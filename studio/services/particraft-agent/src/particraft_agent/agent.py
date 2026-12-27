"""PartiCraft implementation of the ACP v1 text and tool-call flow."""

import asyncio
import inspect
import math
import secrets
import weakref
import json
import os
from collections import Counter, defaultdict, deque
from collections.abc import Callable
from contextlib import suppress
from copy import deepcopy
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import Enum, auto
from pathlib import Path
import re
import sqlite3
import sys
import time
from uuid import uuid4

from .media import compress_image_b64, extract_tool_images
from .model import Model, ModelError
from .model_protocol import (
    ensure_loopback_no_proxy,
    merge_usage,
    normalize_loopback_url,
    parse_tool_arguments,
)
from .store import SessionStore, StoreConflict, timestamp
from .telemetry import (
    active_attempts,
    classify_trigger_reason,
    estimate_input_tokens,
    detect_await_resume_prompt,
    measure_request_segments,
)
from .thinking_summary import ThinkingSummarizer
from .tool_receipt import bounded_tool_json, compact_cad, warning_indices
from itertools import count
from .context_compiler import TurnContext, compile_context, definitions, flatten_tool_history_for_no_tools
from .skills import SkillLoader
from .state_ledger import (
    clear_evidence_cache,
    EvidenceCache,
    evidence_page,
    HistoryReader,
    project,
    receipt as history_receipt,
    sanitize,
)
from .title_summarizer import heuristic_session_title, needs_llm_title_summary
from .tools import Tool, ToolError, ToolServer


RESPONSE_STYLE_GUARDRAILS = (
    "【文风纪律】严禁输出任何装饰性 Emoji 或图形状态图标；克制使用 Markdown 表格（仅用于具体数值/工况对比），"
    "禁用功能菜单大表，采用资深计算力学工程师结论先行、克制准确的纯文本书面表达。"
)

SOLVER_CAPABILITY_AND_BOUNDARY_MAP = (
    "【求解器能力全景与精确边界（mpm.unified.implicit 统一隐式 GPU MPM）】\n"
    "1. 支持 mpm、fluid、Biot u-p 耦合（porosity, permeability_m2, biot_alpha，透水骨架用干骨架表观密度）、"
    "coupling.impermeable 防渗、多体接触。全隐式积分，准静态按位移增量选 max_dt_s。\n"
    "2. 固相 linear_elastic、neo_hookean、j2、mohr_coulomb、drucker_prager、modified_cam_clay、saniclay_rh、custom；"
    "液相 newtonian、custom。SI 字段 E_pa, nu, density_kg_m3, phi_deg, psi_deg, cohesion_pa。\n"
    "3. octree 全邻域 2:1 平衡，uniform/orthogonal 对应 max_level:0。grid.refinement 支持 bounds_m、cylinder、sphere、elevation_band。"
    "grid.adapt 显式判据含 contact_zones(bands,near_media_only)、rigid_tip、buffer_cells、every_steps、"
    "solid_particles（min_plastic_strain 跟踪塑性区，min_speed_m_s 跟踪运动区）、liquid_surface(steep_level)、wall_layers。"
    "contact_zones 的 bands 按 level 和 distance_m 定义，media_clearance_m 指介质净空。"
    "速度滞回由 speed_m_s 与 release_speed_m_s 表示；液面追踪可用 bounds_m 或 xy_bounds_m 限域。"
    "split_particles 配合 grid.particle_refinement 或 mpm.split。\n"
    "4. 刚体 fixed、constant_velocity、translation_path、pose_table、dynamic、controller。"
    "dynamic 中 free_translation_axes 和 free_rotation_axes 分别指定自由平动、转动轴，约束轴初速度必须为 0。\n"
    "constant_velocity 支持含时公式，angular_velocity_rad_s 与 rotation_center_m 表示绕指定中心的旋转。"
    "5. boundary.walls、planes、boundary.inlets[]、boundary.outlets[] 支持边界与域内端口（disk/rect/box/cylinder/sphere/polygon_prism），"
    "可用 velocity_m_s、flow_rate_m3_s、pressure_zero、pressure_specified。另有 seepage_faces、wave_zones、viscous_absorbing。\n"
    "6. UDF 支持表达式与 particraft_udf_sdk、unified_mpm_sdk 插件（ConstitutivePlugin、RheologyPlugin、CouplingLawPlugin、RigidControllerPlugin）。\n"
    "插件可用 ctx.xp 与 UDFCutbackError，校验包含 9-DOF 切线和客观性检查。"
    "7. max_level>=1 需要显式加密判据，裸 adapt:true 或自动模式触发 OCTREE_AUTO_AMR_DISABLED/OCTREE_REFINEMENT_REQUIRED。"
    "不支持接触压力梯度自动加密。mpm.split 不模拟断裂能 G_c 控制的裂纹扩展与碎块分离。等温力学无热传导、相变或化学反应，periodic 仅限零层均匀纯液体箱。"
)

ENGINEERING_MODELING_GUARDRAILS = (
    SOLVER_CAPABILITY_AND_BOUNDARY_MAP + "\n"
    "已有输入用 import_solver_case(case_path=...,validate=True)。分步开挖可配 loads.geostatic 与 stages[].reset_displacement。"
    "新建省略 rebalance_mean_velocity_tolerance 采用无量纲判据，显式值按 m/s 保留。\n"
    "CAD 用 compose_solver_case 获取 validation_id。近细远疏可用 grid_mode=orthogonal、spacing_mm、contact_grading.estimate_only=true，padding_mm 覆盖扫掠范围。"
    "unsampled_solid_count 和 boundary_only_solid_count 分别计未采样和仅边界归属，两者之和为 no_strict_interior_solid_count，均在刚体剔除前统计。\n"
    "per_part_particle_counts 是各部件实采数，characteristic_thickness_mm 为 2V/A。THIN_PART_UNDER_RESOLVED 是采样分辨率提示。"
    "按授权提交，重试核对幂等键，WORKER_CRASHED 核对退出原因。follow_up 或 get_solver_job 可跟踪进度。"
    "动图用 particraft_plot.save_gif(frame_times=...,speed=...) 或 export_result_video。\n"
    "CUDA_RUNTIME_MISSING/cuda_runtime_missing 表示缺共享 CUDA，严禁未经用户明确同意调 configure_compute_environment(action=\"setup_cuda\")，装完无需重启。\n"
    "validate=false 的草案可用 preview_request 调 show_solver_input_preview，不能提交。仅 input_preview.ok=true 表示预览已生成；"
    "校验失败、discretization_preview.generated=false 或 CAD 更新后未重建时，严禁谎称只是默认隐藏。\n"
    + RESPONSE_STYLE_GUARDRAILS
)


def _compact_builtin_modeling_policy(text: str) -> str:
    """Distill the 13.5 KB builtin Studio modeling policy without mutating session.system_prompts."""
    if "【联网检索与资料准备】" not in text or len(text) < 2500:
        return text
    _, rewind, reminder = text.partition("\n【历史消息编辑回退核查】")
    has_solver = "【离散化与流固耦合仿真提交】" in text
    solver_block = (
        "默认隐藏网格与粒子，未要求查看禁调show_discretization/show_solver_input_preview；"
        "input_preview.ok=true才算生成，discretization_preview.generated=false禁谎称默认隐藏。mpm用write_vtu:false，结果用show_solver_result。\n"
        if has_solver
        else ""
    )
    return (
        "PartiCraft建模助手，沿用用户语言。\n"
        "web_search检索，求解器能力/配置查get_solver_profile/load_skill。\n"
        "run_project_python(填title)：\n"
        "绘图用particraft_plot(pp)/matplotlib/numpy/scipy/PIL，存300DPI PNG至reports/并调inspect_project_image(presentation=\"deliverable\")。\n"
        "复杂装配(mm，particraft_cad.sdk Scene/box/cylinder/cone/sphere/extrude_polygon/spline_wire/loft_sections(...,ruled=False,smooth_profile=True)/revolve_polygon/helical_blade/fillet/chamfer/fuse/cut)两次scene.publish(次轮resume=True，重复件零拷贝≤1000)；单件用精确CAD；改面先读get_precision_cad_selection。\n"
        + solver_block
        + "1~3句总结尺寸/结构/结果。"
        + rewind + reminder
    )


def build_system_instructions(session: "Session", mode: str = "auto") -> list[dict]:
    instructions = [
        {
            "role": "system",
            "content": _compact_builtin_modeling_policy(text) if key == "particraft-modeling-policy" else text,
        }
        for key, text in session.system_prompts.items()
        if isinstance(text, str) and text.strip()
    ]
    if mode != "chat":
        if instructions:
            if ENGINEERING_MODELING_GUARDRAILS not in instructions[-1]["content"]:
                instructions[-1]["content"] = (
                    instructions[-1]["content"].rstrip() + "\n\n" + ENGINEERING_MODELING_GUARDRAILS
                )
        elif session.studio_server is not None or session.metadata.get("enableEngineeringGuardrails"):
            instructions.append({"role": "system", "content": ENGINEERING_MODELING_GUARDRAILS})
    if mode == "chat":
        instructions.append({
            "role": "system",
            "content": (
                "当前会话处于「仅聊天 (Chat Only)」模式，工具与扩展已禁用；请直接用文字进行解答与讨论，不要尝试调用工具。\n"
                + RESPONSE_STYLE_GUARDRAILS
            ),
        })
    return instructions


UNCONFIRMED_TOOL_OUTCOME = {
    "outcome": "unknown",
    "message": "The agent did not record a result for this operation. Check the project state before retrying.",
}


class _Effect(Enum):
    NOT_DISPATCHED = auto()
    READ = auto()
    VALIDATION = auto()
    MAY_WRITE = auto()


# Host contracts, keyed by the original operation on the trusted Studio server.
# Approval heuristics and names advertised by extensions are not evidence of purity.
_SUBMIT_TOOLS = frozenset({"submit_solver_job", "submit_job", "run_simulation"})


def _unknown_outcome(name, outcome):
    for item in (outcome, outcome.get("structuredContent")):
        if not isinstance(item, dict):
            continue
        if item.get("outcome") == "unknown":
            return True
        if name in _SUBMIT_TOOLS and any(item.get(k) == "unknown" for k in ("submissionState", "submission_state", "status")):
            return True
    return False


_STUDIO_EFFECTS = {
    "evaluate_numeric_expressions": _Effect.READ,
    "read_project_python_log": _Effect.READ,
    "inspect_project_image": _Effect.READ,
    "get_environment_capabilities": _Effect.READ,
    # Updates derived validation state (including on rejection), but does not
    # edit input assets. A different validation can replace the current one.
    "validate_solver_input": _Effect.VALIDATION,
}


@dataclass(eq=False)
class _ToolReceipt:
    # Identity represents one dispatch, even if two calls returned identical data.
    function: dict
    content: str
    images: list[dict] | None
    failure: tuple | None
    confirmed: bool
    effect: _Effect
    continuation_superseded: bool = False
    studio_compose: bool = False

    @property
    def snapshot(self) -> bool:
        return self.confirmed and self.effect in (_Effect.READ, _Effect.VALIDATION)

    def replay_into(self, response: dict) -> None:
        response["content"] = self.content
        if self.images:
            response["_images"] = self.images


def _call_key(function: dict) -> tuple[str, str] | None:
    arguments = parse_tool_arguments(function.get("arguments"))
    if arguments is None:
        return None
    # Keep public tool namespaces, JSON types and array order significant.
    return function["name"].strip(), json.dumps(arguments, sort_keys=True, separators=(",", ":"))


class _RecoveryWindow:
    """One complete replan. Only dispatches before the cutoff can supply receipts."""

    def __init__(self, calls: list[dict], receipts: dict[str, _ToolReceipt]):
        reserved = {receipts[c["id"]] for c in calls if c["id"] in receipts}
        needed = Counter(_call_key(c["function"]) for c in calls if c["id"] not in receipts)
        self.snapshots = defaultdict(set)
        self.available = defaultdict(deque)
        # First insertion is the real dispatch. An alias never moves its barrier.
        for receipt in dict.fromkeys(receipts.values()):
            self.after_dispatch(receipt)
            if receipt in reserved or receipt.effect is _Effect.NOT_DISPATCHED:
                continue
            key = _call_key(receipt.function)
            if key is None or not needed[key]:
                continue
            if receipt.effect is _Effect.READ and receipt.confirmed and receipt.failure:
                continue  # Only a proven read failure is safe to retry automatically.
            if receipt.snapshot:
                self.snapshots[key].add(receipt)
            queue = self.available[key]
            queue.append(receipt)
            # A shorter replan resumes the most recent occurrences, in dispatch order.
            if len(queue) > needed[key]:
                queue.popleft()

    def after_dispatch(self, receipt: _ToolReceipt) -> None:
        # There is no complete asset dependency graph. Invalidate project-wide,
        # including when a fresh call runs earlier in the recovery batch.
        if receipt.effect is _Effect.MAY_WRITE or not receipt.confirmed:
            self.snapshots.clear()
        elif receipt.effect is _Effect.VALIDATION:
            key = _call_key(receipt.function)
            same = self.snapshots.get(key)
            self.snapshots.clear()
            if same and not receipt.failure:
                self.snapshots[key] = same
        elif receipt.effect is _Effect.READ and receipt.failure:
            self.snapshots.pop(_call_key(receipt.function), None)

    def take(self, function: dict) -> _ToolReceipt | None:
        key = _call_key(function)
        queue = self.available.get(key)
        while queue:
            receipt = queue.popleft()
            if not receipt.snapshot or receipt in self.snapshots[key]:
                return receipt
        return None


class RpcError(Exception):
    def __init__(self, code: int, message: str, *, data: dict | None = None):
        super().__init__(message)
        self.code = code
        self.data = data


@dataclass
class Session:
    id: str
    cwd: str = ""
    title: str = ""
    version: int = 0
    created_at: str = field(default_factory=timestamp)
    updated_at: str = field(default_factory=timestamp)
    metadata: dict = field(default_factory=dict)
    servers: list[ToolServer] = field(default_factory=list)
    tools: dict[str, Tool] = field(default_factory=dict)
    messages: list[dict] = field(default_factory=list)
    history: list[dict] = field(default_factory=list)
    system_prompts: dict[str, str] = field(default_factory=dict)
    provider_replay: dict[int, object] = field(default_factory=dict, repr=False)
    provider_scope: tuple[str, ...] | None = field(default=None, repr=False)
    keep_deepseek_replay: bool = field(default=False, repr=False)
    active_prompt: asyncio.Task | None = None
    cancel_requested: bool = False
    title_task: asyncio.Task | None = None
    studio_server: ToolServer | None = None
    always_allowed_tools: set[str] = field(default_factory=set, repr=False)
    always_denied_tools: set[str] = field(default_factory=set, repr=False)

    def __post_init__(self) -> None:
        if isinstance(self.system_prompts, dict):
            self.system_prompts = {
                k: v
                for k, v in self.system_prompts.items()
                if isinstance(k, str) and k and isinstance(v, str) and v
            }
        else:
            self.system_prompts = {}

    async def disconnect(self, server: ToolServer):
        if self.studio_server is server:
            self.studio_server = None
        self.tools = {name: tool for name, tool in self.tools.items() if tool.server is not server}
        if server in self.servers:
            self.servers.remove(server)
            await server.close()

    async def close(self):
        if self.active_prompt and not self.active_prompt.done():
            if not self.active_prompt.cancelling():
                self.active_prompt.cancel()
            await asyncio.gather(self.active_prompt, return_exceptions=True)
        if self.title_task and not self.title_task.done():
            if not self.title_task.cancelling():
                self.title_task.cancel()
            await asyncio.gather(self.title_task, return_exceptions=True)
        await asyncio.gather(*(self.disconnect(server) for server in self.servers.copy()))


