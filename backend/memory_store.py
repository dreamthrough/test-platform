"""SQLite store for the project's LangMem text memories."""
import asyncio
import os
import re
import unicodedata
from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import blake2b
from pathlib import Path
from threading import RLock

import apsw
import sqlite_vec
from langgraph.store.base import BaseStore, GetOp, Item, PutOp, SearchItem, SearchOp

NAMESPACE = 'test_agent_memories'
DIMENSIONS = 512
WORDS = re.compile(r'[a-z0-9_.-]+|[\u3400-\u9fff]+')


def terms(text):
    normalized = unicodedata.normalize('NFKC', text).casefold().strip()
    words = set()
    for word in WORDS.findall(normalized):
        if '\u3400' <= word[0] <= '\u9fff' and len(word) > 1:
            words.update(word[i:i + 2] for i in range(len(word) - 1))
        else:
            words.add(word)
    return words or ({normalized} if normalized else set())


def embedding(text):
    # Stable feature hashing keeps Chinese and English keyword retrieval local.
    vector = [0.0] * DIMENSIONS
    for word in terms(text):
        index = int.from_bytes(blake2b(word.encode(), digest_size=8).digest(), 'little') % DIMENSIONS
        vector[index] += 1.0
    return sqlite_vec.serialize_float32(vector)


def memory_scope(namespace):
    if len(namespace) != 2 or namespace[0] != NAMESPACE:
        raise ValueError('记忆操作需要指定项目对话的记忆范围。')
    return namespace[1]


class SqliteMemoryStore(BaseStore):
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        os.close(os.open(path, os.O_CREAT | os.O_RDWR, 0o600))
        self._db = apsw.Connection(str(path))
        self._lock = RLock()
        self._db.set_busy_timeout(5000)
        try:
            self._db.enable_load_extension(True)
            self._db.load_extension(sqlite_vec.loadable_path())
        finally:
            self._db.enable_load_extension(False)
        self._db.execute('PRAGMA journal_mode=WAL').get
        self._db.transaction_mode = 'IMMEDIATE'
        with self.transaction():
            self._db.execute(f'''
                CREATE TABLE IF NOT EXISTS memories (
                    id INTEGER PRIMARY KEY,
                    scope TEXT NOT NULL,
                    memory_key TEXT NOT NULL,
                    content TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE (scope, memory_key)
                );
                CREATE VIRTUAL TABLE IF NOT EXISTS memory_vectors USING vec0(
                    scope TEXT PARTITION KEY,
                    embedding FLOAT[{DIMENSIONS}] DISTANCE_METRIC=cosine
                );
            ''')

    @contextmanager
    def transaction(self):
        with self._lock, self._db:
            yield

    def batch(self, ops):
        ops = tuple(ops)
        context = self.transaction() if any(isinstance(op, PutOp) for op in ops) else self._lock
        with context:
            return [self._execute(op) for op in ops]

    async def abatch(self, ops):
        return await asyncio.to_thread(self.batch, tuple(ops))

    def _execute(self, op):
        if isinstance(op, GetOp):
            scope = memory_scope(op.namespace)
            row = self._db.execute('SELECT memory_key, content, created_at, updated_at FROM memories WHERE scope=? AND memory_key=?',
                                   (scope, op.key)).fetchone()
            return Item(namespace=op.namespace, **self._fields(row)) if row else None
        if isinstance(op, PutOp):
            self._put(op)
            return None
        if isinstance(op, SearchOp):
            return self._search(op)
        raise ValueError('项目对话的记忆存储仅支持读取、检索、保存和删除记忆。')

    @staticmethod
    def _fields(row):
        key, content, created_at, updated_at = row
        return {'key': key, 'value': {'content': content}, 'created_at': datetime.fromisoformat(created_at),
                'updated_at': datetime.fromisoformat(updated_at)}

    def _put(self, op):
        scope = memory_scope(op.namespace)
        if op.value is None:
            row_id = self._db.execute('DELETE FROM memories WHERE scope=? AND memory_key=? RETURNING id',
                                      (scope, op.key)).get
            if row_id is not None:
                self._db.execute('DELETE FROM memory_vectors WHERE rowid=?', (row_id,))
            return

        content = op.value.get('content')
        if not isinstance(content, str) or not content.strip():
            raise ValueError('记忆内容必须是非空文本。')
        timestamp = datetime.now(timezone.utc).isoformat()
        row_id = self._db.execute('''
            INSERT INTO memories(scope, memory_key, content, created_at, updated_at) VALUES (?, ?, ?, ?, ?)
            ON CONFLICT (scope, memory_key) DO UPDATE SET content=excluded.content, updated_at=excluded.updated_at
            RETURNING id
        ''', (scope, op.key, content, timestamp, timestamp)).get
        self._db.execute('DELETE FROM memory_vectors WHERE rowid=?', (row_id,))
        self._db.execute('INSERT INTO memory_vectors(rowid, scope, embedding) VALUES (?, ?, ?)',
                         (row_id, scope, embedding(content)))

    def _search(self, op):
        scope = memory_scope(op.namespace_prefix)
        if op.filter:
            raise ValueError('项目对话的记忆检索仅支持范围和文本查询。')
        if op.limit <= 0:
            return []
        query = (op.query or '').strip()
        if query:
            rows = self._db.execute('''
                WITH ranked AS (
                    SELECT rowid, distance FROM memory_vectors WHERE embedding MATCH ? AND k=? AND scope=?
                )
                SELECT m.memory_key, m.content, m.created_at, m.updated_at, ranked.distance
                FROM ranked JOIN memories m ON m.id = ranked.rowid
                WHERE m.scope=?
                ORDER BY ranked.distance, m.updated_at DESC, m.id DESC LIMIT ? OFFSET ?
            ''', (embedding(query), op.limit + op.offset, scope, scope, op.limit, op.offset))
        else:
            rows = self._db.execute('''
                SELECT memory_key, content, created_at, updated_at, NULL FROM memories WHERE scope=?
                ORDER BY updated_at DESC, id DESC LIMIT ? OFFSET ?
            ''', (scope, op.limit, op.offset))
        return [SearchItem(namespace=op.namespace_prefix, **self._fields(row[:4]),
                           score=1 - row[4] if row[4] is not None else None) for row in rows]
