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

    def search(self, scope, query):
        results = self.search_tool.invoke({'query': query, 'limit': MAX_MEMORIES}, self.config(scope))
        memories = [{'id': item['key'], 'text': item['value']['content']}
                    for item in json.loads(results) if item['namespace'] == [NAMESPACE, scope]]
        query_terms = terms(query)
        return [item for item in memories if not query_terms or query_terms & terms(item['text'])][:MAX_SEARCH_RESULTS]

    def remember(self, scope, note):
        if len(note) > MAX_NOTE_LENGTH:
            return f'这条记忆太长，请精简到 {MAX_NOTE_LENGTH} 字以内。'
        if PRIVATE_VALUE.search(note):
            return '这条内容可能包含凭据，我没有保存。请把认证信息放在环境管理中。'
        with self.store.transaction():
            items = self.store.search((NAMESPACE, scope), limit=MAX_MEMORIES)
            if any(item.value.get('content') == note for item in items):
                return '这条记忆已经保存过了。'
            if len(items) >= MAX_MEMORIES:
                return '当前会话的记忆已满，请先删除一条再保存。'
            self.manage_tool.invoke({'action': 'create', 'content': note}, self.config(scope))
        return '已记住：' + note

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
