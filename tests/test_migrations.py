"""Testes de persistência e migrações (spec v2, §3.6, §5, §11.3). Bancos em tempfile."""

from __future__ import annotations

import os
import shutil
import sqlite3
import stat
import tempfile
import unittest
from pathlib import Path

from softphone.domain.enums import Direction, EndReason
from softphone.persistence import db
from softphone.persistence.contacts_repo import Contact, ContactsRepository
from softphone.persistence.db import (
    LATEST_VERSION,
    MIGRATIONS,
    DbTooNewError,
    connect,
    get_version,
    migrate,
    open_database,
)
from softphone.persistence.history_repo import HistoryEntry, HistoryRepository


def columns(conn, table) -> list[str]:
    return [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]


class TmpDirCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="softphone-test-")
        self.addCleanup(shutil.rmtree, self._tmp, ignore_errors=True)
        self.dbfile = Path(self._tmp) / "softphone.db"
        self._conns = []

    def tearDown(self):
        for c in self._conns:
            try:
                c.close()
            except Exception:
                pass

    def track(self, conn):
        self._conns.append(conn)
        return conn

    def make_v1(self) -> Path:
        """Cria um banco só na versão 1 com dados."""
        conn = connect(self.dbfile)
        conn.execute("BEGIN")
        db.MIGRATIONS[0](conn)
        conn.execute("PRAGMA user_version = 1")
        conn.commit()
        conn.execute(
            "INSERT INTO history (direction, remote_number, remote_name, started_at, duration_s, end_reason, code)"
            " VALUES ('in', '1002', 'Ana', '2026-01-01T10:00:00+00:00', 42, 'REMOTE_HANGUP', NULL)"
        )
        conn.execute(
            "INSERT INTO history (direction, remote_number, remote_name, started_at, duration_s, end_reason, code)"
            " VALUES ('missed', '1003', '', '2026-01-02T10:00:00+00:00', 0, 'MISSED', 487)"
        )
        conn.execute("INSERT INTO contacts (name, number, note) VALUES ('Ana', '1002', 'nota')")
        conn.commit()
        conn.close()
        return self.dbfile


