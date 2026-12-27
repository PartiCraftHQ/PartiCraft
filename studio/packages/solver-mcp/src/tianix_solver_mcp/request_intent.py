"""Evidence for the Agent's semantic reading, bound to real human conversation.

This stores an interpretation, not an independent model call or a keyword
classifier. Actual job submission still requires a current interpretation of
an execution request, or the user's approval of the exact submitted input.
"""
import hashlib
import json
import os
from pathlib import Path
import sqlite3

from tianix_solver_sdk.workspace import atomic_json


class IntentEvidenceError(ValueError):
    """Rejected evidence with canonical read-only context for a safe retry."""
    code = 'USER_REQUEST_EVIDENCE_MISMATCH'

    def __init__(self, message, messages):
        super().__init__(message)
        self.details = evidence_context(messages)


def evidence_context(messages, state=None):
    """Relate actual UI choices to human context without granting execution."""
    latest = messages[-1] if messages else None
    current = signature(messages)
    decisions = []
    for item in (state or {}).get('history', []):
        origin = item.get('userRequest')
        if (not latest or not isinstance(origin, dict) or not item.get('accepted')
                or origin.get('message_id') != latest['message_id']
                or origin.get('text') != latest['text']
                or origin.get('context_sha256') != current):
            continue
        decisions.append({key: item[key] for key in
                          ('id', 'stage', 'subject', 'title', 'answer', 'accepted', 'answeredAt')
                          if key in item})
    return dict(latest_user_request=latest, confirmed_decisions=decisions[-5:],
                evidence_guidance='引用 latest_user_request 的逐字原文与 message_id；不要删改后拼成引文。'
                'confirmed_decisions 只说明用户对该原问的实际选择，不是新的用户原话或计算运行授权。')


def _continuations(state):
    state = state or {}
    continuations = {f"{item['title']}：{item['answer']}。请继续下一步。"
                     for item in state.get('history', []) if item.get('accepted')}
    continuations.update(f"{item['title']}：{item['answer']}。用户明确选择不看三维视图，按参数表继续；尚未核验三维呈现，请保留参数表核对。请继续下一步。"
                         for item in state.get('history', [])
                         if item.get('accepted') and item.get('reviewBasis') == 'parameters')
    return continuations


def _unwrap_card_edits(messages, state):
    """Match one generated revision per decision, retaining the actual user correction."""
    edits = {}
    for item in (state or {}).get('history', []):
        if item.get('accepted') is not False or not item.get('title') or not item.get('answer'):
            continue
        wrapper = f"{item['title']}：{item['answer']}。请按此要求修改，更新右侧后再让我确认。"
        edits.setdefault(wrapper, []).append(item)
    for index, message in enumerate(messages):
        matches = edits.get(message['text'])
        if not matches or not index:
            continue
        item = matches[0]
        origin = item.get('userRequest')
        if isinstance(origin, dict):
            prior = messages[index - 1]
            if (origin.get('message_id') != prior['message_id'] or origin.get('text') != prior['text']
                    or origin.get('context_sha256') != signature(messages[:index])):
                continue
        matches.pop(0)
        message.update(text=item['answer'], decision_id=item.get('id'), source='decision_revision')
    return messages


def _agent_state_databases():
    databases = []
    if state_dir := os.environ.get('PARTICRAFT_AGENT_STATE_DIR'):
        databases.append(Path(state_dir) / 'sessions.sqlite3')
    if data_dir := os.environ.get('TIANIX_DATA_DIR'):
        databases.append(Path(data_dir) / 'particraft-agent/sessions.sqlite3')
    return [db for db in databases if db.is_file()]


def _agent_human_requests(session_id, continuations):
    for database in _agent_state_databases():
        with sqlite3.connect(database.resolve().as_uri() + '?mode=ro', uri=True, timeout=5) as connection:
            connection.execute('PRAGMA query_only=ON')
            row = connection.execute('SELECT payload FROM conversations WHERE id=?', (session_id,)).fetchone()
        if not row:
            continue
        try:
            payload = json.loads(row[0])
        except (TypeError, ValueError):
            continue
        if not isinstance(payload, dict):
            continue
        grouped = {}
        order = []
        for entry in payload.get('history', []):
            if not isinstance(entry, dict) or entry.get('sessionUpdate') != 'user_message_chunk':
                continue
            identity = entry.get('messageId')
            content = entry.get('content')
            if not identity or not isinstance(content, dict) or content.get('type') != 'text':
                continue
            text = content.get('text')
            if not isinstance(text, str):
                continue
            key = str(identity)
            if key not in grouped:
                grouped[key] = []
                order.append(key)
            grouped[key].append(text)
        messages = []
        for key in order:
            text = ''.join(grouped[key]).strip()
            if text and text not in continuations:
                messages.append(dict(message_id=key, text=text))
        return messages
    return []


