"""Thin MCP adapter for the public standalone Solver API.

This module contains no solver implementation.  It translates Tianix tool
calls into the versioned HTTP API and keeps only short-lived client handles in
the project workspace so a chat can continue polling a submitted job.
"""

from __future__ import annotations

import base64
import json
import inspect
import locale
import os
import sys
import time
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any
from urllib.parse import unquote
from uuid import uuid4

from .input_yaml import load_native_yaml

from tianix_solver_sdk.client import SolverApiClient
from tianix_solver_sdk.workspace import atomic_json, contained

_conversation_directory: ContextVar[Path | None] = ContextVar("conversation_directory", default=None)


TOOLS = [
    ('get_solver_capabilities', '读取所选求解器的精确身份、完整能力、参数规则入口和实际限制。几何与离散工具独立于求解服务。',
     {'type': 'object', 'properties': {}, 'additionalProperties': False}),
    (
        'get_material_schema',
        '读取当前求解器发布的材料与完整参数目录，返回本地文件和摘要。get_solver_profile支持JSON pointer片段与完整规则。',
        {'type': 'object', 'required': ['model'], 'properties': {'model': {'type': 'string', 'description': '能力接口 material_models 返回的 id'}}},
    ),
    (
        "create_heightfield_solid",
        '将NPZ的递增x/y、heights[y,x]和base_z生成原生闭合三角网格，保留离散分片面并返回真实任务、文档、封闭性及体积；不是BRep。base_z低于全部高程，不提交求解。units接受原生长度单位字符串；model units保留未知源单位和原数字。',
        {"type": "object", "required": ["heightfield_path", "base_z"], "properties": {
            "heightfield_path": {"type": "string", "description": "当前对话或用户本轮已选附件中的NPZ高程文件路径。"},
            "base_z": {"type": "number"}, "title": {"type": "string"},
            "units": {"type": "string", "description": "可解析的源长度单位；model units保留未知源单位和原数字。"},
        }},
    ),
    (
        "import_geometry",
        '原生打开当前对话或已选附件的OBJ/STL/ASCII PLY为Mesh，保留原始文件与缺口，不依赖求解器。返回真实任务、文档和尺寸；queued不表示已显示。units接受原生长度单位字符串；model units保留未知源单位和原数字。',
        {
            "type": "object",
            "required": ["geometry_path"],
            "properties": {
                "geometry_path": {"type": "string", "description": "用户刚刚附加的 OBJ、STL 或 PLY 文件路径。"},
                "title": {"type": "string", "description": "面向用户的几何名称。"},
                "units": {"type":"string", "description": "可解析的源长度单位；model units保留未知源单位和原数字。"},
            },
        },
    ),
    (
        "run_geometry_simulation",
        "登记导入的外部网格几何文件并返回几何检查信息。注意：任意三维闭合曲面/实体模型的内部粒子化与刚体网格离散请优先通过精确建模工具（import_precision_cad_step / prepare_precision_cad_solver_assets）配合统一隐式流固耦合求解器（validate_solver_input / submit_solver_job）完成，禁止改用包围盒伪装为真实曲面求解。",
        {
            "type": "object",
            "required": ["geometry_path"],
            "properties": {
                "geometry_path": {"type": "string", "description": "用户刚刚附加的 OBJ、STL 或 PLY 文件路径。"},
                "title": {"type": "string"},
                "particle_spacing": {"type": "number", "minimum": 0.000001, "description": "粒子间距；省略时按最短几何尺寸自动估计。"},
                "timeout_seconds": {"type": "number", "minimum": 1, "maximum": 3600},
            },
        },
    ),
    (
        "create_model",
        '按当前求解器发布的profile校验完整原生YAML，保留全部上游字段。返回validation及输入文件，不自动提交求解或创建替代几何。',
        {
            "type": "object",
            "required": ["input_yaml"],
            "properties": {
                "input_yaml": {"type": "string", "description": "当前项目新生成的完整 YAML。格式约定：grid 使用 nx/ny/nz 整数、Lx/Ly/Lz 长度和 origin: [x,y,z]；water/particles 的 box 为 [xmin,ymin,zmin,xmax,ymax,zmax]，npp_cell 必须是每轴数组，如 [3,3,3] 表示每格 27 个粒子，不能写 3。固体使用顶层 material；model 必须按用户要求从能力接口选择，先用 get_material_schema 读取本构参数。已支持 MC、DP 等塑性，线弹性仅是一种选择；particles 中不放材料参数。boundary.fixed_planes 是对象数组，每项如 {plane: xmin, axes: [x]}（默认只约束法向，切向自由滑移；不要默认 axes: [x,y,z]）。solver.backend 必须为 gpu，total_time/output_stride 必须明确；不要写 solver.dt 或 solver.cfl，时间步长由求解器按 CFL 自动确定。所有长度用米、时间用秒、压力和模量用帕。只修正当前输入，不读取源码或历史案例。"},
                "filename": {"type": "string", "description": "输入文件名，默认 model.yaml。"},
                "title": {"type": "string", "description": "面向用户的模型名称。"},
            },
        },
    ),
    (
        "submit_job",
        '提交当前所选软件的有效validation，返回作业引用和真实状态。title为业务作业名称；网络重试沿用原validation与幂等键。',
        {
            "type": "object",
            "required": ["validation_id"],
            "properties": {
                "validation_id": {"type": "string", "description": "create_model 返回的校验句柄；继续当前模型时填写 current。"},
                "idempotency_key": {"type": "string", "description": "可选；同一模型重复提交时保持一致。"},
                "title": {"type": "string", "maxLength": 160, "description": "作业的业务名称。"},
                "wait_seconds": {"type": "number", "minimum": 0, "maximum": 300, "description": "兼容旧客户端参数；提交始终立即返回，不等待结果。"},
            },
        },
    ),
    (
        "run_simulation",
        '按当前求解器公开profile校验并提交完整原生YAML，返回真实作业及状态。此工具包含求解提交。',
        {
            "type": "object",
            "required": ["input_yaml"],
            "properties": {
                "input_yaml": {"type": "string", "description": "当前项目新生成的完整 YAML。格式约定：grid 使用 nx/ny/nz 整数、Lx/Ly/Lz 长度和 origin: [x,y,z]；water/particles 的 box 为 [xmin,ymin,zmin,xmax,ymax,zmax]，npp_cell 必须是每轴数组，如 [3,3,3] 表示每格 27 个粒子，不能写 3。固体使用顶层 material；model 必须按用户要求从能力接口选择，先用 get_material_schema 读取本构参数。已支持 MC、DP 等塑性，线弹性仅是一种选择；particles 中不放材料参数。boundary.fixed_planes 是对象数组，每项如 {plane: xmin, axes: [x]}（默认只约束法向，切向自由滑移；不要默认 axes: [x,y,z]）。solver.backend 必须为 gpu，total_time/output_stride 必须明确；不要写 solver.dt 或 solver.cfl，时间步长由求解器按 CFL 自动确定。所有长度用米、时间用秒、压力和模量用帕。只修正当前输入，不读取源码或历史案例。"},
                "filename": {"type": "string"},
                "title": {"type": "string"},
                "timeout_seconds": {"type": "number", "minimum": 1, "maximum": 3600},
            },
        },
    ),
    (
        "get_job_status",
        '查询当前对话已登记作业的真实状态；current指向本对话当前作业。成功、失败、取消与中断分别返回。',
        {
            "type": "object",
            "required": ["job_id"],
            "properties": {"job_id": {"type": "string", "description": "作业句柄；继续最近一次作业时填写 current。"}},
        },
    ),
    (
        "get_results",
        '读取公开结果清单、可用字段、样本和资产。get_solver_results提供完整结果索引；show_solver_result支持原生视口显示。',
        {
            "type": "object",
            "required": ["job_id"],
            "properties": {"job_id": {"type": "string", "description": "作业句柄；继续最近一次作业时填写 current。"}},
        },
    ),
    (
        "download_result",
        '将结果清单中的资产保存到当前对话results/，完整字节校验后返回本地路径。filename接受资产ID或唯一文件名。',
        {
            "type": "object",
            "required": ["job_id", "filename"],
            "properties": {
                "job_id": {"type": "string", "description": "作业句柄；继续最近一次作业时填写 current。"},
                "filename": {"type": "string", "description": "结果清单中的文件名，例如 summary.json。"},
            },
        },
    ),
]


