"""Workspace, validation and job receipts against in-process fixtures only."""
from copy import deepcopy
import json
from pathlib import Path

import pytest

from test_integration_tools import setup, failed_job_diagnostics, validate
from tianix_solver_mcp import integration_tools as tools, precision_cad
from tianix_solver_sdk.integration import SolverIntegrationError


@pytest.mark.parametrize("code", ["RESULTS_NOT_READY", "RESULT_NOT_READY"])
@pytest.mark.parametrize("status", ["failed", "interrupted"])
def test_diagnostic_only_for_explicit_previous_job(failed_job_diagnostics, code, status):
    root, client, job, bodies, calls = failed_job_diagnostics
    job.update(status=status, error={"code": "CRASH", "details": {"classification": "device_lost", "returncode": -1}})
    state = tools._load(root)
    state["job_id"] = "other"
    state["jobs"]["other"] = {"status": "running"}
    tools._save(root, state)

    def missing(identity):
        assert identity == job["job_id"]
        raise SolverIntegrationError(409, dict(code=code))

    def detail(identity):
        assert identity == job["job_id"]
        return deepcopy(job)

    client.results, client.job = missing, detail
    result = tools.invoke(root, "download_solver_artifacts", dict(job_id=job["job_id"], artifact_ids=list(bodies)))
    assert result["job_error"] == job["error"]
    assert result["job_status"] == status and result["job_id"] == job["job_id"]
    assert result["complete"] and len(calls) == 2
    assert tools._load(root)["job_id"] == "other"


def test_wrong_manifest_or_non_409_never_downloads(failed_job_diagnostics):
    root, client, job, bodies, calls = failed_job_diagnostics
    client.results = lambda _: dict(job_id="other", artifacts=job["diagnostic_artifacts"])
    with pytest.raises(ValueError):
        tools.invoke(root, "download_solver_artifacts", dict(artifact_ids=list(bodies)))
    assert not (root / "results" / job["job_id"] / "result-manifest.json").exists()

    def forbidden(_):
        raise SolverIntegrationError(403, dict(code="RESULTS_NOT_READY"))

    client.results = forbidden
    with pytest.raises(SolverIntegrationError) as err:
        tools.invoke(root, "download_solver_artifacts", dict(artifact_ids=list(bodies)))
    assert err.value.status == 403 and calls == []


def test_lost_submit_response_reconciles_original_key_then_only_reads(setup):
    root, client = setup
    submit = client.submit
    validate(root)
    accepted = {}

    def interrupted(validation_id, key, title):
        if not accepted:
            accepted[key] = submit(validation_id, key, title)
            raise TimeoutError()
        return accepted[key]

    client.submit = interrupted
    args = dict(title="run")
    with pytest.raises(TimeoutError):
        tools.invoke(root, "submit_solver_job", args)
    recovered = tools.invoke(root, "submit_solver_job", args)
    client.submit = lambda *_a, **_kw: pytest.fail("replayed an accepted submission")
    assert tools.invoke(root, "submit_solver_job", args)["job_id"] == recovered["job_id"]
    assert len(accepted) == 1


def test_resources_preserve_unknown_and_busy_invalidates_current(setup):
    root, client = setup
    original = client.validate
    estimate = {"resources": {"host_commit": None, "device_live": {"upper_bytes": None, "confidence": "low"}}}
    client.validate = lambda obj: dict(original(obj), estimate=estimate)
    receipt = validate(root)
    assert receipt["estimate"] == receipt["frozen_input"]["estimate"] == estimate
    assert "置信度低" in receipt["summary"]
    client.failure = SolverIntegrationError(409, dict(code="DEVICE_BUSY", retryable=True))
    with pytest.raises(SolverIntegrationError) as busy:
        validate(root)
    assert busy.value.retryable and busy.value.code == "DEVICE_BUSY"
    assert not tools._load(root).get("validation_id")


