import argparse
import json
import os
import struct
import sys
from zipfile import BadZipFile

from .service import dispatch, document_packet
from .exchange import EXCHANGE_ACTIONS, exchange
from .preprocess import PREPROCESS_ACTIONS, preprocess
from .errors import CadError

MAX_REQUEST_BYTES = 1024 * 1024
_BINARY_MAGIC = b"MPB1"


def main() -> None:
    parser = argparse.ArgumentParser(description="PartiCraft CAD workspace host")
    parser.add_argument("workspace", help="Path to an existing project directory")
    parser.add_argument(
        "--worker",
        "--result-worker",
        dest="worker",
        action="store_true",
        help="Keep process resident for line-delimited requests",
    )
    parser.add_argument("--read-worker", action="store_true", help="Read-only CAD workspace worker")
    options = parser.parse_args()
    if options.read_worker:
        _run_worker(options.workspace, read_only=True)
        return
    if options.worker:
        _run_worker(options.workspace)
        return
    try:
        payload = sys.stdin.buffer.read(MAX_REQUEST_BYTES + 1)
        if len(payload) > MAX_REQUEST_BYTES:
            raise ValueError("Request exceeded the size limit.")
        request = json.loads(payload.decode("utf-8"))
    except (ValueError, UnicodeError, RecursionError):
        response = {
            "ok": False,
            "error": {"code": "invalid_request", "message": "Expected one bounded UTF-8 JSON request."},
        }
    else:
        action = request.get("action") if isinstance(request, dict) else None
        if isinstance(action, str) and action in (
            EXCHANGE_ACTIONS | PREPROCESS_ACTIONS | {"get_result_frame", "get_result_octree_grid", "query_contact_forces"}
        ):
            # Native exchange reports progress to the process stdout. Keep the
            # protocol reply separate from diagnostics from the native library.
            with os.fdopen(os.dup(sys.stdout.fileno()), "wb") as protocol:
                os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
                if action == "get_discretization_layer":
                    response, bin_payload = discretization_layer_binary(options.workspace, request, parts=True)
                    _write_binary_packet(protocol, response, bin_payload)
                elif action == "get_result_octree_grid":
                    response, bin_payload = result_octree_grid_binary(options.workspace, request, parts=True)
                    _write_binary_packet(protocol, response, bin_payload)
                elif action == "get_result_frame" and request.get("binary") is True:
                    response, bin_payload = result_frame_binary(options.workspace, request, parts=True)
                    _write_binary_packet(protocol, response, bin_payload)
                elif action == "get_result_frame":
                    _write_reply(protocol, result_frame(options.workspace, request))
                elif action == "query_contact_forces":
                    _write_reply(protocol, contact_forces(options.workspace, request))
                else:
                    handler = exchange if action in EXCHANGE_ACTIONS else preprocess
                    _write_reply(protocol, handler(options.workspace, request))
            return
        response = dispatch(options.workspace, request)
    _write_reply(sys.stdout.buffer, response)


def _run_worker(workspace: str, *, read_only=False) -> None:
    with os.fdopen(os.dup(sys.stdout.fileno()), "wb") as protocol:
        os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
        while True:
            raw_line = sys.stdin.buffer.readline(MAX_REQUEST_BYTES + 2)
            if not raw_line:
                break
            if len(raw_line) > MAX_REQUEST_BYTES:
                _write_binary_packet(
                    protocol,
                    {"ok": False, "error": {"code": "invalid_request", "message": "Request exceeded the size limit."}},
                    b"",
                )
                continue
            line = raw_line.strip()
            if not line:
                continue
            try:
                request = json.loads(line.decode("utf-8"))
            except (ValueError, UnicodeError, RecursionError):
                _write_binary_packet(
                    protocol,
                    {"ok": False, "error": {"code": "invalid_request", "message": "Expected one bounded UTF-8 JSON request."}},
                    b"",
                )
                continue
            action = request.get("action") if isinstance(request, dict) else None
            if read_only and action not in ("workspace_state", "list_documents", "get_selection", "get_document"):
                _write_reply(protocol, {"ok": False, "error": {"code": "read_only", "message": "Read action required"}})
            elif action == "get_document" and request.get("binary_mesh") is True:
                response, payload = document_packet(workspace, request)
                _write_binary_packet(protocol, response, payload)
                del response, payload
            elif action == "get_result_frame" and request.get("binary") is True:
                response, payload = result_frame_binary(workspace, request, parts=True)
                _write_binary_packet(protocol, response, payload)
                del response, payload
            elif action == "get_result_octree_grid":
                response, payload = result_octree_grid_binary(workspace, request, parts=True)
                _write_binary_packet(protocol, response, payload)
                del response, payload
            elif action == "get_discretization_layer":
                response, payload = discretization_layer_binary(workspace, request, parts=True)
                _write_binary_packet(protocol, response, payload)
                del response, payload
            elif action == "get_result_frame":
                response = result_frame(workspace, request)
                _write_reply(protocol, response)
            elif action == "query_contact_forces":
                _write_reply(protocol, contact_forces(workspace, request))
            elif isinstance(action, str) and action in EXCHANGE_ACTIONS:
                _write_reply(protocol, exchange(workspace, request))
            elif isinstance(action, str) and action in PREPROCESS_ACTIONS:
                _write_reply(protocol, preprocess(workspace, request))
            else:
                _write_reply(protocol, dispatch(workspace, request))


