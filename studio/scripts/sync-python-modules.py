"""Stage only maintained product packages into the embedded Python runtime."""
from pathlib import Path
import importlib.util
import os
import shutil
import stat


PACKAGES = (
    ('products/solver/api/src', 'tianix_solver_api'),
    ('packages/solver-sdk/src', 'tianix_solver_sdk'),
    ('packages/solver-mcp/src', 'tianix_solver_mcp'),
    ('packages/preprocessing/src', 'particraft_preprocessing'),
    ('packages/cad-runtime/src', 'particraft_cad'),
    ('packages/plotting/src', 'particraft_plot'),
    ('services/particraft-agent/src', 'particraft_agent'),
    ('packages/solver-adapter-sdk/src', 'tianix_adapter_sdk'),
    ('services/compute-service/src', 'tianix_compute'),
    ('adapters/common', 'tianix_fem'),
    ('adapters/abaqus', 'tianix_abaqus'),
    ('adapters/mapdl', 'tianix_mapdl'),
)


def _check_path(path, allowed_root):
    if not path.resolve().is_relative_to(allowed_root.resolve()):
        raise RuntimeError('Python staging path escaped its managed directory: ' + str(path))
    # Even a link to another managed package could erase that package's files.
    # Never traverse links/reparse points while mirroring a maintained tree.
    current = path
    while True:
        if current.exists() or current.is_symlink():
            attributes = current.lstat()
            if current.is_symlink() or getattr(attributes, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise RuntimeError('Python staging path contains a link: ' + str(current))
        if current == allowed_root:
            break
        current = current.parent


def _check_tree(folder, allowed_root):
    _check_path(folder, allowed_root)
    for directory, names, files in os.walk(folder, followlinks=False):
        for name in names + files:
            _check_path(Path(directory) / name, allowed_root)


def mirror_python_package(source, destination, managed_root):
    """Copy maintained files and retire importable Python/cache remnants only.

    Other data in a managed directory is preserved. Validate both full trees
    before the first mutation, including links pointing back inside the root.
    """
    source, destination, managed_root = (Path(os.path.abspath(path)) for path in (source, destination, managed_root))
    if not source.is_dir():
        raise FileNotFoundError('Missing maintained Python source: ' + str(source))
    _check_tree(source, source)
    _check_tree(destination, managed_root)
    stale = [path for path in destination.rglob('*.py')
             if not (source / path.relative_to(destination)).is_file()]
    caches = [Path(directory) / name for directory, names, _ in os.walk(destination, followlinks=False)
              for name in names if name == '__pycache__']
    for path in stale:
        _check_path(path, managed_root)
        path.unlink()
    # Parents first; nested cache directories disappear with their parent.
    for path in sorted(caches, key=lambda value: len(value.parts)):
        if path.exists():
            _check_tree(path, managed_root)
            shutil.rmtree(path)
    for path in destination.rglob('*.pyc'):
        _check_path(path, managed_root)
        path.unlink()
    if destination.is_dir():
        empty_candidates = sorted(
            (Path(directory) for directory, _, _ in os.walk(destination, followlinks=False)),
            key=lambda value: len(value.parts),
            reverse=True,
        )
        for folder in empty_candidates:
            if folder == destination:
                continue
            if not (source / folder.relative_to(destination)).is_dir() and not any(folder.iterdir()):
                _check_path(folder, managed_root)
                folder.rmdir()
    shutil.copytree(source, destination, dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))


PUBLIC_SOLVER_CONTRACTS_REL = Path('contracts/solver_public')
PUBLIC_SDK_PACKAGES = ('unified_mpm_sdk', 'particraft_udf_sdk')
DEV_SOLVER_SOURCE_ENV = 'PARTICRAFT_DEV_SOLVER_SOURCE'


def _allow_sibling_solver_sync(*, sync_from_sibling: bool = False, env=None) -> bool:
    if sync_from_sibling:
        return True
    active_env = os.environ if env is None else env
    return (active_env.get(DEV_SOLVER_SOURCE_ENV) or '').strip() == '1'