@pytest.mark.parametrize("status", ["cancel_requested", "cancelled", "failed", "succeeded"])
def test_command_body_controls_cancel_and_follow_up(setup, status):
    root, client = setup
    validate(root)
    job = tools.invoke(root, "submit_solver_job", dict(title="run"))["job_id"]
    path = root / ".particraft/continuations" / (job + ".json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"state": "waiting"}))

    def offline(*_):
        raise TimeoutError()

    client.command = offline
    with pytest.raises(TimeoutError):
        tools.invoke(root, "cancel_solver_job", {})
    assert json.loads(path.read_text())["state"] == "waiting"
    client.command = lambda *_: dict(job_id=job, status=status, progress={"diagnostics": {"worker_state": "active"}})
    result = tools.invoke(root, "cancel_solver_job", {})
    assert result["finished"] == (status != "cancel_requested")
    assert result["ok"] == (status != "failed")
    assert result["job"]["status"] == status
    assert (json.loads(path.read_text())["state"] == "cancelled") == status.startswith("cancel")


def test_explicit_target_never_materializes_current_job(tmp_path, monkeypatch):
    tools._save(tmp_path, dict(job_id="other", jobs={"other": {}}))
    queried = []

    def wrong(_root, args):
        queried.append(args["job_id"])
        return object(), {}, "other", None

    monkeypatch.setattr(tools, "_result_context", wrong)
    with pytest.raises(ValueError):
        precision_cad.ensure_workspace_job_results(tmp_path, target_job_id="requested")
    assert queried == ["requested"]


@pytest.fixture(params=[8, 49])
def series_source(tmp_path, monkeypatch, request):
    nframes = request.param
    import hashlib
    import io
    import numpy as np

    root = tmp_path
    job = "job-test"
    revision = "a" * 64
    downloads = []
    calls = []
    assets = {}

    def asset(key, **arrays):
        file = io.BytesIO()
        np.savez(file, **arrays)
        data = assets[key] = file.getvalue()
        return dict(artifact_id=key, sha256=hashlib.sha256(data).hexdigest())

    topology = dict(asset("topo", water_mass=np.ones(128)), role="static-topology")
    samples = []
    for step in range(nframes):
        ref = asset(str(step), coordinates=np.full((128, 3), step, dtype="f4"),
                    velocity=np.ones((128, 3), dtype="f4"))
        samples.append(dict(id=f"step-{step}", coordinates=dict(time=step * 0.1), field_ids=["velocity"],
                            representations=[dict(format_id="mpm.unified.snapshot.npz", artifact=ref,
                                format_version="1.0.0", metadata=dict(phase="water"), field_ids=["velocity"])]))
    field = dict(id="velocity", shape=[3], components=["x", "y", "z"],
                 association=dict(kind="particle", entity_set="water", spatial=True))
    manifest = dict(job_id=job, revision=revision, complete=False, artifacts=[topology],
                    provenance=dict(solver=dict(id="mpm.unified.implicit")),
                    datasets=[dict(id="water", fields=[field], sample_index=dict(count=nframes, inline=samples))])

    class Client:
        def results(self, ident, revision=None):
            assert ident == job
            calls.append(("manifest", len(json.dumps(manifest, separators=(",", ":")).encode())))
            return manifest

        def artifact_json(self, ref):
            assert ref["artifact_id"] == "index"
            calls.append(("index", len(assets["index"])))
            return json.loads(assets["index"])

        def download_artifact(self, aid, dest, sha256=None):
            assert hashlib.sha256(assets[aid]).hexdigest() == sha256
            downloads.append(aid)
            dest.write_bytes(assets[aid])

    monkeypatch.setattr(tools, "_result_context", lambda root, args: (Client(), {}, job, None))
    return nframes, job, revision, downloads, assets, manifest, calls


def test_first_frame_only_then_verified_fetch_and_export(tmp_path, monkeypatch, series_source):
    import hashlib
    import numpy as np
    from particraft_cad.__main__ import result_frame_binary

    root = tmp_path
    nframes, job, revision, downloads, assets, manifest, calls = series_source
    ensure = precision_cad.ensure_workspace_job_results
    req = dict(target_job_id=job, target_manifest_revision=revision)
    doc = ensure(root, **req)
    series = json.loads(Path(doc["series_path"]).read_text())
    assert series["ready_frame_count"] == 1 and series["materialization"] == "on_demand"
    assert series["manifest_complete"] is False
    paths = [row["path"] for row in series["frames"]]
    assert len(paths) == nframes
    assert downloads == ["topo", "0"]
    read = lambda n: result_frame_binary(root, dict(source_path=paths[n], phase_fields={"water": "velocity_x"}))
    assert read(0)[0]["ok"]
    assert read(-1)[0]["error"]["code"] == "frame_not_materialized"
    with pytest.raises(ValueError):
        ensure(root, target_job_id=job, target_manifest_revision="wrong", target_frame_path=paths[-1])
    with pytest.raises(ValueError):
        ensure(root, **req, target_frame_path="results/imported-other/frames/000000.json")
    assert downloads == ["topo", "0"]
    with monkeypatch.context() as m:
        m.setattr(hashlib, "file_digest", lambda *_: pytest.fail("rehashed unchanged asset"))
        assert not ensure(root, **req)["materialized"]
        assert ensure(root, **req, target_frame_path=paths[-1])["frame_path"] == paths[-1]
        assert read(-1)[0]["ok"]
        assert np.frombuffer(read(-1)[1], "<f4", count=1)[0] == nframes - 1
        assert ensure(root, **req, target_frame_path=paths[-1])["materialized"]
    assert downloads == ["topo", "0", str(nframes - 1)]
    latest = json.loads((root / paths[-1]).read_text())
    path = Path(series["source_run_dir"]) / latest["phases"]["water"]
    path.write_bytes(b"truncated")
    assert read(-1)[0]["error"]["code"] == "frame_not_materialized"
    ensure(root, **req, target_frame_path=paths[-1])
    assert read(-1)[0]["ok"] and downloads.count(str(nframes - 1)) == 2
    assert ensure(root, **req, all_frames=True)["ready_frame_count"] == nframes
    assert len(downloads) == nframes + 2
    assert read(nframes // 2)[0]["ok"]
    print("first", nframes, [len(assets[k]) for k in ("topo", "0")], "all", sum(map(len, assets.values())))

@pytest.mark.parametrize("external_index", [False, True])
def test_mcp_open_then_view_one_target(tmp_path, monkeypatch, series_source, external_index):
    import hashlib
    import numpy as np
    from particraft_cad.__main__ import result_frame_binary
    from tianix_solver_mcp import native_results

    nframes, job, revision, downloads, assets, manifest, calls = series_source
    if external_index:
        index = manifest["datasets"][0]["sample_index"]
        data = json.dumps(dict(samples=index.pop("inline")), separators=(",", ":")).encode()
        assets["index"] = data
        index["artifact"] = dict(artifact_id="index", sha256=hashlib.sha256(data).hexdigest())
    monkeypatch.setattr(precision_cad, "independent", lambda: True)
    monkeypatch.setattr(precision_cad, "available", lambda: True)
    monkeypatch.setattr(native_results.full_results, "ensure", lambda *_: pytest.fail("eager full reader"))
    monkeypatch.setattr(native_results.native_geometry, "start_engine", lambda *_: pytest.fail("legacy engine"))
    continuation = tmp_path / ".particraft/continuations" / (job + ".json")
    continuation.parent.mkdir(parents=True, exist_ok=True)
    continuation.write_text(json.dumps({"state": "waiting", "job_id": job}))
    reads = []
    original = np.lib.npyio.NpzFile.__getitem__

    def count_read(store, key):
        reads.append(key)
        return original(store, key)

    monkeypatch.setattr(np.lib.npyio.NpzFile, "__getitem__", count_read)
    receipt = tools.invoke(tmp_path, "show_solver_result", dict(job_id=job))
    assert receipt["status"] == "registered" and not receipt["applied"]
    assert receipt["in_progress"] and json.loads(continuation.read_text())["state"] == "waiting"
    dual = receipt["dual_phase_series"]
    assert dual["ready_frame_count"] == 1 and dual["materialization"] == "on_demand"
    series = json.loads(Path(dual["series_path"]).read_text())
    paths = [row["path"] for row in series["frames"]]
    assert dual["selected_frame_path"] == paths[0] and reads == []
    expected = ["manifest", "index"] if external_index else ["manifest"]
    assert [kind for kind, size in calls] == expected
    assert downloads == ["topo", "0"]
    read = lambda idx: result_frame_binary(tmp_path, dict(source_path=paths[idx], phase_fields={"water": "velocity_x"}))
    assert read(0)[0]["ok"]
    assert read(-1)[0]["error"]["code"] == "frame_not_materialized"
    print("open", nframes, calls, downloads, reads)
    assert sorted(reads) == ["coordinates", "velocity"]
    reads.clear()
    calls.clear()
    delivered = []
    class Desktop:
        def workflow(self, route, **params):
            assert Path(dual["series_path"]).is_file()
            delivered.append((route, params))

    result = tools.set_result_view(tmp_path, dict(field="velocity", frame="last", phase="water"), {}, Desktop())
    assert delivered == [("/show-native-result", dict(jobId=job, manifestRevision=revision, fieldSelection=dict(
        framePath=paths[-1], fields=[dict(datasetId="water", phase="water", sampleId=f"step-{nframes-1}",
                                         fieldId="velocity", component="magnitude")])))]
    assert result["selection"]["frame_index"] == nframes - 1
    assert result["dual_phase_series"]["selected_frame_path"] == paths[-1]
    assert result["dual_phase_series"]["ready_frame_count"] == 2
    assert result["dual_phase_series"]["materialization"] == "on_demand"
    assert result["in_progress"] and not result["applied"]
    assert json.loads(continuation.read_text())["state"] == "waiting"
    assert [kind for kind, size in calls] == expected
    assert downloads == ["topo", "0", str(nframes - 1)] and not reads
    assert read(-1)[0]["ok"]
    assert read(1)[0]["error"]["code"] == "frame_not_materialized"
    print("select", nframes, calls, downloads[-1:], reads)
    tools.set_result_view(tmp_path, dict(field="velocity", frame="last"), {})
    assert len(downloads) == 3


def test_concurrent_same_frame_and_independent_workspaces(tmp_path, series_source):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from tianix_solver_sdk.integration import result_read_session

    nframes, job, revision, downloads, _, manifest, _ = series_source
    ensure = precision_cad.ensure_workspace_job_results
    params = dict(target_job_id=job, target_manifest_revision=revision)
    roots = [tmp_path / name for name in ("one", "two")]
    indices = [Path(ensure(root, **params)["series_path"]) for root in roots]
    last = json.loads(indices[0].read_bytes())["frames"][-1]["path"]
    barrier = Barrier(4)

    def fetch(root):
        with result_read_session():
            barrier.wait(timeout=10)
            return ensure(root, **params, target_frame_path=last)

    with ThreadPoolExecutor(max_workers=4) as pool:
        replies = list(pool.map(fetch, roots * 2))
    assert all(doc["frame_path"] == last and doc["manifest_revision"] == revision for doc in replies)
    assert downloads.count(str(nframes - 1)) == 2
    assert not list(tmp_path.rglob("*.part"))
    for root in roots:
        assert len(list(root.rglob("*.npz"))) == 3
        assert len(json.loads((root / last).read_bytes())["snapshot_stamps"]) == 2
    manifest["revision"] = "b" * 64
    with pytest.raises(ValueError):
        ensure(roots[0], **params, target_frame_path=last)
    assert downloads.count(str(nframes - 1)) == 2


def test_worker_frame_identity(tmp_path, series_source):
    """Use a single Python process and both wire formats, including a warm hit."""
    import io
    import os
    import struct
    import subprocess
    import sys

    _, job, revision, downloads, *_ = series_source
    identity = dict(job_id=job, manifest_revision=revision)
    doc = precision_cad.ensure_workspace_job_results(tmp_path, target_job_id=job, target_manifest_revision=revision)
    rows = json.loads(Path(doc["series_path"]).read_bytes())["frames"]
    requests = []

    def read(row, keys, error=None, binary=True):
        request = dict(action="get_result_frame", source_path=row["path"], binary=binary,
                       phase_fields={"water": "velocity_x"}, **keys)
        requests.append((request, error))

    read(rows[0], identity)
    for row in (rows[0], rows[-1]):
        for keys in (dict(identity, job_id="other"), dict(identity, manifest_revision="old"),
                     {"job_id": job}, {"manifest_revision": revision}, dict(identity, job_id=None),
                     dict(identity, manifest_revision=" ")):
            for binary in (True, False):
                read(row, keys, "frame_identity_mismatch", binary)
    read(rows[-1], identity, "frame_not_materialized")
    read(rows[0], {}, binary=False)
    read(rows[0], identity)
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(map(str, sys.path)))
    proc = subprocess.run([sys.executable, "-B", "-m", "particraft_cad", str(tmp_path), "--worker"],
                          env=env, input=b"".join(json.dumps(req).encode() + b"\n" for req, _ in requests),
                          capture_output=True, check=True, timeout=30)
    wire = io.BytesIO(proc.stdout)
    receipts = []
    for req, error in requests:
        if req["binary"]:
            magic, nmeta, ndata = struct.unpack("<4sII", wire.read(12))
            assert magic == b"MPB1" and ndata == (0 if error else 128 * 20)
            reply = json.loads(wire.read(nmeta))
            assert len(wire.read(ndata)) == ndata
        else:
            reply = json.loads(wire.readline())
        if error:
            assert not reply["ok"] and reply["error"]["code"] == error
        else:
            frame = reply["result"]["result_frame"]
            assert frame["source_path"] == req["source_path"]
            receipts.append({k: frame.get(k) for k in identity})
    assert receipts == [identity, identity, identity]
    assert wire.read() == b"" and downloads == ["topo", "0"]


def test_frame_identity_before_fetch_and_after_decode(tmp_path, series_source, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from particraft_cad import result_preview
    from particraft_cad.__main__ import result_frame_binary
    from tianix_solver_mcp import native_geometry

    _, job, revision, downloads, _, _, calls = series_source
    ensure = precision_cad.ensure_workspace_job_results
    options = dict(target_job_id=job, target_manifest_revision=revision)
    index = Path(ensure(tmp_path, **options)["series_path"])
    series = json.loads(index.read_bytes())
    first, last = (series["frames"][i]["path"] for i in (0, -1))
    request = dict(job_id=job, manifest_revision=revision, source_path=first)
    calls.clear()
    path = tmp_path / last
    original = json.loads(path.read_bytes())
    native_geometry.atomic_json(path, dict(original, job_id="other"))
    with pytest.raises(ValueError):
        ensure(tmp_path, **options, target_frame_path=last)
    assert not calls and downloads == ["topo", "0"]
    native_geometry.atomic_json(path, original)
    native_geometry.atomic_json(index, dict(series, frames=series["frames"][1:]))
    assert result_frame_binary(tmp_path, request)[0]["error"]["code"] == "frame_identity_mismatch"
    native_geometry.atomic_json(index, series)

    started, resume = Event(), Event()
    decode = result_preview._read_phase_npz_arrays

    def paused(*args, **kwargs):
        value = decode(*args, **kwargs)
        started.set()
        assert resume.wait(10)
        return value

    monkeypatch.setattr(result_preview, "_read_phase_npz_arrays", paused)
    with ThreadPoolExecutor(max_workers=1) as executor:
        pending = executor.submit(result_frame_binary, tmp_path, request)
        try:
            assert started.wait(10)
            for file in (tmp_path / first, index):
                native_geometry.atomic_json(file, dict(json.loads(file.read_bytes()), manifest_revision="new"))
        finally:
            resume.set()
        reply, payload = pending.result(timeout=10)
    assert not payload and reply["error"]["code"] == "frame_identity_mismatch"
    assert result_frame_binary(tmp_path, request)[0]["error"]["code"] == "frame_identity_mismatch"
    assert result_frame_binary(tmp_path, dict(request, manifest_revision="new"))[0]["ok"]


def test_frame_identity_changes_during_fetch(tmp_path, series_source, monkeypatch):
    from tianix_solver_mcp import native_geometry

    _, job, revision, *_ = series_source
    ensure = precision_cad.ensure_workspace_job_results
    options = dict(target_job_id=job, target_manifest_revision=revision)
    index = Path(ensure(tmp_path, **options)["series_path"])
    series = json.loads(index.read_bytes())
    path = series["frames"][-1]["path"]
    fetch = precision_cad._fetch_snapshot

    def replace(*args):
        result = fetch(*args)
        for file in (tmp_path / path, index):
            native_geometry.atomic_json(file, dict(json.loads(file.read_bytes()), manifest_revision="new"))
        return result

    monkeypatch.setattr(precision_cad, "_fetch_snapshot", replace)
    with pytest.raises(ValueError):
        ensure(tmp_path, **options, target_frame_path=path)
    assert json.loads((tmp_path / path).read_bytes())["manifest_revision"] == "new"
