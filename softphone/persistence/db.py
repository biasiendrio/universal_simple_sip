"""Banco SQLite com migrações por ``PRAGMA user_version`` (spec v2, §3.6 e §5.1)."""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Callable
from pathlib import Path

LATEST_VERSION = 2


class DbTooNewError(Exception):
    """O banco foi criado por uma versão mais nova do aplicativo."""

    def __init__(self, found: int, supported: int = LATEST_VERSION) -> None:
        self.found = found
        self.supported = supported
        super().__init__(
            f"O banco de dados é da versão {found}, mas este aplicativo só entende até a "
            f"versão {supported}. Atualize o aplicativo."
        )


class Connection(sqlite3.Connection):
    """Conexão com um lock compartilhado pelos repositórios."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.lock = threading.RLock()


def _migration_1(conn: sqlite3.Connection) -> None:
    """Esquema inicial, sem as colunas de conta (account_id/account_label)."""
    conn.execute(
        """CREATE TABLE history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            direction TEXT NOT NULL CHECK (direction IN ('in', 'out', 'missed')),
            remote_number TEXT NOT NULL DEFAULT '',
            remote_name TEXT NOT NULL DEFAULT '',
            started_at TEXT NOT NULL,
            duration_s INTEGER NOT NULL DEFAULT 0,
            end_reason TEXT NOT NULL DEFAULT '',
            code INTEGER
        )"""
    )
    conn.execute(
        """CREATE TABLE contacts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            number TEXT NOT NULL,
            note TEXT,
            UNIQUE (number)
        )"""
    )


def _migration_2(conn: sqlite3.Connection) -> None:
    """Várias contas: account_id em history/contacts, account_label em history."""
    conn.execute("ALTER TABLE history ADD COLUMN account_id TEXT")
    conn.execute("ALTER TABLE history ADD COLUMN account_label TEXT NOT NULL DEFAULT ''")
    conn.execute("ALTER TABLE contacts ADD COLUMN account_id TEXT")
    conn.execute("CREATE INDEX idx_history_account ON history(account_id, started_at)")


MIGRATIONS: list[Callable[[sqlite3.Connection], None]] = [_migration_1, _migration_2]

assert len(MIGRATIONS) == LATEST_VERSION


def connect(path: str | Path) -> sqlite3.Connection:
    """Abre (e cria, se preciso) o banco. NÃO migra: chame ``migrate`` (ou ``open_database``).

    ``check_same_thread=False``; o lock fica em ``conn.lock`` (usado pelos repositórios).
    """
    target = str(path)
    if target != ":memory:" and not target.startswith("file:"):
        Path(target).expanduser().parent.mkdir(parents=True, exist_ok=True)
        target = str(Path(target).expanduser())
    conn = sqlite3.connect(target, check_same_thread=False, factory=Connection)
    conn.row_factory = sqlite3.Row
    return conn


def get_version(conn: sqlite3.Connection) -> int:
    return int(conn.execute("PRAGMA user_version").fetchone()[0])


def _db_file(conn: sqlite3.Connection) -> str:
    for row in conn.execute("PRAGMA database_list"):
        if row[1] == "main":
            return row[2] or ""
    return ""


def _backup(conn: sqlite3.Connection, old_version: int) -> Path | None:
    file = _db_file(conn)
    if not file:
        return None  # em memória
    dest = Path(f"{file}.bak-v{old_version}")
    if dest.exists():
        dest.unlink()
    bak = sqlite3.connect(str(dest))
    try:
        conn.backup(bak)
    finally:
        bak.close()
    try:
        dest.chmod(0o600)
    except OSError:
        pass
    return dest


def migrate(conn: sqlite3.Connection) -> int:
    """Aplica as migrações pendentes. Devolve a versão final.

    - ``user_version > LATEST_VERSION`` levanta ``DbTooNewError``.
    - Em banco de arquivo com versão > 0 e migrações pendentes, copia o arquivo para
      ``<arquivo>.bak-v<antiga>`` antes de migrar.
    - Cada migração roda em uma transação junto com o ``PRAGMA user_version = n``.
    """
    current = get_version(conn)
    if current > LATEST_VERSION:
        raise DbTooNewError(current)
    if current == LATEST_VERSION:
        return current
    if conn.in_transaction:
        conn.commit()
    if current > 0:
        _backup(conn, current)
    for n in range(current + 1, LATEST_VERSION + 1):
        conn.execute("BEGIN")
        try:
            MIGRATIONS[n - 1](conn)
            conn.execute(f"PRAGMA user_version = {n}")
        except BaseException:
            conn.rollback()
            raise
        conn.commit()
    return LATEST_VERSION


def open_database(path: str | Path) -> sqlite3.Connection:
    """``connect`` + ``migrate``. Fecha a conexão se a migração falhar."""
    conn = connect(path)
    try:
        migrate(conn)
    except BaseException:
        conn.close()
        raise
    return conn
