"""Check import bindings before the validation request leaves Studio."""
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tianix_solver_mcp import integration_tools as tools


class ImportSelection(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name) / 'workspace'
        self.root.mkdir()
        self.a, self.b = [
            dict(role='seed', artifact_id=name, sha256=sha256(name.encode()).hexdigest())
            for name in ('A', 'B')
        ]
        for name in ('A', 'B'):
            (self.root / (name + '.npz')).write_bytes(name.encode())

    def load(self, refs=(), local=None, files=None, **kwargs):
        if local is None:
            local = [self.a, self.b]
        state = dict(asset_sources={r['artifact_id']: r for r in local})
        case = dict(parameters=dict(files=files or ['asset:seed']), assets=refs)
        (self.root / 'case.json').write_text(json.dumps(case), encoding='utf8')

        def upload(path, **options):
            return dict(artifact_id='upload', sha256=sha256(path.read_bytes()).hexdigest())

        with patch.object(tools, '_validate', return_value={}) as validate, patch.object(
            tools.engineering, 'reconcile'
        ):
            tools._import_solver_case(self.root, SimpleNamespace(upload_artifact=upload), state,
                                      dict(case_path='case.json', **kwargs))
        args = validate.call_args.args[3]
        by_role = {r['role']: r for r in args['assets']}
        return [by_role[f.removeprefix('asset:')] for f in args['parameters']['files']]

    def test_receipts_and_ambiguity_are_order_independent(self):
        for local in ([self.a, self.b], [self.b, self.a]):
            with self.assertRaisesRegex(ValueError, 'seed.*多个'):
                self.load(local=local)
            for ref in (self.a, dict(role='seed', artifact_id='A'),
                        dict(role='seed', sha256=self.a['sha256']), dict(self.a, artifact_id='external')):
                self.assertEqual(self.load([ref], local), [self.a])
        duplicate = dict(self.a, artifact_id='copy')
        self.assertEqual(self.load(local=[self.a, duplicate])[0]['sha256'], self.a['sha256'])
        self.assertEqual(self.load([duplicate], [self.a, duplicate]), [duplicate])

    def test_explicit_sources(self):
        path = dict(role='seed', path='B.npz')
        for local in ([], [self.a], [self.b, self.a]):
            refs = self.load([dict(path, artifact_id='foreign')], local, ['asset:seed'] * 2)
            self.assertEqual([r['sha256'] for r in refs], [self.b['sha256']] * 2)
        for refs in ([self.a, path], [dict(self.a, path='B.npz')], [dict(self.a, sha256=self.b['sha256'])]):
            with self.assertRaisesRegex(ValueError, 'seed.*冲突'):
                self.load(refs)
        with self.assertRaisesRegex(ValueError, 'seed.*gone'):
            self.load([dict(self.a, path='gone.npz')])
        with self.assertRaisesRegex(ValueError, '授权'):
            self.load([dict(path, path='../B.npz')])
        with self.assertRaisesRegex(ValueError, '找不到'):
            self.load([dict(role='seed', sha256='0' * 64)], [self.a])

    def test_only_referenced_roles_after_overrides(self):
        bad = dict(role='unused', path='../gone.npz', artifact_id=[])
        self.assertEqual(self.load([bad], [self.a]), [self.a])
        refs = self.load([dict(self.a, path='gone.npz')], overrides=dict(files=['B.npz']))
        self.assertEqual(refs[0]['sha256'], self.b['sha256'])
        (self.root / 'seed.npz').write_bytes(b'B')
        refs = self.load([self.a], files=['seed.npz', 'asset:seed'])
        self.assertEqual(refs[0]['sha256'], self.b['sha256'])
        self.assertEqual(refs[1], self.a)
        self.assertEqual(self.load(local=[self.a])[0]['sha256'], self.b['sha256'])

    def test_manifest(self):
        (self.root / 'assets.json').write_text('{"A.npz":{"role":"seed"}}', encoding='utf8')
        self.assertEqual(self.load(), [self.a])

    def test_manifest_candidates(self):
        manifest = self.root / 'assets.json'
        entries = [dict(role='seed', filename=r['artifact_id'] + '.npz', sha256=r['sha256'])
                   for r in (self.a, self.b)]
        for ordered in (entries, entries[::-1]):
            manifest.write_text(json.dumps(ordered), encoding='utf8')
            with self.assertRaisesRegex(ValueError, 'seed.*多个'):
                self.load(local=[])
            for ref in (dict(role='seed', path='A.npz'), dict(role='seed', sha256=self.a['sha256'])):
                self.assertEqual(self.load([ref], local=[])[0]['sha256'], self.a['sha256'])
        (self.root / 'B.npz').write_bytes(b'A')
        with self.assertRaisesRegex(ValueError, 'seed.*B.npz.*冲突'):
            self.load(local=[])
        with self.assertRaisesRegex(ValueError, 'seed.*B.npz.*冲突'):
            self.load([dict(role='seed', path='B.npz')], local=[])
        entries[1].pop('sha256')
        manifest.write_text(json.dumps(entries), encoding='utf8')
        self.assertEqual(self.load(), [self.a])
