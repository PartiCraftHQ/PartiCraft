"""Metadata-only fixtures; these bytes are not native modeling substitutes."""
import hashlib
import json
from pathlib import Path
import sqlite3

import pytest

from tianix_solver_mcp import conversation_assets as assets
from tianix_solver_mcp.native_geometry import provider_paths


@pytest.fixture
def registry(tmp_path, monkeypatch):
    project = tmp_path / '项目'
    current = project / 'conversations/current'
    current.mkdir(parents=True)
    profile = tmp_path / 'profile'
    database = profile / 'data/sessions/sessions.db'
    database.parent.mkdir(parents=True)
    with sqlite3.connect(database) as connection:
        connection.execute('CREATE TABLE sessions(id TEXT,name TEXT,working_dir TEXT,archived_at TEXT,updated_at TEXT)')
    monkeypatch.setenv('PARTICRAFT_PATH_ROOT', str(profile))

    def add(identity, title, *, owner=project, archived=None, model=False):
        directory = owner / 'conversations' / identity
        directory.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(database) as connection:
            connection.execute('INSERT INTO sessions VALUES(?,?,?,?,?)', (identity, title, str(directory), archived, identity))
        if model:
            file = directory / 'models/板.FCStd'
            file.parent.mkdir()
            file.write_bytes(b'identity-only fixture: ' + identity.encode())
            manifest = provider_paths(directory) / 'document.json'
            manifest.parent.mkdir(parents=True)
            manifest.write_text(json.dumps(dict(revision=3, documents=[dict(name='Plate', label=title,
                path=str(file), sha256=hashlib.sha256(file.read_bytes()).hexdigest(), units='mm',
                features=[dict(name='Plate')])])), encoding='utf-8')
        return directory
    add('current', '当前任务')
    return current, database, add


def test_exact_title_distinguishes_real_model_from_empty_same_name_and_wrong_copy(registry, tmp_path):
    current, _database, add = registry
    original = add('original', '悬臂板尺寸方案', model=True)
    add('empty', '悬臂板尺寸方案')
    add('copy', '悬臂板厚度改为25毫米', model=True)
    add('archived', '悬臂板尺寸方案', archived='2026-10-29', model=True)
    add('other-project', '悬臂板尺寸方案', owner=tmp_path / '其他项目', model=True)
    result = assets.find(current, 'current', '悬臂板尺寸方案')
    assert result['total_matches'] == 2
    assert {item['session_id'] for item in result['conversations']} == {'original', 'empty'}
    source = next(item for item in result['conversations'] if item['session_id'] == 'original')
    assert source['directory'] == str(original)
    assert source['exact_title_match'] and source['models'][0]['publication_matches_file']
    assert source['models'][0]['published_feature_count'] == 1
    assert next(item for item in result['conversations'] if item['session_id'] == 'empty')['published_model_count'] == 0


def test_multiple_same_name_models_remain_explicit_candidates_not_silently_selected(registry):
    current, _database, add = registry
    add('first', '同名方案', model=True)
    add('second', '同名方案', model=True)
    result = assets.find(current, 'current', '同名方案')
    assert len(result['conversations']) == 2
    assert all(item['published_model_count'] == 1 for item in result['conversations'])
    assert 'selected' not in result


def test_stale_publication_does_not_claim_old_measurements_match_current_file(registry):
    current, _database, add = registry
    source = add('changed', '修改过的模型', model=True)
    (source / 'models/板.FCStd').write_bytes(b'newer file')
    model = assets.find(current, 'current', '修改过的模型')['conversations'][0]['models'][0]
    assert model['sha256'] != model['file_sha256_at_publication']
    assert model['publication_matches_file'] is False
    assert model['published_feature_count'] is None


def test_outside_conversation_manifest_path_is_not_read_or_authorized(registry, tmp_path, monkeypatch):
    current, _database, add = registry
    source = add('external', '外部引用', model=True)
    manifest = provider_paths(source) / 'document.json'
    state = json.loads(manifest.read_text())
    state['documents'][0]['path'] = str(tmp_path / 'private.FCStd')
    manifest.write_text(json.dumps(state), encoding='utf-8')
    monkeypatch.setattr(assets, '_digest', lambda _path: pytest.fail('Must not hash a project-external file'))
    model = assets.find(current, 'current', '外部引用')['conversations'][0]['models'][0]
    assert model['status'] == 'outside_conversation'
    assert 'sha256' not in model


def test_changes_during_hashing_are_unknown_not_a_published_snapshot(registry, monkeypatch):
    current, _database, add = registry
    add('racing', '保存中', model=True)
    original = assets._digest
    def changing(path):
        value = original(path)
        path.write_bytes(b'changed during read')
        return value
    monkeypatch.setattr(assets, '_digest', changing)
    model = assets.find(current, 'current', '保存中')['conversations'][0]['models'][0]
    assert model['status'] == 'file_changing'
    assert 'sha256' not in model


def test_oversized_manifest_omission_does_not_mean_zero_models(registry, monkeypatch):
    current, _database, add = registry
    source = add('large', '大型模型', model=True)
    monkeypatch.setattr(assets, 'MAX_MANIFEST_BYTES', 32)
    item = assets.find(current, 'current', '大型模型')['conversations'][0]
    assert item['models_status'] == 'details_omitted'
    assert item['published_model_count'] is None
    assert item['manifest_path'] == str(provider_paths(source) / 'document.json')


def test_session_identity_must_match_actual_working_directory(registry):
    current, _database, add = registry
    other = add('other', '其他对话')
    with pytest.raises(ValueError, match='身份与工作目录不符'):
        assets.find(other, 'current', '')
    with pytest.raises(ValueError, match='身份与工作目录不符'):
        assets.find(current, 'unknown', '')


@pytest.mark.parametrize('limit', [0, 21, True, '8'])
def test_limit_is_bounded_and_does_not_silently_expand_scope(registry, limit):
    with pytest.raises(ValueError, match='1–20'):
        assets.find(registry[0], 'current', '', limit)


def test_missing_registry_does_not_create_a_database_or_guess_sources(registry, monkeypatch):
    current, database, _add = registry
    monkeypatch.delenv('PARTICRAFT_PATH_ROOT')
    assert assets.find(current, 'current')['status'] == 'unavailable'
    monkeypatch.setenv('PARTICRAFT_PATH_ROOT', str(database.parent / 'missing'))
    assert assets.find(current, 'current')['status'] == 'unavailable'
    assert not (database.parent / 'missing').exists()


def test_query_pagination_is_explicit(registry):
    current, _database, add = registry
    for index in range(3):
        add(f'model-{index}', f'方案 {index}', model=True)
    result = assets.find(current, 'current', '方案', 2)
    assert len(result['conversations']) == 2
    assert result['total_matches'] == 3 and result['conversations_omitted'] == 1
