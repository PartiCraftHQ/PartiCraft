from hashlib import sha256
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import warnings
from zipfile import ZipFile, ZipInfo

from particraft_cad import project_archive as codec
from particraft_cad.errors import CadError


PROJECT = {
    "format": codec.PROJECT_FORMAT, "project_id": "project-c36c576c-3b15-4af6-9fde-932bbd751fda",
    "name": "结构件 — 验收", "revision": 0,
}
SEED = "4db0adcd-bbeb-4cf8-9730-6a6ba287dbce"
CONVERSATION = f"conversations/对话-{SEED}"


def encoded(value):
    return json.dumps(value, ensure_ascii=False).encode("utf-8")


class ProjectArchiveTests(unittest.TestCase):
    def setUp(self):
        test_parent = Path(__file__).resolve().parents[4]
        scratch = TemporaryDirectory(dir=test_parent, prefix="archive-test-")
        self.addCleanup(scratch.cleanup)
        self.base = Path(scratch.name)
        local_lock_dir = self.base / "locks"
        local_lock_dir.mkdir()
        lock_temp = patch.object(codec, "gettempdir", return_value=str(local_lock_dir))
        lock_temp.start()
        self.addCleanup(lock_temp.stop)
        self.stage = self.base / "阶段"
        self.stage.mkdir()
        self.target = self.base / "项目.pac"
        self.add_file(codec.PROJECT_METADATA, encoded(PROJECT))

    def add_file(self, name, payload):
        path = self.stage / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)

    def assert_error(self, code, operation, *args):
        with self.assertRaises(CadError) as captured:
            operation(*args)
        self.assertEqual(captured.exception.code, code)

    def staged_entries(self):
        return [(path.relative_to(self.stage).as_posix(), path.read_bytes())
                for path in sorted(self.stage.rglob("*")) if path.is_file()]

    def forged_package(self, entries, *, manifest_changes=None, omitted=None):
        manifest = {"format": codec.ARCHIVE_FORMAT, "project": PROJECT, "members": [
            {"path": name.filename if isinstance(name, ZipInfo) else name,
             "size": len(data), "sha256": sha256(data).hexdigest()}
            for name, data in entries
        ]}
        if manifest_changes:
            manifest_changes(manifest)
        with warnings.catch_warnings(), ZipFile(self.target, "w", allowZip64=True) as archive:
            warnings.simplefilter("ignore", UserWarning)
            archive.writestr(codec.MANIFEST, encoded(manifest))
            for name, data in entries:
                if name != omitted:
                    archive.writestr(name, data)

    def test_pac_result_selection_preserves_cad_inputs_and_legacy_read(self):
        for item in ("models/part.step", ".particraft/cad/solids/v1.brep", "mesh.yaml", "scripts/check.py",
                     "reports/plot.svg", "runs/job/series.bin", "results/output.npz"):
            self.add_file(f"{CONVERSATION}/{item}", b"payload")
        self.add_file("results/pressure.csv", b"pressure")
        self.add_file(".particraft/cad/workspace-v1.json", encoded({"documents": {}}))
        for include in (True, False):
            target = self.base / f"结果-{include}.pac"
            codec.write_project(self.stage, target, include_results=include)
            folder = self.base / f"打开-{include}"
            folder.mkdir()
            codec.extract_project(target, folder)
            cwd = folder / CONVERSATION
            for path in (cwd / "results", cwd / "runs", folder / "results"):
                self.assertEqual(path.exists(), include)
            self.assertEqual((cwd / ".particraft/cad/solids/v1.brep").read_bytes(), b"payload")
            self.assertEqual((cwd / "mesh.yaml").read_bytes(), b"payload")
            self.assertTrue((folder / ".particraft/cad/workspace-v1.json").exists())
        legacy = target.with_suffix(".particraft")
        target.rename(legacy)
        self.assertEqual(codec.inspect_project(legacy)["project"], PROJECT)
        self.assert_error("invalid_archive_destination", codec.write_project, self.stage, legacy)

    def test_roundtrip_unicode_assets_conversations_and_zip64(self):
        self.add_file(f"{CONVERSATION}/conversation.json", encoded({"seed": SEED, "sessionId": "会话-1"}))
        self.add_file(f"{CONVERSATION}/.particraft/cad/workspace-v1.json", encoded({"documents": {}}))
        self.add_file(f"{CONVERSATION}/.mpm-studio/workflow.json", encoded({"path": "models/支架.step"}))
        self.add_file(codec.SESSION_METADATA, encoded({"messages": [{"content": r"C:\\原始图纸\file.FCStd"}]}))
        self.add_file("models/支架.step", b"ISO-10303-21;\n" + os.urandom(2_100_000))
        self.add_file(f"{CONVERSATION}/runs/算例/empty.txt", b"")
        entries = self.staged_entries()
        written = codec.write_project(self.stage, self.target)
        self.assertEqual(written["project"], PROJECT)
        self.assertEqual(written["member_count"], len(entries))
        self.assertEqual(written["total_member_bytes"], sum(len(data) for _, data in entries))
        self.assertEqual(written["archive_sha256"], sha256(self.target.read_bytes()).hexdigest())
        self.assertEqual(written["archive_bytes"], self.target.stat().st_size)
        with ZipFile(self.target) as archive:
            self.assertGreaterEqual(archive.getinfo("models/支架.step").extract_version, 45)
            self.assertEqual(json.loads(archive.read(codec.MANIFEST))["format"], codec.ARCHIVE_FORMAT)
        self.assertEqual(codec.inspect_project(self.target), written)
        unpacked = self.base / "解包"
        unpacked.mkdir()
        self.assertEqual(codec.extract_project(self.target, unpacked), written)
        self.assertEqual(sorted((p.relative_to(unpacked).as_posix(), p.read_bytes())
                                for p in unpacked.rglob("*") if p.is_file()), sorted(entries))

    def test_save_requires_current_hash_and_previous_valid_archive_survives_failures(self):
        initial = codec.write_project(self.stage, self.target)
        self.add_file(codec.PROJECT_METADATA, encoded({**PROJECT, "revision": 1}))
        self.assert_error("archive_exists", codec.write_project, self.stage, self.target)
        self.assert_error("archive_conflict", codec.write_project, self.stage, self.target, "a" * 64)
        self.assertEqual(codec.inspect_project(self.target), initial)
        self.add_file("models/bad.FCStd1.bak", b"old container")
        self.assert_error("unsupported_project_asset", codec.write_project,
                          self.stage, self.target, initial["archive_sha256"])
        self.assertEqual(codec.inspect_project(self.target), initial)
        (self.stage / "models/bad.FCStd1.bak").unlink()
        saved = codec.write_project(self.stage, self.target, initial["archive_sha256"])
        self.assertEqual(saved["project"]["revision"], 1)
        self.assertNotEqual(saved["archive_sha256"], initial["archive_sha256"])
        self.assertFalse(list(self.base.glob(".particraft-save-*.tmp")))

    def test_corrupt_member_never_publishes_partial_extraction(self):
        self.add_file("assets/member.bin", b"bytes")
        self.forged_package(self.staged_entries(), manifest_changes=lambda manifest:
                           manifest["members"][0].update(sha256="0" * 64))
        unpacked = self.base / "empty"
        unpacked.mkdir()
        self.assert_error("archive_integrity_failed", codec.extract_project, self.target, unpacked)
        self.assertEqual(list(unpacked.iterdir()), [])
        self.assertEqual(list(self.base.glob(".particraft-extract-*")), [])
        self.forged_package(self.staged_entries(), omitted="assets/member.bin")
        self.assert_error("invalid_archive", codec.inspect_project, self.target)

    def test_archive_envelope_does_not_accept_hidden_prefix_or_trailer(self):
        self.forged_package(self.staged_entries())
        original = self.target.read_bytes()
        for invalid in (b"MZ unindexed bytes" + original, original + b"unindexed bytes"):
            with self.subTest(prefix=invalid[:4]):
                self.target.write_bytes(invalid)
                self.assert_error("invalid_archive", codec.inspect_project, self.target)

    def test_path_aliases_traversal_special_files_and_nested_legacy_are_rejected(self):
        base_entries = self.staged_entries()
        symlink = ZipInfo("assets/link.bin")
        symlink.create_system = 3
        symlink.external_attr = (stat.S_IFLNK | 0o777) << 16
        cases = [
            ("unsafe_archive_path", [("../escape.txt", b"x")]),
            ("unsafe_archive_path", [(r"assets\bad.txt", b"x")]),
            ("unsafe_archive_path", [("assets/c.txt:alternate", b"x")]),
            ("unsafe_archive_path", [("assets/COM².txt", b"x")]),
            ("duplicate_archive_path", [("assets/A.bin", b"x"), ("assets/a.bin", b"y")]),
            ("duplicate_archive_path", [("assets/A.bin", b"x"), ("assets/A.bin", b"y")]),
            ("duplicate_archive_path", [("assets/é.bin", b"x"), ("assets/e\u0301.bin", b"y")]),
            ("duplicate_archive_path", [("assets/file/inner.bin", b"x"), ("assets/file", b"y")]),
            ("duplicate_archive_path", [("assets/file", b"y"), ("assets/file/inner.bin", b"x")]),
            ("invalid_archive", [(symlink, b"target")]),
            ("unsupported_project_asset", [("cad-imports/legacy.FCStd", b"x")]),
            ("unsupported_project_asset", [("assets/runtime/workspace.lock", b"x")]),
            ("unsupported_project_asset", [("assets/unknown.bin", b"SQLite format 3\0")]),
            ("unsupported_project_asset", [("runtime/internal.dll", b"x")]),
        ]
        for error_code, entries in cases:
            with self.subTest(entries=entries):
                self.forged_package(base_entries + entries)
                self.assert_error(error_code, codec.inspect_project, self.target)
        self.assertFalse((self.base / "escape.txt").exists())

    def test_only_typed_metadata_paths_are_checked(self):
        filename = f"{CONVERSATION}/.mpm-studio/workflow.json"
        for unsupported in (r"C:\private\source.inp", "../shared/model.step", "file:///tmp/path", r"\\host\share"):
            with self.subTest(path=unsupported):
                self.add_file(filename, encoded({"files": [unsupported]}))
                self.assert_error("nonportable_reference", codec.write_project, self.stage, self.target)
                self.assertFalse(self.target.exists())
        self.add_file(filename, b'{"path":"models/a.step","path":"models/b.step"}')
        self.assert_error("invalid_project_metadata", codec.write_project, self.stage, self.target)
        self.add_file(filename, b'{"value":1e9999}')
        self.assert_error("invalid_project_metadata", codec.write_project, self.stage, self.target)
        self.add_file(filename, encoded({"inputPath": "models/source.inp", "note": r"C:\private\example.FCStd"}))
        codec.write_project(self.stage, self.target)

    def test_preprocessing_metadata_is_portable_and_retains_member_order(self):
        first = f"{CONVERSATION}/models/discretization-55fedc44-ed82-46a6-a96f-151d41ff6821/receipt.json"
        last = f"{CONVERSATION}/models/discretization-64e6e135-492b-48c6-aee5-6e4bbd63fc0e/manifest.json"
        self.add_file(first, encoded({"result": {"manifest": "models/local/manifest.json"}}))
        self.add_file(last, encoded({"grid": {"axes": {"x": r"C:\old\grid.npy"}}}))
        self.assert_error("nonportable_reference", codec.write_project, self.stage, self.target)
        self.add_file(last, encoded({"grid": {"axes": {"x": "grid.npy"}}}))
        first_time, last_time = 1_700_000_000_123_456_700, 1_700_000_000_123_456_300
        os.utime(self.stage / first, ns=(first_time, first_time))
        os.utime(self.stage / last, ns=(last_time, last_time))
        codec.write_project(self.stage, self.target)
        unpacked = self.base / "relocated"
        unpacked.mkdir()
        codec.extract_project(self.target, unpacked)
        self.assertEqual((unpacked / first).stat().st_mtime_ns, (self.stage / first).stat().st_mtime_ns)
        self.assertEqual((unpacked / last).stat().st_mtime_ns, (self.stage / last).stat().st_mtime_ns)
        self.assertGreater((unpacked / first).stat().st_mtime_ns, (unpacked / last).stat().st_mtime_ns)

    def test_project_uri_is_canonical_and_scoped_to_portable_sessions(self):
        marker = "particraft-project:///"
        valid_path = marker + "models/%E5%AD%94.step"
        self.add_file(codec.SESSION_METADATA, encoded({"messages": [{"path": valid_path, "cwd": marker}]}))
        self.add_file("models/孔.step", b"shape")
        written = codec.write_project(self.stage, self.target)
        unpacked = self.base / "relocated"
        unpacked.mkdir()
        self.assertEqual(codec.extract_project(self.target, unpacked), written)
        for suffix in ("%2E%2E/file", "C%3A/file", "models%2Ffile", "models/%FF", "//host/file", "models/%4A",
                       "models/backup.FCStd1"):
            with self.subTest(suffix=suffix):
                self.add_file(codec.SESSION_METADATA, encoded({"path": marker + suffix}))
                self.assert_error("nonportable_reference", codec.write_project,
                                  self.stage, self.target, written["archive_sha256"])
        self.add_file(codec.SESSION_METADATA, encoded({"path": valid_path}))
        self.add_file(f"{CONVERSATION}/.mpm-studio/workflow.json", encoded({"path": valid_path}))
        self.assert_error("nonportable_reference", codec.write_project, self.stage, self.target,
                          written["archive_sha256"])

    def test_cli_emits_single_utf8_json_line(self):
        environment = {
            **os.environ, "PYTHONPATH": str(Path(codec.__file__).resolve().parents[1]),
            "TEMP": str(self.base / "locks"), "TMP": str(self.base / "locks"),
        }
        write = subprocess.run([sys.executable, "-B", "-m", "particraft_cad.project_archive",
                                "write", str(self.stage), str(self.target)], env=environment,
                               capture_output=True, timeout=30, check=True)
        response = json.loads(write.stdout.decode("utf-8"))
        self.assertTrue(response["ok"], response)
        self.assertEqual(response["result"]["project"]["name"], PROJECT["name"])
        self.assertEqual(write.stderr, b"")
        self.assertEqual(len(write.stdout.splitlines()), 1)
        failed = subprocess.run([sys.executable, "-B", "-m", "particraft_cad.project_archive",
                                 "inspect", str(self.base / "不存在.particraft")], env=environment,
                                capture_output=True, timeout=30, check=True)
        self.assertEqual(json.loads(failed.stdout)["error"]["code"], "archive_path_unavailable")


if __name__ == "__main__":
    unittest.main()
