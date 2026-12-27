"""Small dependency-light client for the public Solver API."""

from __future__ import annotations

import json
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener, urlopen
from urllib.parse import quote, urlsplit

from http.client import HTTPException
from .integration import definitely_unsent, normalize_loopback_url, unknown_outcome

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_NO_PROXY_OPENER = build_opener(ProxyHandler({}))
_LOOPBACK_RETRY_DELAYS = (0.05, 0.15)


class SolverApiClient:
    def __init__(self, base_url: str = "http://127.0.0.1:8787", api_key: str = "dev-local-solver-key"):
        self.base_url = normalize_loopback_url(base_url).rstrip("/")
        self.api_key = api_key
        self.workspace_id = ""

    def _request(
        self,
        method: str,
        path: str,
        *,
        body: bytes | None = None,
        content_type: str = "application/json",
        extra_headers: dict[str, str] | None = None,
    ):
        headers = {"Authorization": f"Bearer {self.api_key}"}
        if self.workspace_id:
            headers["X-Workspace-Id"] = self.workspace_id
        if body is not None:
            headers.update({"Content-Type": content_type, "Content-Length": str(len(body))})
        headers.update(extra_headers or {})
        target_url = self.base_url + path
        parsed = urlsplit(target_url)
        host = (parsed.hostname or "").lower()
        is_loopback = host in _LOOPBACK_HOSTS
        opener = _NO_PROXY_OPENER.open if is_loopback else urlopen
        delays = list(_LOOPBACK_RETRY_DELAYS) if (method == "GET" and is_loopback and parsed.port not in (1, 9)) else []
        for attempt in range(len(delays) + 1):
            request = Request(target_url, method=method, headers=dict(headers), data=body)
            try:
                with opener(request, timeout=60) as response:
                    data = response.read()
                    return response.status, data, response.headers
            except HTTPError as exc:
                try:
                    data = exc.read()
                except (OSError, HTTPException) as interrupted:
                    if method != 'GET':
                        raise unknown_outcome(method, path) from interrupted
                    raise
                try:
                    payload = json.loads(data.decode("utf-8"))
                except json.JSONDecodeError:
                    payload = {"error": data.decode("utf-8", errors="replace")}
                raise RuntimeError(f"Solver API {exc.code}: {payload}") from exc
            except (OSError, HTTPException) as error:
                if method != 'GET' and not definitely_unsent(error):
                    raise unknown_outcome(method, path) from error
                if attempt < len(delays):
                    time.sleep(delays[attempt])
                    continue
                raise

    def register_workspace(self, directory: Path):
        payload = json.dumps({"path": str(directory.resolve())}).encode()
        record = json.loads(self._request("POST", "/v1/workspaces", body=payload)[1])
        self.workspace_id = record["workspace_id"]
        return record

    def capabilities(self):
        return json.loads(self._request("GET", "/v1/capabilities")[1])

    def job_detail(self, job_id: str):
        """Resolve an authenticated public job's actual workspace and identity.

        A new reader has no workspace header; the host ledger resolves it.
        This endpoint neither adopts the job nor grants mutation permissions.
        """
        return json.loads(self._request('GET', '/v1/jobs/' + quote(job_id, safe='') + '/detail')[1])

    def material_schema(self, model: str):
        return json.loads(self._request("GET", "/v1/material-models/" + quote(model, safe=''))[1])

    @staticmethod
    def _header_filename(filename: str) -> str:
        """Return an ASCII filename safe for urllib's HTTP header encoder.

        Windows attachments commonly contain Chinese names.  ``urllib``
        encodes header values as Latin-1, so sending the original name raises
        before the request reaches the public API.  The API only needs the
        extension to select a parser; the user-facing title is carried in the
        JSON geometry import request and remains unchanged.
        """
        name = Path(filename).name or "input.yaml"
        try:
            name.encode("latin-1")
            return name
        except UnicodeEncodeError:
            suffix = Path(name).suffix.lower()
            return f"geometry{suffix}" if suffix else "geometry.dat"

    def upload(self, path: Path):
        return json.loads(
            self._request(
                "POST",
                "/v1/files",
                body=path.read_bytes(),
                content_type="application/x-yaml",
                extra_headers={"X-File-Name": self._header_filename(path.name)},
            )[1]
        )

    def upload_bytes(self, content: bytes, filename: str = "input.yaml"):
        return json.loads(
            self._request(
                "POST",
                "/v1/files",
                body=content,
                content_type="application/x-yaml",
                extra_headers={"X-File-Name": self._header_filename(filename)},
            )[1]
        )

    def import_geometry(self, file_id: str, title: str = "导入几何体", units: str = "model units"):
        body = json.dumps({"file_id": file_id, "title": title, "units": units}, ensure_ascii=False).encode("utf-8")
        return json.loads(self._request("POST", "/v1/geometries", body=body)[1])

    def geometries(self, limit: int = 20):
        return json.loads(self._request("GET", f"/v1/geometries?limit={int(limit)}")[1])

    def input_geometry(self, file_id: str, title: str = "当前项目模型"):
        body = json.dumps({"file_id": file_id, "title": title}).encode()
        return json.loads(self._request("POST", "/v1/geometries/from-input", body=body)[1])

    def create_heightfield(self, file_id: str, base_z: float, title: str, units: str = "model units"):
        payload = dict(file_id=file_id, base_z=base_z, title=title, units=units)
        return json.loads(self._request("POST", "/v1/geometries/heightfield", body=json.dumps(payload).encode())[1])

    def geometry(self, geometry_id: str):
        return json.loads(self._request("GET", f"/v1/geometries/{geometry_id}")[1])

    def create_region(self, geometry_id: str, definition: dict, label: str = '所选区域'):
        return json.loads(self._request('POST', '/v1/regions', body=json.dumps(dict(geometry_id=geometry_id, definition=definition, label=label)).encode())[1])

    def transform_geometry(self, geometry_id: str, matrix: list):
        return json.loads(self._request('POST', '/v1/geometries/transform', body=json.dumps(dict(geometry_id=geometry_id, matrix=matrix)).encode())[1])

    def region(self, region_id: str):
        return json.loads(self._request('GET', f'/v1/regions/{region_id}')[1])

    def particleize(self, geometry_id: str, spacing: float, region_id: str | None = None, units: str = 'm'):
        return json.loads(self._request('POST', '/v1/particle-sets', body=json.dumps(dict(geometry_id=geometry_id, spacing=spacing, region_id=region_id, units=units)).encode())[1])

    def particle_set(self, particle_set_id: str, preview=False):
        return json.loads(self._request('GET', f'/v1/particle-sets/{particle_set_id}?preview={str(preview).lower()}')[1])

    def particle_preview(self, particle_set_id: str, max_points: int = 0) -> bytes:
        """Public MPM1 binary preview. Full numerical inputs are never downsampled."""
        return self._request('GET', f'/v1/particle-sets/{particle_set_id}/preview?max_points={int(max_points)}')[1]

    def frame_preview(self, job_id: str, frame_index: int, phase: str = 'all', max_points: int = 0) -> bytes:
        from urllib.parse import quote
        return self._request('GET', f'/v1/jobs/{job_id}/frames/{int(frame_index)}?format=binary&phase={quote(phase)}&max_points={int(max_points)}')[1]

    def validation_preview(self, validation_id: str) -> bytes:
        """Complete MPM1 initial positions; never starts a computation."""
        return self._request('GET', f'/v1/validations/{validation_id}/particles?format=binary')[1]

    def bind_boundary(self, payload: dict):
        return json.loads(self._request('POST', '/v1/particle-sets/boundary', body=json.dumps(payload).encode())[1])

    def validate(self, file_id: str, total_time: float | None = None, output_stride: int | None = None):
        solver = {}
        if total_time is not None:
            solver["total_time"] = total_time
        if output_stride is not None:
            solver["output_stride"] = output_stride
        payload = {"schema_version": "solver-run/v1", "input": {"file_id": file_id, "profile": "mpm-yaml"}, "solver": solver, "outputs": {"fields": ["pressure", "velocity_magnitude", "velocity_x", "velocity_y", "velocity_z", "displacement_magnitude", "displacement_x", "displacement_y", "displacement_z"]}}
        return self.validate_spec(payload)

    def validate_spec(self, payload: dict):
        if self.workspace_id:
            payload = {**payload, "workspace_id": self.workspace_id}
        return json.loads(self._request("POST", "/v1/validations", body=json.dumps(payload).encode())[1])

    def submit(self, validation_id: str, idempotency_key: str, title: str | None = None):
        payload = {"validation_id": validation_id, "idempotency_key": idempotency_key}
        if title:
            payload["title"] = str(title)[:160]
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        return json.loads(self._request("POST", "/v1/jobs", body=body)[1])

    def wait(self, job_id: str, timeout: float = 300):
        deadline = time.time() + timeout
        while time.time() < deadline:
            job = json.loads(self._request("GET", f"/v1/jobs/{job_id}")[1])
            if job.get("status") in {"completed", "failed", "cancelled", "unknown"}:
                return job
            time.sleep(0.5)
        raise TimeoutError(f"job did not finish within {timeout}s")

    def status(self, job_id: str):
        return json.loads(self._request("GET", f"/v1/jobs/{job_id}")[1])

    def results(self, job_id: str):
        return json.loads(self._request("GET", f"/v1/jobs/{job_id}/results")[1])

    def download(self, file_id: str, destination: Path) -> Path:
        destination.write_bytes(self._request("GET", f"/v1/files/{file_id}/content")[1])
        return destination
