import hashlib
import json
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest

from profile import (
    PRIMARY_BUNDLED_SKILL,
    bind_extensions,
    retire_obsolete_bundled_files,
    stage_bundled_skills,
)


class ProfileMigrationTests(unittest.TestCase):
    def test_refreshes_only_existing_adapter_and_preserves_every_other_choice(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            database = root / 'data/sessions/sessions.db'
            database.parent.mkdir(parents=True)
            developer = {'type': 'platform', 'name': 'developer', 'enabled': True}
            cad = {'type': 'stdio', 'name': 'user-cad', 'cmd': 'cad.exe', 'args': ['--full']}
            original = {
                'enabled_extensions.v0': {'extensions': [developer, cad, {
                    'type': 'stdio', 'name': 'mpm-solver-api', 'cmd': 'old.exe',
                    'enabled': False, 'available_tools': ['get_results'],
                }], 'selection_origin': 'user'},
                'model_data': {'provider': 'unchanged'},
            }
            empty = {'enabled_extensions.v0': {'extensions': []}}
            missing = {'model_data': {'provider': 'default'}}
            with closing(sqlite3.connect(database)) as db, db:
                db.execute('CREATE TABLE sessions (id TEXT PRIMARY KEY, extension_data TEXT)')
                for key, value in [('selected', original), ('empty', empty), ('missing', missing)]:
                    db.execute('INSERT INTO sessions VALUES (?,?)', (key, json.dumps(value)))
            python = root / 'installed/python.exe'
            bind_extensions(root, python)
            with closing(sqlite3.connect(database)) as db, db:
                actual = {key: json.loads(value) for key, value in db.execute(
                    'SELECT id,extension_data FROM sessions')}
            selected = actual['selected']
            self.assertEqual(selected['model_data'], original['model_data'])
            self.assertEqual(selected['enabled_extensions.v0']['selection_origin'], 'user')
            extensions = selected['enabled_extensions.v0']['extensions']
            self.assertEqual(extensions[:2], [developer, cad])
            self.assertEqual(extensions[2]['cmd'], str(python))
            self.assertFalse(extensions[2]['enabled'])
            self.assertEqual(extensions[2]['available_tools'], ['get_results'])
            self.assertEqual(actual['empty'], empty)
            self.assertEqual(actual['missing'], missing)
            bind_extensions(root, python)
            with closing(sqlite3.connect(database)) as db, db:
                rerun = {key: json.loads(value) for key, value in db.execute(
                    'SELECT id,extension_data FROM sessions')}
            self.assertEqual(rerun, actual)

    def test_missing_database_does_not_create_one(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            bind_extensions(root, root / 'python.exe')
            self.assertFalse((root / 'data').exists())

    def test_stages_only_builtin_skill_files_and_retires_only_known_archive_entries(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'bundle/particraft-unified'
            source.mkdir(parents=True)
            (source / 'SKILL.md').write_text('unified CAD and MPM API', encoding='utf-8')
            upstream = source / 'references/upstream/legacy'
            upstream.mkdir(parents=True)
            (upstream / 'SKILL.original.md').write_text('upstream provenance', encoding='utf-8')
            target = root / 'agent/config/skills'
            user_skill = target / 'user-geometry'
            user_skill.mkdir(parents=True)
            (user_skill / 'SKILL.md').write_text('user owned', encoding='utf-8')
            old_archive = target / 'particraft-unified/references/upstream/legacy'
            old_archive.mkdir(parents=True)
            (old_archive / 'SKILL.md').write_text('upstream provenance', encoding='utf-8')
            note = target / 'particraft-unified/user-notes.md'
            note.write_text('keep this customization', encoding='utf-8')
            custom_entry = old_archive / 'custom/SKILL.md'
            custom_entry.parent.mkdir()
            custom_entry.write_text('user custom', encoding='utf-8')
            installed = stage_bundled_skills(root / 'agent', root / 'bundle')
            self.assertEqual(installed, ['particraft-unified'])
            self.assertEqual(
                (target / 'particraft-unified/SKILL.md').read_text(encoding='utf-8'),
                'unified CAD and MPM API',
            )
            self.assertFalse((old_archive / 'SKILL.md').exists())
            self.assertEqual(custom_entry.read_text(encoding='utf-8'), 'user custom')
            self.assertTrue((old_archive / 'SKILL.original.md').is_file())
            self.assertEqual((user_skill / 'SKILL.md').read_text(encoding='utf-8'), 'user owned')
            self.assertEqual(note.read_text(encoding='utf-8'), 'keep this customization')
            self.assertEqual(stage_bundled_skills(root / 'agent', root / 'bundle'), installed)

    def test_updates_confirmed_bundled_text_but_preserves_user_customization(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'bundle/particraft-unified'
            source.mkdir(parents=True)
            entry = source / 'SKILL.md'
            entry.write_text('release one', encoding='utf-8')
            stage_bundled_skills(root / 'agent', root / 'bundle')
            target = root / 'agent/config/skills/particraft-unified/SKILL.md'
            entry.write_text('release two', encoding='utf-8')
            stage_bundled_skills(root / 'agent', root / 'bundle')
            self.assertEqual(target.read_text(encoding='utf-8'), 'release two')
            target.write_text('user custom instructions', encoding='utf-8')
            entry.write_text('release three', encoding='utf-8')
            stage_bundled_skills(root / 'agent', root / 'bundle')
            stage_bundled_skills(root / 'agent', root / 'bundle')
            self.assertEqual(target.read_text(encoding='utf-8'), 'user custom instructions')

    def test_missing_skill_bundle_does_not_create_config(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.assertEqual(stage_bundled_skills(root / 'agent', root / 'missing'), [])
            self.assertFalse((root / 'agent').exists())

    def test_stage_does_not_copy_python_caches(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'bundle/particraft-unified'
            source.mkdir(parents=True)
            (source / 'SKILL.md').write_text('references are read only', encoding='utf-8')
            cache = source / '__pycache__'
            cache.mkdir()
            (cache / 'unused.pyc').write_bytes(b'not bundled')
            stage_bundled_skills(root / 'agent', root / 'bundle')
            self.assertFalse((root / 'agent/config/skills/particraft-unified/__pycache__').exists())

    def test_deploys_particraft_unified_only_and_verifies_bundled_skill_digests(self):
        digests_path = Path(__file__).parent / 'bundled-skill-digests.json'
        digests = json.loads(digests_path.read_text(encoding='utf-8'))

        skills_source = Path(__file__).resolve().parent.parent / 'skills'
        for skill_file in sorted(skills_source.rglob('*')):
            if not skill_file.is_file() or '__pycache__' in skill_file.parts or skill_file.suffix == '.pyc':
                continue
            rel_key = skill_file.relative_to(skills_source).as_posix()
            actual_sha = hashlib.sha256(skill_file.read_bytes()).hexdigest()
            self.assertIn(
                actual_sha,
                digests.get(rel_key, []),
                f'bundled-skill-digests.json missing current SHA-256 for {rel_key}',
            )
            text = skill_file.read_text(encoding='utf-8', errors='ignore')
            self.assertNotIn('rebalance_steps', text, f'Illegal rebalance_steps found in {rel_key}')
            self.assertNotIn('inertia_diag_kg_m2', text, f'Illegal inertia_diag_kg_m2 found in {rel_key}')
            self.assertNotIn('"geostatic": {"enabled"', text, f'Illegal geostatic.enabled in {rel_key}')
            self.assertNotIn('geostatic: {enabled', text, f'Illegal geostatic.enabled in {rel_key}')

        unified_inputs = (skills_source / 'particraft-unified/references/unified-solver-inputs.md').read_text(
            encoding='utf-8'
        )
        self.assertIn('"kind": "dynamic"', unified_inputs)
        self.assertIn('"inertia_kg_m2"', unified_inputs)
        self.assertNotIn('"kind": "free_6dof"', unified_inputs)

        unified_skill_md = (skills_source / 'particraft-unified/SKILL.md').read_text(encoding='utf-8')
        self.assertIn('"dynamic"', unified_skill_md)
        self.assertIn('inertia_kg_m2', unified_skill_md)
        self.assertNotIn('free_6dof', unified_skill_md)

        cad_recipes_md = (skills_source / 'particraft-unified/references/cad-sdk-recipes.md').read_text(
            encoding='utf-8'
        )
        for symbol in ('spline_wire', 'extrude_spline', 'revolve_spline', 'fillet', 'chamfer', 'ruled=False'):
            self.assertIn(symbol, cad_recipes_md)

        with tempfile.TemporaryDirectory() as directory:
            agent_root = Path(directory) / 'agent'
            installed = stage_bundled_skills(agent_root, skills_source)
            self.assertEqual(installed, [PRIMARY_BUNDLED_SKILL])
            unified_skill = agent_root / 'config/skills/particraft-unified/SKILL.md'
            self.assertTrue(unified_skill.is_file())
            skill_text = unified_skill.read_text(encoding='utf-8')
            self.assertIn('compose_solver_case', skill_text)
            self.assertIn('"enable": true', skill_text)

    def test_retires_obsolete_unmodified_bundled_files_while_keeping_user_edits(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            skills_root = root / 'config/skills'
            obsolete_dir = skills_root / 'legacy-cad/references'
            obsolete_dir.mkdir(parents=True)
            unmodified = obsolete_dir / 'legacy-obsolete.md'
            unmodified_bytes = b'old bundled content'
            unmodified.write_bytes(unmodified_bytes)
            customized = obsolete_dir / 'legacy-edited.md'
            customized.write_bytes(b'user edited content')

            known = {
                'legacy-cad/references/legacy-obsolete.md': [
                    hashlib.sha256(unmodified_bytes).hexdigest()
                ],
                'legacy-cad/references/legacy-edited.md': [
                    hashlib.sha256(b'original bundled bytes').hexdigest()
                ],
            }
            retired = retire_obsolete_bundled_files(
                skills_root,
                current_keys={'particraft-unified/SKILL.md'},
                known_digests=known,
                previous_receipt={},
            )
            self.assertEqual(retired, ['legacy-cad/references/legacy-obsolete.md'])
            self.assertFalse(unmodified.exists())
            self.assertTrue(customized.is_file())
            self.assertEqual(customized.read_bytes(), b'user edited content')


if __name__ == '__main__':
    unittest.main()
