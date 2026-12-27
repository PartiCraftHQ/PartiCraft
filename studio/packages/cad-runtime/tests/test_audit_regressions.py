"""Regression tests for V12 audit fixes in cad-runtime (archive, contact analysis, cache pruning)."""
from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

import numpy as np

from particraft_cad.contact_analysis import _load_face_groups_map
from particraft_cad.errors import CadError
from particraft_cad.project_archive import write_project
from particraft_cad.service import _prune_cache_dir


class ProjectArchiveAuditTests(unittest.TestCase):
    def _stage_minimal_project(self, root: Path) -> None:
        (root / "particraft-project.json").write_text(
            json.dumps(
                {
                    "format": "particraft.project/1",
                    "project_id": "11111111-1111-4111-8111-111111111111",
                    "name": "Demo",
                    "revision": 1,
                }
            ),
            encoding="utf-8",
        )
        assets = root / "assets"
        assets.mkdir(parents=True, exist_ok=True)
        (assets / "frame_0001.npz").write_bytes(b"PK\x03\x04" + b"\x00" * 1024)
        (assets / "clip.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x11" * 1024)
        (assets / "notes.json").write_text('{"hello": "world"}', encoding="utf-8")

    def test_incompressible_media_and_npz_use_zip_stored_and_allow_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "src"
            src.mkdir()
            self._stage_minimal_project(src)
            archive = Path(tmp) / "demo.pac"

            write_project(src, archive)
            with ZipFile(archive) as zf:
                infos = {info.filename: info.compress_type for info in zf.infolist()}
                self.assertEqual(infos["assets/frame_0001.npz"], ZIP_STORED)
                self.assertEqual(infos["assets/clip.mp4"], ZIP_STORED)
                self.assertEqual(infos["assets/notes.json"], ZIP_DEFLATED)

            # Without allow_overwrite or expected_sha256, overwriting must fail
            with self.assertRaises(CadError) as ctx:
                write_project(src, archive)
            self.assertEqual(ctx.exception.code, "archive_exists")

            # With explicit allow_overwrite=True (user-confirmed Save As), overwriting succeeds
            report = write_project(src, archive, allow_overwrite=True)
            self.assertEqual(report["project"]["project_id"], "11111111-1111-4111-8111-111111111111")


class CachePruneAndContactMetaTests(unittest.TestCase):
    def test_prune_cache_dir_caps_file_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "cache"
            cache.mkdir()
            for idx in range(18):
                f = cache / f"mesh-{idx:02d}.json"
                f.write_text("{}", encoding="utf-8")
                os.utime(f, (1000 + idx, 1000 + idx))
            _prune_cache_dir(cache, max_files=12, max_bytes=128 * 1024 * 1024)
            remaining = sorted(p.name for p in cache.iterdir())
            self.assertEqual(len(remaining), 12)
            self.assertIn("mesh-17.json", remaining)
            self.assertNotIn("mesh-00.json", remaining)

    def test_load_face_groups_map_prefers_newest_mtime_and_body_name_match(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            run_dir = ws / "runs" / "run_1"
            older_dir = run_dir / "a_old"
            newer_dir = run_dir / "z_new"
            older_dir.mkdir(parents=True)
            newer_dir.mkdir(parents=True)

            old_meta = older_dir / "rigid_surface.meta.json"
            new_meta = newer_dir / "rigid_surface.meta.json"
            old_meta.write_text(
                json.dumps(
                    {
                        "body_name": "pile_old",
                        "triangle_count": 2,
                        "face_groups": [{"face_id": 0, "label": "old_tip"}],
                    }
                ),
                encoding="utf-8",
            )
            new_meta.write_text(
                json.dumps(
                    {
                        "body_name": "pile_new",
                        "triangle_count": 2,
                        "face_groups": [{"face_id": 0, "label": "new_tip"}],
                    }
                ),
                encoding="utf-8",
            )
            now = time.time()
            os.utime(old_meta, (now - 100, now - 100))
            os.utime(new_meta, (now, now))

            tris = np.zeros((2, 3), dtype=np.int32)
            body_idx = np.zeros(2, dtype=np.int32)

            # Without matching body name, newest mtime wins over lexicographic order
            _, meta_newest = _load_face_groups_map(ws, run_dir, {}, ["unmatched_body"], tris, body_idx)
            self.assertEqual(meta_newest[(0, 0)]["label"], "new_tip")

            # With exact body_name match, matching metadata wins even with older mtime
            _, meta_matched = _load_face_groups_map(ws, run_dir, {}, ["pile_old"], tris, body_idx)
            self.assertEqual(meta_matched[(0, 0)]["label"], "old_tip")


if __name__ == "__main__":
    unittest.main()
