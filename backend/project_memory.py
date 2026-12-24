"""Scoped LangMem tools for the project chat."""
import json
import re
from functools import lru_cache
from pathlib import Path

from langmem import create_manage_memory_tool, create_search_memory_tool

from .memory_store import NAMESPACE, SqliteMemoryStore, terms
from .services.memory_pg import DatabaseMemoryStore

MAX_MEMORIES = 50
MAX_SEARCH_RESULTS = 5
MAX_NOTE_LENGTH = 500
REMEMBER = re.compile(r'^(?:请\s*)?(?:帮我\s*)?(?:记住|记下|记一下|保存记忆|remember\b)\s*[：:，,]?\s*(\S.*)$', re.I | re.S)
FORGET = re.compile(r'^(?:请\s*)?(?:帮我\s*)?(?:忘掉|忘记|删除记忆|forget\b)\s*[：:，,]?\s*(\S.*)$', re.I | re.S)
PRIVATE_VALUE = re.compile(r'密码|口令|密钥|凭据|password|passwd|api[ _-]?key|client[ _-]?secret|access[ _-]?token|bearer|authorization|cookie|\bsk-[a-z0-9_-]+|\beyJ[a-z0-9_-]+\.', re.I)
SECRET_TOKEN_LITERAL = re.compile(
    r'\bsk-[a-z0-9_-]{8,}|\beyJ[a-z0-9_-]+\.[a-z0-9_-]+|\b(?:bearer|basic)\s+[a-z0-9._+/=-]{8,}',
    re.I,
)
SECRET_ASSIGNMENT = re.compile(
    r'(?:密码|口令|密钥|凭据|password|passwd|api[ _-]?key|client[ _-]?secret|access[ _-]?token|refresh[ _-]?token|authorization|cookie)'
    r'\s*(?:是|为|=|:|：)\s*(?!\$\{)([^\s，。；;,]{3,})',
    re.I,
)


def contains_private_value(text: str) -> bool:
    if SECRET_TOKEN_LITERAL.search(text):
        return True
    for match in SECRET_ASSIGNMENT.finditer(text):
        val = match.group(1).strip().strip('"\'`')
        if val and not val.startswith('${'):
            return True
    return False


def memory_intent(message):
    for mode, pattern in [('create', REMEMBER), ('delete', FORGET)]:
        if match := pattern.fullmatch(message.strip()):
            text = match[1].strip().lstrip('：:，,').strip()
            if text and not text.endswith(('？', '?')):
                return mode, text
    return None


class ProjectMemory:
    def __init__(self, store: SqliteMemoryStore):
        namespace = (NAMESPACE, '{memory_scope}')
        self.store = store
        self.manage_tool = create_manage_memory_tool(namespace=namespace, store=store, actions_permitted=('create', 'delete'))
        self.search_tool = create_search_memory_tool(namespace=namespace, store=store)

    @staticmethod
    def config(scope):
        return {'configurable': {'memory_scope': scope}}

    def list_all(self, scope: str) -> list[dict]:
        items = self.store.search((NAMESPACE, scope), limit=MAX_MEMORIES)
        return [
            {
                'id': item.key,
                'text': item.value.get('content', ''),
                'createdAt': item.created_at.isoformat() if item.created_at else None,
                'updatedAt': item.updated_at.isoformat() if item.updated_at else None,
            }
            for item in items
            if item.value and item.value.get('content')
        ]

    def search(self, scope, query):
        results = self.search_tool.invoke({'query': query, 'limit': MAX_MEMORIES}, self.config(scope))
        memories = [{'id': item['key'], 'text': item['value']['content']}
                    for item in json.loads(results) if item['namespace'] == [NAMESPACE, scope]]
        query_terms = terms(query)
        return [item for item in memories if not query_terms or query_terms & terms(item['text'])][:MAX_SEARCH_RESULTS]

    def remember_item(self, scope: str, note: str) -> tuple[bool, str, dict | None]:
        cleaned = (note or '').strip()
        if not cleaned:
            return False, '记忆内容不能为空。', None
        if len(cleaned) > MAX_NOTE_LENGTH:
            return False, f'这条记忆太长，请精简到 {MAX_NOTE_LENGTH} 字以内。', None
        if contains_private_value(cleaned):
            return False, '这条内容可能包含凭据，我没有保存。请把认证信息放在环境管理中。', None
        with self.store.transaction():
            items = self.store.search((NAMESPACE, scope), limit=MAX_MEMORIES)
            for existing in items:
                if existing.value.get('content') == cleaned:
                    return True, '这条记忆已经保存过了。', {
                        'id': existing.key,
                        'text': cleaned,
                        'createdAt': existing.created_at.isoformat() if existing.created_at else None,
                        'updatedAt': existing.updated_at.isoformat() if existing.updated_at else None,
                    }
            if len(items) >= MAX_MEMORIES:
                return False, '当前会话的记忆已满，请先删除一条再保存。', None
            self.manage_tool.invoke({'action': 'create', 'content': cleaned}, self.config(scope))
            updated_items = self.store.search((NAMESPACE, scope), limit=MAX_MEMORIES)
            saved = next((it for it in updated_items if it.value.get('content') == cleaned), None)
        payload = (
            {
                'id': saved.key,
                'text': cleaned,
                'createdAt': saved.created_at.isoformat() if saved.created_at else None,
                'updatedAt': saved.updated_at.isoformat() if saved.updated_at else None,
            }
            if saved
            else None
        )
        return True, '已记住：' + cleaned, payload

    def remember(self, scope, note):
        _, message, _ = self.remember_item(scope, note)
        return message

    def delete_by_id(self, scope: str, memory_id: str) -> bool:
        with self.store.transaction():
            existing = self.store.get((NAMESPACE, scope), memory_id)
            if existing is None:
                return False
            self.manage_tool.invoke({'action': 'delete', 'id': memory_id}, self.config(scope))
        return True

    def forget(self, scope, memory_id, user_query):
        query = user_query.casefold()
        with self.store.transaction():
            items = self.store.search((NAMESPACE, scope), limit=MAX_MEMORIES)
            candidates = [item for item in items if query in item.value['content'].casefold()]
            if not candidates:
                return '没有找到与这条描述匹配的记忆。'
            if len(candidates) != 1 or candidates[0].key != memory_id:
                return '请告诉我更具体的记忆内容，我再删除。'
            self.manage_tool.invoke({'action': 'delete', 'id': memory_id}, self.config(scope))
        return '已删除这条记忆。'


@lru_cache
def project_memory_for(path: Path) -> ProjectMemory:
    return ProjectMemory(SqliteMemoryStore(path))


def database_project_memory(connect) -> ProjectMemory:
    return ProjectMemory(DatabaseMemoryStore(connect))


def active_project_memory(rt_module) -> ProjectMemory:
    if rt_module.current_database_url():
        return database_project_memory(rt_module.db)
    return project_memory_for(rt_module.LOCAL_DIR / 'langmem.sqlite3')


def load_project_memories(rt_module, project_id: str) -> list[dict]:
    try:
        return active_project_memory(rt_module).list_all(f'project:{project_id}')
    except Exception:
        return []
