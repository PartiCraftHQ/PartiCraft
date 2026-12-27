"""Remove only maintained legacy MPM code, never project/solver result data.

Dry run by default. The immutable external 2.0.0 ZIP and all conversation files
are outside the allowlist. Directory removal does not follow junctions.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import shutil

ROOT = Path(__file__).resolve().parents[1]
OLD_DIRECTORIES = (
    'products/solver/engine',
    'products/solver/tests/engine',
    'products/solver/.mpm-studio',
    'external-solver-source/legacy-mpm',
    'external-solver-source/流固双点+自由流MPM求解器',
    'adapters/mpm',
    '.local/runtime/python/Lib/site-packages/mpm',
    '.local/runtime/python/Lib/site-packages/tianix_mpm_adapter',
)
CUDA_ALIASES = {
    'nvrtc64_130_0.dll': 'nvrtc64_120_0.dll',
    'nvrtc-builtins64_130.dll': 'nvrtc-builtins64_129.dll',
    'nvJitLink_130_0.dll': 'nvJitLink_120_0.dll',
}


def checked_target(root: Path, relative: str) -> Path:
    root = root.resolve(strict=True)
    target = root / relative
    if not target.resolve().is_relative_to(root) or target.resolve() == root:
        raise ValueError('Legacy cleanup escaped its explicit workspace: ' + str(target))
    return target


def legacy_directories(root: Path) -> list[Path]:
    paths = [checked_target(root, relative) for relative in OLD_DIRECTORIES]
    # Product QA runtime copies only, never conversation scripts or results.
    for base in (root / '.local/tmp', root / 'dist', root / 'apps/studio/out'):
        if base.is_dir():
            for package in ('mpm', 'tianix_mpm_adapter'):
                for target in base.glob('*/.local/runtime/python/Lib/site-packages/' + package):
                    paths.append(checked_target(root, str(target.relative_to(root))))
                for target in base.glob('*/resources/runtime/python/Lib/site-packages/' + package):
                    paths.append(checked_target(root, str(target.relative_to(root))))
    # QA runtimes can share the managed Python via a junction. Count/remove the
    # canonical target only once, not once per alias into the same package.
    unique = {}
    for path in paths:
        if path.exists():
            unique.setdefault(path.resolve(), path)
    return list(unique.values())


def file_hash(path: Path) -> str:
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def retire(root: Path, *, apply: bool = False) -> dict:
    paths = legacy_directories(root)
    report = {'applied': apply, 'directories': [], 'cuda_aliases': [], 'preserved': ['user projects/results', 'external original integration ZIP', 'shared Python/CUDA', 'non-MPM adapters']}
    for target in paths:
        record = {'path': target.relative_to(root).as_posix(), 'files': sum(p.is_file() for p in target.rglob('*'))}
        # This historical studio cache must be empty; unexpected results are
        # data, not an installation, and must not be removed automatically.
        if target == root / 'products/solver/.mpm-studio' and any(target.iterdir()):
            record['skipped'] = 'nonempty historical state; preserved'
        elif apply:
            if target.is_symlink() or target.is_junction():
                target.rmdir()
            else:
                shutil.rmtree(target)
            record['removed'] = True
        report['directories'].append(record)
    cuda_bin = checked_target(root, '.local/runtime/cuda/bin')
    for alias, original in CUDA_ALIASES.items():
        path, source = cuda_bin / alias, cuda_bin / original
        if path.is_file():
            item = {'path': path.relative_to(root).as_posix()}
            if source.is_file() and file_hash(path) == file_hash(source):
                item['verified_renamed_copy_of'] = original
                if apply:
                    path.unlink()
                    item['removed'] = True
            else:
                item['skipped'] = 'not the generated CUDA12 alias; inspect manually'
            report['cuda_aliases'].append(item)
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--report', type=Path, default=ROOT / 'artifacts/mpm-2.0.0/legacy-cleanup.json')
    args = parser.parse_args()
    result = retire(ROOT, apply=args.apply)
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf8')
    print(json.dumps(result, ensure_ascii=False))