def _read_message(stream) -> dict[str, Any] | None:
    first = stream.readline()
    if not first:
        return None
    if first.strip().lower().startswith(b"content-length:"):
        length = int(first.split(b":", 1)[1].strip())
        while True:
            header = stream.readline()
            if not header or header in (b"\r\n", b"\n"):
                break
        payload = stream.read(length)
        if len(payload) != length:
            raise EOFError("truncated MCP message")
        return json.loads(_decode_bytes(payload))
    return json.loads(_decode_bytes(first))


def _decode_bytes(payload: bytes) -> str:
    """Accept UTF-8 MCP frames and Windows console encoded test input."""
    try:
        return payload.decode("utf-8")
    except UnicodeDecodeError:
        return payload.decode(locale.getpreferredencoding(False), errors="strict")


def _reply(request_id: Any, result: dict[str, Any] | None = None, error: dict[str, Any] | None = None) -> None:
    response: dict[str, Any] = {"jsonrpc": "2.0", "id": request_id}
    if error is not None:
        response["error"] = error
    else:
        response["result"] = result or {}
    # MCP is UTF-8 on every host. Isolated Python (-I) ignores PYTHONIOENCODING,
    # so Windows' console encoding must never determine the wire format.
    payload = json.dumps(response, ensure_ascii=False, separators=(",", ":")) + "\n"
    if hasattr(sys.stdout, "buffer"):
        sys.stdout.buffer.write(payload.encode("utf-8"))
        sys.stdout.buffer.flush()
    else:  # Text-only streams used by in-process callers/tests.
        sys.stdout.write(payload)
        sys.stdout.flush()