def _strip_bytecode(folder):
    folder = Path(folder)
    if not folder.is_dir():
        return
    caches = [Path(directory) / name for directory, names, _ in os.walk(folder, followlinks=False)
              for name in names if name == '__pycache__']
    for path in sorted(caches, key=lambda value: len(value.parts)):
        if path.exists():
            _check_tree(path, folder)
            shutil.rmtree(path)
    for path in list(folder.rglob('*.pyc')):
        _check_path(path, folder)
        path.unlink()


def sync_solver_public_contracts(root, *, sync_from_sibling: bool = False, env=None):
    """Refresh contracts/solver_public/ from sibling unified-mpm-solver ONLY when explicitly opted in.

    By default (without PARTICRAFT_DEV_SOLVER_SOURCE=1 or --sync-from-sibling-solver),
    any adjacent ../unified-mpm-solver directory is completely ignored and
    contracts/solver_public/ inside this repository is the sole authoritative source.
    """
    root = Path(root).resolve()
    contracts_dir = root / PUBLIC_SOLVER_CONTRACTS_REL
    if not _allow_sibling_solver_sync(sync_from_sibling=sync_from_sibling, env=env):
        return contracts_dir
    unified_solver = root.parent / 'unified-mpm-solver'
    if unified_solver.is_dir():
        contracts_dir.mkdir(parents=True, exist_ok=True)
        version_src = unified_solver / 'VERSION'
        if version_src.is_file():
            version_dst = contracts_dir / 'VERSION'
            _check_path(version_dst, contracts_dir)
            shutil.copyfile(version_src, version_dst)
        schema_src = unified_solver / 'simhub' / 'schema' / 'case.schema.json'
        if schema_src.is_file():
            schema_dst = contracts_dir / 'case.schema.json'
            _check_path(schema_dst, contracts_dir)
            shutil.copyfile(schema_src, schema_dst)
        for sdk_pkg in PUBLIC_SDK_PACKAGES:
            sdk_src = unified_solver / sdk_pkg
            if sdk_src.is_dir():
                mirror_python_package(sdk_src, contracts_dir / sdk_pkg, contracts_dir)
        _strip_bytecode(contracts_dir)
    return contracts_dir


def stage_public_solver_sdks(root, site, *, sync_from_sibling: bool = False, env=None):
    """Stage public solver SDK packages strictly from contracts/solver_public/ unless sibling sync is enabled."""
    root = Path(root).resolve()
    site = Path(site).resolve()
    allow_sibling = _allow_sibling_solver_sync(sync_from_sibling=sync_from_sibling, env=env)
    contracts_dir = sync_solver_public_contracts(root, sync_from_sibling=allow_sibling, env=env)
    unified_solver = root.parent / 'unified-mpm-solver'
    staged = []
    for sdk_pkg in PUBLIC_SDK_PACKAGES:
        sdk_src = contracts_dir / sdk_pkg
        if not sdk_src.is_dir() and allow_sibling and unified_solver.is_dir():
            sdk_src = unified_solver / sdk_pkg
        if sdk_src.is_dir():
            mirror_python_package(sdk_src, site / sdk_pkg, site)
            staged.append(sdk_pkg)
    return staged


def _is_link_or_reparse_point(path: Path) -> bool:
    if path.is_symlink():
        return True
    try:
        attributes = path.lstat()
    except OSError:
        return False
    reparse_flag = getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x400)
    return bool(getattr(attributes, 'st_file_attributes', 0) & reparse_flag)


def _guard_shared_local_junction(root: Path, *, allow_shared_junction: bool = False) -> None:
    if allow_shared_junction:
        return
    resolved_root = root.resolve()
    for rel in ('.local', '.local/runtime', '.local/runtime/python'):
        candidate = root / rel
        if not (candidate.exists() or candidate.is_symlink()):
            continue
        if _is_link_or_reparse_point(candidate):
            target = candidate.resolve()
            if not target.is_relative_to(resolved_root):
                raise RuntimeError(
                    f'Refusing to write into shared .local junction/symlink ({candidate} -> {target}). '
                    'Use worktree PYTHONPATH/hostModule isolation during development, or pass '
                    '--allow-shared-junction explicitly to override.'
                )


