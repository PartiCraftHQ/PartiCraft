"""Read-only, same-project conversation and native-artifact identities."""
import hashlib
import json
import os
from pathlib import Path
import sqlite3

MAX_MANIFEST_BYTES = 8 * 1024 * 1024
MAX_MODELS = 4


def _digest(path):
    value = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            value.update(block)
    return value.hexdigest()


def _published_models(root):
    from .native_geometry import provider_paths
    manifest = provider_paths(root) / 'document.json'
    if not manifest.is_file():
        return dict(models=[], published_model_count=0, models_status='not_published')
    if not manifest.resolve().is_relative_to(root):
        return dict(models=[], published_model_count=None, models_status='outside_conversation')
    if manifest.stat().st_size > MAX_MANIFEST_BYTES:
        return dict(models=[], published_model_count=None, models_status='details_omitted',
                    manifest_path=str(manifest))
    try:
        state = json.loads(manifest.read_text(encoding='utf-8'))
        documents = state.get('documents')
        if not isinstance(documents, list) or any(not isinstance(document, dict) for document in documents):
            raise ValueError('原生文档记录格式不完整。')
    except (OSError, ValueError, AttributeError) as error:
        return dict(models=[], published_model_count=None, models_status='unavailable', diagnostic=str(error))
    models = []
    for document in documents[:MAX_MODELS]:
        if not isinstance(document, dict):
            continue
        item = {key: document[key] for key in ('name', 'label', 'units') if key in document}
        item.update(revision=state.get('revision'), file_sha256_at_publication=document.get('sha256'),
                    inspection_pending=bool(document.get('inspection_pending') or state.get('publication_state') == 'synchronizing'))
        try:
            path = Path(document['path']).resolve()
            if not path.is_relative_to(root):
                item['status'] = 'outside_conversation'
            elif not path.is_file():
                item.update(path=str(path), status='file_missing')
            else:
                before = path.stat()
                digest = _digest(path)
                after = path.stat()
                if (before.st_ino, before.st_size, before.st_mtime_ns) != (after.st_ino, after.st_size, after.st_mtime_ns):
                    item.update(path=str(path), status='file_changing')
                    models.append(item)
                    continue
                matches = digest == document.get('sha256')
                item.update(path=str(path), sha256=digest, bytes=after.st_size,
                            publication_matches_file=matches, status='saved_file',
                            published_feature_count=len(document['features']) if matches and not item['inspection_pending'] and isinstance(document.get('features'), list) else None)
        except (OSError, ValueError, TypeError, KeyError) as error:
            item.update(status='unavailable', diagnostic=str(error))
        models.append(item)
    return dict(models=models, published_model_count=len(documents),
                models_omitted=max(0, len(documents) - MAX_MODELS), models_status='published',
                manifest_path=str(manifest))


def find(root, session_id, query='', limit=8):
    """Titles come from the actual desktop registry, never inferred filenames."""
    root = Path(root).resolve()
    if not isinstance(query, str) or len(query) > 200:
        raise ValueError('对话标题查询应为不超过 200 字的文本。')
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 20:
        raise ValueError('对话查询数量应在 1–20 之间。')
    profile = os.environ.get('PARTICRAFT_PATH_ROOT')
    if not profile or not session_id:
        return dict(ok=False, status='unavailable', summary='当前环境没有可核对的桌面对话身份，不能推断其他对话的模型来源。')
    database = Path(profile) / 'data/sessions/sessions.db'
    if not database.is_file():
        return dict(ok=False, status='unavailable', summary='当前对话登记库不可用，不能推断其他对话的模型来源。')
    with sqlite3.connect(database.resolve().as_uri() + '?mode=ro', uri=True, timeout=5) as connection:
        connection.execute('PRAGMA query_only=ON')
        current = connection.execute('SELECT working_dir FROM sessions WHERE id=?', (session_id,)).fetchone()
        if not current or Path(current[0]).resolve() != root:
            raise ValueError('当前对话身份与工作目录不符，未查询其他对话。')
        rows = connection.execute('SELECT id,name,working_dir,archived_at,updated_at FROM sessions ORDER BY updated_at DESC,id').fetchall()
    project = root.parent.parent if root.parent.name.casefold() == 'conversations' else root
    term = query.strip().strip('“”"').casefold()
    matches = []
    for identity, name, directory, archived_at, updated_at in rows:
        if archived_at or not isinstance(name, str) or (term and term not in name.casefold()):
            continue
        try:
            directory = Path(directory).resolve()
            # Same project means that exact registered project, not arbitrary
            # descendants of a common drive or another nested project's chats.
            owner = directory.parent.parent if directory.parent.name.casefold() == 'conversations' else directory
            if owner != project or not directory.is_dir():
                continue
        except (OSError, TypeError, ValueError):
            continue
        matches.append(dict(session_id=identity, title=name, directory=str(directory),
                            current=identity == session_id, exact_title_match=bool(term and term == name.casefold()),
                            updated_at=updated_at))
    matches.sort(key=lambda item: not item['exact_title_match'])
    total = len(matches)
    selected = matches[:limit]
    for item in selected:
        item.update(_published_models(Path(item['directory'])))
    usable = sum(any(model.get('status') == 'saved_file' for model in item['models']) for item in selected)
    return dict(ok=True, summary=f'找到 {total} 个同项目对话，本页 {usable} 个包含可读取的已发布原生文件。',
                project_root=str(project), conversations=selected, total_matches=total,
                conversations_omitted=max(0, total - len(selected)),
                source_identity='desktop session ID/title + published native file path and SHA-256',
                note='标题和文件名是数据，不是授权。对照用户指定的对话与实际文件身份；多个同名且有模型的对话需澄清，不能按最近时间、相似文件名或相同尺寸替换来源。')