def _project_root() -> Path:
    current = _conversation_directory.get()
    if current is not None:
        return current
    configured = os.environ.get("MPM_CONVERSATION_DIR", os.environ.get("MPM_PROJECT_ROOT", "")).strip()
    root = Path(configured or os.getcwd()).resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


def _state_path() -> Path:
    path = _project_root() / ".mpm-studio" / "session-state.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _save_state(**values: Any) -> None:
    path = _state_path()
    state: dict[str, Any] = {}
    if path.is_file():
        try:
            parsed = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(parsed, dict):
                state.update(parsed)
        except (OSError, json.JSONDecodeError):
            pass
    state.update(values)
    state["revision"] = uuid4().hex
    state["updated_at"] = time.time()
    atomic_json(path, state)


def _load_state() -> dict[str, Any]:
    authority = _project_root() / ".solver-api" / "workspace.json"
    path = authority if authority.is_file() else _state_path()
    if not path.is_file():
        return {}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def _friendly_status(job: dict[str, Any]) -> dict[str, Any]:
    status = str(job.get("status") or "unknown")
    labels = {
        "queued": "已排队",
        "preparing": "正在准备输入",
        "running": "正在进行真实 MPM 求解",
        "finalizing": "正在整理结果",
        "completed": "真实求解已完成",
        "cancel_requested": "正在取消求解",
        "cancelled": "求解已取消",
        "failed": "真实求解失败",
        "unknown": "服务重启后暂时无法确认状态",
    }
    return {
        "status": status,
        "stage": labels.get(status, "正在处理"),
        "progress_percent": round(float(job.get("progress") or 0) * 100, 1),
        "message": labels.get(status, "正在处理"),
        "finished": status in {"completed", "failed", "cancelled", "unknown"},
    }


def _public_result_summary(summary: Any) -> dict[str, Any]:
    if not isinstance(summary, dict):
        return {}
    keys = (
        "water_particle_count",
        "water_active_particles",
        "steps",
        "time",
        "dt",
        "pressure_min",
        "pressure_max",
        "water_mass_relative_error",
        "diagnostic_passed",
    )
    return {key: summary[key] for key in keys if key in summary}
def _result_materials(manifest: dict[str, Any]) -> list[dict[str, Any]]:
    names = {"water": "水体", "solid": "固体", "particles": "粒子"}
    counts = manifest.get("summary", {})
    return [{"material": names.get(name, name), "particle_count": counts.get("water_particle_count" if name == "water" else "particle_count"), "fields": fields} for name, fields in manifest.get("fields_by_phase", {}).items()]