def sync(root, *, allow_shared_junction: bool = False, sync_from_sibling: bool = False):
    root = Path(root).resolve()
    _guard_shared_local_junction(root, allow_shared_junction=allow_shared_junction)
    runtime = root / '.local/runtime'
    site = runtime / 'python/Lib/site-packages'
    for relative, package in PACKAGES:
        mirror_python_package(root / relative / package, site / package, site)
    stage_public_solver_sdks(root, site, sync_from_sibling=sync_from_sibling)
    sitecustomize = root / 'packaging/windows/sitecustomize.py'
    if sitecustomize.is_file():
        _check_path(site / 'sitecustomize.py', site)
        shutil.copyfile(sitecustomize, site / 'sitecustomize.py')
    studio = runtime / 'studio'
    studio_runtime_src = root / 'apps/studio/runtime'
    if studio_runtime_src.is_dir():
        # This tree includes particraft_native and all of its maintained modules.
        mirror_python_package(studio_runtime_src, studio, runtime)
    if studio.is_dir():
        icon_src = root / 'assets/branding/particraft.ico'
        if icon_src.is_file():
            shutil.copyfile(icon_src, studio / 'particraft.ico')
        mirror_python_package(root / 'packages/preprocessing/src/particraft_preprocessing',
                              studio / 'particraft_preprocessing', studio)
    skills = root / 'apps/studio/skills'
    if skills.is_dir():
        runtime_skills = runtime / 'skills'
        runtime_skills.mkdir(parents=True, exist_ok=True)
        active_skill_names = []
        for skill_dir in sorted(skills.iterdir()):
            if not skill_dir.is_dir() or skill_dir.name.startswith('.'):
                continue
            active_skill_names.append(skill_dir.name)
            dest_skill = runtime_skills / skill_dir.name
            if dest_skill.is_dir():
                for existing_file in list(dest_skill.rglob('*')):
                    if existing_file.is_file() and not (skill_dir / existing_file.relative_to(dest_skill)).is_file():
                        _check_path(existing_file, runtime_skills)
                        existing_file.unlink()
            shutil.copytree(skill_dir, dest_skill, dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
        for stale_dir in list(runtime_skills.iterdir()):
            if stale_dir.is_dir() and stale_dir.name not in active_skill_names and stale_dir.name != 'particraft-unified':
                _check_tree(stale_dir, runtime_skills)
                shutil.rmtree(stale_dir)
        destination = root / '.local/data/agent/config/skills'
        unified_skill_src = skills / 'particraft-unified'
        if unified_skill_src.is_dir() and (unified_skill_src / 'SKILL.md').is_file():
            destination.mkdir(parents=True, exist_ok=True)
            shutil.copytree(unified_skill_src, destination / 'particraft-unified', dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
        profile_py = (
            studio_runtime_src / 'profile.py'
            if (studio_runtime_src / 'profile.py').is_file()
            else studio / 'profile.py'
        )
        if profile_py.is_file():
            profile_spec = importlib.util.spec_from_file_location(
                'particraft_bundled_skill_profile', profile_py)
            profile_module = importlib.util.module_from_spec(profile_spec)
            profile_spec.loader.exec_module(profile_module)
            profile_module.stage_bundled_skills(root / '.local/data/agent', skills)
            if hasattr(profile_module, 'retire_bundled_examples'):
                for staged_skills in (runtime_skills, destination):
                    profile_module.retire_bundled_examples(
                        staged_skills, root / '.local/backups/retired-bundled-skill-assets')
    print('PartiCraft Python modules staged')


if __name__ == '__main__':
    import sys

    studio_root = Path(__file__).resolve().parents[1]
    argv = sys.argv[1:]
    from_sibling = '--sync-from-sibling-solver' in argv
    if '--contracts-only' in argv:
        out = sync_solver_public_contracts(studio_root, sync_from_sibling=from_sibling)
        print(f'PartiCraft public solver contracts synced: {out}')
    else:
        sync(
            studio_root,
            allow_shared_junction='--allow-shared-junction' in argv,
            sync_from_sibling=from_sibling,
        )
