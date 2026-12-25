"""Async SQLite persistence layer for AIVO AI."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional

import aiosqlite

from backend.config import settings


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    instruction TEXT NOT NULL,
    status TEXT NOT NULL,
    priority INTEGER NOT NULL DEFAULT 5,
    mode TEXT NOT NULL DEFAULT 'autonomous',
    plan_json TEXT,
    result_summary TEXT,
    error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS task_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL,
    step TEXT NOT NULL,
    message TEXT NOT NULL,
    payload_json TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY(task_id) REFERENCES tasks(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS memories (
    id TEXT PRIMARY KEY,
    category TEXT NOT NULL,
    content TEXT NOT NULL,
    metadata_json TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS conversations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    language TEXT NOT NULL DEFAULT 'en',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    action TEXT NOT NULL,
    risk_tier TEXT NOT NULL,
    approved INTEGER NOT NULL,
    details_json TEXT,
    created_at TEXT NOT NULL
);
"""


class Database:
    """Thin async SQLite wrapper with explicit lifecycle."""

    def __init__(self, db_path: Optional[str] = None) -> None:
        self.db_path = Path(db_path or settings.aivo_db_path)
        self.conn: Optional[aiosqlite.Connection] = None

    async def connect(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = await aiosqlite.connect(str(self.db_path), timeout=15.0)
        self.conn.row_factory = aiosqlite.Row
        await self.conn.execute("PRAGMA busy_timeout=5000;")
        try:
            await self.conn.execute("PRAGMA journal_mode=WAL;")
        except Exception:
            pass
        await self.conn.executescript(SCHEMA_SQL)
        # Recover any orphaned tasks left non-terminal from a previous process crash/restart
        await self.conn.execute(
            """
            UPDATE tasks
            SET status = 'failed',
                error = COALESCE(error, 'Interrupted by backend restart')
            WHERE status IN ('queued', 'planning', 'running', 'paused', 'awaiting_confirmation')
            """
        )
        await self.conn.commit()

    async def close(self) -> None:
        if self.conn is not None:
            await self.conn.close()
            self.conn = None

    async def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        assert self.conn is not None, "Database not connected"
        await self.conn.execute(sql, params)
        await self.conn.commit()

    async def fetch_all(self, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        assert self.conn is not None, "Database not connected"
        async with self.conn.execute(sql, params) as cursor:
            rows = await cursor.fetchall()
            return [dict(r) for r in rows]

    async def fetch_one(self, sql: str, params: tuple[Any, ...] = ()) -> Optional[dict[str, Any]]:
        assert self.conn is not None, "Database not connected"
        async with self.conn.execute(sql, params) as cursor:
            row = await cursor.fetchone()
            return dict(row) if row else None

    async def log_audit(
        self,
        action: str,
        risk_tier: str,
        approved: bool,
        details: Optional[dict[str, Any]],
        timestamp: str,
    ) -> None:
        await self.execute(
            "INSERT INTO audit_logs (action, risk_tier, approved, details_json, created_at) VALUES (?, ?, ?, ?, ?)",
            (action, risk_tier, 1 if approved else 0, json.dumps(details or {}), timestamp),
        )


db = Database()