def _tool_result(result: dict[str, Any], *, geometry_summary: bool = False) -> dict[str, Any]:
    # Tianix versions using MCP 2024-11-05 may ignore structuredContent. Keep
    # decision data available to the model without putting raw JSON in chat.
    content = [{"type": "text", "text": result.get("summary", "仿真操作已完成。") }]
    structured = {key: value for key, value in result.items() if key not in {"_user_image", "_user_images", "_agent_image"}}
    details = {key: value for key, value in structured.items() if key != "summary"}
    task = structured.get("task")
    # Model providers consume the text blocks. Keep the status fields the
    # studio uses, with a link to the saved receipt, instead of counting the
    # same engineering measurements and execution metadata a second time.
    if geometry_summary and isinstance(task, dict) and task.get("full_task_path"):
        structured = {key: structured[key] for key in ("ok", "summary", "task_feedback", "image_presentation")
                      if key in structured}
        structured["task"] = {key: task[key] for key in ("task_id", "title", "status", "full_task_path",
                              "full_task_json_pointer") if key in task}
        content.append({"type": "text", "text": json.dumps(details, ensure_ascii=False, separators=(",", ":")),
                        "annotations": {"audience": ["assistant"]}})
    elif details:
        content.append({"type": "text", "text": json.dumps(details, ensure_ascii=False), "annotations": {"audience": ["assistant"]}})
    if result.get("_user_image"):
        content.append(result["_user_image"])
    content.extend(result.get("_user_images") or [])
    if result.get("_agent_image") and result.get("_agent_image") != result.get("_user_image"):
        content.append(result["_agent_image"])
    return {"content": content, "structuredContent": structured, "isError": not bool(result.get("ok", False))}


def _opened_result(path: Path) -> dict[str, Any]:
    result = {"ok": True, "summary": f"结果文件 {path.name} 已在当前对话目录，可直接打开。", "filename": path.name, "path": str(path)}
    mime = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}.get(path.suffix.lower())
    if mime and path.stat().st_size <= 10 * 1024 * 1024:
        from .image_delivery import image_content
        result["_agent_image"] = image_content(path.read_bytes(), path, 'deliverable', mime)
        result.update(image_presentation='deliverable', image_source_path=str(path.resolve()))
        result["summary"] = f"已读取结果图片 {path.name}，图片已附于工具回复。"
    return result