class MigrateTest(TmpDirCase):
    def test_constants(self):
        self.assertEqual(LATEST_VERSION, 2)
        self.assertEqual(len(MIGRATIONS), LATEST_VERSION)

    def test_new_db_goes_to_latest(self):
        conn = self.track(open_database(self.dbfile))
        self.assertEqual(get_version(conn), LATEST_VERSION)
        self.assertEqual(
            columns(conn, "history"),
            ["id", "direction", "remote_number", "remote_name", "started_at", "duration_s",
             "end_reason", "code", "account_id", "account_label"],
        )
        self.assertEqual(columns(conn, "contacts"), ["id", "name", "number", "note", "account_id"])
        idx = [r[1] for r in conn.execute("PRAGMA index_list(history)")]
        self.assertIn("idx_history_account", idx)

    def test_new_db_has_no_backup(self):
        self.track(open_database(self.dbfile)).close()
        self.assertEqual([p.name for p in Path(self._tmp).glob("*.bak-*")], [])

    def test_new_db_memory(self):
        conn = self.track(connect(":memory:"))
        self.assertEqual(get_version(conn), 0)
        self.assertEqual(migrate(conn), LATEST_VERSION)
        self.assertEqual(get_version(conn), LATEST_VERSION)

    def test_connect_creates_parent_dir_and_lock(self):
        target = Path(self._tmp) / "sub" / "dir" / "x.db"
        conn = self.track(connect(target))
        self.assertTrue(target.parent.is_dir())
        self.assertTrue(hasattr(conn, "lock"))

    def test_v1_to_v2_preserves_data(self):
        self.make_v1()
        conn = self.track(connect(self.dbfile))
        self.assertEqual(get_version(conn), 1)
        self.assertNotIn("account_id", columns(conn, "history"))
        self.assertEqual(migrate(conn), 2)
        self.assertEqual(get_version(conn), 2)

        rows = conn.execute("SELECT * FROM history ORDER BY id").fetchall()
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["remote_number"], "1002")
        self.assertEqual(rows[0]["remote_name"], "Ana")
        self.assertEqual(rows[0]["duration_s"], 42)
        self.assertEqual(rows[0]["end_reason"], "REMOTE_HANGUP")
        self.assertIsNone(rows[0]["account_id"])
        self.assertEqual(rows[0]["account_label"], "")
        self.assertEqual(rows[1]["code"], 487)
        self.assertEqual(rows[1]["direction"], "missed")
        c = conn.execute("SELECT * FROM contacts").fetchall()
        self.assertEqual(len(c), 1)
        self.assertEqual((c[0]["name"], c[0]["number"], c[0]["note"]), ("Ana", "1002", "nota"))
        self.assertIsNone(c[0]["account_id"])

    def test_v1_to_v2_creates_backup_0600(self):
        self.make_v1()
        conn = self.track(open_database(self.dbfile))
        bak = Path(f"{self.dbfile}.bak-v1")
        self.assertTrue(bak.exists())
        self.assertEqual(stat.S_IMODE(os.stat(bak).st_mode), 0o600)
        # o backup está na v1 e tem os dados originais
        b = sqlite3.connect(str(bak))
        try:
            self.assertEqual(b.execute("PRAGMA user_version").fetchone()[0], 1)
            self.assertEqual(b.execute("SELECT COUNT(*) FROM history").fetchone()[0], 2)
            self.assertNotIn("account_id", [r[1] for r in b.execute("PRAGMA table_info(history)")])
        finally:
            b.close()
        self.assertEqual(get_version(conn), 2)

    def test_backup_replaces_stale_backup(self):
        self.make_v1()
        bak = Path(f"{self.dbfile}.bak-v1")
        bak.write_bytes(b"lixo")
        self.track(open_database(self.dbfile))
        b = sqlite3.connect(str(bak))
        try:
            self.assertEqual(b.execute("PRAGMA user_version").fetchone()[0], 1)
        finally:
            b.close()

    def test_too_new(self):
        conn = connect(self.dbfile)
        conn.execute(f"PRAGMA user_version = {LATEST_VERSION + 1}")
        conn.commit()
        with self.assertRaises(DbTooNewError) as cm:
            migrate(conn)
        self.assertEqual(cm.exception.found, LATEST_VERSION + 1)
        self.assertEqual(cm.exception.supported, LATEST_VERSION)
        self.assertIn(str(LATEST_VERSION + 1), str(cm.exception))
        self.assertEqual(get_version(conn), LATEST_VERSION + 1)
        conn.close()
        self.assertEqual([p.name for p in Path(self._tmp).glob("*.bak-*")], [])

    def test_open_database_too_new_closes_and_raises(self):
        conn = connect(self.dbfile)
        conn.execute("PRAGMA user_version = 99")
        conn.commit()
        conn.close()
        with self.assertRaises(DbTooNewError):
            open_database(self.dbfile)

    def test_idempotent(self):
        conn = self.track(open_database(self.dbfile))
        HistoryRepository(conn).add(HistoryEntry(remote_number="1"))
        self.assertEqual(migrate(conn), LATEST_VERSION)
        self.assertEqual(migrate(conn), LATEST_VERSION)
        self.assertEqual(get_version(conn), LATEST_VERSION)
        self.assertEqual(len(HistoryRepository(conn).list()), 1)
        # Reabrir também não cria backup nem altera nada
        conn.close()
        conn2 = self.track(open_database(self.dbfile))
        self.assertEqual(get_version(conn2), LATEST_VERSION)
        self.assertEqual(len(HistoryRepository(conn2).list()), 1)
        self.assertEqual([p.name for p in Path(self._tmp).glob("*.bak-*")], [])

    def test_failed_migration_rolls_back(self):
        self.make_v1()
        conn = self.track(connect(self.dbfile))
        original = list(db.MIGRATIONS)

        def boom(c):
            c.execute("ALTER TABLE history ADD COLUMN account_id TEXT")
            raise RuntimeError("falha")

        db.MIGRATIONS[1] = boom
        self.addCleanup(lambda: db.MIGRATIONS.__setitem__(slice(None), original))
        with self.assertRaises(RuntimeError):
            migrate(conn)
        self.assertEqual(get_version(conn), 1)
        self.assertNotIn("account_id", columns(conn, "history"))
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM history").fetchone()[0], 2)

    def test_check_constraint_direction(self):
        conn = self.track(open_database(self.dbfile))
        with self.assertRaises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO history (direction, started_at) VALUES ('xx', '2026-01-01')"
            )


