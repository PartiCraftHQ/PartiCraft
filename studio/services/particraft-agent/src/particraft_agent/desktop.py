"""PartiCraft desktop configuration and session extensions."""

import asyncio
import ctypes
from ctypes import wintypes
import math
import os
from pathlib import Path
from urllib.parse import urlsplit

from .agent import RpcError, Session
from .codex_subscription import CODEX_PLAN_BADGES
from .history_window import session_preview
from .model import Model
from .providers import PROVIDERS, ProviderRegistry
from .reasoning import DEPTHS
from .store import timestamp


class DataBlob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]


def protect(data: bytes, encrypt: bool) -> bytes:
    if os.name != "nt":
        raise RpcError(-32000, "Credential storage requires the Windows user profile")
    source = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    supplied, result = DataBlob(len(data), source), DataBlob()
    crypt = ctypes.windll.crypt32
    operation = crypt.CryptProtectData if encrypt else crypt.CryptUnprotectData
    if not operation(ctypes.byref(supplied), None, None, None, None, 1, ctypes.byref(result)):
        raise RpcError(-32000, "The Windows credential store could not be accessed")
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.cast(result.data, ctypes.c_void_p))


THINKING_EFFORT_CANONICAL_KEY = "particraftThinkingEffort"
THINKING_EFFORT_LEGACY_KEYS = ("thinking_effort",)


def _wrap_preference_reader(read_preference):
    if read_preference is None:
        return None

    def reader(key: str):
        if key in ("thinking_effort", THINKING_EFFORT_CANONICAL_KEY):
            val = read_preference(THINKING_EFFORT_CANONICAL_KEY)
            if val is None:
                val = read_preference("thinking_effort")
            return val
        return read_preference("particraftServiceTier" if key == "service_tier" else key)

    return reader


_RETIRED_BUILTIN_SKILLS: frozenset[str] = frozenset()