MAX_IDLE_SESSIONS = 8
MAX_HISTORY_RAW_OUTPUT_BYTES = 32 * 1024
_HOST_SRC_REL_PATHS = (
    "packages/solver-mcp/src",
    "packages/solver-sdk/src",
    "packages/preprocessing/src",
    "packages/cad-runtime/src",
    "packages/usage-ledger/src",
    "packages/plotting/src",
    "services/particraft-agent/src",
    "products/solver/api/src",
    "contracts/solver_public",
)
_DELIVERABLE_IMAGE_TOOLS = frozenset({"plot_result_curve"})


def _worktree_host_src_paths() -> list[str]:
    here = Path(__file__).resolve()
    if len(here.parents) < 5:
        return []
    studio_root = here.parents[4]
    if not (studio_root / "packages/solver-mcp/src/tianix_solver_mcp").is_dir():
        return []
    paths: list[str] = []
    for rel in _HOST_SRC_REL_PATHS:
        candidate = studio_root / rel
        if candidate.is_dir():
            paths.append(str(candidate))
    return paths


def _resolve_artifact_class(title: str, outcome: object, ui_images: list[dict], succeeded: bool) -> str:
    public = outcome.get("structuredContent", outcome) if isinstance(outcome, dict) else None
    if isinstance(public, dict):
        explicit = public.get("artifact_class") or public.get("image_presentation")
        if explicit in ("deliverable", "diagnostic"):
            return str(explicit)
    for img in ui_images or ():
        if not isinstance(img, dict):
            continue
        meta = img.get("_meta")
        if isinstance(meta, dict) and meta.get("particraft/presentation") == "deliverable":
            return "deliverable"
        annotations = img.get("annotations")
        if isinstance(annotations, dict):
            audience = annotations.get("audience")
            if isinstance(audience, list) and "user" in audience:
                return "deliverable"
    if succeeded and title in _DELIVERABLE_IMAGE_TOOLS:
        return "deliverable"
    return "diagnostic"


def _fmt_token_count(count: int | float) -> str:
    """Format token counts compactly (e.g. 300_000 -> '300K', 1_500_000 -> '1.5M', 3_000_000 -> '3M')."""
    val = max(0, int(count))
    if val >= 1_000_000:
        digits = 2 if (val % 100_000 != 0 and val % 10_000 == 0) else 1
        formatted = f"{val / 1_000_000:.{digits}f}".rstrip("0").rstrip(".")
        return f"{formatted}M"
    if val >= 1_000:
        if round(val / 1_000, 1) >= 1_000:
            return "1M"
        digits = 2 if (val % 100 != 0 and val % 10 == 0 and val < 10_000) else 1
        formatted = f"{val / 1_000:.{digits}f}".rstrip("0").rstrip(".")
        return f"{formatted}K"
    return str(val)


@dataclass
class _RunUsage:
    # Scoped to one session/user action/run. Never serialize physical request IDs.
    seen: set[tuple[str, str]] = field(default_factory=set)
    reported: dict[str, int] | None = None
    estimated_input: int | None = None

    def breakdown(self):
        result = dict(self.reported or {})
        if "inputTokens" in result:
            result["uncachedInputTokens"] = max(0, result["inputTokens"] - result.get("cacheReadTokens", 0))
        if self.estimated_input is not None:
            result["estimatedInputTokens"] = self.estimated_input
        return result


