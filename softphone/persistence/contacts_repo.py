"""Repositório de contatos (spec v2, §3.6).

``add``/``update`` com número duplicado levantam ``sqlite3.IntegrityError`` (UNIQUE(number)).
"""

from __future__ import annotations

import sqlite3
import threading
from dataclasses import dataclass

_COLUMNS = "id, name, number, note, account_id"


@dataclass
class Contact:
    id: int | None = None
    name: str = ""
    number: str = ""
    note: str = ""
    account_id: str | None = None  # conta preferida para discar


def _row_to_contact(row: sqlite3.Row | tuple) -> Contact:
    return Contact(id=row[0], name=row[1], number=row[2], note=row[3] or "", account_id=row[4])


def _escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class ContactsRepository:
    def __init__(self, conn: sqlite3.Connection, lock: threading.RLock | None = None) -> None:
        self._conn = conn
        self._lock = lock or getattr(conn, "lock", None) or threading.RLock()

    def add(self, c: Contact) -> int:
        with self._lock:
            try:
                cur = self._conn.execute(
                    "INSERT INTO contacts (name, number, note, account_id) VALUES (?, ?, ?, ?)",
                    (c.name, c.number, c.note, c.account_id),
                )
                self._conn.commit()
            except sqlite3.Error:
                self._conn.rollback()
                raise
            return int(cur.lastrowid)

    def update(self, c: Contact) -> None:
        if c.id is None:
            raise ValueError("Contato sem id.")
        with self._lock:
            try:
                self._conn.execute(
                    "UPDATE contacts SET name = ?, number = ?, note = ?, account_id = ? WHERE id = ?",
                    (c.name, c.number, c.note, c.account_id, c.id),
                )
                self._conn.commit()
            except sqlite3.Error:
                self._conn.rollback()
                raise

    def delete(self, contact_id: int) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM contacts WHERE id = ?", (contact_id,))
            self._conn.commit()

    def get(self, contact_id: int) -> Contact | None:
        with self._lock:
            row = self._conn.execute(
                f"SELECT {_COLUMNS} FROM contacts WHERE id = ?", (contact_id,)
            ).fetchone()
        return _row_to_contact(row) if row else None

    def list(self, search: str = "") -> list[Contact]:
        sql = f"SELECT {_COLUMNS} FROM contacts"
        params: list[object] = []
        if search:
            like = f"%{_escape_like(search)}%"
            sql += " WHERE name LIKE ? ESCAPE '\\' OR number LIKE ? ESCAPE '\\'"
            params += [like, like]
        sql += " ORDER BY name COLLATE NOCASE, id"
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [_row_to_contact(r) for r in rows]

    def find_by_number(self, number: str) -> Contact | None:
        with self._lock:
            row = self._conn.execute(
                f"SELECT {_COLUMNS} FROM contacts WHERE number = ?", (number,)
            ).fetchone()
        return _row_to_contact(row) if row else None

    def clear_account(self, account_id: str) -> int:
        """Zera ``account_id`` dos contatos da conta (usado em remove_account). Devolve as linhas."""
        with self._lock:
            cur = self._conn.execute(
                "UPDATE contacts SET account_id = NULL WHERE account_id = ?", (account_id,)
            )
            self._conn.commit()
            return cur.rowcount
