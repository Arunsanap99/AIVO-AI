"""Aivo Memory (Hardened): Project Scoping, Knowledge Edges, Experience Learning & User-Controlled Management."""

from __future__ import annotations

from collections import Counter
import json
import math
import re
import time
from typing import Any, Optional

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
    """SQLite-backed project memory, knowledge graph relationships, experience stats, and user forget controls."""

    async def ensure_tables(self) -> None:
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS aivo_memories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                category TEXT NOT NULL,
                project TEXT DEFAULT 'global',
                content TEXT NOT NULL,
                tags TEXT DEFAULT '',
                use_count INTEGER DEFAULT 0,
                success_count INTEGER DEFAULT 0,
                created_at REAL NOT NULL
            )
            """
        )
        # Lightweight forward migration for existing DBs created before Phase 14 hardening
        cols = {r["name"] for r in await db.fetch_all("PRAGMA table_info(aivo_memories)")}
        for col, ddl in (
            ("project", "ALTER TABLE aivo_memories ADD COLUMN project TEXT DEFAULT 'global'"),
            ("use_count", "ALTER TABLE aivo_memories ADD COLUMN use_count INTEGER DEFAULT 0"),
            ("success_count", "ALTER TABLE aivo_memories ADD COLUMN success_count INTEGER DEFAULT 0"),
        ):
            if col not in cols:
                await db.execute(ddl)

        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS aivo_memory_edges (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                src_id INTEGER NOT NULL,
                relation TEXT NOT NULL,
                dst_id INTEGER NOT NULL,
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

    async def remember(
        self,
        content: str,
        category: str = "fact",
        tags: str = "",
        project: str = "global",
    ) -> dict[str, Any]:
        await self.ensure_tables()
        ts = time.time()
        await db.execute(
            "INSERT INTO aivo_memories (category, project, content, tags, created_at) VALUES (?, ?, ?, ?, ?)",
            (category, project.strip().lower() or "global", content.strip(), tags.strip(), ts),
        )
        row = await db.fetch_one("SELECT last_insert_rowid() AS id")
        mem_id = int(row["id"]) if row else 0
        return {"status": "stored", "id": mem_id, "category": category, "project": project, "content": content.strip()}

    async def link_memories(self, src_id: int, relation: str, dst_id: int) -> dict[str, Any]:
        await self.ensure_tables()
        await db.execute(
            "INSERT INTO aivo_memory_edges (src_id, relation, dst_id, created_at) VALUES (?, ?, ?, ?)",
            (src_id, relation.strip().lower(), dst_id, time.time()),
        )
        return {"status": "linked", "src_id": src_id, "relation": relation, "dst_id": dst_id}

    async def get_related(self, memory_id: int) -> list[dict[str, Any]]:
        await self.ensure_tables()
        return await db.fetch_all(
            """
            SELECT e.relation, m.id, m.category, m.project, m.content
            FROM aivo_memory_edges e
            JOIN aivo_memories m ON m.id = e.dst_id
            WHERE e.src_id = ?
            """,
            (memory_id,),
        )

    async def recall(self, query: str, limit: int = 5, project: Optional[str] = None) -> list[dict[str, Any]]:
        await self.ensure_tables()
        if project:
            rows = await db.fetch_all(
                "SELECT id, category, project, content, tags, use_count, success_count, created_at FROM aivo_memories WHERE project = ? OR project = 'global' ORDER BY id DESC LIMIT 300",
                (project.strip().lower(),),
            )
        else:
            rows = await db.fetch_all(
                "SELECT id, category, project, content, tags, use_count, success_count, created_at FROM aivo_memories ORDER BY id DESC LIMIT 300"
            )
        q_vec = Counter(_tokenize(query))
        scored: list[tuple[float, dict[str, Any]]] = []
        for r in rows:
            doc_vec = Counter(_tokenize(f"{r['content']} {r['tags']} {r['category']} {r['project']}"))
            sim = _cosine_counter(q_vec, doc_vec)
            if sim > 0.0:
                # Subtle boost for proven successful experiences
                exp_boost = min(0.15, (r.get("success_count") or 0) * 0.02)
                scored.append((round(sim + exp_boost, 4), r))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [{"score": s, **r} for s, r in scored[:limit]]

    async def record_experience_outcome(self, memory_id: int, succeeded: bool) -> dict[str, Any]:
        await self.ensure_tables()
        if succeeded:
            await db.execute(
                "UPDATE aivo_memories SET use_count = use_count + 1, success_count = success_count + 1 WHERE id = ?",
                (memory_id,),
            )
        else:
            await db.execute("UPDATE aivo_memories SET use_count = use_count + 1 WHERE id = ?", (memory_id,))
        return {"status": "updated", "id": memory_id, "succeeded": succeeded}

    async def forget_memory(self, memory_id: int) -> dict[str, Any]:
        """User-controlled deletion of a stored memory and its graph edges."""
        await self.ensure_tables()
        await db.execute("DELETE FROM aivo_memory_edges WHERE src_id = ? OR dst_id = ?", (memory_id, memory_id))
        await db.execute("DELETE FROM aivo_memories WHERE id = ?", (memory_id,))
        return {"status": "deleted", "id": memory_id}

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