class Agent:
    def __init__(self, model: Model | None, write: Callable[[dict], None],
                 store: SessionStore | None = None, studio_mcp: bool = False, extensions=None,
                 *, max_idle_sessions: int = MAX_IDLE_SESSIONS,
                 token_budget_confirm_handler: Callable[..., object] | None = None):
        self.model = model
        self.write = write
        self.store = store
        self.studio_mcp = studio_mcp
        self.extensions = extensions
        self.max_idle_sessions = max(1, int(max_idle_sessions))
        self._token_budget_confirm_handler = token_budget_confirm_handler
        self._interactive_rpc: bool | None = None
        self.initialized = False
        self._read_epoch = 0
        self._read_binding = None
        self._read_lock = asyncio.Lock()
        self.sessions: dict[str, Session] = {}
        self.requests: dict[int | str, asyncio.Task] = {}
        self.client_requests: dict[str, asyncio.Future] = {}

    def _clear_read_binding(self) -> None:
        binding = self._read_binding
        if binding is not None:
            self._read_binding = None
            clear_evidence_cache(binding[3], dispose=True)

    def _touch_session(self, session_id: str) -> None:
        session = self.sessions.get(session_id)
        if session is not None:
            self.sessions[session_id] = self.sessions.pop(session_id)

    async def _evict_idle_sessions(self, *, protect: set[str] | None = None) -> list[str]:
        protected = protect or set()
        idle_ids = [
            sid for sid, sess in self.sessions.items()
            if sess.active_prompt is None or sess.active_prompt.done()
        ]
        evicted: list[str] = []
        excess = len(idle_ids) - self.max_idle_sessions
        if excess <= 0:
            return evicted
        for sid in idle_ids:
            if excess <= 0:
                break
            if sid in protected:
                continue
            if self._read_binding and self._read_binding[1] == sid:
                self._clear_read_binding()
            sess = self.sessions.pop(sid, None)
            if sess is not None:
                evicted.append(sid)
                excess -= 1
                with suppress(Exception):
                    await sess.close()
        return evicted

    @staticmethod
    def _bound_raw_output(value: object, max_bytes: int = MAX_HISTORY_RAW_OUTPUT_BYTES) -> object:
        """Bound tool rawOutput persisted in session.history/IPC to <= max_bytes UTF-8 JSON."""
        try:
            encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        except (TypeError, ValueError):
            encoded = json.dumps(str(value), ensure_ascii=False).encode("utf-8")
        orig_bytes = len(encoded)
        if orig_bytes <= max_bytes:
            return value

        def _shrink(node: object, *, max_str: int, max_list: int, depth: int, key=None) -> tuple[object, bool]:
            if isinstance(node, str):
                if len(node) > max_str:
                    omitted = len(node) - max_str
                    return f"{node[:max_str]}...[truncated {omitted} chars]", True
                return node, False
            if isinstance(node, list):
                changed = False
                kept = []
                positions = warning_indices(node, max_list) if key == "warnings" else range(min(len(node), max_list))
                for index in positions:
                    item = node[index]
                    s_item, item_changed = _shrink(item, max_str=max_str, max_list=max_list, depth=depth + 1)
                    kept.append(s_item)
                    if item_changed:
                        changed = True
                if len(node) > max_list:
                    kept.append({"truncated": True, "omittedItems": len(node) - max_list})
                    changed = True
                return kept, changed
            if isinstance(node, dict):
                if depth >= 6:
                    return {"truncated": True, "omittedKeys": len(node)}, True
                out: dict[str, object] = {}
                changed = False
                for k, v in node.items():
                    s_val, v_changed = _shrink(v, max_str=max_str, max_list=max_list, depth=depth + 1, key=k)
                    out[str(k)] = s_val
                    if v_changed:
                        changed = True
                return out, changed
            return node, False

        # Protect v1 receipt envelope metadata and refs[].handle from truncation or stripping.
        is_receipt_envelope = (
            isinstance(value, dict)
            and value.get("schema_version") == 1
            and isinstance(value.get("refs"), list)
        )
        if is_receipt_envelope:
            protected: dict[str, object] = {
                "schema_version": 1,
                "refs": value["refs"],
                "truncated": True,
                "originalBytes": orig_bytes,
            }
            for meta_key in ("tool_name", "status", "artifact_class"):
                if meta_key in value and isinstance(value[meta_key], str):
                    protected[meta_key] = value[meta_key]
            ui_view = value.get("ui_view") if isinstance(value.get("ui_view"), dict) else {}
            for max_str, max_list in ((4096, 64), (1024, 16), (256, 8), (128, 4), (64, 2)):
                shrunk_view, _ = _shrink(ui_view, max_str=max_str, max_list=max_list, depth=0)
                candidate_obj = {**protected, "ui_view": shrunk_view}
                candidate = json.dumps(candidate_obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                if len(candidate) <= max_bytes:
                    return candidate_obj
            compact_ui: dict[str, object] = {"truncated": True, **compact_cad(ui_view)}
            for key in ("ok", "isError", "outcome", "status", "code", "exitCode", "validation_id", "job_id", "summary", "message", "error"):
                val = ui_view.get(key)
                if isinstance(val, (bool, int, float)):
                    compact_ui[key] = val
                elif isinstance(val, str):
                    compact_ui[key] = val[:256]
            structured = ui_view.get("structuredContent")
            if isinstance(structured, dict):
                diag: dict[str, object] = compact_cad(structured)
                for key in ("ok", "status", "code", "message", "summary", "validation_id", "job_id", "artifact_class"):
                    val = structured.get(key)
                    if isinstance(val, (bool, int, float)):
                        diag[key] = val
                    elif isinstance(val, str):
                        diag[key] = val[:256]
                if diag:
                    compact_ui["structuredContent"] = diag
            return {**protected, "ui_view": compact_ui}

        for max_str, max_list in ((4096, 64), (1024, 16), (256, 8), (128, 4)):
            shrunk, _ = _shrink(value, max_str=max_str, max_list=max_list, depth=0)
            if isinstance(shrunk, dict):
                shrunk["truncated"] = True
                shrunk["originalBytes"] = orig_bytes
            else:
                shrunk = {"truncated": True, "originalBytes": orig_bytes, "value": shrunk}
            candidate = json.dumps(shrunk, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            if len(candidate) <= max_bytes:
                return shrunk

        fallback: dict[str, object] = {"truncated": True, "originalBytes": orig_bytes}
        if isinstance(value, dict):
            for key in ("ok", "isError", "outcome", "status", "code", "exitCode", "validation_id", "job_id"):
                if key in value and isinstance(value[key], (bool, int, float, str)):
                    fallback[key] = value[key]
            structured = value.get("structuredContent")
            if isinstance(structured, dict):
                diag: dict[str, object] = compact_cad(structured)
                for key in ("ok", "status", "code", "message", "summary", "validation_id", "job_id"):
                    if key in structured and isinstance(structured[key], (bool, int, float, str)):
                        val = structured[key]
                        diag[key] = val[:512] if isinstance(val, str) else val
                if diag:
                    fallback["structuredContent"] = diag
            if isinstance(value.get("message"), str):
                fallback["message"] = value["message"][:512]
        overhead = len(json.dumps(fallback, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        remaining = max(0, max_bytes - overhead - 64)
        if remaining > 32:
            preview_text = encoded[:remaining].decode("utf-8", errors="ignore")
            fallback["preview"] = preview_text
            while len(json.dumps(fallback, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) > max_bytes:
                preview_text = preview_text[: max(0, len(preview_text) // 2)]
                fallback["preview"] = preview_text
                if not preview_text:
                    fallback.pop("preview", None)
                    break
        return fallback

    def send(self, **message):
        self.write({"jsonrpc": "2.0", **message})

    def update(self, session: Session, subtype: str, *, checkpoint: bool = False, **update):
        if "rawOutput" in update and update["rawOutput"] is not None:
            update = {**update, "rawOutput": self._bound_raw_output(update["rawOutput"])}
        entry = {"sessionUpdate": subtype, **update}
        if subtype in {"agent_message_chunk", "tool_call", "tool_call_update"}:
            session.history.append(entry)
        if checkpoint:
            self.save(session)
        self.send(method="session/update", params={
            "sessionId": session.id, "update": entry,
        })

    def save(self, session: Session):
        session.updated_at = timestamp()
        if self.store:
            record = self.record(session)
            session.version = self.store.write(session.id, session.version, record)

    @staticmethod
    def record(session: Session) -> dict:
        persisted_prompts = {
            k: v
            for k, v in (session.system_prompts or {}).items()
            if isinstance(k, str) and k and isinstance(v, str) and v
        }
        return {
            "id": session.id, "cwd": session.cwd, "title": session.title, "created_at": session.created_at,
            "updated_at": session.updated_at, "metadata": session.metadata,
            "messages": session.messages, "history": session.history,
            "system_prompts": persisted_prompts,
        }

    def session_info(self, record: dict) -> dict:
        meta = dict(record["metadata"])
        msg_count = record["message_count"] if "message_count" in record else len(record.get("messages") or ())
        meta.update({
            "createdAt": record["created_at"], "messageCount": int(msg_count),
            "sessionType": "user",
        })
        if self.model and "modelId" not in meta:
            meta["modelId"] = self.model.name
        return {
            "sessionId": record["id"], "cwd": record["cwd"], "title": record["title"] or None,
            "updatedAt": record["updated_at"], "_meta": meta,
        }

    def find_record(self, session_id: str) -> dict | None:
        session = self.sessions.get(session_id)
        if session:
            return self.record(session)
        entry = self.store.read(session_id) if self.store else None
        return entry[1] if entry else None

    def _list(self, params: dict) -> dict:
        meta = params.get("_meta") or {}
        query = meta.get("query", "") if isinstance(meta, dict) else ""
        cwd_filter = params.get("cwd") if isinstance(params.get("cwd"), str) else None
        if self.store:
            records = self.store.list_summaries(
                cwd=cwd_filter,
                query=query if isinstance(query, str) and query else None,
            )
        else:
            records = list(map(self.record, self.sessions.values()))
            if isinstance(query, str) and query:
                records = [record for record in records if query.casefold() in record["title"].casefold()]
            if cwd_filter is not None:
                records = [record for record in records if record["cwd"] == cwd_filter]
        cursor = params.get("cursor")
        if cursor is not None and (not isinstance(cursor, str) or not cursor.isascii() or not cursor.isdecimal() or len(cursor) > 10):
            raise RpcError(-32602, "Invalid history cursor")
        offset = int(cursor or "0")
        return {
            "sessions": [self.session_info(record) for record in records[offset:offset + 50]],
            "nextCursor": str(offset + 50) if offset + 50 < len(records) else None,
        }

    def receive(self, message: object):
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            self.send(id=None, error={"code": -32600, "message": "Invalid request"})
            return
        method, message_id = message.get("method"), message.get("id")
        if "method" not in message:
            if isinstance(message_id, str):
                pending_fut = self.client_requests.pop(message_id, None)
                if pending_fut is not None and not pending_fut.done():
                    if "error" in message:
                        pending_fut.set_result({"error": message["error"]})
                    else:
                        pending_fut.set_result(message.get("result"))
            return
        if "id" not in message:
            if method == "session/cancel" and isinstance(params := message.get("params"), dict):
                session_id = params.get("sessionId")
                session = self.sessions.get(session_id) if isinstance(session_id, str) else None
                if session and session.active_prompt and not session.active_prompt.cancelling():
                    session.cancel_requested = True
                    session.active_prompt.cancel()
            return
        if type(message_id) not in {int, str} or not isinstance(method, str):
            self.send(id=None, error={"code": -32600, "message": "Invalid request"})
            return
        if message_id in self.requests:
            # A second response with the same ID would be ambiguous to the Client.
            return
        self.requests[message_id] = asyncio.create_task(self._respond(message_id, method, message.get("params", {})))

    async def _respond(self, message_id: int | str, method: str, params: object):
        try:
            if not isinstance(params, dict):
                raise RpcError(-32602, "Method parameters must be an object")
            self.send(id=message_id, result=await self._dispatch(method, params))
        except asyncio.CancelledError:
            if method == "session/prompt":
                self.send(id=message_id, result={"stopReason": "cancelled"})
            else:
                self.send(id=message_id, error={"code": -32800, "message": "Request cancelled"})
        except RpcError as error:
            err_payload: dict = {"code": error.code, "message": str(error)}
            if isinstance(error.data, dict):
                err_payload["data"] = error.data
            self.send(id=message_id, error=err_payload)
        except (ModelError, ToolError, StoreConflict) as error:
            payload: dict = {"code": -32603, "message": str(error)}
            if isinstance(error, (ModelError, ToolError)) and isinstance(error.data, dict):
                payload["data"] = error.data
            self.send(id=message_id, error=payload)
        except sqlite3.Error:
            self.send(id=message_id, error={"code": -32603, "message": "The conversation could not be saved"})
        finally:
            self.requests.pop(message_id, None)

    async def _dispatch(self, method: str, params: dict) -> dict:
        if method == "initialize":
            if self.initialized or type(params.get("protocolVersion")) is not int:
                raise RpcError(-32602, "Expected one ACP protocol version negotiation")
            self.initialized = True
            return {
                "protocolVersion": 1,
                "agentCapabilities": {"loadSession": True, "sessionCapabilities": {"list": {}, "fork": {}}} if self.store else {},
                "agentInfo": {"name": "particraft-agent", "title": "PartiCraft", "version": "0.1.0"},
                "authMethods": [],
            }
        if not self.initialized:
            raise RpcError(-32600, "Initialize the ACP connection first")
        if method in {"_particraft/session/read-evidence", "_particraft/unstable/session/read-evidence"}:
            async with self._read_lock:
                binding = self._read_binding
                if not binding or params.get("lease") != binding[0]:
                    return {"error": "lease_expired"}
                session = self.sessions.get(binding[1])
                if session is None or session is not binding[2]() or not self.store.is_current(session.id, session.version):
                    self._clear_read_binding()
                    return {"error": "lease_expired"}
                return await asyncio.to_thread(evidence_page, session, params, binding[3])
        if method in {"session/new", "session/load", "session/resume", "session/fork"}:
            self._clear_read_binding()
            self._read_epoch += 1
            epoch = self._read_epoch
            if method == "session/new":
                result = {"sessionId": (await self._new_session(params)).id}
            elif method == "session/fork":
                result = await self._fork(params)
            else:
                if not isinstance(params.get("sessionId"), str):
                    raise RpcError(-32602, "A session ID is required")
                result = await self._load(params, replay=method == "session/load")
            meta = params.get("_meta")
            sid = result.get("sessionId", params.get("sessionId"))
            if (self.store and epoch == self._read_epoch and sid in self.sessions
                    and isinstance(meta, dict) and meta.get("evidenceLease") is True):
                token = secrets.token_hex(32)
                self._read_binding = (token, sid, weakref.ref(self.sessions[sid]), EvidenceCache())
                result.setdefault("_meta", {})["evidenceLease"] = token
            return result
        if method == "session/list":
            return self._list(params)
        if method == "session/set_config_option" and self.extensions:
            return await self.extensions(self, "session/set_config_option", params)
        if method.startswith("_particraft/") and self.extensions:
            ext_method = method.removeprefix("_particraft/").removeprefix("unstable/")
            return await self.extensions(self, ext_method, params)
        if method not in {"session/prompt", "session/close", "session/load", "session/resume", "session/delete"}:
            raise RpcError(-32601, "Method not supported")
        session_id = params.get("sessionId")
        if not isinstance(session_id, str):
            raise RpcError(-32602, "A session ID is required")
        if method in {"session/close", "session/delete"} and self._read_binding and self._read_binding[1] == session_id:
            self._clear_read_binding()
        if method == "session/close":
            if session := self.sessions.pop(session_id, None):
                await session.close()
            return {}
        if method == "session/delete":
            if not self.store:
                raise RpcError(-32601, "Persistent session storage is unavailable")
            if session := self.sessions.pop(session_id, None):
                await session.close()
            entry = self.store.read(session_id)
            if entry:
                self.store.delete(session_id, entry[0])
            return {}
        session = self.sessions.get(session_id)
        if session is None:
            raise RpcError(-32002, "Unknown session")
        self._touch_session(session_id)
        if session.active_prompt:
            raise RpcError(-32602, "A prompt is already active for this session")
        session.cancel_requested = False
        session.active_prompt = asyncio.current_task()
        try:
            return {"stopReason": await self._prompt(session, params.get("prompt"), meta=params.get("_meta"))}
        finally:
            session.active_prompt = None
            await self._evict_idle_sessions(protect={session.id})

    @staticmethod
    def _parse_base_epoch(created_at: str | None) -> int:
        if isinstance(created_at, str) and created_at:
            with suppress(ValueError):
                return int(datetime.fromisoformat(created_at.replace("Z", "+00:00")).timestamp())
        return max(1, int(time.time()) - 3600)

    @staticmethod
    def _extract_ext_meta(meta: object) -> dict:
        if not isinstance(meta, dict):
            return {}
        pc = meta.get("particraft")
        if isinstance(pc, dict):
            return pc
        return {}

    @staticmethod
    def _history_created(entry: dict) -> int | None:
        ext = Agent._extract_ext_meta(entry.get("_meta"))
        created = ext.get("created")
        if isinstance(created, (int, float)) and not isinstance(created, bool):
            return int(created)
        return None

    @staticmethod
    def _history_message_id(entry: dict) -> str | None:
        mid = entry.get("messageId")
        if isinstance(mid, str) and mid:
            return mid
        ext = Agent._extract_ext_meta(entry.get("_meta"))
        mid = ext.get("messageId")
        if isinstance(mid, str) and mid:
            return mid
        return None

    @staticmethod
    def _set_history_created(entry: dict, created: int) -> None:
        meta = entry.get("_meta")
        if not isinstance(meta, dict):
            meta = {}
            entry["_meta"] = meta
        pc = meta.get("particraft")
        if not isinstance(pc, dict):
            pc = {}
            meta["particraft"] = pc
        pc["created"] = int(created)

    def _ensure_timestamps(self, messages: list[dict], history: list[dict], created_at: str | None = None,
                           *, history_offset: int = 0) -> None:
        """Backfill deterministic monotonic unix-second timestamps for legacy sessions."""
        base = self._parse_base_epoch(created_at)
        # First pass: ensure history entries have deterministic monotonic created timestamps
        # grouping consecutive/same-messageId chunks together.
        cursor = base + history_offset
        seen_by_mid: dict[str, int] = {}
        seen_by_tool: dict[str, int] = {}
        last_role_kind: str | None = None
        for index, entry in enumerate(history):
            if not isinstance(entry, dict):
                continue
            existing = self._history_created(entry)
            mid = self._history_message_id(entry)
            tid = entry.get("toolCallId") if isinstance(entry.get("toolCallId"), str) else None
            kind = entry.get("sessionUpdate")
            if existing is not None:
                cursor = max(cursor, existing)
                if mid and mid not in seen_by_mid:
                    seen_by_mid[mid] = existing
                if tid and tid not in seen_by_tool:
                    seen_by_tool[tid] = existing
                last_role_kind = kind
                continue
            if mid and mid in seen_by_mid:
                assigned = seen_by_mid[mid]
            elif tid and tid in seen_by_tool:
                assigned = seen_by_tool[tid]
            else:
                if last_role_kind is not None:
                    cursor += 1
                assigned = cursor
                if mid:
                    seen_by_mid[mid] = assigned
                if tid:
                    seen_by_tool[tid] = assigned
            history[index] = dict(entry, _meta=deepcopy(entry.get("_meta")))
            self._set_history_created(history[index], assigned)
            last_role_kind = kind

        # Match user/assistant history turn anchors to messages so timestamps align 1-to-1.
        user_anchors: list[tuple[int, str | None]] = []
        seen_user_mids: set[str] = set()
        for entry in history:
            if not isinstance(entry, dict) or entry.get("sessionUpdate") != "user_message_chunk":
                continue
            mid = self._history_message_id(entry)
            if mid and mid in seen_user_mids:
                continue
            if mid:
                seen_user_mids.add(mid)
            c = self._history_created(entry)
            if c is not None:
                user_anchors.append((c, mid))

        user_idx = 0
        msg_cursor = base
        for message in messages:
            if not isinstance(message, dict):
                continue
            if isinstance(message.get("_created"), (int, float)) and not isinstance(message.get("_created"), bool):
                msg_cursor = max(msg_cursor, int(message["_created"]))
                if message.get("role") == "user":
                    user_idx += 1
                continue
            role = message.get("role")
            if role == "user" and user_idx < len(user_anchors):
                anchor_created, anchor_mid = user_anchors[user_idx]
                user_idx += 1
                msg_cursor = max(msg_cursor, anchor_created)
                message["_created"] = anchor_created
                if anchor_mid and not message.get("_message_id"):
                    message["_message_id"] = anchor_mid
            else:
                if role == "user":
                    msg_cursor += 1
                message["_created"] = msg_cursor

    def _next_created(self, session: Session, requested: int | None = None) -> int:
        last = 0
        for message in session.messages:
            c = message.get("_created")
            if isinstance(c, (int, float)) and not isinstance(c, bool):
                last = max(last, int(c))
        for entry in session.history:
            c = self._history_created(entry)
            if c is not None:
                last = max(last, c)
        if isinstance(requested, (int, float)) and not isinstance(requested, bool):
            req = int(requested)
            if req > last:
                return req
            return max(req, last + 1) if last > 0 else req
        now = int(time.time())
        return max(now, last + 1) if last > 0 else now

    @staticmethod
    def _clean_trailing_orphans(messages: list[dict]) -> list[dict]:
        """Drop orphaned tool responses and trailing assistant tool_calls lacking matching responses."""
        valid_call_ids: set[str] = set()
        cleaned: list[dict] = []
        for msg in messages:
            role = msg.get("role")
            if role == "tool":
                if msg.get("tool_call_id") not in valid_call_ids:
                    continue
                cleaned.append(msg)
                continue
            if role == "assistant" and msg.get("tool_calls"):
                for call in msg.get("tool_calls") or ():
                    if isinstance(call, dict) and isinstance(call.get("id"), str):
                        valid_call_ids.add(call["id"])
            cleaned.append(msg)
        while cleaned:
            tail = cleaned[-1]
            if tail.get("role") == "assistant" and tail.get("tool_calls"):
                cleaned.pop()
                continue
            break
        return cleaned

    def _slice_before(
        self,
        messages: list[dict],
        history: list[dict],
        cutoff: int | float,
        *,
        before_message_id: str | None = None,
    ) -> tuple[list[dict], list[dict]]:
        cutoff_int = int(cutoff)
        msg_cut = len(messages)
        if before_message_id:
            for idx, msg in enumerate(messages):
                if msg.get("_message_id") == before_message_id:
                    msg_cut = idx
                    break
        if msg_cut == len(messages):
            for idx, msg in enumerate(messages):
                created = msg.get("_created")
                if isinstance(created, (int, float)) and int(created) >= cutoff_int:
                    msg_cut = idx
                    break

        hist_cut = len(history)
        if before_message_id:
            for idx, entry in enumerate(history):
                if self._history_message_id(entry) == before_message_id:
                    hist_cut = idx
                    break
        if hist_cut == len(history):
            for idx, entry in enumerate(history):
                created = self._history_created(entry)
                if created is not None and created >= cutoff_int:
                    hist_cut = idx
                    break

        return self._clean_trailing_orphans(messages[:msg_cut]), history[:hist_cut]

    def _slice_through_message_id(
        self,
        messages: list[dict],
        history: list[dict],
        target_message_id: str,
    ) -> tuple[list[dict], list[dict]]:
        hist_last = -1
        for idx, entry in enumerate(history):
            if self._history_message_id(entry) == target_message_id:
                hist_last = idx
        msg_last = -1
        for idx, msg in enumerate(messages):
            if msg.get("_message_id") == target_message_id:
                msg_last = idx
        if hist_last < 0 and msg_last < 0:
            raise RpcError(-32602, "Message not found in conversation")
        if msg_last < 0 and hist_last >= 0:
            # Align messages using the timestamp of the target history entry.
            target_created = self._history_created(history[hist_last])
            if target_created is not None:
                for idx, msg in enumerate(messages):
                    c = msg.get("_created")
                    if isinstance(c, (int, float)) and int(c) <= target_created:
                        msg_last = idx
        if hist_last < 0 and msg_last >= 0:
            target_created = messages[msg_last].get("_created")
            if isinstance(target_created, (int, float)):
                for idx, entry in enumerate(history):
                    c = self._history_created(entry)
                    if c is not None and c <= int(target_created):
                        hist_last = idx
        if msg_last >= 0:
            target_msg = messages[msg_last]
            if target_msg.get("role") == "assistant" and target_msg.get("tool_calls"):
                expected_ids = {
                    call.get("id")
                    for call in (target_msg.get("tool_calls") or ())
                    if isinstance(call, dict) and isinstance(call.get("id"), str)
                }
                while msg_last + 1 < len(messages):
                    nxt = messages[msg_last + 1]
                    if nxt.get("role") == "tool" and nxt.get("tool_call_id") in expected_ids:
                        msg_last += 1
                    else:
                        break
        kept_messages = self._clean_trailing_orphans(messages[: msg_last + 1]) if msg_last >= 0 else []
        kept_history = history[: hist_last + 1] if hist_last >= 0 else []
        return kept_messages, kept_history

    def truncate(
        self,
        session: Session,
        truncate_from: int | float,
        *,
        before_message_id: str | None = None,
    ) -> None:
        self._ensure_timestamps(session.messages, session.history, session.created_at)
        session.messages, session.history = self._slice_before(
            session.messages,
            session.history,
            truncate_from,
            before_message_id=before_message_id,
        )
        if session.keep_deepseek_replay:
            session.provider_replay = {
                id(message): session.provider_replay[id(message)]
                for message in session.messages if id(message) in session.provider_replay
            }
        else:
            session.provider_replay.clear()
        self.save(session)

    @staticmethod
    def _extract_requested_model_meta(meta: object) -> dict[str, str] | None:
        if not isinstance(meta, dict):
            return None
        ext = Agent._extract_ext_meta(meta)

        def _pick_str(key: str) -> str:
            for container in (ext, meta):
                val = container.get(key)
                if isinstance(val, str) and val.strip():
                    return val.strip()
            return ""

        provider_id = _pick_str("providerId")
        if not provider_id:
            return None
        requested: dict[str, str] = {"providerId": provider_id}
        model_id = _pick_str("modelId")
        if model_id:
            requested["modelId"] = model_id
        if tier := _pick_str("serviceTier"):
            requested["serviceTier"] = tier
        thinking_effort = _pick_str("thinkingEffort")
        if thinking_effort:
            requested["thinkingEffort"] = thinking_effort
        return requested

    async def _new_session(self, params: dict, source: dict | None = None) -> Session:
        directory, configurations = params.get("cwd"), params.get("mcpServers")
        if not isinstance(directory, str) or not Path(directory).is_absolute() or not Path(directory).is_dir():
            raise RpcError(-32602, "The working directory must be an existing absolute path")
        if not isinstance(configurations, list) or any(not isinstance(config, dict) for config in configurations):
            raise RpcError(-32602, "MCP servers must be a list of configurations")
        session = Session(str(uuid4()), cwd=str(Path(directory).resolve()))
        if source:
            session.title = source["title"]
            session.messages = deepcopy(source["messages"])
            session.history = deepcopy(source["history"])
            source_prompts = source.get("system_prompts")
            if isinstance(source_prompts, dict):
                session.system_prompts = {
                    k: v
                    for k, v in source_prompts.items()
                    if isinstance(k, str) and k and isinstance(v, str) and v
                }
            source_meta = source.get("metadata")
            if isinstance(source_meta, dict) and isinstance(source_meta.get("projectId"), str) and source_meta["projectId"]:
                session.metadata["projectId"] = source_meta["projectId"]
        pin_source: dict | None = source["metadata"] if source else None
        if source is None:
            requested_meta = self._extract_requested_model_meta(params.get("_meta"))
            if requested_meta and (registry := getattr(self.extensions, "registry", None)):
                req_provider = requested_meta["providerId"]
                req_model = requested_meta.get("modelId")
                resolved_model: str | None = None
                try:
                    if registry.configured(req_provider):
                        try:
                            resolved_model = registry.profile_selection(req_provider, req_model)
                        except RpcError:
                            resolved_model = registry.profile_selection(req_provider, None)
                except (RpcError, ModelError, ValueError, KeyError, TypeError):
                    resolved_model = None
                if resolved_model:
                    pin_source = {**requested_meta, "modelId": resolved_model}
        self._pin_provider(session, pin_source)
        try:
            await self._connect_servers(session, configurations)
            self.save(session)
        except BaseException:
            await session.close()
            raise
        self.sessions[session.id] = session
        await self._evict_idle_sessions(protect={session.id})
        return session

    def _pin_provider(self, session: Session, source: dict | None = None):
        if registry := getattr(self.extensions, "registry", None):
            source = source if source is not None else session.metadata
            picked = registry.selection(source)
            if picked["providerId"] and picked["modelId"]:
                _, effort = registry.thinking_settings(picked["providerId"], picked["modelId"], source)
                _, tier = registry.service_tier_settings(picked["providerId"], picked["modelId"], source)
                if tier:
                    session.metadata["serviceTier"] = tier
                session.metadata.update(picked)
                if effort:
                    session.metadata["thinkingEffort"] = effort

    def _recover_waiting(self, history):
        # A persisted waiting checkpoint has no live model request after restart.
        for entry in history:
            if entry.get("sessionUpdate") != "session_info_update":
                continue
            status = self._extract_ext_meta(entry.get("_meta")).get("turnStatus")
            if isinstance(status, dict) and status.get("state") == "waiting":
                ended = timestamp()
                status.update(state="missing_reply", reason="host_interrupted", recoverable=True,
                              at=ended, endedAt=ended, stopReason="interrupted")

    def _load_history(self, session: Session) -> list[dict]:
        # Keep inferred timestamps in the replay view. Persisting them would
        # invalidate history byte cursors issued before activation.
        history = session.history.copy()
        self._ensure_timestamps(session.messages, history, session.created_at)
        return history

    async def _load(self, params: dict, replay: bool) -> dict:
        session_id = params["sessionId"]
        existing = self.sessions.get(session_id)
        if existing and not existing.active_prompt and self.store and not self.store.is_current(session_id, existing.version):
            self.sessions.pop(session_id)
            await existing.close()
            existing = None
        saved = self.store.read(session_id) if self.store and not existing else None
        if saved is None and existing is None:
            raise RpcError(-32002, "Unknown session")
        if existing and existing.active_prompt:
            raise RpcError(-32602, "The session is still active")
        record = self.record(existing) if existing else saved[1]
        cwd = params.get("cwd")
        configs = params.get("mcpServers")
        if not isinstance(cwd, str) or not Path(cwd).is_absolute() or Path(cwd).resolve() != Path(record["cwd"]):
            raise RpcError(-32602, "The working directory does not match the saved session")
        if not isinstance(configs, list) or any(not isinstance(config, dict) for config in configs):
            raise RpcError(-32602, "MCP servers must be a list of configurations")
        if not existing:
            session_record = dict(record)
            raw_prompts = session_record.get("system_prompts")
            session_record["system_prompts"] = (
                {
                    k: v
                    for k, v in raw_prompts.items()
                    if isinstance(k, str) and k and isinstance(v, str) and v
                }
                if isinstance(raw_prompts, dict)
                else {}
            )
            session = Session(version=saved[0], **session_record)
            self._recover_waiting(session.history)
            history = self._load_history(session)
            try:
                await self._connect_servers(session, configs)
            except BaseException:
                await session.close()
                raise
            self.sessions[session.id] = session
            await self._evict_idle_sessions(protect={session.id})
            record = self.record(session)
        else:
            self._touch_session(existing.id)
            history = self._load_history(existing)
            if configs and not existing.servers:
                await self._connect_servers(existing, configs)
            record = self.record(existing)
        if replay:
            meta = params.get("_meta") or {}
            if isinstance(meta, dict) and meta.get("replayTail") == 1:
                history = history[-1:]
            for update in self._replay_updates(history):
                self.send(method="session/update", params={"sessionId": session_id, "update": update})
        return {"_meta": {"workingDir": record["cwd"]}}

    @staticmethod
    def _replay_updates(history):
        finalized = {update["toolCallId"] for update in history
                     if update["sessionUpdate"] == "tool_call_update" and update["status"] in {"completed", "failed"}}
        for update in history:
            if (update["sessionUpdate"] == "tool_call_update" and update["status"] == "in_progress"
                    and update["toolCallId"] not in finalized):
                pending = dict(UNCONFIRMED_TOOL_OUTCOME)
                if "operation_id" in update:
                    pending["operation_id"] = update["operation_id"]
                update = {**update, "status": "failed", "rawOutput": pending}
            yield update

    async def _fork(self, params: dict) -> dict:
        source_id = params.get("sessionId")
        record = self.find_record(source_id) if isinstance(source_id, str) else None
        if record is None:
            raise RpcError(-32002, "Unknown session")
        existing = self.sessions.get(source_id)
        if existing and existing.active_prompt:
            raise RpcError(-32602, "Wait for the current turn before duplicating the session")
        source = deepcopy(record)
        self._ensure_timestamps(source["messages"], source["history"], source.get("created_at"))
        metadata = params.get("_meta")
        if isinstance(metadata, dict):
            conv_before = metadata.get("conversationBefore")
            through_mid = metadata.get("conversationThroughMessageId")
            before_mid = metadata.get("beforeMessageId")
            if through_mid is not None:
                if not isinstance(through_mid, str) or not through_mid:
                    raise RpcError(-32602, "Invalid conversationThroughMessageId")
                source["messages"], source["history"] = self._slice_through_message_id(
                    source["messages"], source["history"], through_mid,
                )
            elif conv_before is not None:
                if not isinstance(conv_before, (int, float)) or isinstance(conv_before, bool):
                    raise RpcError(-32602, "Invalid conversationBefore timestamp")
                source["messages"], source["history"] = self._slice_before(
                    source["messages"],
                    source["history"],
                    conv_before,
                    before_message_id=before_mid if isinstance(before_mid, str) else None,
                )
        is_slice = isinstance(metadata, dict) and (
            metadata.get("conversationBefore") is not None
            or metadata.get("conversationThroughMessageId") is not None
        )
        if not is_slice:
            base_title = str(source.get("title") or "").strip()
            if base_title and not base_title.endswith("(副本)"):
                source["title"] = f"{base_title} (副本)"
        duplicate = await self._new_session({"cwd": params.get("cwd", source["cwd"]), "mcpServers": []}, source)
        if self.store:
            # Let subsequent session/load initialize MCP tool servers cleanly for the forked session.
            self.sessions.pop(duplicate.id, None)
        return {"sessionId": duplicate.id}

    async def _connect_servers(self, session: Session, configs: list[dict]):
        for config in configs:
            await self._connect_server(session, config)

    async def _connect_server(self, session: Session, config: dict) -> ToolServer:
        index = len(session.servers) + 1
        server = await ToolServer.connect(config, Path(session.cwd))
        try:
            tools = await server.tools(index)
        except BaseException:
            await server.close()
            raise
        session.servers.append(server)
        reserved_names = {HistoryReader.name, SkillLoader.name}
        for tool_index, tool in enumerate(tools, 1):
            if tool.public_name in session.tools or tool.public_name in reserved_names:
                alias = f"tool_{index}_{tool_index}"
                suffix = 2
                while alias in session.tools or alias in reserved_names:
                    alias = f"tool_{index}_{tool_index}_{suffix}"
                    suffix += 1
                tool = replace(tool, public_name=alias)
            session.tools[tool.public_name] = tool
        return server

    async def _attach_studio(self, session: Session):
        if not self.studio_mcp:
            return
        if server := session.studio_server:
            if server.process.returncode is None:
                return
            await session.disconnect(server)
        target = Path(session.cwd)
        is_scheduled = bool(session.metadata.get("scheduleId"))
        if not (target / "conversation.json").is_file() and not is_scheduled:
            return
        env_map: dict[str, str] = {"MPM_CONVERSATION_DIR": session.cwd,
                                   "PARTICRAFT_STUDIO_SESSION_ID": session.id}
        if self.store:
            env_map["PARTICRAFT_AGENT_STATE_DIR"] = str(self.store.path.parent)
        url_keys = {"MPM_STUDIO_BRIDGE_URL", "SOLVER_API_URL", "TIANIX_SOLVER_URL"}
        for key in (
            "PARTICRAFT_EDITION",
            "PARTICRAFT_RUNTIME_ROOT",
            "PARTICRAFT_SHARED_CUDA_DIR",
            "PARTICRAFT_CUDA_ROOT",
            "PARTICRAFT_CUDA_WHEEL_DIR",
            "PARTICRAFT_PYPI_MIRROR",
            "MPM_STUDIO_BRIDGE_URL",
            "MPM_STUDIO_BRIDGE_TOKEN",
            "SOLVER_API_URL",
            "SOLVER_API_KEY",
            "TIANIX_SOLVER_URL",
            "TIANIX_SOLVER_KEY",
            "PARTICRAFT_UNIFIED_SOLVER",
            "PARTICRAFT_UNIFIED_SOLVER_ENTRY",
            "PARTICRAFT_SOLVER_RELEASE_DIR",
            "PARTICRAFT_DEV_SOLVER_SOURCE",
            "PARTICRAFT_UNIFIED_PYTHON",
            "PARTICRAFT_LOCAL_SOLVER",
            "PARTICRAFT_UNIFIED_BUILD",
            "LOCALAPPDATA",
            "APPDATA",
            "PUBLIC",
            "USERPROFILE",
            "CUDA_PATH",
            "TIANIX_DATA_DIR",
            "TIANIX_PROJECTS_DIR",
            "HTTP_PROXY",
            "HTTPS_PROXY",
            "ALL_PROXY",
            "NO_PROXY",
            "no_proxy",
            "SSL_CERT_FILE",
            "SSL_CERT_DIR",
            "REQUESTS_CA_BUNDLE",
            "CURL_CA_BUNDLE",
            "PYTHONUTF8",
            "PYTHONIOENCODING",
        ):
            if key in os.environ:
                val = os.environ[key]
                env_map[key] = normalize_loopback_url(val) if key in url_keys else val
        from .telemetry import sanitize_telemetry_env
        sanitize_telemetry_env(env_map)
        ensure_loopback_no_proxy(env_map)
        src_paths = _worktree_host_src_paths()
        if src_paths:
            env_map["PYTHONPATH"] = os.pathsep.join(src_paths)
            mcp_args = [
                "-I", "-B", "-X", "utf8", "-c",
                "import sys,runpy;mod=sys.argv.pop();sys.path[:0]=sys.argv[1:];sys.argv=[mod];"
                "runpy.run_module(mod,run_name='__main__',alter_sys=True)",
                *src_paths,
                "tianix_solver_mcp.studio_mcp",
            ]
        else:
            mcp_args = ["-I", "-B", "-X", "utf8", "-m", "tianix_solver_mcp.studio_mcp"]
        environment = [{"name": k, "value": v} for k, v in env_map.items()]
        session.studio_server = await self._connect_server(session, {
            "command": sys.executable,
            "args": mcp_args,
            "env": environment,
        })

    @staticmethod
    def _deduplicate_mcp_outcome_mirror(outcome: object) -> object:
        """Remove redundant stringified JSON items in content[] that duplicate structuredContent."""
        if not isinstance(outcome, dict):
            return outcome
        structured = outcome.get("structuredContent")
        content_list = outcome.get("content")
        if not isinstance(structured, dict) or not isinstance(content_list, list) or not content_list:
            return outcome
        structured_no_summary = (
            {k: v for k, v in structured.items() if k != "summary"}
            if "summary" in structured
            else None
        )
        filtered: list = []
        removed = False
        for block in content_list:
            if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str):
                raw_txt = block["text"].lstrip()
                if raw_txt.startswith("{"):
                    try:
                        parsed = json.loads(raw_txt)
                    except ValueError:
                        parsed = None
                    if isinstance(parsed, dict) and (
                        parsed == structured
                        or (structured_no_summary is not None and parsed == structured_no_summary)
                    ):
                        removed = True
                        continue
            filtered.append(block)
        if not removed:
            return outcome
        return {**outcome, "content": filtered}

    @staticmethod
    def _compact_tool_payload(outcome: object, max_chars: int = 8192) -> str:
        """Compact tool results for LLM context: eliminate content/structuredContent duplication and bound size."""
        compact: object = outcome
        if isinstance(outcome, dict) and "structuredContent" in outcome:
            compact = {"structuredContent": outcome["structuredContent"]}
            for key in ("outcome", "submissionState", "submission_state", "idempotency_key"):
                if key in outcome:
                    compact[key] = outcome[key]
            if outcome.get("isError"):
                compact["isError"] = True
            # Keep non-JSON plain text summary only if it adds brief non-duplicate context
            content_blocks = outcome.get("content")
            if isinstance(content_blocks, list):
                extra_notes: list[str] = []
                for block in content_blocks:
                    if not isinstance(block, dict) or block.get("type") != "text":
                        continue
                    text = str(block.get("text") or "").strip()
                    if not text or text.startswith("{") or text.startswith("["):
                        continue
                    if len(text) <= 400:
                        extra_notes.append(text)
                if extra_notes:
                    compact["summary"] = "\n".join(extra_notes[:2])
        serialized = json.dumps(compact, ensure_ascii=False)
        if len(serialized) <= max_chars:
            return serialized
        return bounded_tool_json(compact, serialized, max_chars)

    def _compact_session(self, session: Session, *, keep_recent_turns: int = 6) -> tuple[int, int]:
        before = len(json.dumps(session.messages, ensure_ascii=False))
        session.metadata["compactThrough"] = len(session.messages)
        return before, len(json.dumps(compile_context(session), ensure_ascii=False))

    def _assistant_mode(self, session: Session) -> str:
        if session.metadata.get("scheduleId") or not self.store:
            return "auto"
        prefs = self.store.preferences()
        mode = prefs.get("PARTICRAFT_MODE")
        return mode if mode in {"auto", "approve", "smart_approve", "chat"} else "auto"

    @staticmethod
    def _tool_requires_approval(mode: str, tool_name: str, tool: object | None = None) -> bool:
        if mode not in {"approve", "smart_approve"}:
            return False
        if tool_name == SkillLoader.name and (tool is None or isinstance(tool, SkillLoader)):
            return False
        if mode == "approve":
            return True
        base = tool_name.rsplit("__", 1)[-1].rsplit("/", 1)[-1].lower()
        read_prefixes = (
            "read_",
            "list_",
            "get_",
            "query_",
            "inspect_",
            "check_",
            "validate_",
            "preflight_",
            "search_",
            "show_",
            "describe_",
            "status",
        )
        mutating_tokens = ("write", "edit", "delete", "remove", "submit", "execute", "cancel", "create", "run")
        if base.startswith(read_prefixes) and not any(tok in base for tok in mutating_tokens):
            return False
        return True

    async def _request_tool_permission(
        self,
        session: Session,
        tool_call_id: str,
        title: str,
        arguments: dict,
    ) -> tuple[bool, str]:
        if title in session.always_allowed_tools:
            return True, ""
        if title in session.always_denied_tools:
            return False, "Tool execution denied by user permission preference"
        req_id = f"perm-{uuid4()}"
        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        self.client_requests[req_id] = fut
        self.send(
            id=req_id,
            method="session/request_permission",
            params={
                "sessionId": session.id,
                "toolCall": {
                    "toolCallId": tool_call_id,
                    "title": title,
                    "rawInput": arguments,
                },
                "options": [
                    {"optionId": "allow_once", "name": "允许本次", "kind": "allow_once"},
                    {"optionId": "allow_always", "name": "始终允许", "kind": "allow_always"},
                    {"optionId": "reject_once", "name": "拒绝本次", "kind": "reject_once"},
                    {"optionId": "reject_always", "name": "始终拒绝", "kind": "reject_always"},
                ],
            },
        )
        try:
            resp = await fut
        finally:
            self.client_requests.pop(req_id, None)
        if not isinstance(resp, dict):
            return False, "Tool execution cancelled by user"
        outcome = resp.get("outcome")
        if isinstance(outcome, dict) and outcome.get("outcome") == "selected":
            opt = outcome.get("optionId")
            if opt == "allow_always":
                session.always_allowed_tools.add(title)
                session.always_denied_tools.discard(title)
                return True, ""
            if opt == "allow_once":
                return True, ""
            if opt == "reject_always":
                session.always_denied_tools.add(title)
                session.always_allowed_tools.discard(title)
                return False, "Tool execution rejected by user (always deny)"
            return False, "Tool execution rejected by user"
        return False, "Tool execution cancelled by user"

    def _tool_enabled(self, session: Session, tool: Tool) -> bool:
        return self._assistant_mode(session) != "chat"

    def _inference_meta(self, session: Session, model: object) -> dict[str, str]:
        provider_id = getattr(model, "provider_id", "") or session.metadata.get("providerId")
        requested_model = getattr(model, "name", "") or session.metadata.get("modelId")
        thinking_effort = getattr(model, "effort", session.metadata.get("thinkingEffort"))
        tier = getattr(model, "service_tier", session.metadata.get("serviceTier"))
        info: dict[str, str] = {}
        if provider_id:
            info["provider"] = provider_id
        if requested_model:
            info["requestedModel"] = requested_model
            info["resolvedModel"] = requested_model
        if tier:
            info["serviceTier"] = tier
        if thinking_effort:
            info["thinkingEffort"] = thinking_effort
        return info

    @staticmethod
    def _tool_failure_signature(name: str, outcome: dict) -> tuple | None:
        structured = outcome.get("structuredContent")
        result = structured if isinstance(structured, dict) else outcome
        failed = (
            outcome.get("isError") is True or result.get("ok") is False or result.get("valid") is False
            or result.get("status") in ("failed", "tool_error", "error", "invalid", "rejected", "denied")
            or outcome.get("outcome") == "not_dispatched" or result.get("outcome") == "not_dispatched"
            or _unknown_outcome(name, outcome)
        )
        if not failed:
            return None
        issues = result.get("issues")
        issue_keys = []
        if isinstance(issues, list):
            for issue in issues[:8]:
                if isinstance(issue, dict):
                    code = issue.get("code")
                    path = issue.get("pointer") or issue.get("path")
                    issue_keys.append((str(code or issue.get("message") or "")[:160], str(path or "")[:160]))
        code = result.get("code") or result.get("errorCode")
        detail = code or result.get("error") or result.get("message") or result.get("summary") or outcome.get("content")
        return (name, str(detail or result.get("status") or "")[:240], tuple(sorted(issue_keys)))

    DEFAULT_PY_HOST_WAIT_MAX_SECONDS = 25.0

    @classmethod
    def _resolve_py_host_wait_max_seconds(cls) -> float:
        raw = os.getenv("PARTICRAFT_PY_HOST_WAIT_MAX_SECONDS")
        if raw is not None and raw.strip():
            with suppress(ValueError):
                parsed = float(raw.strip())
                if parsed >= 0:
                    return parsed
        return cls.DEFAULT_PY_HOST_WAIT_MAX_SECONDS

    async def _wait_python(self, session, title, arguments, outcome, tool_call_id, seen, meta):
        if (seen is None or title not in {"get_project_python_task", "run_project_python"}
                or os.getenv("PARTICRAFT_PY_HOST_WAIT") == "0" or arguments.get("cancel_follow_up")):
            return outcome
        has_follow_up = bool(arguments.get("follow_up"))
        raw_wait = arguments.get("wait_seconds")
        explicit_zero_wait = (
            not has_follow_up
            and isinstance(raw_wait, (int, float))
            and not isinstance(raw_wait, bool)
            and raw_wait == 0
        )
        if explicit_zero_wait:
            return outcome
        reader = session.tools.get("get_project_python_task")
        source = session.tools.get(title)
        if reader is None or getattr(reader, "server", None) is not getattr(source, "server", None):
            body = outcome.get("structuredContent", outcome) if isinstance(outcome, dict) else None
            if isinstance(body, dict) and body.get("continuation_claimed") is True:
                body["continuation_claimed"] = False
            return outcome
        max_wait_s = self._resolve_py_host_wait_max_seconds()
        enforce_budget = not has_follow_up or os.getenv("PARTICRAFT_PY_HOST_WAIT_MAX_SECONDS") is not None
        deadline = time.monotonic() + max_wait_s
        poll_idx = 0
        while isinstance(outcome, dict):
            body = outcome.get("structuredContent", outcome)
            if not isinstance(body, dict) or not body.get("ok") or body.get("issues") or body.get("error"):
                break
            if body.get("continuation_claimed") is False:
                break
            if "intent_revision" in body:
                meta.setdefault("python-wait-revision", body["intent_revision"])
            task = body.get("task")
            if not isinstance(task, dict) or task.get("status") not in {"queued", "running"}:
                break
            key = task.get("task_id")
            if not key or task.get("cancel_requested") or task.get("error"):
                break
            signature = (task.get("seq"), task.get("status"), task.get("log_bytes"))
            seen[key] = signature
            if session.cancel_requested:
                raise asyncio.CancelledError
            if enforce_budget:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
            else:
                remaining = 30.0
            self.update(session, "tool_call_update", toolCallId=tool_call_id, status="in_progress",
                        rawOutput={"task_id": key, "status": task["status"], "log_bytes": task.get("log_bytes")})
            await asyncio.sleep(min(0.1, max(0.01, remaining)))
            if session.cancel_requested:
                raise asyncio.CancelledError
            if enforce_budget:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
            step_target = 2.0 if poll_idx == 0 else 3.0
            poll_wait: int | float = min(step_target, round(remaining, 2)) if enforce_budget else int(step_target)
            if isinstance(poll_wait, float) and poll_wait.is_integer():
                poll_wait = int(poll_wait)
            outcome = await reader.call({"task_id": key, "wait_seconds": poll_wait}, meta=meta)
            poll_idx += 1
        body = outcome.get("structuredContent", outcome) if isinstance(outcome, dict) else None
        if isinstance(body, dict) and body.get("continuation_claimed") is True:
            task = body["task"]
            body["continuation_claimed"] = False
            if session.cancel_requested:
                raise asyncio.CancelledError
            try:
                check = await reader.call({"task_id": task["task_id"], "wait_seconds": 0},
                                          meta={**meta, "python-wait-revision": body["intent_revision"],
                                                "python-dispatch-seq": task["seq"]})
            except ToolError:
                return outcome
            verified = check.get("structuredContent", check) if isinstance(check, dict) else None
            body["continuation_claimed"] = isinstance(verified, dict) and verified.get("continuation_claimed") is True
        return outcome

    async def _call(
        self,
        session: Session,
        call: dict,
        response: dict,
        *,
        created: int | None = None,
        inference: dict[str, str] | None = None,
        turn: dict | None = None,
        python_seen: dict | None = None,
    ) -> _ToolReceipt:
        function = call["function"]
        if function["name"] == HistoryReader.name and session.tools:
            tool = HistoryReader(session)
        elif function["name"] == SkillLoader.name and session.tools:
            tool = SkillLoader(session, extensions=self.extensions)
        else:
            tool = session.tools.get(function["name"])
        arguments = parse_tool_arguments(function.get("arguments"))
        title = tool.name if tool else function["name"]
        tool_call: dict[str, object] = {"toolCallId": str(uuid4()), "title": title, "name": title, "status": "pending"}
        # Keep the provider function unchanged for call-ID checks and truncation replay.
        # The ACP ID belongs to this dispatch, even for identical calls in one batch.
        compose = (title == "compose_solver_case" and isinstance(arguments, dict)
                   and session.studio_server is not None and getattr(tool, "server", None) is session.studio_server)
        if compose:
            arguments = {"operation_id": tool_call["toolCallId"], **arguments}
        if isinstance(arguments, dict):
            tool_call["rawInput"] = project(arguments, True, workspace_root=session.cwd or None)
        call_ext: dict[str, object] = {}
        if created is not None:
            call_ext["created"] = created
        if inference:
            call_ext["inference"] = dict(inference)
        if call_ext:
            tool_call["_meta"] = {"particraft": call_ext}
        self.update(session, "tool_call", **tool_call)
        effect = _Effect.NOT_DISPATCHED
        succeeded = False
        outcome: object = {"outcome": "not_dispatched", "message": "Tool arguments or name were invalid"}
        update_meta = {"_meta": {"particraft": {"created": created}}} if created is not None else {}
        try:
            if tool and isinstance(arguments, dict):
                if self._tool_enabled(session, tool) and not (
                    isinstance(tool, (HistoryReader, SkillLoader)) and title in session.always_denied_tools
                ):
                    mode = self._assistant_mode(session)
                    allowed = True
                    deny_reason = ""
                    requires_approval = self._tool_requires_approval(mode, title, tool) or (
                        mode in {"approve", "smart_approve"}
                        and not isinstance(tool, SkillLoader)
                        and title == SkillLoader.name
                    )
                    if requires_approval:
                        if turn is not None and title not in session.always_allowed_tools | session.always_denied_tools:
                            turn.update(reason="awaiting_approval", at=timestamp())
                            self.update(session, "session_info_update", checkpoint=True,
                                        _meta={"particraft": {"activeRunId": turn["runId"], "turnStatus": dict(turn)}})
                        allowed, deny_reason = await self._request_tool_permission(
                            session, str(tool_call["toolCallId"]), title, arguments
                        )
                    if not allowed:
                        outcome = {"outcome": "not_dispatched", "message": deny_reason or "Tool execution denied by user"}
                    else:
                        outcome = {"outcome": "not_dispatched", "message": "The tool call could not be dispatched"}
                        if turn is not None:
                            turn.update(reason="awaiting_tool", at=timestamp())
                            self.update(session, "session_info_update",
                                        _meta={"particraft": {"activeRunId": turn["runId"], "turnStatus": dict(turn)}})
                            if title in _SUBMIT_TOOLS:
                                turn["submissionState"] = "unknown"
                        pending = dict(UNCONFIRMED_TOOL_OUTCOME)
                        if compose:
                            update_meta["operation_id"] = pending["operation_id"] = arguments["operation_id"]
                        response["content"] = json.dumps(pending)
                        # Record the uncertain outcome before the tool can change project state.
                        self.update(session, "tool_call_update", checkpoint=True,
                                    toolCallId=tool_call["toolCallId"], status="in_progress", **update_meta)
                        effect = _Effect.MAY_WRITE
                        # Local implementations and the managed Studio process share
                        # the host contract. A third-party MCP can use the same name.
                        if not hasattr(tool, "server") or (
                            session.studio_server is not None and tool.server is session.studio_server
                        ):
                            effect = (
                                _Effect.READ
                                if isinstance(tool, (HistoryReader, SkillLoader))
                                else _STUDIO_EFFECTS.get(title, _Effect.MAY_WRITE)
                            )
                        else:
                            python_seen = None
                        meta = {"agent-session-id": session.id}
                        if python_seen is not None and title in {"run_project_python", "get_project_python_task"}:
                            if arguments.get("follow_up") and os.getenv("PARTICRAFT_PY_HOST_WAIT") != "0":
                                meta["python-wait-owner"] = tool_call["toolCallId"]
                        if compose:
                            outcome = pending
                        outcome = await tool.call(arguments, meta=meta)
                        if compose:
                            result = outcome.get("structuredContent") or {}
                            if isinstance(result, dict):
                                if result.get("operation_id", arguments["operation_id"]) != arguments["operation_id"]:
                                    outcome = pending
                                elif str(result.get("summary", "")).startswith("operation_unknown"):
                                    outcome = {**outcome, "outcome": "unknown"}
                        outcome = await self._wait_python(session, title, arguments, outcome,
                                                          tool_call["toolCallId"], python_seen, meta)
                        succeeded = self._tool_failure_signature(title, outcome) is None
                else:
                    outcome = {"outcome": "not_dispatched", "message": "This task cannot use that tool"}
        except (ToolError, asyncio.CancelledError) as error:
            started = effect is not _Effect.NOT_DISPATCHED
            outcome = {
                "outcome": "unknown" if started else "not_dispatched",
                "message": str(error) or "Tool invocation was cancelled",
            }
            if isinstance(error, ToolError) and error.data:
                outcome["data"] = error.data
            reconnect_studio = False
            if started and getattr(tool, "server", None) is not None:
                reconnect_studio = session.studio_server is tool.server
                await asyncio.shield(session.disconnect(tool.server))
            if isinstance(error, asyncio.CancelledError):
                raise
            if reconnect_studio:
                with suppress(ToolError):
                    await self._attach_studio(session)
        finally:
            sanitized_outcome, model_images, ui_images = extract_tool_images(outcome)
            sanitized_outcome = self._deduplicate_mcp_outcome_mirror(sanitized_outcome)
            if compose and effect is _Effect.MAY_WRITE:
                public = sanitized_outcome.get("structuredContent")
                if isinstance(public, dict):
                    public.setdefault("operation_id", arguments["operation_id"])
                else:
                    sanitized_outcome["operation_id"] = arguments["operation_id"]
            # Checkpoints serialize the tool row itself, independently of the UI
            # projection. Scrub before either can be saved or used for retries.
            ws_root = session.cwd or None
            outcome = sanitized_outcome = sanitize(sanitized_outcome, workspace_root=ws_root)
            response["content"] = json.dumps(sanitized_outcome, ensure_ascii=False)
            if model_images:
                response["_images"] = sanitize(model_images, workspace_root=ws_root)
            else:
                response.pop("_images", None)
            extra: dict[str, object] = {**update_meta}
            if turn is not None:
                turn["at"] = timestamp()
                public = sanitized_outcome.get("structuredContent", sanitized_outcome)
                if succeeded and isinstance(public, dict):
                    if title in {"import_solver_case", "compose_solver_case", "validate_solver_input", "create_model"}:
                        validation = public.get("validation_id")
                        if isinstance(validation, str) and validation:
                            turn["validationId"] = validation
                            turn.setdefault("submissionState", "not_submitted")
                    if title in _SUBMIT_TOOLS:
                        job_id = public.get("job_id")
                        if isinstance(job_id, str) and job_id:
                            turn.update(jobId=job_id, submissionState="accepted")
            index = next((i for i in reversed(range(len(session.messages)))
                          if session.messages[i] is response), None)
            if index is not None:
                envelope = history_receipt(session, index)
                artifact_class = _resolve_artifact_class(title, sanitized_outcome, ui_images, succeeded)
                sanitized_outcome = {
                    "schema_version": envelope["schema_version"],
                    "tool_name": title,
                    "status": "completed" if succeeded else "failed",
                    "artifact_class": artifact_class,
                    "ui_view": envelope["ui_view"],
                    "refs": envelope["refs"],
                }
            if ui_images:
                extra["content"] = [{"type": "content", "content": img}
                                    for img in sanitize(ui_images, workspace_root=ws_root)]
            self.update(session, "tool_call_update", checkpoint=True, toolCallId=tool_call["toolCallId"],
                        status="completed" if succeeded else "failed", rawOutput=sanitized_outcome, **extra)
        confirmed = not _unknown_outcome(title, outcome)
        public_result = outcome.get("structuredContent", outcome) if isinstance(outcome, dict) else {}
        superseded = (python_seen is not None and title in {"run_project_python", "get_project_python_task"}
                      and isinstance(public_result, dict) and public_result.get("continuation_claimed") is False)
        return _ToolReceipt(
            function, response["content"], response.get("_images"),
            self._tool_failure_signature(title, outcome), confirmed, effect, superseded, studio_compose=compose,
        )

    async def _prompt(self, session: Session, prompt: object, *, meta: object = None) -> str:
        if not isinstance(prompt, list) or not prompt:
            raise RpcError(-32602, "A prompt must contain text or image blocks")
        text_parts: list[str] = []
        user_images: list[dict] = []
        history_images: list[dict] = []
        for block in prompt:
            if not isinstance(block, dict):
                raise RpcError(-32602, "A prompt must contain text or image blocks")
            kind = block.get("type")
            if kind == "text" and isinstance(block.get("text"), str):
                text_parts.append(block["text"])
            elif kind == "image" and isinstance(block.get("data"), str):
                mime = block.get("mimeType") if isinstance(block.get("mimeType"), str) else "image/png"
                model_img = compress_image_b64(block["data"], mime, max_side=1280, quality=82, max_raw_bytes=160 * 1024)
                ui_img = compress_image_b64(block["data"], mime, max_side=960, quality=80, max_raw_bytes=90 * 1024)
                if model_img:
                    user_images.append({"mimeType": model_img["mimeType"], "data": model_img["data"]})
                if ui_img:
                    history_images.append({"type": "image", "mimeType": ui_img["mimeType"], "data": ui_img["data"]})
            else:
                raise RpcError(-32602, "A prompt must contain text or image blocks")
        content = "\n".join(text_parts)
        command = content.strip().lower()
        if not user_images and command in {"/clear", "/compact"}:
            if command == "/clear":
                session.messages.clear()
                session.metadata.pop("compactThrough", None)
                session.history.clear()
                session.provider_replay.clear()
                self.save(session)
                return "end_turn"
            before_chars, after_chars = self._compact_session(session)
            saved = max(0, before_chars - after_chars)
            notice = (
                f"已压缩历史对话上下文（释放约 {saved // 4} tokens，保留最近对话完整记录）。"
                if saved > 0
                else "当前上下文已经很精简，无需额外压缩。"
            )
            msg_id = str(uuid4())
            now_ts = self._next_created(session)
            self.update(
                session,
                "agent_message_chunk",
                checkpoint=True,
                messageId=msg_id,
                content={"type": "text", "text": notice},
                _meta={"particraft": {"created": now_ts}},
            )
            self.save(session)
            return "end_turn"
        self._pin_provider(session)
        model = self.extensions.model_for(session) if self.extensions else self.model
        if model is None:
            raise RpcError(-32000, "Configure a model before sending a message")
        await self._attach_studio(session)
        ext_in = self._extract_ext_meta(meta)
        req_created = ext_in.get("created")
        req_mid = ext_in.get("messageId")
        req_created_int: int | None = None
        if isinstance(req_created, (int, float)) and not isinstance(req_created, bool):
            req_created_int = int(req_created)
        user_created = self._next_created(session, req_created_int)
        user_message_id = req_mid if isinstance(req_mid, str) and req_mid else str(uuid4())
        if req_mid and detect_await_resume_prompt(content) and any(
            row.get("role") == "user" and row.get("_message_id") == req_mid for row in session.messages
        ):
            return "end_turn"
        if req_mid:
            # Redelivery of a persisted ACP request is not permission to replan a write.
            # Reopen the existing history, including unresolved checkpoints, without inference.
            same_request = False
            for entry in session.history:
                if entry.get("sessionUpdate") == "user_message_chunk":
                    same_request = entry.get("messageId") == req_mid
                elif same_request and entry.get("status") == "in_progress" and "operation_id" in entry:
                    raise RpcError(-32602, "此消息已有组装记录，请先核对会话回执。", data={
                        "reason": "compose_already_dispatched", "operation_id": entry["operation_id"],
                    })
        user_msg: dict[str, object] = {
            "role": "user",
            "content": content,
            "_created": user_created,
            "_message_id": user_message_id,
        }
        if user_images:
            user_msg["_images"] = user_images
        session.messages.append(user_msg)
        user_meta = {"particraft": {"created": user_created, "messageId": user_message_id}}
        if content or not history_images:
            session.history.append({
                "sessionUpdate": "user_message_chunk",
                "messageId": user_message_id,
                "content": {"type": "text", "text": content},
                "_meta": user_meta,
            })
        for img_block in history_images:
            session.history.append({
                "sessionUpdate": "user_message_chunk",
                "messageId": user_message_id,
                "content": img_block,
                "_meta": user_meta,
            })
        should_auto_title = (not session.title and not session.metadata.get("userSetName")
                             and not detect_await_resume_prompt(content))
        if should_auto_title:
            session.title = heuristic_session_title(content, has_images=bool(history_images))
            session.metadata["autoTitled"] = True
        self._mark_cad_turn(session)
        self.save(session)
        if (
            should_auto_title
            and needs_llm_title_summary(content)
            and callable(getattr(model, "summarize_title", None))
        ):
            session.title_task = asyncio.create_task(
                self._summarize_session_title(session, model, content, user_action_id=user_message_id)
            )
        try:
            return await self._run_model(
                session,
                model,
                turn_created=user_created,
                user_action_id=user_message_id,
                is_await_resume=detect_await_resume_prompt(content, session.metadata),
            )
        finally:
            self.save(session)

    async def _summarize_session_title(
        self,
        session: Session,
        model: object,
        content: str,
        *,
        user_action_id: str | None = None,
    ) -> None:
        summarizer = getattr(model, "summarize_title", None)
        if not callable(summarizer):
            return
        attempts = []
        token = active_attempts.set(attempts)
        smart = None
        try:
            smart = await summarizer(content)
        except asyncio.CancelledError:
            raise
        except Exception:
            return
        finally:
            active_attempts.reset(token)
            if self.store and (attempts or smart):
                self._record_model_usage(
                    session, self._inference_meta(session, model), created_timestamp=int(time.time()),
                    usage=getattr(model, "_last_title_usage", None) if smart else None,
                    user_action_id=user_action_id, model_turn_id=str(uuid4()), trigger_reason="title",
                    segments=getattr(model, "_last_title_segments", None) if smart else None,
                    attempts=attempts,
                )
        if not isinstance(smart, str) or not smart or session.metadata.get("userSetName"):
            return
        if session.id not in self.sessions and self.store and self.store.read(session.id) is None:
            return
        session.metadata["llmTitleGenerated"] = True
        if smart != session.title:
            session.title = smart
            self.save(session)
            self.update(session, "session_info_update", title=session.title)
        else:
            self.save(session)

    @staticmethod
    def _mark_cad_turn(session: Session) -> None:
        if not session.cwd:
            return
        turn_index = sum(1 for msg in session.messages if msg.get("role") == "user")
        with suppress(OSError, ValueError):
            cad_dir = Path(session.cwd) / ".particraft" / "cad"
            if Path(session.cwd).is_dir():
                cad_dir.mkdir(parents=True, exist_ok=True)
                target = cad_dir / "active-turn.json"
                tmp = cad_dir / f".turn-{uuid4().hex}.tmp"
                payload = {
                    "turn_id": str(uuid4()),
                    "turn_index": turn_index,
                    "started_at": timestamp(),
                }
                tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
                os.replace(tmp, target)

    _BOOT_MAX_TURN_REQUESTS_ENV = os.environ.get("PARTICRAFT_MAX_TURN_REQUESTS")
    MAX_TURN_REQUESTS = int(_BOOT_MAX_TURN_REQUESTS_ENV or "0")
    DEFAULT_MAX_TURN_UNCACHED_INPUT_TOKENS = 300_000

    def _resolve_token_budget_prompt_enabled(self, prefs: dict | None = None) -> bool:
        env_enabled: bool | None = None
        raw_env = os.environ.get("PARTICRAFT_TOKEN_BUDGET_PROMPT_ENABLED")
        if raw_env is not None and raw_env.strip():
            norm = raw_env.strip().lower()
            if norm in {"0", "false", "no", "off"}:
                env_enabled = False
            elif norm in {"1", "true", "yes", "on"}:
                env_enabled = True
        if prefs is None and self.store:
            prefs = self.store.preferences()
        pref_enabled: bool | None = None
        if isinstance(prefs, dict) and "PARTICRAFT_TOKEN_BUDGET_PROMPT_ENABLED" in prefs:
            pref_val = prefs.get("PARTICRAFT_TOKEN_BUDGET_PROMPT_ENABLED")
            if isinstance(pref_val, bool):
                pref_enabled = pref_val
            elif isinstance(pref_val, (int, float)) and math.isfinite(pref_val):
                pref_enabled = bool(pref_val)
            elif isinstance(pref_val, str) and pref_val.strip():
                norm_p = pref_val.strip().lower()
                if norm_p in {"0", "false", "no", "off"}:
                    pref_enabled = False
                elif norm_p in {"1", "true", "yes", "on"}:
                    pref_enabled = True
        if pref_enabled is False or env_enabled is False:
            return False
        if pref_enabled is not None:
            return pref_enabled
        if env_enabled is not None:
            return env_enabled
        return True

    def _resolve_max_turn_uncached_input_tokens(self, prefs: dict | None = None) -> int:
        limit = self.DEFAULT_MAX_TURN_UNCACHED_INPUT_TOKENS
        raw_env = os.environ.get("PARTICRAFT_MAX_TURN_UNCACHED_INPUT_TOKENS")
        if raw_env is not None and raw_env.strip():
            with suppress(ValueError, OverflowError):
                parsed_f = float(raw_env.strip())
                if math.isfinite(parsed_f) and int(parsed_f) >= 0:
                    limit = int(parsed_f)
        if prefs is None and self.store:
            prefs = self.store.preferences()
        if isinstance(prefs, dict) and "PARTICRAFT_MAX_TURN_UNCACHED_INPUT_TOKENS" in prefs:
            pref_val = prefs.get("PARTICRAFT_MAX_TURN_UNCACHED_INPUT_TOKENS")
            if isinstance(pref_val, (int, float)) and not isinstance(pref_val, bool) and math.isfinite(pref_val):
                if int(pref_val) >= 0:
                    limit = int(pref_val)
            elif isinstance(pref_val, str) and pref_val.strip():
                with suppress(ValueError, OverflowError):
                    parsed_pf = float(pref_val.strip())
                    if math.isfinite(parsed_pf) and int(parsed_pf) >= 0:
                        limit = int(parsed_pf)
        return limit

    def _has_interactive_rpc(self, session: Session | None = None) -> bool:
        if session is not None and session.metadata.get("scheduleId"):
            return False
        if self._token_budget_confirm_handler is not None:
            return True
        if self._interactive_rpc is not None:
            return bool(self._interactive_rpc)
        return bool(self.initialized and self.requests)

    async def _request_token_budget_confirmation(
        self,
        session: Session,
        *,
        threshold_tokens: int,
        current_tokens: int,
    ) -> str:
        prompt_text = (
            f"当前对话 Token 消耗已超 {_fmt_token_count(threshold_tokens)}"
            f"（本轮已消耗 {_fmt_token_count(current_tokens)}），是否继续？"
        )
        request_params = {
            "sessionId": session.id,
            "toolCall": {
                "toolCallId": f"token-budget-{uuid4().hex[:8]}",
                "title": "token_budget_confirmation",
                "prompt": prompt_text,
                "content": [{"type": "content", "content": {"type": "text", "text": prompt_text}}],
                "rawInput": {
                    "thresholdTokens": threshold_tokens,
                    "currentTokens": current_tokens,
                },
            },
            "options": [
                {"optionId": "allow_once", "name": "继续", "kind": "allow_once"},
                {"optionId": "allow_always", "name": "本对话不再提示", "kind": "allow_always"},
                {"optionId": "reject_once", "name": "暂停并汇总", "kind": "reject_once"},
            ],
        }
        if self._token_budget_confirm_handler is not None:
            resp = self._token_budget_confirm_handler(session, request_params)
            if inspect.isawaitable(resp):
                resp = await resp
        else:
            req_id = f"perm-{uuid4()}"
            loop = asyncio.get_running_loop()
            fut: asyncio.Future = loop.create_future()
            self.client_requests[req_id] = fut
            self.send(
                id=req_id,
                method="session/request_permission",
                params=request_params,
            )
            try:
                resp = await fut
            finally:
                self.client_requests.pop(req_id, None)
        if isinstance(resp, str) and resp in {"allow_once", "allow_always", "reject_once", "cancelled"}:
            return resp
        if isinstance(resp, dict):
            outcome = resp.get("outcome")
            if isinstance(outcome, dict) and outcome.get("outcome") == "selected":
                opt = outcome.get("optionId")
                if opt in {"allow_once", "allow_always", "reject_once"}:
                    return str(opt)
        return "cancelled"

    @staticmethod
    def _uncached_input_tokens_from_usage(usage: object) -> int:
        if not isinstance(usage, dict):
            return 0
        raw_in = usage.get("inputTokens", usage.get("input_tokens", 0))
        raw_cache = usage.get("cacheReadTokens", usage.get("cache_read_tokens", 0))
        in_tok = int(raw_in) if isinstance(raw_in, int) and not isinstance(raw_in, bool) and raw_in > 0 else 0
        cache_tok = int(raw_cache) if isinstance(raw_cache, int) and not isinstance(raw_cache, bool) and raw_cache > 0 else 0
        return max(0, in_tok - cache_tok)

    def _resolve_max_turns(self, prefs: dict | None = None) -> int:
        max_turns = self.MAX_TURN_REQUESTS
        if "MAX_TURN_REQUESTS" not in self.__dict__:
            cur_env = os.environ.get("PARTICRAFT_MAX_TURN_REQUESTS")
            if cur_env != self._BOOT_MAX_TURN_REQUESTS_ENV:
                with suppress(ValueError):
                    max_turns = int(cur_env or "0")
        if prefs is None and self.store:
            prefs = self.store.preferences()
        if prefs is not None:
            pref_turns = prefs.get("PARTICRAFT_MAX_TURNS")
            if isinstance(pref_turns, (int, float)) and not isinstance(pref_turns, bool) and int(pref_turns) >= 0 and pref_turns >= 0:
                max_turns = int(pref_turns)
        return max_turns

    def _record_model_usage(
        self,
        session: Session,
        inference: dict | None,
        *,
        created_timestamp: int,
        usage: dict | None,
        user_action_id: str | None,
        model_turn_id: str,
        trigger_reason: str,
        segments: dict[str, int] | None,
        attempts: list[dict[str, object]] | None = None,
        run_usage: _RunUsage | None = None,
    ) -> None:
        resolved_m = (
            (inference.get("resolvedModel") or inference.get("requestedModel") or inference.get("model"))
            if isinstance(inference, dict)
            else None
        ) or session.metadata.get("modelId")
        resolved_p = (
            inference.get("provider") if isinstance(inference, dict) else None
        ) or session.metadata.get("providerId")
        attempt_list = list(attempts) if isinstance(attempts, list) and attempts else [
            {"attempt_id": str(uuid4()), "retry_reason": None}
        ]
        # The last returned usage and the last stream snapshot describe the same request.
        unique = {}
        for attempt in attempt_list:
            att_id = str(attempt.get("attempt_id") or uuid4())
            unique[att_id] = {**unique.get(att_id, {}), **attempt}
        final_id = next(reversed(unique))
        for att_id, attempt in unique.items():
            snapshot = dict(attempt.get("usage") or {})
            if att_id == final_id and usage:
                snapshot.update(usage)
            att_reason = str(attempt.get("retry_reason") or trigger_reason)
            att_segments = segments
            if segments and attempt.get("include_images") is False:
                text_bytes = sum(v for k, v in segments.items() if k.endswith("_bytes"))
                att_segments = dict(segments, image_count=0, est_input_tokens=estimate_input_tokens(text_bytes))
            if run_usage is not None:
                key = (model_turn_id, att_id)
                if key in run_usage.seen:
                    continue
                run_usage.seen.add(key)
                if snapshot:
                    run_usage.reported = merge_usage(run_usage.reported, snapshot)
                elif (estimate := (att_segments or {}).get("est_input_tokens")) is not None:
                    run_usage.estimated_input = (run_usage.estimated_input or 0) + estimate
            if not self.store:
                continue
            try:
                self.store.record_usage(
                    session.id,
                    model=resolved_m,
                    provider=resolved_p,
                    created_timestamp=created_timestamp,
                    usage=snapshot or None,
                    user_action_id=user_action_id,
                    model_turn_id=model_turn_id,
                    attempt_id=att_id,
                    trigger_reason=att_reason,
                    segments=att_segments,
                )
            except sqlite3.Error:
                pass

    async def _run_model(
        self,
        session: Session,
        model: Model,
        *,
        turn_created: int | None = None,
        user_action_id: str | None = None,
        is_await_resume: bool = False,
    ) -> str:
        # Keep the legacy ACP notification sequence for unrelated model adapters.
        reporting = (getattr(model, "reports_turn_status", False) is True
                     or session.metadata.get("providerId") == "chatgpt_codex")
        started = timestamp()
        user_id = user_action_id or next(
            (m.get("_message_id") for m in reversed(session.messages) if m.get("role") == "user"),
            None,
        )
        turn = dict(runId=str(uuid4()), userMessageId=user_id, state="waiting", reason="awaiting_model",
                    startedAt=started, at=started, modelRound=0, toolRounds=0, toolFailures=0,
                    recoveredToolErrors=0, recoverable=False, hasFinalReply=False)
        run_usage = _RunUsage()
        terminal = reporting or isinstance(model, Model)
        checkpoint = {"sessionUpdate": "session_info_update", "_meta": {"particraft": {"turnStatus": turn}}}
        if reporting:
            session.history.append(checkpoint)
        try:
            stop = await self._model_rounds(
                session,
                model,
                turn,
                reporting,
                turn_created,
                run_usage,
                user_action_id=user_id,
                is_await_resume=is_await_resume,
            )
            if turn["state"] == "waiting":
                if stop == "end_turn":
                    turn.update(state="completed", reason=stop, hasFinalReply=True)
                else:
                    turn.update(state="failed", reason=stop, recoverable=stop != "refusal")
            turn.update(stopReason=stop)
            return stop
        except asyncio.CancelledError:
            if session.cancel_requested:
                turn.update(state="cancelled", reason="user_cancelled", stopReason="cancelled")
            else:
                turn.update(state="missing_reply", reason="host_interrupted", stopReason="interrupted", recoverable=True)
            raise
        except Exception as exc:
            data = getattr(exc, "data", None) or {}
            reason = data.get("reason") if isinstance(data, dict) else None
            missing = reason in {"empty_output", "stream_incomplete", "stream_disconnected", "stream_timeout"}
            turn.update(state="missing_reply" if missing else "failed",
                        reason=reason if missing or reason in {"credits_exhausted", "rate_limited"} else "model_error",
                        recoverable=True, stopReason="error")
            if missing and turn.get("submissionState") == "not_submitted":
                exc.args = (f"{exc} 校验已通过，尚未提交计算。",)
            if isinstance(exc, ModelError) and terminal:
                exc.data = {**data, "turnStatus": turn}
            if not isinstance(exc, (ModelError, RpcError, ToolError, StoreConflict, sqlite3.Error)):
                raise RpcError(-32603, "本轮执行异常，已保留工具记录。请核对当前进度后继续。",
                               data={"turnStatus": turn}) from exc
            raise
        finally:
            if terminal:
                turn["at"] = turn["endedAt"] = timestamp()
                if reporting:
                    session.history.remove(checkpoint)
                meta = {"activeRunId": None, "completedRunId": turn["runId"], "runId": turn["runId"],
                        "turnStatus": dict(turn), "usage": run_usage.reported,
                        "usageBreakdown": run_usage.breakdown()}
                title = {"title": session.title} if session.title and session.metadata.get("autoTitled") else {}
                fields = {**title, "_meta": {"particraft": meta}}
                session.history.append({"sessionUpdate": "session_info_update", **fields})
                self.save(session)
                self.update(session, "session_info_update", **fields)

    async def _model_rounds(
        self,
        session,
        model,
        turn,
        reporting,
        turn_created,
        run_usage: _RunUsage,
        *,
        user_action_id: str | None = None,
        is_await_resume: bool = False,
    ):
        if session.provider_scope != model.replay_scope:
            session.provider_replay.clear()
            session.provider_scope = model.replay_scope
        session.keep_deepseek_replay = getattr(model, "deepseek", False) is True

        def remember_replay(row, replay):
            if replay is None:
                return
            if getattr(model, "protocol", None) == "gemini":
                # SessionStore serializes message-private fields alongside tool_calls.
                row["_gemini_parts"] = replay
                row["_gemini_scope"] = list(model.replay_scope[:4])
            else:
                session.provider_replay[id(row)] = replay

        receipts: dict[str, _ToolReceipt] = {}
        consecutive_failures = 0
        same_failure_count = 0
        last_failure = None
        truncation_feedback = None
        truncation_count = 0

        def track_failure(signature: tuple | None) -> None:
            nonlocal last_failure, consecutive_failures, same_failure_count
            if signature is None:
                consecutive_failures = same_failure_count = 0
            else:
                consecutive_failures += 1
                same_failure_count = same_failure_count + 1 if signature == last_failure else 1
            last_failure = signature

        correction = (
            "连续工具调用失败。请先读取错误及 field_corrections。现成算例使用 import_solver_case，"
            "根据 CAD 组装使用 compose_solver_case。核实参数或当前项目状态后再调用工具，避免重复同一失败操作。"
        )
        stop_reasons = {"stop": "end_turn", "length": "max_tokens", "content_filter": "refusal"}
        run_id = turn["runId"]
        turn_context = TurnContext()
        announced_run = reporting
        pending_failures = Counter()
        uncertain = {}
        unknown_submit = None
        unknown_compose = None

        def unconfirmed(function):
            tool = session.tools.get(function.get("name"))
            if unknown_submit is not None and tool and tool.name in _SUBMIT_TOOLS:
                # A changed title or a newly invented key must not create a second job.
                return unknown_submit
            if unknown_compose is not None and function.get("name") == unknown_compose.function["name"]:
                # A replan cannot authorize another write, even under a fresh key.
                return replace(unknown_compose, function=function)
            return uncertain.get(_call_key(function))

        def note_receipt(receipt):
            nonlocal unknown_submit, unknown_compose
            name = receipt.function.get("name")
            tool = session.tools.get(name)
            operation = tool.name if tool else name
            if receipt.failure:
                turn["toolFailures"] += 1
                pending_failures[operation] += 1
            elif receipt.confirmed:
                recovered = {operation}
                validation_tools = {"import_solver_case", "compose_solver_case", "validate_solver_input"}
                if operation in validation_tools and turn.get("validationId"):
                    recovered.update(validation_tools)
                turn["recoveredToolErrors"] += sum(pending_failures.pop(key, 0) for key in recovered)
            key = _call_key(receipt.function)
            if not receipt.confirmed and receipt.effect is _Effect.MAY_WRITE and key is not None:
                uncertain[key] = receipt
                if operation in _SUBMIT_TOOLS:
                    unknown_submit = receipt
                if receipt.studio_compose:
                    unknown_compose = receipt

        inference = self._inference_meta(session, model)
        base_created = turn_created if turn_created is not None else self._next_created(session)

        def chunk_meta(msg_created: int, *, include_inference: bool = False, extra: dict | None = None) -> dict:
            pc_meta: dict[str, object] = {"created": msg_created, "runId": run_id, "activeRunId": run_id}
            if reporting:
                pc_meta["messageChannel"] = "commentary"
            if include_inference and inference:
                pc_meta["inference"] = dict(inference)
            if extra:
                pc_meta.update(extra)
            return {"particraft": pc_meta}

        def emit_thought_update(summary) -> None:
            nonlocal announced_run
            if not announced_run:
                announced_run = True
                self.update(session, "session_info_update", _meta={"particraft": {"activeRunId": run_id}})
            pc_meta: dict[str, object] = {"activeRunId": run_id}
            if summary.current or summary.steps:
                pc_meta["thinkingSummary"] = {
                    "current": summary.current,
                    "steps": list(summary.steps),
                }
            self.update(
                session,
                "agent_thought_chunk",
                content={"type": "text", "text": ""},
                _meta={"particraft": pc_meta},
            )

        def apply_resolved_model(turn_result: object) -> bool:
            echoed = getattr(turn_result, "resolved_model", None)
            if isinstance(echoed, str) and echoed.strip():
                cleaned = echoed.strip()
                changed = inference.get("resolvedModel") != cleaned
                inference["resolvedModel"] = cleaned
                return changed
            return False

        def emit_turn_usage(target_message_id: str, msg_created: int, *, force_inference: bool = False) -> None:
            turn_usage = run_usage.reported
            if turn_usage or reporting or force_inference:
                tail: dict[str, object] = {}
                if turn_usage:
                    tail["usage"] = dict(turn_usage)
                    in_tok = int(turn_usage.get("inputTokens") or 0)
                    cache_tok = int(turn_usage.get("cacheReadTokens") or 0)
                    out_tok = int(turn_usage.get("outputTokens") or 0)
                    tot_tok = int(turn_usage.get("totalTokens") or (in_tok + out_tok))
                    uncached_tok = max(0, in_tok - cache_tok)
                    tail["usageBreakdown"] = {
                        "inputTokens": in_tok,
                        "uncachedInputTokens": uncached_tok,
                        "cacheReadTokens": cache_tok,
                        "outputTokens": out_tok,
                        "totalTokens": tot_tok,
                    }
                    turn["uncachedInputTokens"] = uncached_tok
                    turn["cacheReadTokens"] = cache_tok
                if reporting and turn["state"] == "waiting":
                    tail["messageChannel"] = "final"
                self.update(
                    session,
                    "agent_message_chunk",
                    messageId=target_message_id,
                    content={"type": "text", "text": ""},
                    _meta=chunk_meta(msg_created, include_inference=True, extra=tail),
                )

        async def metered_call(*args, reason, segments, model_id, created, **kwargs):
            attempts = []
            token = active_attempts.set(attempts)
            result = None
            try:
                result = await call_model(*args, **kwargs)
                return result, apply_resolved_model(result)
            finally:
                active_attempts.reset(token)
                if attempts or result is not None:
                    self._record_model_usage(
                        session, inference, created_timestamp=created, usage=getattr(result, "usage", None),
                        user_action_id=user_action_id or turn.get("userMessageId"),
                        model_turn_id=model_id, trigger_reason=reason, segments=segments,
                        attempts=attempts or getattr(result, "attempts", None), run_usage=run_usage,
                    )

        async def call_model(messages: list[dict], tools: list[dict], emit, on_thought, tool_executor=None):
            turn.update(modelRound=turn["modelRound"] + 1, reason="awaiting_model", at=timestamp())
            if reporting:
                self.save(session)
                self.update(session, "session_info_update",
                            _meta={"particraft": {"activeRunId": run_id, "turnStatus": dict(turn)}})
            replay = {id(row): session.provider_replay[id(row)] for row in messages if id(row) in session.provider_replay}
            if getattr(model, "handles_tool_loop", False):
                return await model.complete(
                    messages,
                    tools,
                    emit,
                    replay=replay,
                    on_thought=on_thought,
                    tool_executor=tool_executor,
                    cwd=session.cwd or None,
                    reset_text_on_tool_call=True,
                )
            if isinstance(model, Model) or getattr(model, "supports_thought_callback", False):
                return await model.complete(
                    messages, tools, emit, replay=replay, on_thought=on_thought
                )
            return await model.complete(messages, tools, emit, replay=replay)

        mode = self._assistant_mode(session)
        threshold = None
        prefs = self.store.preferences() if self.store else None
        if prefs is not None:
            threshold = prefs.get("PARTICRAFT_AUTO_COMPACT_THRESHOLD")
        max_turns = self._resolve_max_turns(prefs)
        token_budget_prompt_enabled = self._resolve_token_budget_prompt_enabled(prefs)
        max_uncached_tokens = (
            self._resolve_max_turn_uncached_input_tokens(prefs)
            if token_budget_prompt_enabled
            else 0
        )
        next_uncached_prompt_at = (
            0
            if (
                not token_budget_prompt_enabled
                or max_uncached_tokens <= 0
                or session.metadata.get("tokenBudgetPromptMuted") is True
            )
            else max_uncached_tokens
        )
        paused_threshold_tokens = max_uncached_tokens
        turn_uncached_input_tokens = 0
        uncached_budget_exceeded = False

        python_seen = {}
        is_schedule = bool(session.metadata.get("scheduleId"))
        try:
            for round_index in (range(max_turns) if max_turns > 0 else count()):
                message_id = str(uuid4())
                msg_created = max(base_created, int(time.time()))
                summarizer = ThinkingSummarizer()
                visible_started = False
                partial_text: list[str] = []

                async def emit(text: str):
                    nonlocal visible_started
                    first_chunk = not visible_started
                    visible_started = True
                    partial_text.append(text)
                    self.update(
                        session,
                        "agent_message_chunk",
                        messageId=message_id,
                        content={"type": "text", "text": text},
                        _meta=chunk_meta(msg_created, include_inference=first_chunk),
                    )

                async def on_thought(thought: str):
                    if visible_started:
                        return
                    summary = summarizer.feed(thought)
                    if summary is not None:
                        emit_thought_update(summary)

                async def codex_tool_executor(call_id: str, tool_name: str, raw_arguments: object) -> dict:
                    nonlocal message_id, msg_created, visible_started, summarizer
                    parsed_args = parse_tool_arguments(raw_arguments)
                    if parsed_args is not None:
                        args_str = json.dumps(parsed_args, ensure_ascii=False)
                    elif isinstance(raw_arguments, str):
                        args_str = raw_arguments
                    else:
                        args_str = json.dumps(raw_arguments, ensure_ascii=False)
                    call_obj = {
                        "id": call_id,
                        "type": "function",
                        "function": {"name": tool_name, "arguments": args_str},
                    }
                    step_text = "".join(partial_text)
                    step_assistant: dict[str, object] = {
                        "role": "assistant",
                        "content": step_text,
                        "tool_calls": [call_obj],
                        "_created": msg_created,
                        "_message_id": message_id,
                    }
                    if inference:
                        step_assistant["_inference"] = dict(inference)
                    session.messages.append(step_assistant)
                    tool_resp: dict[str, object] = {
                        "role": "tool",
                        "tool_call_id": call_id,
                        "content": json.dumps({"outcome": "not_dispatched"}),
                        "_created": msg_created,
                    }
                    session.messages.append(tool_resp)

                    # Rotate ACP message stream anchor for any assistant text emitted after this tool call
                    partial_text.clear()
                    visible_started = False
                    message_id = str(uuid4())
                    summarizer = ThinkingSummarizer()

                    receipt = receipts.get(call_id)
                    if receipt and _call_key(receipt.function) != _call_key(call_obj["function"]):
                        raise ModelError("The model reused a tool call ID for different arguments")
                    receipt = receipt or unconfirmed(call_obj["function"])
                    if receipt:
                        receipt.replay_into(tool_resp)
                    else:
                        turn.update(toolRounds=turn["toolRounds"] + 1, reason="awaiting_tool", at=timestamp())
                        receipt = await self._call(
                            session, call_obj, tool_resp, created=msg_created, inference=inference,
                            python_seen=python_seen,
                            turn=turn if reporting else None,
                        )
                        note_receipt(receipt)
                    receipts[call_id] = receipt
                    turn.update(reason="awaiting_model", at=timestamp())
                    msg_created = max(msg_created, int(time.time()))
                    return {
                        "text": compile_context(session, model)[-1]["content"],
                        "images": tool_resp.get("_images") or [],
                        "success": receipt.failure is None,
                    }

                instructions = build_system_instructions(session, mode)
                active_tools = definitions(session, mode, tool_filter=lambda tool: self._tool_enabled(session, tool))
                model_messages = compile_context(session, model, threshold=threshold,
                                                 prefix=(instructions, active_tools), turn_context=turn_context)
                for feedback in (correction if consecutive_failures >= 2 else None, truncation_feedback):
                    if feedback:
                        model_messages.append({"role": "user", "content": "<turn-context>" + feedback + "</turn-context>"})
                model_turn_id = str(uuid4())
                round_trigger = classify_trigger_reason(
                    round_index=round_index,
                    is_schedule=is_schedule,
                    is_await_resume=is_await_resume,
                    is_correction=consecutive_failures >= 2,
                    is_truncation_continue=bool(truncation_feedback),
                )
                round_segments = measure_request_segments(instructions, active_tools, model_messages)
                try:
                    result, resolved_changed = await metered_call(
                        instructions + model_messages,
                        active_tools,
                        emit,
                        on_thought,
                        reason=round_trigger, segments=round_segments, model_id=model_turn_id, created=msg_created,
                        tool_executor=codex_tool_executor if getattr(model, "handles_tool_loop", False) else None,
                    )
                except asyncio.CancelledError:
                    if partial_text and session.cancel_requested:
                        partial_assistant: dict[str, object] = {
                            "role": "assistant",
                            "content": "".join(partial_text) + "\n\n[Generation stopped by user]",
                            "_created": msg_created,
                            "_message_id": message_id,
                        }
                        if inference:
                            partial_assistant["_inference"] = dict(inference)
                        session.messages.append(partial_assistant)
                    raise
                call_usage = getattr(result, "usage", None)
                turn_uncached_input_tokens += self._uncached_input_tokens_from_usage(call_usage)
                if not result.calls and not getattr(result, "truncation_feedback", None):
                    if not (result.content or "").strip():
                        reason = "empty_output" if result.finish_reason == "stop" else "stream_incomplete"
                        raise ModelError("模型未给出最终答复。工具回执已保留，请核对进度后继续。",
                                         data={"reason": reason, "stopReason": result.finish_reason})
                    if reporting and not visible_started:
                        await emit(result.content)
                assistant_content: str | None
                if result.calls:
                    assistant_content = result.content or ""
                else:
                    assistant_content = result.content or None
                assistant: dict[str, object] = {
                    "role": "assistant",
                    "content": assistant_content,
                    "_created": msg_created,
                    "_message_id": message_id,
                }
                if inference:
                    assistant["_inference"] = dict(inference)
                for call in result.calls:
                    receipt = receipts.get(call["id"])
                    if receipt and receipt.function != call["function"]:
                        key = _call_key(call["function"])
                        if key is None or key != _call_key(receipt.function):
                            raise ModelError("The model reused a tool call ID for different arguments")
                if result.calls:
                    assistant["tool_calls"] = result.calls
                if result.calls or result.content:
                    session.messages.append(assistant)
                    remember_replay(assistant, result.replay)
                truncation_feedback = getattr(result, "truncation_feedback", None)
                if truncation_feedback:
                    truncation_count += 1
                    if truncation_count < 3:
                        continue
                    await emit(truncation_feedback)
                    assistant["content"] = (assistant_content or "") + truncation_feedback
                    if not result.content:
                        session.messages.append(assistant)
                    turn.update(state="failed", reason="max_tokens", recoverable=True)
                    emit_turn_usage(message_id, msg_created, force_inference=resolved_changed)
                    return "max_tokens"
                if not result.calls:
                    if result.finish_reason != "stop":
                        turn.update(state="failed", reason=stop_reasons.get(result.finish_reason, "stream_incomplete"),
                                    recoverable=result.finish_reason != "content_filter")
                    if visible_started:
                        emit_turn_usage(message_id, msg_created, force_inference=resolved_changed)
                    return stop_reasons[result.finish_reason]
                decision = None
                if (
                    next_uncached_prompt_at > 0
                    and session.metadata.get("tokenBudgetPromptMuted") is not True
                    and turn_uncached_input_tokens >= next_uncached_prompt_at
                ):
                    prompt_threshold = next_uncached_prompt_at
                    decision = "reject_once"
                    if self._has_interactive_rpc(session):
                        if reporting:
                            turn.update(reason="awaiting_approval", at=timestamp())
                            self.update(
                                session,
                                "session_info_update",
                                checkpoint=True,
                                _meta={"particraft": {"activeRunId": run_id, "turnStatus": dict(turn)}},
                            )
                        decision = await self._request_token_budget_confirmation(
                            session,
                            threshold_tokens=prompt_threshold,
                            current_tokens=turn_uncached_input_tokens,
                        )
                    if decision == "allow_once":
                        next_uncached_prompt_at += max_uncached_tokens
                        while next_uncached_prompt_at <= turn_uncached_input_tokens:
                            next_uncached_prompt_at += max_uncached_tokens
                    elif decision == "allow_always":
                        session.metadata["tokenBudgetPromptMuted"] = True
                        next_uncached_prompt_at = 0
                        self.save(session)
                    else:
                        uncached_budget_exceeded = True
                        paused_threshold_tokens = prompt_threshold
                        budget_msg = (
                            f"单轮累计未缓存输入 Token（{turn_uncached_input_tokens}）已达保护阈值（{prompt_threshold}），"
                            "后续工具调用已暂停，转为汇总当前已完成进度并请求用户确认后继续。"
                        )
                        for call in result.calls:
                            session.messages.append({
                                "role": "tool",
                                "tool_call_id": call["id"],
                                "content": json.dumps(
                                    {
                                        "outcome": "not_dispatched",
                                        "reason": "turn_uncached_token_budget_exceeded",
                                        "message": budget_msg,
                                    },
                                    ensure_ascii=False,
                                ),
                                "_created": msg_created,
                            })
                        break
                turn.update(toolRounds=turn["toolRounds"] + 1, reason="awaiting_tool", at=timestamp())
                if reporting and decision in ("allow_once", "allow_always"):
                    self.update(session, "session_info_update",
                                _meta={"particraft": {"activeRunId": run_id, "turnStatus": dict(turn)}})
                recovery = None
                if truncation_count:
                    recovery = _RecoveryWindow(result.calls, receipts)
                    truncation_count = 0
                # A persisted assistant tool-call message must have a response for every call in its batch.
                responses = {
                    call["id"]: {
                        "role": "tool",
                        "tool_call_id": call["id"],
                        "content": json.dumps({"outcome": "not_dispatched"}),
                        "_created": msg_created,
                    }
                    for call in result.calls
                }
                session.messages.extend(responses.values())
                for call in result.calls:
                    call_id = call["id"]
                    response = responses[call_id]
                    receipt = receipts.get(call_id)
                    if not receipt:
                        receipt = unconfirmed(call["function"])
                    if recovery and not receipt:
                        receipt = recovery.take(call["function"])
                    if receipt:
                        receipt.replay_into(response)
                    else:
                        receipt = await self._call(
                            session, call, response, created=msg_created, inference=inference,
                            python_seen=python_seen if len(result.calls) == 1 else None,
                            turn=turn if reporting else None,
                        )
                        note_receipt(receipt)
                        if recovery:
                            recovery.after_dispatch(receipt)
                        # Only a new dispatch can advance or reset either failure streak.
                        if receipt.effect is not _Effect.NOT_DISPATCHED:
                            track_failure(receipt.failure)
                    receipts[call_id] = receipt
                    if receipt.continuation_superseded:
                        return "end_turn"
                    # An unknown outcome still blocks this batch, even on replay.
                    if same_failure_count >= 6 or not receipt.confirmed:
                        break
                if same_failure_count >= 6:
                    turn.update(state="failed", reason="tool_error", recoverable=True)
                    diagnostic = (
                        f"工具 {last_failure[0]} 已连续六次返回相同的错误，本轮工具调用已停止。"
                        f"{last_failure[1]}。请检查现成算例的路径与资产，或按最近一次 field_corrections 修正后继续。"
                    )
                    message_id = str(uuid4())
                    visible_started = False
                    await emit(diagnostic)
                    session.messages.append({
                        "role": "assistant", "content": diagnostic,
                        "_created": msg_created, "_message_id": message_id,
                    })
                    emit_turn_usage(message_id, msg_created)
                    return "end_turn"
            wrap_message_id = str(uuid4())
            wrap_created = max(base_created, int(time.time()))
            wrap_summarizer = ThinkingSummarizer()
            wrap_visible_started = False

            async def emit_wrap(text: str):
                nonlocal wrap_visible_started
                first_chunk = not wrap_visible_started
                wrap_visible_started = True
                self.update(
                    session,
                    "agent_message_chunk",
                    messageId=wrap_message_id,
                    content={"type": "text", "text": text},
                    _meta=chunk_meta(wrap_created, include_inference=first_chunk),
                )

            async def on_wrap_thought(thought: str):
                if wrap_visible_started:
                    return
                summary = wrap_summarizer.feed(thought)
                if summary is not None:
                    emit_thought_update(summary)

            instructions = build_system_instructions(session, mode)
            wrap_directive = (
                f"<turn-context>本轮工具循环累计未缓存输入 Token（{turn_uncached_input_tokens}）已达到单轮保护阈值（{paused_threshold_tokens}），"
                "后续工具调用已自动暂停。请停止调用工具，简明向用户汇报当前已完成进度与卡点，并请求用户确认后继续。</turn-context>"
                if uncached_budget_exceeded
                else "<turn-context>本轮工具调用次数已达上限，请停止调用工具，简明说明已完成的工作、当前状态及未完成部分。</turn-context>"
            )
            wrap_messages = flatten_tool_history_for_no_tools([
                *compile_context(session, model, threshold=threshold,
                                 prefix=(instructions, active_tools), turn_context=turn_context),
                {
                    "role": "user",
                    "content": wrap_directive,
                },
            ])
            wrap_model_turn_id = str(uuid4())
            wrap_segments = measure_request_segments(instructions, [], wrap_messages)
            wrap, wrap_resolved_changed = await metered_call(
                instructions + wrap_messages, [], emit_wrap, on_wrap_thought,
                reason="wrap", segments=wrap_segments, model_id=wrap_model_turn_id, created=wrap_created,
            )
            turn.update(state="failed", reason="tool_limit", recoverable=True)
            if uncached_budget_exceeded:
                turn.update(
                    uncachedTokenBudgetExceeded=True,
                    turnUncachedInputTokens=turn_uncached_input_tokens,
                    maxTurnUncachedInputTokens=paused_threshold_tokens,
                )
            if (wrap.content or "").strip():
                if reporting and not wrap_visible_started:
                    await emit_wrap(wrap.content)
                assistant = {
                    "role": "assistant",
                    "content": wrap.content,
                    "_created": wrap_created,
                    "_message_id": wrap_message_id,
                }
                if inference:
                    assistant["_inference"] = dict(inference)
                session.messages.append(assistant)
                remember_replay(assistant, wrap.replay)
                if wrap_visible_started:
                    emit_turn_usage(wrap_message_id, wrap_created, force_inference=wrap_resolved_changed)
                return stop_reasons.get(wrap.finish_reason, "max_turn_requests")
            fallback = (
                f"本轮累计未缓存输入已达保护阈值（{turn_uncached_input_tokens} / {paused_threshold_tokens} tokens），已暂停后续工具调用。已生成的中间结果已保留，请确认当前进度后回复“继续”接着完成。"
                if uncached_budget_exceeded
                else "已达到单轮工具调用上限，未能继续执行后续步骤。已生成的中间结果已保留，请发送“继续”或具体指令接着完成。"
            )
            await emit_wrap(fallback)
            emit_turn_usage(wrap_message_id, wrap_created, force_inference=wrap_resolved_changed)
            session.messages.append({
                "role": "assistant",
                "content": fallback,
                "_created": wrap_created,
                "_message_id": wrap_message_id,
            })
            return "max_turn_requests"
        finally:
            if session.title_task and not session.title_task.done():
                with suppress(TimeoutError, Exception):
                    await asyncio.wait_for(asyncio.shield(session.title_task), timeout=0.15 if reporting else 1.5)
            if announced_run and not reporting and not isinstance(model, Model):
                info_kwargs: dict[str, object] = {"_meta": {"particraft": {
                    "activeRunId": None, "completedRunId": run_id, "runId": run_id,
                }}}
                if session.title and session.metadata.get("autoTitled"):
                    info_kwargs["title"] = session.title
                self.update(session, "session_info_update", **info_kwargs)

    async def shutdown(self):
        self._clear_read_binding()
        for task in list(self.requests.values()):
            if not task.done() and not task.cancelling():
                task.cancel()
        await asyncio.gather(*self.requests.values(), return_exceptions=True)
        await asyncio.gather(*(session.close() for session in self.sessions.values()))
