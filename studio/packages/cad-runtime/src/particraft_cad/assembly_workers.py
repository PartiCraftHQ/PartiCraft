"""Two private OCCT interpreters for large assembly batches."""
import io
import os
import pickle
import subprocess
import sys
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import ExitStack, suppress
from pathlib import Path

from .errors import CadError, check_cad_wait


def _watch_parent(pid):
    import threading
    if os.name == "nt":
        import _winapi
        handle = _winapi.OpenProcess(_winapi.SYNCHRONIZE, False, pid)

        def monitor():
            _winapi.WaitForSingleObject(handle, _winapi.INFINITE)
            os._exit(1)
    else:
        def monitor():
            while os.getppid() == pid:
                time.sleep(.1)
            os._exit(1)
    threading.Thread(target=monitor, daemon=True).start()


def _worker():
    # Keep native OCCT diagnostics out of the binary reply stream.
    output = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)
    _watch_parent(int(sys.argv[1]))
    import numpy as np
    from OCP.BinTools import BinTools
    from OCP.TopAbs import TopAbs_OUT
    from OCP.TopoDS import TopoDS_Shape
    from .assembly_particles import _states

    prototypes = {}
    pickle.dump(None, output)
    output.flush()
    while True:
        try:
            data, xyz, low, high, tol, key = pickle.load(sys.stdin.buffer)
        except EOFError:
            return
        try:
            check_cad_wait()
            solid = TopoDS_Shape()
            BinTools.Read_s(solid, io.BytesIO(data))
            index = {"prototype": prototypes.setdefault(key, {})}
            states = np.full(len(xyz), int(TopAbs_OUT), dtype=np.int8)
            for group, state in _states(solid, np.arange(len(xyz)), xyz, low, high, tol, index):
                states[group] = int(state)
            reply = (states, index.get("section_events", []))
        except CadError as exc:
            reply = (exc.code, exc.message, exc.details)
        pickle.dump(reply, output, protocol=5)
        output.flush()


def _exchange(proc, request=None):
    if request is not None:
        pickle.dump(request, proc.stdin, protocol=5)
        proc.stdin.flush()
    return pickle.load(proc.stdout)


def _ready(pending, startup_limit=None):
    while True:
        check_cad_wait()
        if startup_limit is not None and time.monotonic() >= startup_limit:
            raise TimeoutError("CAD worker did not start")
        done, _ = wait(pending, timeout=.05, return_when=FIRST_COMPLETED)
        if done:
            return done.pop()


def _launch():
    # Embedded Python ignores PYTHONPATH. Import only the installed CAD package.
    code = ("import sys;sys.path.insert(0,sys.argv[2]);"
            "from particraft_cad.assembly_workers import _worker;_worker()")
    env = dict(os.environ, OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1",
               MKL_NUM_THREADS="1", NUMEXPR_NUM_THREADS="1")
    return subprocess.Popen(
        [sys.executable, "-B", "-c", code, str(os.getpid()),
         str(Path(__file__).resolve().parent.parent)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def _close_pipes(proc):
    # Windows may flush a partial request to an already terminated reader.
    # Do not replace the original cancellation or worker error with EINVAL.
    for pipe in (proc.stdin, proc.stdout):
        with suppress(OSError):
            pipe.close()


def parallel(parts, jobs, xyz, tol, indices):
    """Keep one candidate array in flight per worker. Never retry a failed classification."""
    if (len(jobs) < 2 or len(xyz) < 4096 or sum(len(j[1]) for j in jobs) < 32768
            or (os.cpu_count() or 1) < 2 or getattr(sys, "frozen", False)):
        return None
    import numpy as np
    from OCP.TopAbs import TopAbs_IN, TopAbs_ON, TopAbs_OUT
    try:
        from OCP.BinTools import BinTools
    except ImportError:
        return None

    results = {}
    processes = []
    workers = min(max(2, (os.cpu_count() or 2) // 2), 6, len(jobs))
    with ExitStack() as cleanup, ThreadPoolExecutor(max_workers=workers) as pool:
        try:
            try:
                for _ in range(workers):
                    check_cad_wait()
                    processes.append(_launch())
                    cleanup.callback(_close_pipes, processes[-1])
                pending = {pool.submit(_exchange, p): p for p in processes}
                startup_limit = time.monotonic() + 10
                while pending:
                    future = _ready(pending, startup_limit)
                    future.result()
                    del pending[future]
            except (OSError, EOFError, RuntimeError, pickle.UnpicklingError):
                check_cad_wait()
                return None

            queue = sorted(jobs, key=lambda job: len(job[1]))
            available = processes.copy()
            while queue or pending:
                while queue and available:
                    check_cad_wait()
                    proc = available.pop()
                    j, ix, low, high = queue.pop()
                    stream = io.BytesIO()
                    BinTools.Write_s(parts[j], stream)
                    req = (stream.getvalue(), xyz[ix], low, high, tol, id(indices[j]["prototype"]))
                    pending[pool.submit(_exchange, proc, req)] = proc, j, ix
                future = _ready(pending)
                proc, j, ix = pending.pop(future)
                try:
                    reply = future.result()
                except (EOFError, OSError, pickle.UnpicklingError) as exc:
                    check_cad_wait()
                    raise CadError("invalid_geometry", "Assembly worker failed.",
                                   {"exit_code": proc.poll(), "solid_index": j}) from exc
                if len(reply) == 3:
                    raise CadError(*reply)
                states, events = reply
                valid = [int(TopAbs_IN), int(TopAbs_ON), int(TopAbs_OUT)]
                if states.shape != ix.shape or not np.isin(states, valid).all():
                    raise CadError("invalid_geometry", "Unknown assembly containment.")
                results[j] = states, events
                available.append(proc)
            return results
        finally:
            for proc in processes:
                if proc.poll() is None:
                    proc.kill()
            for proc in processes:
                proc.wait()
