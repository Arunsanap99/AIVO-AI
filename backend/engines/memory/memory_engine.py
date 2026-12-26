"""Aivo Memory, Learning, Workflow Replay & Self-Improvement Engine."""

from __future__ import annotations

from collections import Counter
import json
import math
import re
import time
from typing import Any

from backend.database.db import db


def _tokenize(text: str) -> list[str]:
    return [t for t in re.findall(r"[a-zA-Z0-9]+", text.lower()) if len(t) > 1]


def _cosine_counter(a: Counter[str], b: Counter[str]) -> float:
    if not a or not b:
        return 0.0
    common = set(a.keys()) & set(b.keys())
    num = sum(a[k] * b[k] for k in common)
    da = math.sqrt(sum(v * v for v in a.values()))
    db_v = math.sqrt(sum(v * v for v in b.values()))
    if da == 0 or db_v == 0:
        return 0.0
    return num / (da * db_v)


class MemoryEngine:
    """Zero-VRAM SQLite memory store with lexical-cosine recall, workflow replay, and self-critique."""

    async def ensure_tables(self) -> None:
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS aivo_memories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                category TEXT NOT NULL,
                content TEXT NOT NULL,
                tags TEXT DEFAULT '',
                created_at REAL NOT NULL
            )
            """
        )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS aivo_workflows (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT UNIQUE NOT NULL,
                steps_json TEXT NOT NULL,
                created_at REAL NOT NULL
            )
            """
        )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS aivo_reflections (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id TEXT NOT NULL,
                outcome TEXT NOT NULL,
                lesson TEXT NOT NULL,
                created_at REAL NOT NULL
            )
            """
        )

    async def remember(self, content: str, category: str = "fact", tags: str = "") -> dict[str, Any]:
        await self.ensure_tables()
        ts = time.time()
        await db.execute(
            "INSERT INTO aivo_memories (category, content, tags, created_at) VALUES (?, ?, ?, ?)",
            (category, content.strip(), tags.strip(), ts),
        )
        return {"status": "stored", "category": category, "content": content.strip()}

    async def recall(self, query: str, limit: int = 5) -> list[dict[str, Any]]:
        await self.ensure_tables()
        rows = await db.fetch_all("SELECT id, category, content, tags, created_at FROM aivo_memories ORDER BY id DESC LIMIT 250")
        q_vec = Counter(_tokenize(query))
        scored: list[tuple[float, dict[str, Any]]] = []
        for r in rows:
            doc_vec = Counter(_tokenize(f"{r['content']} {r['tags']} {r['category']}"))
            sim = _cosine_counter(q_vec, doc_vec)
            if sim > 0.0:
                scored.append((round(sim, 4), r))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [{"score": s, **r} for s, r in scored[:limit]]

    async def save_workflow(self, name: str, steps: list[dict[str, Any]]) -> dict[str, Any]:
        await self.ensure_tables()
        await db.execute(
            """
            INSERT INTO aivo_workflows (name, steps_json, created_at)
            VALUES (?, ?, ?)
            ON CONFLICT(name) DO UPDATE SET steps_json=excluded.steps_json, created_at=excluded.created_at
            """,
            (name.strip().lower(), json.dumps(steps), time.time()),
        )
        return {"status": "saved", "name": name.strip().lower(), "step_count": len(steps)}

    async def get_workflow(self, name: str) -> dict[str, Any] | None:
        await self.ensure_tables()
        row = await db.fetch_one("SELECT name, steps_json, created_at FROM aivo_workflows WHERE name = ?", (name.strip().lower(),))
        if not row:
            return None
        return {"name": row["name"], "steps": json.loads(row["steps_json"]), "created_at": row["created_at"]}

    async def record_reflection(self, task_id: str, outcome: str, lesson: str) -> dict[str, Any]:
        await self.ensure_tables()
        await db.execute(
            "INSERT INTO aivo_reflections (task_id, outcome, lesson, created_at) VALUES (?, ?, ?, ?)",
            (task_id, outcome, lesson.strip(), time.time()),
        )
        return {"status": "recorded", "task_id": task_id, "outcome": outcome}

    async def list_reflections(self, limit: int = 20) -> list[dict[str, Any]]:
        await self.ensure_tables()
        return await db.fetch_all("SELECT * FROM aivo_reflections ORDER BY id DESC LIMIT ?", (limit,))


memory_engine = MemoryEngine()