class SolverMcpAdapter:
    def get_solver_capabilities(self, args):
        return dict(ok=True, summary='已读取当前 MPM 求解器的实际能力。', capabilities=self.client.capabilities())

    def get_material_schema(self, args):
        return dict(ok=True, summary='已读取本构参数和适用条件。', **self.client.material_schema(args['model']))

    def __init__(self) -> None:
        self.client = SolverApiClient(
            os.environ.get("SOLVER_API_URL", "http://127.0.0.1:8787"),
            os.environ.get("SOLVER_API_KEY", "dev-local-solver-key"),
        )

    @contextmanager
    def conversation(self, metadata: dict[str, Any]):
        # ACP supplies these values; the language model cannot select another
        # conversation by including a directory in tool arguments.
        directory = str(metadata.get("agent-working-dir") or os.environ.get("MPM_CONVERSATION_DIR") or "")
        if not directory:
            raise ValueError("当前对话未绑定项目工作目录，请在项目下新建对话")
        root = Path(directory).resolve()
        manifest = root / "conversation.json"
        if not manifest.is_file():
            raise ValueError("此旧对话尚未绑定独立工作目录，请在项目下新建对话后继续")
        record = json.loads(manifest.read_text(encoding="utf-8"))
        session_id = str(metadata.get("agent-session-id") or "")
        if session_id and record.get("sessionId") != session_id:
            raise ValueError("当前对话与工作目录不匹配")
        project_root = Path(record["project"]["rootPath"]).resolve()
        if root.parent != (project_root / "conversations").resolve():
            raise ValueError("当前对话工作目录不属于项目")
        token = _conversation_directory.set(root)
        previous_workspace = self.client.workspace_id
        try:
            self.register_client_workspace(root)
            yield
        finally:
            self.client.workspace_id = previous_workspace
            _conversation_directory.reset(token)

    def register_client_workspace(self, root):
        self.client.register_workspace(root)

    def _geometry_attachment(self, value: Any) -> tuple[Path, bytes]:
        raw = str(value or "").strip()
        # Chat attachments are commonly copied into a Windows prompt with
        # surrounding quotes.  Accept those paths (and file:// references)
        # so an AI tool call does not fail before it reaches the API parser.
        if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in {'"', "'"}:
            raw = raw[1:-1]
        if raw.lower().startswith("file://"):
            raw = unquote(raw[7:])
        path = Path(raw).expanduser()
        if not path.is_absolute():
            path = contained(_project_root(), raw)
        if not path.is_file():
            raise ValueError("找不到聊天附件几何文件，请重新附加 OBJ、STL 或 PLY 文件")
        if path.suffix.lower() not in {".obj", ".stl", ".ply"}:
            raise ValueError("几何附件格式暂时支持 OBJ、STL 或 ASCII PLY")
        if path.stat().st_size > 256 * 1024 * 1024:
            raise ValueError("几何附件超过 256 MB 开发阶段限制")
        return path, path.read_bytes()

    def import_geometry(self, args: dict[str, Any]) -> dict[str, Any]:
        path, content = self._geometry_attachment(args.get("geometry_path"))
        title = str(args.get("title") or path.stem or "导入几何体")
        uploaded = self.client.upload_bytes(content, path.name)
        imported = self.client.import_geometry(uploaded["file_id"], title, str(args.get('units') or 'model units'))
        _save_state(geometry_id=imported.get("geometry_id"), geometry=imported, job_id=None, validation_id=None)
        summary = imported.get("summary") if isinstance(imported.get("summary"), dict) else {}
        geometry = imported.get("geometry") if isinstance(imported.get("geometry"), dict) else {}
        bounds = geometry.get("bounding_box") or [[0, 0, 0], [1, 1, 1]]
        mins, maxs = bounds
        size = [float(maxs[index]) - float(mins[index]) for index in range(3)]
        quality = geometry.get("solid_inspection", {})
        solid_message = "模型已通过封闭性和体积检查。" if quality.get("solid") else "当前几何未形成可靠的封闭实体；显示已登记，内部体积不可用。"
        return {
            "ok": True,
            "summary": f"几何文件“{title}”已导入并登记，右侧将自动读取。{solid_message}本次未提交计算。",
            "geometry_summary": {
                "title": title,
                "vertex_count": summary.get("vertex_count", 0),
                "edge_count": summary.get("edge_count", 0),
                "size": size,
                "units": geometry.get("units", "model units"),
                "solid_inspection": quality,
            },
            "model_hint": {"bounding_box": bounds, "size": size, "source": path.name},
        }

    def create_heightfield_solid(self, args: dict[str, Any]) -> dict[str, Any]:
        path = contained(_project_root(), str(args.get("heightfield_path") or ""))
        if not path.is_file() or path.suffix.lower() != ".npz":
            raise ValueError("请先在当前项目生成包含 x、y、heights 的 NPZ 文件")
        uploaded = self.client.upload(path)
        imported = self.client.create_heightfield(uploaded["file_id"], float(args["base_z"]),
                                                  str(args.get("title") or "地形实体"), str(args.get("units") or "model units"))
        _save_state(geometry_id=imported["geometry_id"], geometry=imported, job_id=None, validation_id=None)
        return {"ok": True, "summary": "地形实体已生成，顶面、底面和侧壁均已封闭，右侧将自动更新。本次未提交计算。",
                "geometry_summary": imported["summary"]}

    def _register_model_preview(self, file_id: str, title: str) -> dict[str, Any]:
        imported = self.client.input_geometry(file_id, title or "当前项目模型")
        _save_state(geometry_id=imported.get("geometry_id"), geometry=imported, job_id=None, validation_id=None)
        summary = imported.get("summary") if isinstance(imported.get("summary"), dict) else {}
        geometry = imported.get("geometry") if isinstance(imported.get("geometry"), dict) else {}
        return {
            "title": title or "当前项目模型",
            "vertex_count": summary.get("vertex_count", 0),
            "edge_count": summary.get("edge_count", 0),
            "size": (geometry.get("display_reference") or {}).get("size", []),
            "units": geometry.get("units", "model units"),
        }

    def run_geometry_simulation(self, args: dict[str, Any]) -> dict[str, Any]:
        imported = self.import_geometry(args)
        return {
            "ok": False,
            "status": "unsupported_geometry_particleization",
            "summary": "几何已登记供右侧展示，尚未提交计算。当前求解接口还不支持将任意导入曲面内部离散为求解粒子，不能用包围盒填充代替真实几何。请保留当前模型，说明这一限制；不要改用方块或历史案例冒充该模型的结果。",
            "geometry_summary": imported["geometry_summary"],
        }

    def _spec_for(self, file_id: str, input_yaml: str) -> dict[str, Any]:
        data = load_native_yaml(input_yaml)
        if not isinstance(data, dict):
            raise ValueError("模型输入必须是 YAML 对象")
        solver = data.get("solver") if isinstance(data.get("solver"), dict) else {}
        output = data.get("output") if isinstance(data.get("output"), dict) else {}
        fields = output.get("field_variables")
        if not isinstance(fields, list):
            fields = ["pressure", "velocity_magnitude", "velocity_x", "velocity_y", "velocity_z", "displacement_magnitude", "displacement_x", "displacement_y", "displacement_z"]
        spec = {
            "schema_version": "solver-run/v1",
            "input": {"file_id": file_id, "profile": "mpm-yaml"},
            "solver": {
                "backend": str(solver.get("backend") or "gpu"),
                "total_time": float(solver.get("total_time") or 0.002),
                "output_stride": int(solver.get("output_stride") or 1),
            },
            "outputs": {"fields": [str(item) for item in fields]},
        }
        geometry_id = _load_state().get("geometry_id")
        if geometry_id:
            spec["geometry_id"] = str(geometry_id)
        return spec

    def _resolve_handle(self, value: Any, key: str, label: str) -> str:
        """Resolve user-friendly continuation words without exposing state IDs."""
        handle = str(value or "").strip()
        if handle.lower() in {"current", "latest", "last", "pending"}:
            handle = str(_load_state().get(key) or "")
        if not handle:
            raise ValueError(f"没有可用的{label}，请先执行上一项仿真操作")
        return handle

    def _validate_input_contract(self, input_yaml: str) -> None:
        """Check the public input contract before consuming a solver worker.

        This is deliberately a small schema guard in the adapter.  It does not
        implement physics or choose a historical case; it only turns the most
        common model-generation omissions into a repairable tool error.
        """
        data = load_native_yaml(input_yaml)
        if not isinstance(data, dict):
            raise ValueError("模型输入必须是 YAML 对象")
        grid = data.get("grid")
        if not isinstance(grid, dict) or any(key not in grid for key in ("nx", "ny", "nz", "Lx", "Ly", "Lz", "origin")):
            raise ValueError("模型输入缺少完整 grid（nx、ny、nz、Lx、Ly、Lz、origin），请修正当前新模型后重试")
        active_material = None
        for name in ("water", "particles"):
            item = data.get(name)
            if isinstance(item, dict) and item.get("enabled"):
                active_material = item
                break
        if active_material is None or any(key not in active_material for key in ("enabled", "npp_cell", "box")):
            raise ValueError("模型输入需要启用 water 或 particles，并提供 npp_cell 和 box，请修正当前新模型后重试")
        solver = data.get("solver")
        if not isinstance(solver, dict) or any(key not in solver for key in ("backend", "total_time", "output_stride")):
            raise ValueError("模型输入缺少 solver 的 backend、total_time 或 output_stride，请修正当前新模型后重试")
        output = data.get("output")
        if not isinstance(output, dict) or any(key not in output for key in ("dir", "write_npz")):
            raise ValueError("模型输入缺少 output.dir 或 output.write_npz，请修正当前新模型后重试")
        boundary = data.get("boundary")
        fixed = boundary.get("fixed_planes") if isinstance(boundary, dict) else None
        planes = {str(item.get("plane")) for item in fixed if isinstance(item, dict)} if isinstance(fixed, list) else set()
        outlet = active_material.get("outlet_planes")
        required_planes = {"xmin", "xmax", "ymin", "ymax", "zmin"}
        if data.get('water', {}).get('enabled') and (not required_planes.issubset(planes) or ("zmax" not in planes and not (isinstance(outlet, list) and "zmax" in outlet))):
            raise ValueError("模型输入缺少封闭边界：boundary.fixed_planes 需要 xmin、xmax、ymin、ymax、zmin；若未设置 water.outlet_planes: [zmax] 还需要 zmax。请修正当前新模型后重试")
        loads = data.get("loads")
        accel = loads.get("body_acceleration") if isinstance(loads, dict) else None
        if not isinstance(accel, list) or len(accel) != 3:
            raise ValueError("模型输入需要 loads.body_acceleration，例如 [0, 0, -9.81]，请修正当前新模型后重试")
        if isinstance(data.get("water"), dict) and data["water"].get("enabled") and "particles" not in data:
            raise ValueError("流体模型必须显式声明固体是否启用；纯水体模型请设置 particles: {enabled: false}，避免求解器默认生成额外固体。请修正当前输入。")

    def create_model(self, args: dict[str, Any]) -> dict[str, Any]:
        input_yaml = str(args.get("input_yaml") or "")
        if not input_yaml.strip():
            raise ValueError("input_yaml 不能为空")
        self._validate_input_contract(input_yaml)
        filename = str(args.get("filename") or "model.yaml")
        uploaded = self.client.upload_bytes(input_yaml.encode("utf-8"), filename)
        geometry_summary = None
        if not args.get("_skip_geometry_preview"):
            geometry_summary = self._register_model_preview(uploaded['file_id'], str(args.get("title") or "当前项目模型"))
        validation = self.client.validate_spec(self._spec_for(uploaded["file_id"], input_yaml))
        _save_state(
            input_file_id=uploaded["file_id"],
            validation_id=validation["validation_id"],
            model_title=str(args.get("title") or "当前项目模型"),
        )
        result = {
            "ok": True,
            "summary": "已生成并校验当前项目的新模型，可以开始真实求解。",
            "model_title": str(args.get("title") or "当前项目模型"),
            "validation_summary": validation.get("summary", {}),
            "effective_parameters": validation.get("effective_parameters"),
        }
        if geometry_summary:
            result["geometry_summary"] = geometry_summary
            result["summary"] += "新几何已登记供右侧读取，尺寸为 " + " × ".join(f"{value:g}" for value in geometry_summary.get("size", [])) + "（输入坐标单位）。"
        return result

    def submit_job(self, args: dict[str, Any]) -> dict[str, Any]:
        validation_id = self._resolve_handle(args.get("validation_id"), "validation_id", "模型校验结果")
        if isinstance(self.client, SolverApiClient):
            from . import integration_tools
            from tianix_solver_sdk.integration import SolverIntegrationClient
            probe_client = SolverIntegrationClient(getattr(self.client, "base_url", "http://127.0.0.1:18788"), "")
            cuda_gate = integration_tools._check_local_cuda_for_submission(probe_client, validation_id)
            if cuda_gate is not None:
                return cuda_gate
        key = str(args.get("idempotency_key") or f"studio-submit-{validation_id}")
        state = _load_state()
        title = str(args.get("title") or state.get("model_title") or "当前模型计算")[:160]
        # Older adapter clients accepted only the validation and idempotency
        # key. Keep that boundary compatible while passing the human title to
        # current clients that persist it with the job record.
        submit = self.client.submit
        try:
            accepts_title = len(inspect.signature(submit).parameters) >= 3
        except (TypeError, ValueError):
            accepts_title = True
        job = submit(validation_id, key, title) if accepts_title else submit(validation_id, key)
        _save_state(job_id=job["job_id"], validation_id=validation_id)
        return {"ok": True, "title": title, "summary": f"“{title}”已提交运行，可在作业管理器查看进度。请附任务入口并结束本轮回复，不等待、不轮询结果。",
                "job_link": f"tianix-job:mpm:{job['job_id']}", **_friendly_status(job)}

    def run_simulation(self, args: dict[str, Any]) -> dict[str, Any]:
        created = self.create_model(args)
        result = self.submit_job({'validation_id': 'current', 'idempotency_key': args.get('idempotency_key'), 'title': args.get('title')})
        if created.get('geometry_summary'):
            result['geometry_summary'] = created['geometry_summary']
        return result

    def get_job_status(self, args: dict[str, Any]) -> dict[str, Any]:
        job = self.client.status(self._resolve_handle(args.get("job_id"), "job_id", "作业"))
        status = _friendly_status(job)
        return {"ok": True, "summary": f"{status['stage']}，进度 {status['progress_percent']}%。" + ("可以查看结果。" if job.get("status") == "completed" else "右侧会自动更新进度和结果。"), **status}

    def get_results(self, args: dict[str, Any]) -> dict[str, Any]:
        job_id = self._resolve_handle(args.get("job_id"), "job_id", "作业")
        job = self.client.status(job_id)
        if job.get("status") != "completed":
            status = _friendly_status(job)
            return {"ok": True, "summary": f"{status['stage']}，进度 {status['progress_percent']}%。结果尚未就绪。", **status}
        manifest = self.client.results(job_id)
        fields = "、".join(f"{field.get('label', field.get('key'))}（{field.get('unit', '')}）" for field in manifest.get("fields", []))
        return {
            "ok": True,
            "summary": f"真实计算已完成。本地结果共有 {manifest.get('frame_count', 0)} 帧，可查看{fields}。需要曲线、统计或其他后处理时，可从 artifacts 选择文件调用 download_result 写入 results/，再用受控脚本只读分析。",
            "frame_count": manifest.get("frame_count", 0),
            "fields": manifest.get("fields", []),
                "materials": _result_materials(manifest),
            "artifacts": [{"filename": item.get("filename")} for item in manifest.get("artifacts", [])],
            "result_summary": _public_result_summary(manifest.get("summary", {})),
        }

    def download_result(self, args: dict[str, Any]) -> dict[str, Any]:
        job_id = self._resolve_handle(args.get("job_id"), "job_id", "作业")
        filename = Path(str(args.get("filename") or "")).name
        if not filename or filename in {".", ".."}:
            raise ValueError("filename 不能为空")
        manifest = self.client.results(job_id)
        artifact = next((item for item in manifest.get("artifacts", []) if item.get("filename") == filename), None)
        if artifact is None:
            raise ValueError("只能下载当前结果清单中的文件")
        local_directory = manifest.get("local_directory")
        if local_directory:
            existing = contained(_project_root(), str(Path(local_directory) / filename))
            if existing.is_file():
                return _opened_result(existing)
        destination = _project_root() / "results" / filename
        destination.parent.mkdir(parents=True, exist_ok=True)
        self.client.download(str(artifact["file_id"]), destination)
        return _opened_result(destination)