class HistoryRepositoryTest(TmpDirCase):
    def setUp(self):
        super().setUp()
        self.conn = self.track(open_database(self.dbfile))
        self.repo = HistoryRepository(self.conn)

    def test_add_and_list_roundtrip(self):
        i = self.repo.add(HistoryEntry(
            direction="in", remote_number="1002", remote_name="Ana",
            started_at="2026-02-01T10:00:00+00:00", duration_s=30, end_reason="REMOTE_HANGUP",
            code=200, account_id="acc-1", account_label="Casa"))
        self.assertIsInstance(i, int)
        (e,) = self.repo.list()
        self.assertEqual(e.id, i)
        self.assertEqual((e.direction, e.remote_number, e.remote_name), ("in", "1002", "Ana"))
        self.assertEqual((e.duration_s, e.end_reason, e.code), (30, "REMOTE_HANGUP", 200))
        self.assertEqual((e.account_id, e.account_label), ("acc-1", "Casa"))
        self.assertEqual(e.started_at, "2026-02-01T10:00:00+00:00")

    def test_defaults(self):
        self.repo.add(HistoryEntry(remote_number="9"))
        (e,) = self.repo.list()
        self.assertEqual(e.direction, "out")
        self.assertIsNone(e.account_id)
        self.assertEqual(e.account_label, "")
        self.assertIsNone(e.code)
        self.assertTrue(e.started_at)  # preenchido com "agora"
        self.assertIn("+00:00", e.started_at)

    def test_enums_accepted(self):
        self.repo.add(HistoryEntry(direction=Direction.IN.value.lower(), end_reason=EndReason.BUSY))
        (e,) = self.repo.list()
        self.assertEqual(e.end_reason, "BUSY")

    def test_list_order_and_limit(self):
        for n in range(5):
            self.repo.add(HistoryEntry(remote_number=str(n), started_at=f"2026-03-0{n + 1}T00:00:00+00:00"))
        nums = [e.remote_number for e in self.repo.list()]
        self.assertEqual(nums, ["4", "3", "2", "1", "0"])
        self.assertEqual([e.remote_number for e in self.repo.list(limit=2)], ["4", "3"])

    def test_filter_direction_and_account(self):
        self.repo.add(HistoryEntry(direction="in", remote_number="1", account_id="a"))
        self.repo.add(HistoryEntry(direction="out", remote_number="2", account_id="a"))
        self.repo.add(HistoryEntry(direction="missed", remote_number="3", account_id="b"))
        self.repo.add(HistoryEntry(direction="in", remote_number="4", account_id=None))
        self.assertEqual({e.remote_number for e in self.repo.list(account_id="a")}, {"1", "2"})
        self.assertEqual({e.remote_number for e in self.repo.list(account_id="b")}, {"3"})
        self.assertEqual({e.remote_number for e in self.repo.list(direction="in")}, {"1", "4"})
        self.assertEqual(
            {e.remote_number for e in self.repo.list(direction="in", account_id="a")}, {"1"}
        )
        self.assertEqual(len(self.repo.list()), 4)
        self.assertEqual(self.repo.list(account_id="zzz"), [])

    def test_delete_and_clear(self):
        a = self.repo.add(HistoryEntry(remote_number="1"))
        self.repo.add(HistoryEntry(remote_number="2"))
        self.repo.delete(a)
        self.assertEqual([e.remote_number for e in self.repo.list()], ["2"])
        self.repo.delete(9999)  # inexistente: sem erro
        self.repo.clear()
        self.assertEqual(self.repo.list(), [])

    def test_invalid_direction_rejected(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.repo.add(HistoryEntry(direction="sideways"))

    def test_old_rows_show_as_no_account_after_migration(self):
        self.conn.close()
        self.dbfile.unlink()
        self.make_v1()
        conn = self.track(open_database(self.dbfile))
        entries = HistoryRepository(conn).list()
        self.assertEqual(len(entries), 2)
        self.assertTrue(all(e.account_id is None and e.account_label == "" for e in entries))


class ContactsRepositoryTest(TmpDirCase):
    def setUp(self):
        super().setUp()
        self.conn = self.track(open_database(self.dbfile))
        self.repo = ContactsRepository(self.conn)

    def test_add_get_roundtrip(self):
        i = self.repo.add(Contact(name="Ana", number="1002", note="n", account_id="acc-1"))
        c = self.repo.get(i)
        self.assertEqual((c.id, c.name, c.number, c.note, c.account_id), (i, "Ana", "1002", "n", "acc-1"))

    def test_defaults_and_none_note(self):
        i = self.repo.add(Contact(name="Bia", number="1"))
        c = self.repo.get(i)
        self.assertIsNone(c.account_id)
        self.assertEqual(c.note, "")

    def test_get_missing(self):
        self.assertIsNone(self.repo.get(12345))
        self.assertIsNone(self.repo.find_by_number("nope"))

    def test_update(self):
        i = self.repo.add(Contact(name="Ana", number="1002"))
        self.repo.update(Contact(id=i, name="Ana B", number="1003", note="x", account_id="acc-2"))
        c = self.repo.get(i)
        self.assertEqual((c.name, c.number, c.note, c.account_id), ("Ana B", "1003", "x", "acc-2"))

    def test_update_without_id(self):
        with self.assertRaises(ValueError):
            self.repo.update(Contact(name="x", number="y"))

    def test_delete(self):
        i = self.repo.add(Contact(name="Ana", number="1002"))
        self.repo.delete(i)
        self.assertIsNone(self.repo.get(i))
        self.repo.delete(i)

    def test_duplicate_number_integrity_error(self):
        self.repo.add(Contact(name="Ana", number="1002"))
        with self.assertRaises(sqlite3.IntegrityError):
            self.repo.add(Contact(name="Outra", number="1002"))
        # a conexão continua utilizável após a falha
        self.assertEqual(len(self.repo.list()), 1)
        self.repo.add(Contact(name="Outra", number="1003"))
        self.assertEqual(len(self.repo.list()), 2)

    def test_update_duplicate_number_integrity_error(self):
        self.repo.add(Contact(name="Ana", number="1002"))
        j = self.repo.add(Contact(name="Bia", number="1003"))
        with self.assertRaises(sqlite3.IntegrityError):
            self.repo.update(Contact(id=j, name="Bia", number="1002"))
        self.assertEqual(self.repo.get(j).number, "1003")

    def test_list_order_case_insensitive(self):
        for n, num in (("bruno", "2"), ("Ana", "1"), ("carla", "3")):
            self.repo.add(Contact(name=n, number=num))
        self.assertEqual([c.name for c in self.repo.list()], ["Ana", "bruno", "carla"])

    def test_list_search(self):
        self.repo.add(Contact(name="Ana Souza", number="1001"))
        self.repo.add(Contact(name="Bruno", number="2002"))
        self.assertEqual([c.name for c in self.repo.list("ana")], ["Ana Souza"])
        self.assertEqual([c.name for c in self.repo.list("200")], ["Bruno"])
        self.assertEqual(self.repo.list("zzz"), [])

    def test_list_search_escapes_wildcards(self):
        self.repo.add(Contact(name="100%", number="1"))
        self.repo.add(Contact(name="abc", number="2"))
        self.repo.add(Contact(name="a_c", number="3"))
        self.assertEqual([c.name for c in self.repo.list("%")], ["100%"])
        self.assertEqual([c.name for c in self.repo.list("_")], ["a_c"])

    def test_find_by_number(self):
        self.repo.add(Contact(name="Ana", number="1002"))
        self.assertEqual(self.repo.find_by_number("1002").name, "Ana")

    def test_clear_account(self):
        a = self.repo.add(Contact(name="A", number="1", account_id="acc-1"))
        b = self.repo.add(Contact(name="B", number="2", account_id="acc-1"))
        c = self.repo.add(Contact(name="C", number="3", account_id="acc-2"))
        d = self.repo.add(Contact(name="D", number="4"))
        self.assertEqual(self.repo.clear_account("acc-1"), 2)
        self.assertIsNone(self.repo.get(a).account_id)
        self.assertIsNone(self.repo.get(b).account_id)
        self.assertEqual(self.repo.get(c).account_id, "acc-2")
        self.assertIsNone(self.repo.get(d).account_id)
        self.assertEqual(self.repo.clear_account("acc-1"), 0)
        self.assertEqual(len(self.repo.list()), 4)  # contatos não são apagados

    def test_clear_account_does_not_touch_history(self):
        h = HistoryRepository(self.conn)
        h.add(HistoryEntry(remote_number="1", account_id="acc-1", account_label="Casa"))
        self.repo.add(Contact(name="A", number="1", account_id="acc-1"))
        self.repo.clear_account("acc-1")
        (e,) = h.list()
        self.assertEqual((e.account_id, e.account_label), ("acc-1", "Casa"))

    def test_migrated_v1_contacts_have_no_account(self):
        self.conn.close()
        self.dbfile.unlink()
        self.make_v1()
        conn = self.track(open_database(self.dbfile))
        (c,) = ContactsRepository(conn).list()
        self.assertEqual((c.name, c.number, c.note), ("Ana", "1002", "nota"))
        self.assertIsNone(c.account_id)


if __name__ == "__main__":
    unittest.main()
