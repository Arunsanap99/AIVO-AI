"""Self-Learning Skill Factory, Proactive Reminders & Offline-Required Task Queue."""

from __future__ import annotations

import json
import time
from typing import Any

from backend.database.db import db


class SkillAndProactiveEngine:
    """Persists reusable verified skills, proactive reminders, and offline task queues in SQLite."""

    async def ensure_tables(self) -> None:
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS aivo_skills (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT UNIQUE NOT NULL,
                description TEXT NOT NULL,
                steps_json TEXT NOT NULL,
                runs INTEGER DEFAULT 0,
                successes INTEGER DEFAULT 0,
                created_at REAL NOT NULL
            )
            """
        )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS aivo_reminders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                due_ts REAL NOT NULL,
                triggered INTEGER DEFAULT 0,
                created_at REAL NOT NULL
            )
            """
        )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS aivo_offline_queue (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                instruction TEXT NOT NULL,
                status TEXT DEFAULT 'queued',
                created_at REAL NOT NULL
            )
            """
        )

    async def register_skill(self, name: str, description: str, steps: list[dict[str, Any]]) -> dict[str, Any]:
        await self.ensure_tables()
        clean_name = name.strip().lower().replace(" ", "_")
        await db.execute(
            """
            INSERT INTO aivo_skills (name, description, steps_json, created_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(name) DO UPDATE SET description=excluded.description, steps_json=excluded.steps_json
            """,
            (clean_name, description.strip(), json.dumps(steps), time.time()),
        )
        return {"status": "registered", "name": clean_name, "step_count": len(steps)}

    async def record_skill_outcome(self, name: str, succeeded: bool) -> dict[str, Any]:
        await self.ensure_tables()
        clean_name = name.strip().lower().replace(" ", "_")
        if succeeded:
            await db.execute("UPDATE aivo_skills SET runs = runs + 1, successes = successes + 1 WHERE name = ?", (clean_name,))
        else:
            await db.execute("UPDATE aivo_skills SET runs = runs + 1 WHERE name = ?", (clean_name,))
        return {"status": "recorded", "name": clean_name, "succeeded": succeeded}

    async def list_skills(self) -> list[dict[str, Any]]:
        await self.ensure_tables()
        rows = await db.fetch_all("SELECT name, description, steps_json, runs, successes FROM aivo_skills ORDER BY successes DESC")
        return [
            {
                "name": r["name"],
                "description": r["description"],
                "steps": json.loads(r["steps_json"]),
                "runs": r["runs"],
                "successes": r["successes"],
            }
            for r in rows
        ]

    async def add_reminder(self, title: str, delay_seconds: float) -> dict[str, Any]:
        await self.ensure_tables()
        now = time.time()
        due = now + max(0.0, delay_seconds)
        await db.execute("INSERT INTO aivo_reminders (title, due_ts, created_at) VALUES (?, ?, ?)", (title.strip(), due, now))
        row = await db.fetch_one("SELECT last_insert_rowid() AS id")
        return {"status": "scheduled", "id": int(row["id"]) if row else 0, "title": title.strip(), "due_ts": round(due, 2)}

    async def get_due_reminders(self) -> list[dict[str, Any]]:
        await self.ensure_tables()
        now = time.time()
        rows = await db.fetch_all("SELECT id, title, due_ts FROM aivo_reminders WHERE triggered = 0 AND due_ts <= ?", (now,))
        for r in rows:
            await db.execute("UPDATE aivo_reminders SET triggered = 1 WHERE id = ?", (r["id"],))
        return rows

    async def enqueue_offline_task(self, instruction: str) -> dict[str, Any]:
        await self.ensure_tables()
        await db.execute("INSERT INTO aivo_offline_queue (instruction, status, created_at) VALUES (?, 'queued', ?)", (instruction.strip(), time.time()))
        row = await db.fetch_one("SELECT last_insert_rowid() AS id")
        return {"status": "queued", "id": int(row["id"]) if row else 0, "instruction": instruction.strip()}

    async def list_offline_queue(self) -> list[dict[str, Any]]:
        await self.ensure_tables()
        return await db.fetch_all("SELECT * FROM aivo_offline_queue WHERE status = 'queued' ORDER BY id ASC")


skill_proactive_engine = SkillAndProactiveEngine()