def human_requests(session_id, state):
    if not session_id:
        return []
    continuations = _continuations(state)
    base = os.environ.get('PARTICRAFT_PATH_ROOT')
    database = (Path(base) / 'data/sessions/sessions.db') if base else None
    if database and database.is_file():
        with sqlite3.connect(database.resolve().as_uri() + '?mode=ro', uri=True, timeout=5) as connection:
            connection.execute('PRAGMA query_only=ON')
            columns = {row[1] for row in connection.execute('PRAGMA table_info(messages)')}
            identity_column = 'message_id' if 'message_id' in columns else 'NULL'
            metadata_column = 'metadata_json' if 'metadata_json' in columns else 'NULL'
            order = 'created_timestamp, id' if 'created_timestamp' in columns else 'id'
            rows = connection.execute(
                f'SELECT id, {identity_column}, content_json, {metadata_column} '
                f'FROM messages WHERE session_id=? AND role=? ORDER BY {order}',
                (session_id, 'user')).fetchall()
        messages = []
        for row_id, identity, content, raw_metadata in rows:
            # Agent-only state and compaction notes are not human instructions,
            # even when their transport role is "user". Archived real messages
            # remain user-visible but become agent-invisible after compaction.
            try:
                metadata = json.loads(raw_metadata) if raw_metadata else {}
            except (TypeError, ValueError):
                continue
            if not isinstance(metadata, dict):
                continue
            if metadata.get('userVisible', True) is not True:
                continue
            if metadata.get('turnContext') not in (None, False):
                continue
            blocks = json.loads(content)
            if not isinstance(blocks, list) or any(not isinstance(item, dict) for item in blocks):
                continue
            if any(item.get('type') == 'toolResponse' for item in blocks):
                continue
            text = '\n'.join(item.get('text', '') for item in blocks if item.get('type') == 'text').strip()
            legacy_context = 'userVisible' not in metadata and text.startswith('<turn-context>')
            if text and not legacy_context and text not in continuations:
                # SQLite row IDs change when the Agent replaces a conversation.
                # Only old databases/messages without a durable ID use that fallback.
                messages.append(dict(message_id=str(identity or row_id), text=text))
        if messages:
            return _unwrap_card_edits(messages, state)
    return _unwrap_card_edits(_agent_human_requests(session_id, continuations), state)


def signature(messages):
    return hashlib.sha256(json.dumps(messages, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def assessments(root, messages):
    path = root / '.mpm-studio/request-intent.json'
    if not path.is_file():
        return {}
    document = json.loads(path.read_text(encoding='utf8'))
    if not messages:
        return {}
    by_id = {item['after_message_id']: item for item in document.get('interpretations', [])}
    latest_id = messages[-1]['message_id']
    for index in range(len(messages) - 1, -1, -1):
        message = messages[index]
        item = by_id.get(message['message_id'])
        if item and item.get('context_sha256') == signature(messages[:index + 1]):
            if index == len(messages) - 1:
                return {latest_id: item}
            # A card revision can retain a hold, never a previous approval to run.
            if item.get('scope') == 'hold':
                return {latest_id: item}
            break
        if message.get('source') != 'decision_revision':
            break
    return {}


def record(root, messages, args):
    if not messages:
        raise ValueError('当前对话没有可核对的真实用户要求，不能记录执行意图。')
    if args.get('scope') not in ('prepare', 'run', 'hold', 'unclear'):
        raise ValueError('执行范围必须是 prepare、run、hold 或 unclear。')
    if args.get('purpose', 'unspecified') not in ('preliminary', 'engineering', 'unspecified'):
        raise ValueError('任务用途无效。')
    rationale = str(args.get('rationale') or '').strip()
    if not rationale:
        raise ValueError('需要说明结合上下文得到这一判断的原因。')
    evidence = args.get('evidence') or []
    if not isinstance(evidence, list) or not 1 <= len(evidence) <= 4:
        raise ValueError('需要引用 1–4 段当前对话真实用户原话。')
    by_id = {item['message_id']: item['text'] for item in messages}
    normalized = []
    for item in evidence:
        if not isinstance(item, dict) or not isinstance(item.get('quote'), str):
            raise IntentEvidenceError('意图依据与当前对话的用户原话不符；助手、工具和其他会话不能授权。', messages)
        quote = item['quote'].strip()
        # Current quotes need no model-guessed internal identifier. Explicit
        # identities remain strict, including historical evidence and bad IDs.
        identity = item.get('message_id') if 'message_id' in item else messages[-1]['message_id']
        if not isinstance(identity, str) or not quote or quote not in by_id.get(identity, ''):
            raise IntentEvidenceError('意图依据与当前对话的用户原话不符；助手、工具和其他会话不能授权。', messages)
        normalized.append(dict(message_id=identity, quote=quote))
    if messages[-1]['message_id'] not in {item['message_id'] for item in normalized}:
        raise IntentEvidenceError('请结合最新用户要求重新判断，不能只用先前的运行指令。', messages)
    value = dict(after_message_id=messages[-1]['message_id'], context_sha256=signature(messages),
                 scope=args['scope'], purpose=args.get('purpose', 'unspecified'),
                 rationale=rationale, evidence=normalized)
    path = root / '.mpm-studio/request-intent.json'
    existing = json.loads(path.read_text(encoding='utf8')).get('interpretations', []) if path.is_file() else []
    existing = [item for item in existing if item['after_message_id'] != value['after_message_id']]
    atomic_json(path, dict(format='particraft.request-intent/1', interpretations=[*existing, value]))
    return value
