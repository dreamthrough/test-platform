"""Portable database-backed LangMem store for PostgreSQL (and SQLite fallback)."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
import json
import math
from datetime import datetime, timezone
from hashlib import blake2b
from threading import RLock

from langgraph.store.base import BaseStore, GetOp, Item, PutOp, SearchItem, SearchOp

from ..memory_store import DIMENSIONS, memory_scope, terms


def feature_vector(text: str) -> list[float]:
    vector = [0.0] * DIMENSIONS
    for word in terms(text):
        index = int.from_bytes(blake2b(word.encode(), digest_size=8).digest(), "little") % DIMENSIONS
        vector[index] += 1.0
    norm = math.sqrt(sum(v * v for v in vector))
    if norm > 0:
        return [v / norm for v in vector]
    return vector


def _cosine_similarity(a: list[float], b: list[float]) -> float:
    if len(a) != len(b):
        return 0.0
    return sum(x * y for x, y in zip(a, b))


class DatabaseMemoryStore(BaseStore):
    """Stores LangMem memories in the shared relational DB (PostgreSQL/SQLite)."""

    def __init__(self, connect):
        self._connect = connect
        self._lock = RLock()

    @contextmanager
    def transaction(self):
        with self._lock:
            yield

    def batch(self, ops):
        return [self._execute(op) for op in ops]

    async def abatch(self, ops):
        return await asyncio.to_thread(self.batch, tuple(ops))

    def _execute(self, op):
        if isinstance(op, GetOp):
            scope = memory_scope(op.namespace)
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT memory_key, content, created_at, updated_at FROM agent_memories WHERE scope=? AND memory_key=?",
                    (scope, op.key),
                ).fetchone()
            return self._item(op.namespace, row) if row else None

        if isinstance(op, PutOp):
            scope = memory_scope(op.namespace)
            with self._connect() as conn:
                if op.value is None:
                    conn.execute(
                        "DELETE FROM agent_memories WHERE scope=? AND memory_key=?",
                        (scope, op.key),
                    )
                    return None
                content = op.value.get("content")
                if not isinstance(content, str) or not content.strip():
                    raise ValueError("记忆内容不能为空。")
                now = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
                vec_json = json.dumps(feature_vector(content))
                conn.execute(
                    """INSERT INTO agent_memories(scope, memory_key, content, embedding_json, created_at, updated_at)
                    VALUES(?, ?, ?, ?, ?, ?)
                    ON CONFLICT (scope, memory_key) DO UPDATE SET
                        content=excluded.content,
                        embedding_json=excluded.embedding_json,
                        updated_at=excluded.updated_at""",
                    (scope, op.key, content, vec_json, now, now),
                )
            return None

        if isinstance(op, SearchOp):
            scope = memory_scope(op.namespace_prefix)
            with self._connect() as conn:
                rows = conn.execute(
                    """SELECT memory_key, content, embedding_json, created_at, updated_at
                    FROM agent_memories WHERE scope=?
                    ORDER BY updated_at DESC, id DESC LIMIT 500""",
                    (scope,),
                ).fetchall()
            if not op.query or not op.query.strip():
                sliced = rows[op.offset : op.offset + op.limit]
                return [self._search_item(op.namespace_prefix, row, None) for row in sliced]
            query_vec = feature_vector(op.query)
            scored = []
            for row in rows:
                try:
                    row_vec = json.loads(row["embedding_json"])
                except (TypeError, ValueError):
                    row_vec = []
                score = _cosine_similarity(query_vec, row_vec)
                scored.append((score, row))
            scored.sort(key=lambda pair: pair[0], reverse=True)
            sliced = scored[op.offset : op.offset + op.limit]
            return [self._search_item(op.namespace_prefix, row, score) for score, row in sliced]

        raise NotImplementedError(f"Unsupported store operation: {type(op).__name__}")

    @staticmethod
    def _item(namespace, row):
        return Item(
            value={"content": row["content"]},
            key=row["memory_key"],
            namespace=namespace,
            created_at=datetime.fromisoformat(row["created_at"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
        )

    @staticmethod
    def _search_item(namespace, row, score):
        return SearchItem(
            namespace=namespace,
            key=row["memory_key"],
            value={"content": row["content"]},
            created_at=datetime.fromisoformat(row["created_at"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
            score=score,
        )
