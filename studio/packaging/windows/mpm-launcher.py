"""Launch the pinned upstream MPM in private packages using managed Python.

The vendor installation contains absolute paths and an NVRTC ASCII junction.
A moved application installs a fresh copy from its immutable offline delivery;
it never rewrites vendor files or borrows packages from the host environment.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import time

sys.dont_write_bytecode = True


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding='utf-8-sig'))


def installation_matches(installation: Path, runtime: Path, lock: dict) -> bool:
    try:
        config = read_json(installation / 'installation.json')
        alias = Path(config['package_alias'])
        return (
            config['format'] == 'mpm.private-installation/1'
            and config['solver'] == lock['solver']
            and config['delivery_revision'] == lock['delivery_revision']
            and Path(config['python']).resolve() == (runtime / 'python/python.exe').resolve()
            and Path(config['cuda_root']).resolve() == (runtime / 'cuda').resolve()
            and Path(config['installation_root']).resolve() == installation.resolve()
            and alias.is_junction()
            and alias.resolve() == (installation / 'packages').resolve()
            and (installation / 'launcher.py').is_file()
        )
    except (OSError, ValueError, KeyError, TypeError):
        return False


def user_cache() -> Path:
    value = os.environ.get('LOCALAPPDATA')
    if not value:
        raise RuntimeError('LOCALAPPDATA is required for the private MPM installation.')
    return Path(value) / 'PartiCraft/solver-installations'


def alias_root() -> Path:
    base = user_cache().parent / 'solver-package-links'
    if not str(base).isascii():
        # NVRTC cannot load headers through a non-ASCII path. No system PATH or
        # administrator changes are made; the installer checks writability.
        public = os.environ.get('PUBLIC')
        if not public or not str(Path(public)).isascii():
            raise RuntimeError('An ASCII PUBLIC directory is required for the NVRTC package junction.')
        base = Path(public) / 'PartiCraft/solver-package-links'
    return base


@contextmanager
def installation_lock(path: Path, timeout: float = 120):
    """OS-released lock: concurrent windows cannot install the same target."""
    import msvcrt
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a+b') as stream:
        stream.seek(0, os.SEEK_END)
        if stream.tell() == 0:
            stream.write(b'0')
            stream.flush()
        deadline = time.monotonic() + timeout
        while True:
            try:
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise TimeoutError('Another window is still preparing the private MPM installation.')
                time.sleep(0.1)
        try:
            yield
        finally:
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)


def install(runtime: Path, delivery: Path, destination: Path) -> Path:
    command = [str(runtime / 'python/python.exe'), '-I', '-X', 'utf8',
               str(delivery / 'tools/install.py'), '--destination', str(destination),
               '--cuda-root', str(runtime / 'cuda'), '--alias-root', str(alias_root())]
    result = subprocess.run(command, capture_output=True, text=True, encoding='utf8',
                            timeout=180, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if result.returncode:
        raise RuntimeError('Private MPM installation failed: ' + (result.stderr or result.stdout).strip())
    # Keep service stdout reserved for the upstream ready JSON.
    if result.stdout.strip():
        print(result.stdout.strip(), file=sys.stderr, flush=True)
    return destination


def ensure_installation(runtime: Path, *, destination: Path | None = None) -> Path:
    runtime = runtime.resolve()
    lock = read_json(runtime / 'mpm-runtime.lock.json')
    if Path(sys.executable).resolve() != (runtime / 'python/python.exe').resolve():
        raise RuntimeError('Use the application managed Python for the MPM launcher.')
    if sys.version_info[:2] != (3, 13):
        raise RuntimeError('The pinned MPM delivery requires managed CPython 3.13.')
    delivery = runtime / 'solver-bundles' / lock['directory'] / 'delivery'
    if hashlib.sha256((delivery / 'manifest.json').read_bytes()).hexdigest() != lock['delivery_manifest_sha256']:
        raise RuntimeError('The offline MPM delivery manifest differs from its pinned SHA256.')
    manifest = read_json(delivery / 'manifest.json')
    if manifest['solver'] != lock['solver'] or manifest['delivery_revision'] != lock['delivery_revision']:
        raise RuntimeError('The offline MPM delivery differs from the pinned release.')
    local = destination or runtime / 'solvers' / lock['directory']
    if installation_matches(local, runtime, lock):
        return local
    if destination is None:
        # A copied runtime retains installation.json pointing at its old home.
        # Reinstall in a different directory rather than modifying that copy.
        key = hashlib.sha256((str(runtime) + '\0' + lock['solver']['build']).encode('utf8')).hexdigest()[:24]
        local = user_cache() / lock['directory'] / key
    with installation_lock(local.parent / (local.name + '.lock')):
        if installation_matches(local, runtime, lock):
            return local
        if local.exists():
            raise RuntimeError('Existing MPM installation is invalid; inspect it before replacing it: ' + str(local))
        install(runtime, delivery, local)
        if not installation_matches(local, runtime, lock):
            raise RuntimeError('New MPM installation did not bind to the managed runtime.')
        return local


def service_arguments(arguments: list[str], runtime: Path, lock: dict) -> list[str]:
    if arguments and arguments[0] == 'service' and not any(
        item == '--limits-file' or item.startswith('--limits-file=') for item in arguments
    ):
        limits = runtime / 'solver-bundles' / lock['directory'] / 'service-limits.json'
        return [*arguments, '--limits-file', str(limits)]
    return list(arguments)


def main() -> None:
    runtime = Path(__file__).resolve().parent
    lock = read_json(runtime / 'mpm-runtime.lock.json')
    if sys.argv[1:] == ['--prepare-installation']:
        installation = ensure_installation(runtime, destination=runtime / 'solvers' / lock['directory'])
        print(json.dumps({'installed': str(installation), 'solver': lock['solver']}, ensure_ascii=False))
        return
    installation = ensure_installation(runtime)
    arguments = service_arguments(sys.argv[1:], runtime, lock)
    sys.argv = [str(installation / 'launcher.py'), *arguments]
    runpy.run_path(sys.argv[0], run_name='__main__')


if __name__ == '__main__':
    main()