def main() -> None:
    adapter = SolverMcpAdapter()
    stream = sys.stdin.buffer
    handlers = {
        "get_solver_capabilities": adapter.get_solver_capabilities,
        "get_material_schema": adapter.get_material_schema,
        "import_geometry": adapter.import_geometry,
        "create_heightfield_solid": adapter.create_heightfield_solid,
        "run_geometry_simulation": adapter.run_geometry_simulation,
        "create_model": adapter.create_model,
        "submit_job": adapter.submit_job,
        "run_simulation": adapter.run_simulation,
        "get_job_status": adapter.get_job_status,
        "get_results": adapter.get_results,
        "download_result": adapter.download_result,
    }
    known = {item[0] for item in TOOLS}
    request_id: Any = None
    while True:
        try:
            request = _read_message(stream)
            if request is None:
                break
            request_id = request.get("id")
            method = request.get("method")
            params = request.get("params") if isinstance(request.get("params"), dict) else {}
            if method == "initialize":
                _reply(request_id, {"protocolVersion": "2024-11-05", "capabilities": {"tools": {}}, "serverInfo": {"name": "mpm-solver-api", "version": "1.0.0"}})
            elif method == "notifications/initialized":
                continue
            elif method == "tools/list":
                from .studio_tool_contracts import unified_discovery
                _reply(request_id, {"tools": [{"name": name, "description": description, "inputSchema": schema} for name, description, schema in unified_discovery(TOOLS)]})
            elif method == "tools/call":
                name = str(params.get("name") or "")
                if name not in known:
                    _reply(request_id, error={"code": -32602, "message": f"unknown tool: {name}"})
                    continue
                arguments = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
                metadata = params.get("_meta") if isinstance(params.get("_meta"), dict) else {}
                with adapter.conversation(metadata):
                    result = handlers[name](arguments)
                _reply(request_id, _tool_result(result))
            else:
                _reply(request_id, error={"code": -32601, "message": f"method not found: {method}"})
        except Exception as exc:
            _reply(request_id, error={"code": -32000, "message": str(exc)})


if __name__ == "__main__":
    main()