def _parse_skill_frontmatter(raw_text: str, fallback_name: str) -> tuple[str, str]:
    name = fallback_name
    description = ""
    stripped = raw_text.lstrip("\ufeff")
    if not stripped.startswith("---"):
        return name, description
    lines = stripped.splitlines()
    end_idx = -1
    for idx in range(1, min(len(lines), 80)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break
    if end_idx < 0:
        return name, description

    current_key = ""
    folded_parts: list[str] = []
    for line in lines[1:end_idx]:
        if current_key and (line.startswith("  ") or line.startswith("\t")):
            folded_parts.append(line.strip())
            continue
        if current_key and folded_parts:
            joined = " ".join(folded_parts).strip()
            if current_key == "description":
                description = joined
            elif current_key == "name" and joined:
                name = joined
            current_key = ""
            folded_parts = []
        if ":" not in line:
            continue
        k, _, v = line.partition(":")
        key = k.strip().lower()
        val = v.strip().strip('"').strip("'")
        if key in {"name", "description"}:
            if val in {">", ">-", "|", "|-", ""}:
                current_key = key
                folded_parts = []
            elif key == "name" and val:
                name = val
            elif key == "description":
                description = val
    if current_key and folded_parts:
        joined = " ".join(folded_parts).strip()
        if current_key == "description":
            description = joined
        elif current_key == "name" and joined:
            name = joined
    return name, description


def _read_skill_entry(
    skill_dir: Path,
    *,
    source_type: str,
    synthetic_path: str | None = None,
    is_global: bool = True,
    writable: bool = False,
) -> dict | None:
    skill_md = skill_dir / "SKILL.md"
    if not skill_md.is_file():
        return None
    try:
        content = skill_md.read_text(encoding="utf-8")
    except OSError:
        return None
    name, description = _parse_skill_frontmatter(content, skill_dir.name)
    supporting: list[str] = []
    try:
        for child in sorted(skill_dir.rglob("*")):
            if not child.is_file() or child.name == "SKILL.md":
                continue
            if "__pycache__" in child.parts or child.suffix.lower() == ".pyc":
                continue
            supporting.append(str(child.resolve()))
    except OSError:
        supporting = []
    return {
        "type": source_type,
        "name": name,
        "description": description,
        "content": content,
        "path": synthetic_path if synthetic_path is not None else str(skill_dir.resolve()),
        "global": is_global,
        "writable": writable,
        "supportingFiles": supporting,
    }


class DesktopExtensions:
    def __init__(self, client, state_dir: Path, model: Model | None, read_preference=None):
        self.state_dir = Path(state_dir)
        self.registry = ProviderRegistry(
            client, state_dir, model, protect, _wrap_preference_reader(read_preference)
        )
        self.dictation = None
        self.schedules = None

    def list_sources(self, params: dict) -> dict:
        req_type = params.get("type")
        if req_type not in (None, "builtinSkill", "skill"):
            return {"sources": []}

        runtime_env = os.environ.get("PARTICRAFT_RUNTIME_ROOT")
        builtin_roots: list[Path] = []
        if runtime_env:
            builtin_roots.append(Path(runtime_env) / "skills")
        else:
            for candidate in (
                self.state_dir.parent.parent / "runtime" / "skills",
                Path.cwd() / ".local" / "runtime" / "skills",
                Path.cwd() / "apps" / "studio" / "skills",
            ):
                if candidate.is_dir():
                    builtin_roots.append(candidate)
                    break

        bundled_names: set[str] = set()
        builtin_entries: list[dict] = []
        for b_root in builtin_roots:
            if not b_root.is_dir():
                continue
            for child in sorted(b_root.iterdir()):
                if not child.is_dir() or child.name in _RETIRED_BUILTIN_SKILLS or child.name in bundled_names:
                    continue
                entry = _read_skill_entry(
                    child,
                    source_type="builtinSkill",
                    synthetic_path=f"builtin://skills/{child.name}",
                    is_global=True,
                    writable=False,
                )
                if entry is not None:
                    bundled_names.add(child.name)
                    builtin_entries.append(entry)

        # Also check staged config/skills for active bundled skill `particraft-unified` if runtime/skills wasn't populated
        staged_unified = self.state_dir / "config" / "skills" / "particraft-unified"
        if "particraft-unified" not in bundled_names and staged_unified.is_dir():
            entry = _read_skill_entry(
                staged_unified,
                source_type="builtinSkill",
                synthetic_path="builtin://skills/particraft-unified",
                is_global=True,
                writable=False,
            )
            if entry is not None:
                bundled_names.add("particraft-unified")
                builtin_entries.append(entry)

        if req_type == "builtinSkill":
            return {"sources": builtin_entries}

        user_entries: list[dict] = []
        seen_user_dirs: set[Path] = set()
        config_skills = self.state_dir / "config" / "skills"
        if config_skills.is_dir():
            for child in sorted(config_skills.iterdir()):
                if not child.is_dir() or child.name in _RETIRED_BUILTIN_SKILLS or child.name in bundled_names:
                    continue
                resolved = child.resolve()
                if resolved in seen_user_dirs:
                    continue
                entry = _read_skill_entry(child, source_type="skill", is_global=True, writable=True)
                if entry is not None:
                    seen_user_dirs.add(resolved)
                    user_entries.append(entry)

        proj_dir_raw = params.get("projectDir")
        if isinstance(proj_dir_raw, str) and proj_dir_raw.strip():
            proj_path = Path(proj_dir_raw)
            if proj_path.is_absolute() and proj_path.is_dir():
                for rel_sub in (".particraft/skills", ".agents/skills"):
                    p_skills = proj_path / rel_sub
                    if not p_skills.is_dir():
                        continue
                    for child in sorted(p_skills.iterdir()):
                        if not child.is_dir() or child.name in _RETIRED_BUILTIN_SKILLS:
                            continue
                        resolved = child.resolve()
                        if resolved in seen_user_dirs:
                            continue
                        entry = _read_skill_entry(child, source_type="skill", is_global=False, writable=True)
                        if entry is not None:
                            seen_user_dirs.add(resolved)
                            user_entries.append(entry)

        if req_type == "skill":
            return {"sources": user_entries}
        return {"sources": [*builtin_entries, *user_entries]}

    def model_for(self, session=None):
        return self.registry.model_for(session)

    async def __call__(self, agent, method: str, params: dict):
        if method in {"config/read", "config/read-all", "config/upsert", "config/remove"}:
            return self.preferences(agent, method, params)
        if self.dictation and self.dictation.handles(method):
            return await self.dictation.dispatch(method, params)
        if self.schedules and method.startswith("schedules/"):
            return await self.schedules.dispatch(agent, method, params)
        if method in {"preferences/read", "preferences/save"}:
            return self.thinking_preferences(agent, method, params)
        if method == "providers/subscription-usage":
            windows, meta = await self.registry.codex.usage_report()
            configured = bool(meta.get("configured"))
            store = getattr(agent, "store", None)
            local = store.summarize_provider_windows("chatgpt_codex", (18000, 604800)) if configured and store else []
            return {"windows": windows, "configured": configured, "localWindows": local,
                    "quotaSource": "remote" if windows else ("local_ledger" if configured else "none"),
                    "unavailableReason": meta.get("unavailableReason")}
        if method == "providers/accounts":
            accounts = {}
            for provider, profile in self.registry.read()["providers"].items():
                if not profile.get("credential"):
                    continue
                try:
                    host = urlsplit(profile.get("base_url") or "").hostname
                except ValueError:
                    host = None
                accounts[provider] = {"apiKeyConfigured": True, "host": host}
            badge = agent.store.preferences().get("particraftCodexPlanBadge") if getattr(agent, "store", None) else None
            account = self.registry.codex.account_details(badge_override=badge)
            if account:
                accounts["chatgpt_codex"] = account
            return {"accounts": accounts}
        if method == "providers/canonical-model-info":
            provider, name = params.get("provider"), params.get("model")
            if not isinstance(provider, str) or not isinstance(name, str):
                raise RpcError(-32602, "A model and provider are required")
            identity = params.get("sessionId")
            record, _ = session_preview(agent, identity)
            metadata = record["metadata"] if record else None
            return {"modelInfo": None, "thinkingEffort": self.registry.thinking_capability(provider, name, metadata),
                    "serviceTier": self.registry.service_tier_capability(provider, name, metadata)}
        if method.startswith(("providers/", "defaults/")):
            return await self.registry.dispatch(method, params)
        if method == "sources/list":
            return self.list_sources(params)
        # These are inventories of optional services absent from this component.
        inventories = {
            "config/extensions/list": {"extensions": []},
            "session/extensions/list": {"extensions": []},
            "local-inference/models/list": {"models": []},
            "dictation/config": {"providers": {}},
            "dictation/models/list": {"models": []},
            "schedules/list": {"jobs": []},
        }
        if method in inventories:
            return inventories[method]
        session_id = params.get("sessionId")
        if method == "session/info":
            meta = params.get("_meta")
            window = meta.get("historyWindow") if isinstance(meta, dict) else None
            record, page = session_preview(agent, session_id, window)
            if record is None:
                raise RpcError(-32002, "Unknown session")
            info = agent.session_info(record)
            if page is not None:
                info["_meta"]["historyPage"] = page
            picked = self.registry.selection(record["metadata"])
            if picked["providerId"]:
                info["_meta"].update(picked)
                if picked.get("modelId"):
                    try:
                        _, effort = self.registry.thinking_settings(
                            picked["providerId"], picked["modelId"], record["metadata"]
                        )
                        if effort:
                            info["_meta"]["thinkingEffort"] = effort
                        _, tier = self.registry.service_tier_settings(
                            picked["providerId"], picked["modelId"], record["metadata"])
                        if tier:
                            info["_meta"]["serviceTier"] = tier
                    except Exception:
                        pass
            return {"session": info}
        if method == "session/export":
            record = agent.find_record(session_id) if isinstance(session_id, str) else None
            if record is None:
                raise RpcError(-32002, "Unknown session")
            fmt = str(params.get("format") or "json").lower()
            return {"data": _format_session_export(record, fmt)}
        session = agent.sessions.get(session_id) if isinstance(session_id, str) else None
        if method == "session/set_config_option":
            if session is None and isinstance(session_id, str) and agent.store:
                stored = agent.store.read(session_id)
                if stored:
                    session = Session(version=stored[0], **stored[1])
            if session is None:
                raise RpcError(-32002, "Unknown session")
            current = self.registry.selection(session.metadata)
            provider_id, model_id = current["providerId"], current["modelId"]
            option, value = params.get("configId"), params.get("value")
            if option == "provider":
                provider_id = value
                model_id = model_id if provider_id == current["providerId"] else None
            elif option == "model":
                model_id = value
            elif option not in ("thinking_effort", "service_tier"):
                raise RpcError(-32602, "The requested model option is unavailable")
            model_id = self.registry.profile_selection(provider_id, model_id)
            tiers, _ = self.registry.service_tier_settings(provider_id, model_id, session.metadata)
            if option == "service_tier":
                if value not in tiers:
                    raise RpcError(-32602, "The selected model does not support that speed")
                session.metadata["serviceTier"] = value
            elif option == "thinking_effort":
                spec, _ = self.registry.thinking_settings(provider_id, model_id, session.metadata)
                if not spec or value not in spec.levels:
                    raise RpcError(-32602, "The selected model does not support that thinking depth")
                session.metadata["thinkingEffort"] = value
            else:
                if (provider_id, model_id) != (current["providerId"], current["modelId"]):
                    session.metadata.pop("thinkingEffort", None)
                if session.metadata.get("serviceTier") not in tiers:
                    session.metadata.pop("serviceTier", None)
                session.metadata.update(providerId=provider_id, modelId=model_id)
                _, effort = self.registry.thinking_settings(provider_id, model_id, session.metadata)
                if effort:
                    session.metadata["thinkingEffort"] = effort
            agent.save(session)
            options = [{
                "id": "provider", "name": "Provider", "type": "select", "currentValue": provider_id,
                "options": [{"name": provider.name, "value": identity}
                            for identity, provider in PROVIDERS.items() if self.registry.configured(identity)],
            }, {
                "id": "model", "name": "Model", "type": "select", "currentValue": model_id,
                "options": [{"name": item["name"], "value": item["id"]}
                            for item in self.registry.models(provider_id)],
            }]
            for key, label, capability in (
                ("thinking_effort", "Thinking depth", self.registry.thinking_capability),
                ("service_tier", "Speed", self.registry.service_tier_capability),
            ):
                cap = capability(provider_id, model_id, session.metadata)
                if cap["options"]:
                    options.append({"id": key, "name": label, "type": "select", "currentValue": cap["currentValue"],
                                    "options": [{"name": item["label"], "value": item["value"]} for item in cap["options"]]})
            return {"configOptions": options}
        if method in {"session/system-prompt/set", "session/rename", "session/working-dir/update",
                      "session/project/update", "session/archive", "session/unarchive",
                      "session/conversation/truncate"}:
            if session is None and isinstance(session_id, str) and agent.store and method in {
                "session/rename", "session/project/update", "session/archive", "session/unarchive",
                "session/conversation/truncate",
            }:
                stored = agent.store.read(session_id)
                if stored:
                    session = Session(version=stored[0], **stored[1])
            if session is None:
                raise RpcError(-32002, "Load the session before changing it")
            if session.active_prompt and method in {
                "session/system-prompt/set",
                "session/working-dir/update",
                "session/conversation/truncate",
            }:
                raise RpcError(-32602, "The session is active")
            if method == "session/system-prompt/set":
                name = params.get("key")
                prompt = params.get("text")
                if not isinstance(name, str) or not isinstance(prompt, str):
                    raise RpcError(-32602, "A named system prompt is required")
                if prompt:
                    session.system_prompts[name] = prompt
                else:
                    session.system_prompts.pop(name, None)
                agent.save(session)
                return {}
            if method == "session/conversation/truncate":
                truncate_from = params.get("truncateFrom")
                if not isinstance(truncate_from, (int, float)) or isinstance(truncate_from, bool):
                    raise RpcError(-32602, "A numeric truncateFrom timestamp is required")
                before_mid = params.get("beforeMessageId")
                agent.truncate(
                    session,
                    truncate_from,
                    before_message_id=before_mid if isinstance(before_mid, str) and before_mid else None,
                )
                return {}
            if method == "session/rename" and isinstance(params.get("title"), str):
                session.title = params["title"]
                session.metadata["userSetName"] = True
            elif method == "session/working-dir/update" and isinstance(params.get("workingDir"), str):
                directory = Path(params["workingDir"])
                if not directory.is_absolute() or not directory.is_dir():
                    raise RpcError(-32602, "Invalid project directory")
                await asyncio.gather(*(session.disconnect(server) for server in session.servers.copy()))
                session.cwd = str(directory.resolve())
            elif method == "session/project/update" and isinstance(params.get("projectId"), str):
                session.metadata["projectId"] = params["projectId"]
            elif method == "session/archive":
                session.metadata["archivedAt"] = timestamp()
            elif method == "session/unarchive":
                session.metadata.pop("archivedAt", None)
            else:
                raise RpcError(-32602, "Session operation is unavailable")
            agent.save(session)
            return {}
        raise RpcError(-32601, "This PartiCraft Agent does not support the requested extension")

    @staticmethod
    def thinking_preferences(agent, method, params):
        accepted_keys = {THINKING_EFFORT_CANONICAL_KEY: DEPTHS, "particraftServiceTier": ("default", "priority"),
                         "particraftCodexPlanBadge": ("", "CODEX", *CODEX_PLAN_BADGES)}
        if method == "preferences/read":
            keys = params.get("keys", [])
            if not isinstance(keys, list):
                raise RpcError(-32602, "Invalid preference keys")
            stored = agent.store.preferences()
            if stored.get(THINKING_EFFORT_CANONICAL_KEY) is None:
                stored[THINKING_EFFORT_CANONICAL_KEY] = stored.get("thinking_effort")
            return {"values": [{"key": key, "value": stored.get(key)} for key in keys or [THINKING_EFFORT_CANONICAL_KEY]
                               if isinstance(key, str) and key in accepted_keys]}
        values = params.get("values")
        if not isinstance(values, list) or not values:
            raise RpcError(-32602, "A preference is required")
        for item in values:
            key = item.get("key") if isinstance(item, dict) else None
            if not isinstance(key, str) or item.get("value") not in accepted_keys.get(key, ()):
                raise RpcError(-32602, "The preference value is unsupported")
        for item in values:
            agent.store.set_preference(item["key"], item["value"])
            if item["key"] == THINKING_EFFORT_CANONICAL_KEY:
                for legacy_key in THINKING_EFFORT_LEGACY_KEYS:
                    agent.store.remove_preference(legacy_key)
        return {}

    def preferences(self, agent, method: str, params: dict) -> dict:
        raw_prefs = agent.store.preferences()
        values: dict[str, object] = {
            "telemetry_enabled": False,
            "PARTICRAFT_MODE": "auto",
            "PARTICRAFT_TOKEN_BUDGET_PROMPT_ENABLED": True,
        }
        for raw_key, raw_val in raw_prefs.items():
            values[raw_key] = raw_val
        if values.get("voice_dictation_provider") == "local":
            values["voice_dictation_provider"] = ""
        key = params.get("key")
        secret = params.get("isSecret") is True
        if method == "config/read-all":
            return {"config": values}
        if method == "config/read":
            if isinstance(key, str) and not secret:
                return {"value": values.get(key)}
            return {"value": None}
        if secret and isinstance(key, str):
            value = params.get("value")
            if method == "config/upsert" and not isinstance(value, str):
                raise RpcError(-32602, "The voice credential must be text")
            self.registry.set_voice_secret(key, None if method == "config/remove" else value)
            return {}
        allowed_keys = {
            "telemetry_enabled",
            "PARTICRAFT_MODE",
            "PARTICRAFT_MAX_TURNS",
            "PARTICRAFT_TOKEN_BUDGET_PROMPT_ENABLED",
            "PARTICRAFT_MAX_TURN_UNCACHED_INPUT_TOKENS",
            "PARTICRAFT_AUTO_COMPACT_THRESHOLD",
            "PARTICRAFT_TOOL_PAIR_SUMMARIZATION",
            "PARTICRAFT_SLASH_COMMANDS_ENABLED",
            "voice_dictation_provider",
            "voice_dictation_preferred_mic",
            "LOCAL_WHISPER_LANGUAGE",
            "LOCAL_WHISPER_MODEL",
            "local_whisper_model",
            "SECURITY_PROMPT_ENABLED",
            "SECURITY_PROMPT_THRESHOLD",
            "SECURITY_PROMPT_CLASSIFIER_ENABLED",
            "SECURITY_PROMPT_CLASSIFIER_MODEL",
            "SECURITY_PROMPT_CLASSIFIER_ENDPOINT",
            "SECURITY_COMMAND_CLASSIFIER_ENABLED",
            "SECURITY_COMMAND_CLASSIFIER_ENDPOINT",
            "SCREENSHOT_SCALE",
        }
        if not isinstance(key, str) or key not in allowed_keys:
            raise RpcError(-32602, "This preference is unavailable")
        canonical_key = key
        if method == "config/remove":
            agent.store.remove_preference(canonical_key)
            return {}
        value = params.get("value")
        bool_keys = {
            "telemetry_enabled",
            "PARTICRAFT_TOKEN_BUDGET_PROMPT_ENABLED",
            "PARTICRAFT_TOOL_PAIR_SUMMARIZATION",
            "PARTICRAFT_SLASH_COMMANDS_ENABLED",
            "SECURITY_PROMPT_ENABLED",
            "SECURITY_PROMPT_CLASSIFIER_ENABLED",
            "SECURITY_COMMAND_CLASSIFIER_ENABLED",
        }
        str_keys = {
            "voice_dictation_preferred_mic",
            "LOCAL_WHISPER_MODEL",
            "local_whisper_model",
            "SECURITY_PROMPT_CLASSIFIER_MODEL",
            "SECURITY_PROMPT_CLASSIFIER_ENDPOINT",
            "SECURITY_COMMAND_CLASSIFIER_ENDPOINT",
        }
        is_num = False
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            is_num = True
        valid = False
        if canonical_key in bool_keys and type(value) is bool:
            valid = True
        elif canonical_key == "PARTICRAFT_MODE" and value in ("auto", "approve", "smart_approve", "chat"):
            valid = True
        elif canonical_key == "PARTICRAFT_MAX_TURNS" and is_num and math.isfinite(value) and 0 <= value <= 10000 and int(value) == value:
            value = int(value)
            valid = True
        elif (
            canonical_key == "PARTICRAFT_MAX_TURN_UNCACHED_INPUT_TOKENS"
            and is_num
            and math.isfinite(value)
            and 0 <= value <= 100_000_000
            and int(value) == value
        ):
            value = int(value)
            valid = True
        elif canonical_key in {"PARTICRAFT_AUTO_COMPACT_THRESHOLD", "SECURITY_PROMPT_THRESHOLD"} and is_num and 0.0 <= float(value) <= 1.0:
            valid = True
        elif canonical_key == "voice_dictation_provider" and value in ("", "local", "openai", "groq", "elevenlabs", "model"):
            if value == "local":
                value = ""
            valid = True
        elif canonical_key in str_keys and isinstance(value, str):
            valid = True
        elif (
            canonical_key == "LOCAL_WHISPER_LANGUAGE"
            and isinstance(value, str)
            and value.isascii()
            and value.isalpha()
            and len(value) <= 12
        ):
            valid = True
        elif canonical_key == "SCREENSHOT_SCALE" and type(value) is int and value in (1, 2, 3, 4):
            valid = True
        if not valid:
            raise RpcError(-32602, "The preference value is unsupported")
        agent.store.set_preference(canonical_key, value)
        return {}


def _normalize_export_messages(messages: list[dict]) -> list[dict]:
    exported: list[dict] = []
    for raw in messages:
        if not isinstance(raw, dict):
            continue
        role = raw.get("role")
        if role not in {"user", "assistant"}:
            continue
        blocks: list[dict] = []
        content = raw.get("content")
        if isinstance(content, str) and content.strip():
            blocks.append({"type": "text", "text": content.strip()})
        elif isinstance(content, list):
            for item in content:
                if isinstance(item, dict) and isinstance(item.get("text"), str) and item["text"].strip():
                    blocks.append({"type": "text", "text": item["text"].strip()})
        for call in raw.get("tool_calls") or ():
            if not isinstance(call, dict):
                continue
            fn = call.get("function") if isinstance(call.get("function"), dict) else {}
            name = fn.get("name") or call.get("name") or "tool"
            blocks.append({
                "type": "toolRequest",
                "id": call.get("id") or "",
                "toolCall": {"status": "success", "value": {"name": name, "arguments": fn.get("arguments", "")}},
            })
        if not blocks:
            continue
        entry: dict = {"role": role, "content": blocks}
        if isinstance(raw.get("_created"), (int, float)):
            entry["created"] = int(raw["_created"])
        if isinstance(raw.get("_message_id"), str):
            entry["id"] = raw["_message_id"]
        exported.append(entry)
    return exported


def _format_session_export(record: dict, fmt: str) -> str:
    import json as _json

    title = str(record.get("title") or record.get("id") or "Conversation")
    messages = _normalize_export_messages(record.get("messages") or [])
    if fmt == "markdown":
        lines = [
            f"# {title}",
            "",
            f"- Session ID: `{record.get('id', '')}`",
            f"- Working Directory: `{record.get('cwd', '')}`",
            f"- Updated At: {record.get('updated_at', '')}",
            "",
            "---",
            "",
        ]
        for msg in messages:
            heading = "## User" if msg["role"] == "user" else "## Assistant"
            parts: list[str] = []
            for block in msg["content"]:
                if block.get("type") == "text":
                    parts.append(block["text"])
                elif block.get("type") == "toolRequest":
                    val = (block.get("toolCall") or {}).get("value") or {}
                    parts.append(f"> [Tool] `{val.get('name', 'tool')}`")
            if parts:
                lines.extend([heading, "", "\n\n".join(parts), ""])
        return "\n".join(lines)
    payload = {
        "id": record.get("id", ""),
        "name": title,
        "title": title,
        "working_dir": record.get("cwd", ""),
        "created_at": record.get("created_at", ""),
        "updated_at": record.get("updated_at", ""),
        "metadata": record.get("metadata") or {},
        "messages": messages,
        "conversation": messages,
    }
    return _json.dumps(payload, ensure_ascii=False, indent=2)