def _write_reply(stream, response):
    output = json.dumps(response, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    stream.write(output.encode("utf-8") + b"\n")
    stream.flush()


def _write_binary_packet(stream, meta: dict, payload: bytes) -> None:
    meta_bytes = json.dumps(meta, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    parts = payload if isinstance(payload, list) else [payload]
    stream.write(_BINARY_MAGIC + struct.pack("<II", len(meta_bytes), sum(map(len, parts))))
    block = 1024 * 1024
    for part in (meta_bytes, *parts):
        view = memoryview(part)
        for start in range(0, len(view), block):
            stream.write(view[start:start + block])
    stream.flush()


def _frame_options(request):
    keys = ("phase_fields", "rigid_only_field", "max_packet_bytes", "include_grid", "job_id", "manifest_revision")
    return {key: request[key] for key in keys if key in request}


def _octree_grid_options(request):
    keys = ("frame_index", "step", "max_packet_bytes", "job_id", "manifest_revision")
    return {key: request[key] for key in keys if key in request}


def discretization_layer_binary(workspace, request, *, parts=False):
    from .preprocess import load_discretization_layer_binary

    try:
        result, payload = load_discretization_layer_binary(workspace, request, parts=parts)
        return {"ok": True, "result": {"discretization_layer": result}}, payload
    except CadError as error:
        err: dict = {"code": error.code, "message": str(error)}
        if error.details is not None:
            err["details"] = error.details
        return {"ok": False, "error": err}, b""
    except (OSError, RuntimeError, ValueError, TypeError, KeyError) as error:
        return {"ok": False, "error": {"code": "preprocessing_failed", "message": str(error)}}, b""


def result_octree_grid_binary(workspace, request, *, parts=False):
    from .result_preview import load_result_octree_grid_binary

    try:
        result, payload = load_result_octree_grid_binary(
            workspace, request.get("source_path"), parts=parts, **_octree_grid_options(request)
        )
        return {"ok": True, "result": {"octree_grid": result}}, payload
    except CadError as error:
        err: dict = {"code": error.code, "message": str(error)}
        if error.details is not None:
            err["details"] = error.details
        return {"ok": False, "error": err}, b""
    except (OSError, RuntimeError, ValueError, TypeError, BadZipFile, EOFError) as error:
        return {"ok": False, "error": {"code": "result_read_failed", "message": str(error)}}, b""


def result_frame(workspace, request):
    from .result_preview import load_result_frame

    try:
        result = load_result_frame(workspace, request.get("source_path"), **_frame_options(request))
        return {"ok": True, "result": {"result_frame": result}}
    except CadError as error:
        return {"ok": False, "error": {"code": error.code, "message": str(error)}}
    except (OSError, RuntimeError, ValueError, TypeError, BadZipFile, EOFError) as error:
        return {"ok": False, "error": {"code": "result_read_failed", "message": str(error)}}


def result_frame_binary(workspace, request, *, parts=False):
    from .result_preview import _frame_parts, load_result_frame_binary

    try:
        reader = _frame_parts if parts else load_result_frame_binary
        result, payload = reader(workspace, request.get("source_path"), **_frame_options(request))
        return {"ok": True, "result": {"result_frame": result}}, payload
    except CadError as error:
        return {"ok": False, "error": {"code": error.code, "message": str(error), "details": error.details}}, b""
    except (OSError, RuntimeError, ValueError, TypeError, BadZipFile, EOFError) as error:
        return {"ok": False, "error": {"code": "result_read_failed", "message": str(error)}}, b""


def contact_forces(workspace, request):
    from .contact_analysis import query_contact_forces

    try:
        result = query_contact_forces(workspace, request)
        return {"ok": True, "result": result}
    except CadError as error:
        return {"ok": False, "error": {"code": error.code, "message": str(error)}}
    except (OSError, RuntimeError, ValueError, TypeError) as error:
        return {"ok": False, "error": {"code": "contact_query_failed", "message": str(error)}}


if __name__ == "__main__":
    main()
