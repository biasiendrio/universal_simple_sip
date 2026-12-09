"""Repositório do histórico de chamadas (spec v2, §3.6)."""

from __future__ import annotations

import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum

_COLUMNS = (
    "id, direction, remote_number, remote_name, started_at, duration_s, "
    "end_reason, code, account_id, account_label"
)


@dataclass
class HistoryEntry:
    id: int | None = None
    direction: str = "out"  # 'in' | 'out' | 'missed'
    remote_number: str = ""
    remote_name: str = ""
    started_at: str = ""  # ISO-8601 UTC; vazio => agora, ao adicionar
    duration_s: int = 0
    end_reason: str = ""
    code: int | None = None
    account_id: str | None = None
    account_label: str = ""


def _text(value: object) -> str:
    return value.value if isinstance(value, Enum) else ("" if value is None else str(value))


def _row_to_entry(row: sqlite3.Row | tuple) -> HistoryEntry:
    return HistoryEntry(
        id=row[0],
        direction=row[1],
        remote_number=row[2],
        remote_name=row[3],
        started_at=row[4],
        duration_s=row[5],
        end_reason=row[6],
        code=row[7],
        account_id=row[8],
        account_label=row[9],
    )


class HistoryRepository:
    def __init__(self, conn: sqlite3.Connection, lock: threading.RLock | None = None) -> None:
        self._conn = conn
        self._lock = lock or getattr(conn, "lock", None) or threading.RLock()

    def add(self, entry: HistoryEntry) -> int:
        started = entry.started_at or datetime.now(timezone.utc).isoformat()
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO history (direction, remote_number, remote_name, started_at, "
                "duration_s, end_reason, code, account_id, account_label) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    _text(entry.direction),
                    entry.remote_number or "",
                    entry.remote_name or "",
                    started,
                    int(entry.duration_s or 0),
                    _text(entry.end_reason),
                    entry.code,
                    entry.account_id,
                    entry.account_label or "",
                ),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def list(
        self,
        limit: int = 200,
        direction: str | None = None,
        account_id: str | None = None,
    ) -> list[HistoryEntry]:
        where: list[str] = []
        params: list[object] = []
        if direction is not None:
            where.append("direction = ?")
            params.append(direction)
        if account_id is not None:
            where.append("account_id = ?")
            params.append(account_id)
        sql = f"SELECT {_COLUMNS} FROM history"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY started_at DESC, id DESC LIMIT ?"
        params.append(int(limit))
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [_row_to_entry(r) for r in rows]

    def delete(self, entry_id: int) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM history WHERE id = ?", (entry_id,))
            self._conn.commit()

    def clear(self) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM history")
            self._conn.commit()
