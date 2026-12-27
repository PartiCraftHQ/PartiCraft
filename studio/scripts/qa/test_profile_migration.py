import importlib.util
import json
from pathlib import Path
import sqlite3

source = Path(__file__).resolve().parents[2] / 'apps/studio/runtime/profile.py'
spec = importlib.util.spec_from_file_location('tianix_profile', source)
profile = importlib.util.module_from_spec(spec)
spec.loader.exec_module(profile)


def test_rebind_preserves_session_and_other_metadata(tmp_path):
    database = tmp_path / 'data/sessions/sessions.db'
    database.parent.mkdir(parents=True)
    with sqlite3.connect(database) as db:
        db.execute('CREATE TABLE sessions(id TEXT, extension_data TEXT, working_dir TEXT)')
        db.execute('CREATE TABLE messages(content TEXT)')
        db.execute('INSERT INTO messages VALUES(?)', ('已有对话不变',))
        data = {'enabled_extensions.v0': {'extensions': [{'type':'platform','name':'developer'}]}, 'other': {'keep': True}}
        db.execute('INSERT INTO sessions VALUES(?,?,?)', ('s1', json.dumps(data), 'D:/用户模型'))
    python = Path('C:/Tianix/runtime/python.exe')
    profile.bind_extensions(tmp_path, python)
    profile.bind_extensions(tmp_path, python)
    with sqlite3.connect(database) as db:
        encoded, directory = db.execute('SELECT extension_data,working_dir FROM sessions').fetchone()
        data = json.loads(encoded)
        assert data['other'] == {'keep': True}
        assert data['enabled_extensions.v0']['extensions'][0]['cmd'] == str(python)
        assert len(data['enabled_extensions.v0']['extensions']) == 1
        assert directory == 'D:/用户模型'
        assert db.execute('SELECT content FROM messages').fetchone()[0] == '已有对话不变'
