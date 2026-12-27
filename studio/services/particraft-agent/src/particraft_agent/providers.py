"""Model providers, account-scoped discovery and encrypted profile settings."""

import asyncio
import base64
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import tempfile
from urllib.parse import urlsplit

import httpx

from .agent import RpcError
from .media import classify_http_error_reason, extract_http_error_info, format_http_error_detail
from .model import Model, ModelError, default_context_window
from .model_protocol import normalize_loopback_url
from .reasoning import LABELS, Reasoning, capabilities


@dataclass(frozen=True)
class Provider:
    name: str
    api_key: str
    base_url: str = ""
    protocol: str = "chat"
    preferred: tuple[str, ...] = ()
    legacy_url_keys: tuple[str, ...] = ()


COMPATIBLE = "particraft_compatible"
SUBSCRIPTION = "chatgpt_codex"
VOICE_CREDENTIALS = {
    "openai": ("OPENAI_API_KEY", "https://api.openai.com/v1"),
    "groq": ("GROQ_API_KEY", "https://api.groq.com/openai/v1"),
    "elevenlabs": ("ELEVENLABS_API_KEY", "https://api.elevenlabs.io/v1"),
}
PROVIDERS = {
    "anthropic": Provider("Anthropic", "ANTHROPIC_API_KEY", "https://api.anthropic.com/v1", "anthropic",
                          ("claude-sonnet",), ("ANTHROPIC_HOST",)),
    "custom_deepseek": Provider(
        "DeepSeek",
        "DEEPSEEK_API_KEY",
        "https://api.deepseek.com",
        preferred=("deepseek-chat", "deepseek-reasoner", "deepseek-v4-pro", "deepseek-v4-flash", "deepseek-flash"),
    ),
    "zhipu": Provider("GLM", "ZHIPU_API_KEY", "https://open.bigmodel.cn/api/paas/v4",
                     preferred=("glm-4.7", "glm-4.6", "glm-4"), legacy_url_keys=("ZHIPU_BASE_URL",)),
    "google": Provider("Google", "GOOGLE_API_KEY", "https://generativelanguage.googleapis.com/v1beta", "gemini",
                       ("gemini-2.5-flash", "gemini-3-flash"), ("GOOGLE_HOST",)),
    SUBSCRIPTION: Provider("GPT-Codex", "CHATGPT_CODEX_TOKEN"),
    "xai": Provider("Grok", "XAI_API_KEY", "https://api.x.ai/v1",
                   preferred=("grok-4-fast", "grok-4"), legacy_url_keys=("XAI_HOST",)),
    "moonshot": Provider("Kimi", "MOONSHOT_API_KEY", "https://api.moonshot.cn/v1",
                        preferred=("kimi-k2", "moonshot-v1"), legacy_url_keys=("MOONSHOT_BASE_URL",)),
    "openai": Provider("OpenAI API", "OPENAI_API_KEY", "https://api.openai.com/v1",
                       preferred=("gpt-5-mini", "gpt-4.1-mini", "gpt-5"), legacy_url_keys=("OPENAI_BASE_URL", "OPENAI_HOST")),
    COMPATIBLE: Provider("PartiCraft Compatible", "API_KEY"),
}


def _model_id(value: object) -> str:
    return value.strip() if isinstance(value, str) and 0 < len(value.strip()) <= 256 else ""


def _setting(name, value=None, *, required=False, secret=False, primary=False, oauth=False):
    return {"name": name, "default": value, "required": required, "secret": secret,
            "primary": primary, "oauthFlow": oauth}


def validate_url(value: str) -> str:
    parts = urlsplit(value)
    loopback = parts.hostname in ("localhost", "127.0.0.1", "::1")
    if (parts.scheme != "https" and not (parts.scheme == "http" and loopback)) or not parts.hostname:
        raise ValueError("Provide an HTTPS base URL or an HTTP loopback address.")
    if parts.username or parts.password or parts.query or parts.fragment or any(ord(char) < 33 for char in value):
        raise ValueError("The base URL must not contain credentials, a query or a fragment.")
    return value.rstrip("/")


class ProviderRegistry:
    def __init__(self, client, state_dir: Path, reference_model: Model | None, protect, read_preference=None):
        self.client = client
        self.state_dir = state_dir
        self.file = state_dir / "providers-v1.json"
        self.previous = state_dir / "compatible-provider.json"
        self.reference_model = reference_model
        self.protect = protect
        self.read_preference = read_preference
        self.lock = asyncio.Lock()
        from .codex_subscription import CodexSubscription
        self.codex = CodexSubscription(client, state_dir, protect)

    def read(self) -> dict:
        try:
            if self.file.is_file():
                state = json.loads(self.file.read_text("utf-8"))
                if state.get("format") != 1 or not isinstance(state.get("providers"), dict):
                    raise ValueError("format")
                return state
            if self.previous.is_file():
                previous = json.loads(self.previous.read_text("utf-8"))
                name = previous["model"]
                return {"format": 1, "providers": {COMPATIBLE: {**previous, "models": [{"id": name, "name": name}]}},
                        "defaults": {"providerId": COMPATIBLE, "modelId": name}}
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            raise RpcError(-32000, "The saved model profiles could not be read") from None
        return {"format": 1, "providers": {}, "defaults": {}}

    def write(self, state: dict) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=self.state_dir, delete=False) as stream:
                temporary = Path(stream.name)
                json.dump(state, stream, ensure_ascii=False)
                stream.flush()
            temporary.replace(self.file)
        finally:
            if temporary:
                temporary.unlink(missing_ok=True)

    @staticmethod
    def definition(provider_id):
        if not isinstance(provider_id, str) or provider_id not in PROVIDERS:
            raise RpcError(-32602, "Unknown model provider")
        return PROVIDERS[provider_id]

    def credential(self, profile: dict) -> str:
        encrypted = profile.get("credential")
        if not encrypted:
            return ""
        try:
            return self.protect(base64.b64decode(encrypted, validate=True), False).decode("utf-8")
        except (ValueError, TypeError):
            raise RpcError(-32000, "The Windows credential could not be read") from None

    def lookup(self, provider_id: str) -> tuple[str, str] | None:
        state = self.read()
        voice = VOICE_CREDENTIALS.get(provider_id)
        if voice and (encrypted := state.get("voiceCredentials", {}).get(voice[0])):
            return (voice[1], self.credential({"credential": encrypted}))
        profile = state["providers"].get(provider_id)
        if profile and profile.get("credential"):
            return (profile["base_url"], self.credential(profile))
        return None

    def set_voice_secret(self, name: str, key: str | None) -> None:
        if name not in {pair[0] for pair in VOICE_CREDENTIALS.values()}:
            raise RpcError(-32602, "This voice credential is unavailable")
        if key is not None and (not key.strip() or len(key) > 4096 or any(ord(char) < 32 for char in key)):
            raise RpcError(-32602, "Enter a valid voice provider API key")
        state = self.read()
        all_keys = state.setdefault("voiceCredentials", {})
        if key is None:
            all_keys.pop(name, None)
        else:
            all_keys[name] = base64.b64encode(self.protect(key.strip().encode(), True)).decode("ascii")
        self.write(state)

    def models(self, provider_id: str, state: dict | None = None) -> list[dict]:
        if provider_id == SUBSCRIPTION:
            return self.codex.catalog()
        state = self.read() if state is None else state
        profile = state["providers"].get(provider_id, {})
        if profile:
            return profile.get("models", []) or [{"id": profile["model"], "name": profile["model"]}]
        if provider_id == COMPATIBLE and self.reference_model:
            return [{"id": self.reference_model.name, "name": self.reference_model.name}]
        return []

    def configured(self, provider_id: str, state: dict | None = None) -> bool:
        return bool(self.models(provider_id, state))

    def settings(self, provider_id: str):
        provider = self.definition(provider_id)
        if provider_id == SUBSCRIPTION:
            return [
                _setting(provider.api_key, required=False, secret=True, primary=True, oauth=True),
                _setting("CODEX_TRANSPORT", "oauth", required=False, secret=False),
            ]
        return [_setting(provider.api_key, required=provider_id != COMPATIBLE, secret=True, primary=True),
                _setting("BASE_URL", provider.base_url or None, required=provider_id == COMPATIBLE),
                _setting("MODEL", required=provider_id == COMPATIBLE)]

    def profile_selection(self, provider_id: str, model_id=None, state=None) -> str:
        self.definition(provider_id)
        models = self.models(provider_id, state)
        if not models:
            raise RpcError(-32602, "Configure and verify this provider before selecting it")
        if model_id is None or model_id == "":
            return models[0]["id"]
        if not isinstance(model_id, str) or all(item["id"] != model_id for item in models):
            raise RpcError(-32602, "The model is not available for this provider")
        return model_id

    def defaults(self) -> dict:
        state = self.read()
        value = state.get("defaults", {})
        provider_id = value.get("providerId")
        if provider_id in PROVIDERS and self.configured(provider_id, state):
            names = self.models(provider_id, state)
            model_id = value.get("modelId")
            if any(row["id"] == model_id for row in names):
                return {"providerId": provider_id, "modelId": model_id}
            return {"providerId": provider_id, "modelId": names[0]["id"]}
        if self.reference_model and COMPATIBLE not in state["providers"]:
            return {"providerId": COMPATIBLE, "modelId": self.reference_model.name}
        return {"providerId": None, "modelId": None}

    def selection(self, metadata: dict | None = None) -> dict:
        if metadata and metadata.get("providerId") in PROVIDERS:
            return {"providerId": metadata["providerId"], "modelId": metadata.get("modelId")}
        return self.defaults()

    def thinking_settings(self, provider_id: str, name: str, metadata: dict | None = None):
        if provider_id == SUBSCRIPTION:
            model = next((item for item in self.models(SUBSCRIPTION) if item["id"] == name), {})
            levels = tuple(model.get("reasoningLevels", []))
            spec = Reasoning("subscription", levels, model.get("defaultReasoningLevel") or levels[0]) if levels else None
        else:
            protocol = getattr(PROVIDERS.get(provider_id), "protocol", None)
            spec = capabilities("google" if protocol == "gemini" else provider_id, name)
        if not spec:
            return None, ""
        if metadata and metadata.get("providerId") == provider_id and metadata.get("modelId") == name:
            level = metadata.get("thinkingEffort")
            if level in ("ultra", "persistent"):
                return spec, next((v for v in ("xhigh", "max", "high") if v in spec.levels), spec.default)
            if level in spec.levels:
                return spec, level
        preferred = self.read_preference("thinking_effort") if self.read_preference else None
        return spec, spec.choose(preferred)

    def thinking_capability(self, provider_id: str, name: str, metadata: dict | None = None) -> dict:
        spec, value = self.thinking_settings(provider_id, name, metadata)
        return {"currentValue": value, "options": [
            {"label": LABELS.get(level, level), "value": level} for level in spec.levels
        ] if spec else []}

    def service_tier_settings(self, provider_id: str, name: str, metadata: dict | None = None) -> tuple[tuple[str, ...], str]:
        tiers = ("default", "priority")
        if provider_id == SUBSCRIPTION:
            model = next((item for item in self.models(provider_id) if item["id"] == name), {})
            tiers = tuple(model.get("serviceTiers") or tiers)
        elif provider_id != "openai" or not re.match(r"^(?:gpt-[5-9]|gpt-4\.1|o[134])", name, re.I):
            return (), ""
        if metadata and metadata.get("providerId") == provider_id and metadata.get("serviceTier") in tiers:
            return tiers, metadata["serviceTier"]
        preferred = self.read_preference("service_tier") if self.read_preference else None
        return tiers, preferred if preferred in tiers else "default"

    def service_tier_capability(self, provider_id: str, name: str, metadata: dict | None = None) -> dict:
        tiers, value = self.service_tier_settings(provider_id, name, metadata)
        return {"currentValue": value, "options": [
            {"label": "Fast" if tier == "priority" else "Standard", "value": tier} for tier in tiers
        ]}

    def build(self, provider_id: str, profile: dict, name: str, key: str, metadata: dict | None = None):
        spec, effort = self.thinking_settings(provider_id, name, metadata)
        model = Model(
            self.client,
            profile["base_url"],
            name,
            key or None,
            protocol=PROVIDERS[provider_id].protocol,
            reasoning=spec,
            effort=effort,
            provider_id=provider_id,
            service_tier=self.service_tier_settings(provider_id, name, metadata)[1],
        )

        model.context_window = self._context_window(profile.get("models", []), name) or default_context_window(name, provider_id)
        return model

    @staticmethod
    def _context_window(models, name):
        for item in models:
            limit = item.get("contextLimit")
            if item.get("id") == name and type(limit) is int and limit > 0:
                return limit

    def model_for(self, session=None):
        picked = self.selection(session.metadata if session else None)
        provider_id = picked["providerId"]
        if not provider_id:
            return None
        state = self.read()
        name = self.profile_selection(provider_id, picked["modelId"], state)
        if provider_id == SUBSCRIPTION:
            _, effort = self.thinking_settings(provider_id, name, session.metadata if session else None)
            session_id = getattr(session, "id", None) if session is not None else None
            _, tier = self.service_tier_settings(provider_id, name, session.metadata if session else None)
            model = self.codex.model(name, effort or None, session_id=session_id, service_tier=tier)
            model.context_window = self._context_window(self.models(provider_id, state), name) or default_context_window(name, provider_id)
            return model
        profile = state["providers"].get(provider_id)
        if profile:
            return self.build(
                provider_id, profile, name, self.credential(profile),
                session.metadata if session else None,
            )
        return self.reference_model if provider_id == COMPATIBLE else None

    def dictation_model(self) -> tuple[str, str, str, str | None] | None:
        active = self.defaults()
        provider_id, name = active["providerId"], active["modelId"]
        if provider_id not in {"google", "openai", COMPATIBLE} or not name:
            return None
        profile = self.read()["providers"].get(provider_id)
        if profile:
            return provider_id, name, profile["base_url"], self.credential(profile)
        if provider_id == COMPATIBLE and self.reference_model:
            token = self.reference_model.headers.get("Authorization", "").removeprefix("Bearer ")
            return provider_id, name, self.reference_model.url, token
        return None

    async def discover(self, provider_id: str, base_url: str, key: str) -> list[dict]:
        provider = PROVIDERS[provider_id]
        if provider_id == COMPATIBLE:
            return []
        headers = {}
        if provider.protocol == "anthropic":
            headers = {"x-api-key": key, "anthropic-version": "2023-06-01"}
            endpoint = base_url if base_url.endswith("/v1") else f"{base_url}/v1"
        elif provider.protocol == "gemini":
            headers = {"x-goog-api-key": key}
            endpoint = base_url if urlsplit(base_url).path else f"{base_url}/v1beta"
        else:
            headers = {"Authorization": f"Bearer {key}"}
            endpoint = base_url
        async def fetch(client):
            response = await client.get(f"{endpoint}/models", headers=headers)
            response.raise_for_status()
            return response.json()
        try:
            endpoint = normalize_loopback_url(endpoint)
            if urlsplit(endpoint).hostname in {"127.0.0.1", "::1", "localhost"}:
                async with httpx.AsyncClient(timeout=12, trust_env=False, follow_redirects=False) as local:
                    payload = await fetch(local)
            else:
                async with asyncio.timeout(12):
                    payload = await fetch(self.client)
            rows = payload["models"] if provider.protocol == "gemini" else payload["data"]
            if not isinstance(rows, list):
                raise ValueError("model inventory")
        except httpx.HTTPStatusError as failure:
            status_code = failure.response.status_code
            if status_code in (404, 405, 501):
                return []
            scrub = (key.strip(),) if isinstance(key, str) and key.strip() else ()
            info = extract_http_error_info(
                failure.response.content,
                content_type=failure.response.headers.get("content-type", ""),
                secrets_to_scrub=scrub,
            )
            detail = format_http_error_detail(info)
            reason = classify_http_error_reason(status_code, info)
            msg = f"The provider model list returned HTTP {status_code}"
            if detail:
                msg = f"{msg}: {detail}"
            raise ModelError(
                msg,
                data={
                    "statusCode": status_code,
                    "reason": reason,
                    "errorCode": info.code or info.status or info.error_type or f"http_{status_code}",
                    "providerId": provider_id,
                    "transport": "api_key",
                    "detail": detail,
                },
            ) from None
        except (httpx.HTTPError, TimeoutError, TypeError, ValueError, KeyError):
            raise ModelError("The provider model list could not be read") from None
        entries = {}
        for row in rows[:500]:
            if not isinstance(row, dict):
                continue
            if provider.protocol == "gemini" and "generateContent" not in row.get("supportedGenerationMethods", []):
                continue
            name = _model_id(row.get("name" if provider.protocol == "gemini" else "id")).removeprefix("models/")
            if not name or not self._chat_model(provider_id, name):
                continue
            model = {"id": name, "name": _model_id(row.get("displayName") or row.get("display_name") or
                                                (row.get("name") if provider.protocol != "gemini" else None)) or name}
            limit = (
                row.get("inputTokenLimit")
                if type(row.get("inputTokenLimit")) is int
                else row.get("context_window")
                if type(row.get("context_window")) is int
                else row.get("context_length")
            )
            if type(limit) is int and limit > 0:
                model["contextLimit"] = limit
            entries[name] = model
        def rank(name):
            for index, wanted in enumerate(provider.preferred):
                if name == wanted or name.startswith(wanted + "-"):
                    return index, name != wanted, name
            return len(provider.preferred), True, name
        return [entries[name] for name in sorted(entries, key=rank)]

    @staticmethod
    def _chat_model(provider_id: str, name: str) -> bool:
        forbidden = ("embedding", "rerank", "whisper", "transcrib", "tts", "moderation", "imagegen",
                     "image-generation", "codex", "realtime", "audio", "imagine", "vision-image", "live")
        folded = name.casefold()
        if any(word in folded for word in forbidden):
            return False
        return provider_id != "openai" or bool(re.match(r"^(?:gpt-|o[1-9](?:-|$)|chatgpt-)", folded))

    async def _save_codex_settings(self, fields: object) -> None:
        if not isinstance(fields, list) or any(not isinstance(field, dict) for field in fields):
            raise RpcError(-32602, "Invalid model settings")
        values = {
            field.get("key"): field.get("value")
            for field in fields
            if isinstance(field.get("key"), str)
        }
        if len(values) != len(fields) or any(not isinstance(v, str) for v in values.values()):
            raise RpcError(-32602, "Invalid model settings")
        provider = self.definition(SUBSCRIPTION)
        token_val = values.pop(provider.api_key, None)
        if token_val:
            raise RpcError(-32602, "Use the ChatGPT sign-in button for the subscription provider")
        if any(k not in {"CODEX_TRANSPORT", "CODEX_BIN_PATH"} for k in values):
            raise RpcError(-32602, "Invalid model settings")

        async with self.lock:
            state = self.read()
            state["providers"][SUBSCRIPTION] = {"codex_transport": "oauth"}
            self.write(state)

    async def save(self, provider_id: str, fields: object) -> None:
        provider = self.definition(provider_id)
        if provider_id == SUBSCRIPTION:
            await self._save_codex_settings(fields)
            return
        if not isinstance(fields, list) or any(not isinstance(field, dict) for field in fields):
            raise RpcError(-32602, "Invalid model settings")
        values = {field.get("key"): field.get("value") for field in fields
                  if isinstance(field.get("key"), str)}
        accepted = {"BASE_URL", "MODEL", provider.api_key, *provider.legacy_url_keys}
        if len(values) != len(fields) or any(key not in accepted or not isinstance(value, str)
                                             for key, value in values.items()):
            raise RpcError(-32602, "Invalid model settings")
        async with self.lock:
            profile = self.read()["providers"].get(provider_id, {})
            base = (values.get("BASE_URL") or next((values[key] for key in provider.legacy_url_keys
                                                   if values.get(key)), "") or profile.get("base_url")
                    or provider.base_url)
            try:
                base_url = validate_url(base.strip())
                key = values.get(provider.api_key)
                if key is None:
                    key = self.credential(profile) if profile.get("base_url") == base_url else ""
                if provider_id != COMPATIBLE and not key:
                    raise ValueError("Enter the provider API key.")
                name = _model_id(values.get("MODEL")) or _model_id(profile.get("model"))
                try:
                    models = await self.discover(provider_id, base_url, key)
                except ModelError:
                    if not name:
                        raise
                    models = []
                if not name and models:
                    name = models[0]["id"]
                if not name:
                    raise ValueError("Enter a model ID if this endpoint does not provide a model list.")
                # Verify the endpoint without an expensive reasoning request.
                model = Model(
                    self.client,
                    base_url,
                    name,
                    key or None,
                    protocol=provider.protocol,
                    provider_id=provider_id,
                )
                async def discard(_):
                    pass
                async with asyncio.timeout(22):
                    result = await model.complete([{"role": "user", "content": "Reply with OK."}], [], discard)
                if not result.content.strip():
                    raise ModelError("The model did not return a text reply during verification.")
            except (ValueError, ModelError, TimeoutError) as problem:
                err_data = problem.data if isinstance(problem, ModelError) and isinstance(problem.data, dict) else None
                raise RpcError(
                    -32000,
                    str(problem) or "The endpoint did not complete verification",
                    data=err_data,
                ) from None
            picked = next((row for row in models if row["id"] == name), {"id": name, "name": name})
            models = [picked] + [
                row for row in models if row["id"] != name
            ]
            credential = base64.b64encode(self.protect(key.encode(), True)).decode("ascii") if key else ""
            state = self.read()
            state["providers"][provider_id] = {"base_url": base_url, "model": name, "credential": credential,
                                                "models": models}
            active = state.get("defaults", {}).get("providerId")
            if not active or active == provider_id:
                state["defaults"] = {"providerId": provider_id, "modelId": name}
            self.write(state)

    def items(self, params: dict) -> dict:
        state = self.read()
        requested = params.get("providerIds")
        if requested is not None and not isinstance(requested, list):
            raise RpcError(-32602, "Invalid provider filter")
        entries = []
        for provider_id, provider in PROVIDERS.items():
            if requested and provider_id not in requested:
                continue
            models = self.models(provider_id, state)
            ready = self.configured(provider_id, state)
            desc = provider.name
            setup_steps: list[str] = []
            supports_refresh = False
            if provider_id == SUBSCRIPTION:
                setup_steps = ["使用浏览器通过 ChatGPT 登录。"]
                supports_refresh = True
            entries.append({"providerId": provider_id, "providerName": provider.name,
                            "description": desc, "defaultModel": models[0]["id"] if models else "",
                            "configured": ready, "available": ready, "providerType": "BuiltIn",
                            "visibleInSetup": True, "deprecated": False, "configKeys": self.settings(provider_id),
                            "setupSteps": setup_steps, "supportsRefresh": supports_refresh, "refreshing": False,
                            "models": models, "stale": False, "acp": provider_id == SUBSCRIPTION})
        return {"entries": entries}

    def change(self, provider_id):
        return {"status": {"providerId": provider_id, "isConfigured": self.configured(provider_id)},
                "refresh": {"started": [], "skipped": []}}

    async def refresh(self, provider_id):
        if provider_id == SUBSCRIPTION:
            if self.codex.configured():
                await self.codex.models()
            return self.models(provider_id)
        if provider_id == COMPATIBLE:
            return self.models(provider_id)
        async with self.lock:
            state = self.read()
            profile = state["providers"].get(provider_id)
            if not profile:
                return []
            models = await self.discover(provider_id, profile["base_url"], self.credential(profile))
            if not models:
                return self.models(provider_id, state)
            selected = profile["model"]
            if all(item["id"] != selected for item in models):
                models.insert(0, {"id": selected, "name": selected})
            state = self.read()
            state["providers"][provider_id] = {**profile, "models": models}
            self.write(state)
            return models

    async def dispatch(self, method, params):
        if method == "providers/list":
            return self.items(params)
        if method == "defaults/read":
            return self.defaults()
        if method == "defaults/clear":
            state = self.read()
            state["defaults"] = {}
            self.write(state)
            return {}
        if method == "defaults/save":
            provider_id = params.get("providerId")
            name = self.profile_selection(provider_id, params.get("modelId"))
            state = self.read()
            state["defaults"] = {"providerId": provider_id, "modelId": name}
            self.write(state)
            return state["defaults"]
        if method == "providers/config/status":
            return {"statuses": [self.change(provider_id)["status"] for provider_id in PROVIDERS]}
        if method in {"providers/catalog/list", "providers/setup/catalog/list"}:
            return {"providers": []}
        if method == "providers/secrets/list":
            return {"secrets": []}
        if method == "providers/inventory/refresh":
            requested = params.get("providerIds")
            if not isinstance(requested, list) or any(item not in PROVIDERS for item in requested if isinstance(item, str)):
                raise RpcError(-32602, "Invalid provider refresh list")
            for provider_id in requested:
                self.definition(provider_id)
                if self.configured(provider_id):
                    try:
                        await self.refresh(provider_id)
                    except ModelError as failure:
                        raise RpcError(-32000, str(failure), data=failure.data) from None
            return {"started": [], "skipped": []}
        provider_id = params.get("providerId")
        provider = self.definition(provider_id)
        if method == "providers/config/save":
            await self.save(provider_id, params.get("fields"))
            return self.change(provider_id)
        if method in {"providers/config/authenticate", "providers/config/authenticate/cancel"}:
            if provider_id != SUBSCRIPTION:
                raise RpcError(-32602, "This provider uses an API key")
            attempt_id = params.get("attemptId")
            if "attemptId" in params and (
                not isinstance(attempt_id, str) or not attempt_id.strip() or len(attempt_id) > 128
            ):
                raise RpcError(-32602, "Invalid ChatGPT sign-in attemptId")
            if method.endswith("/cancel"):
                if attempt_id is None:
                    raise RpcError(-32602, "Missing ChatGPT sign-in attemptId")
                return {"cancelled": await self.codex.cancel_authenticate(attempt_id)}
            new_account = params.get("newAccount", False)
            if not isinstance(new_account, bool):
                raise RpcError(-32602, "Invalid ChatGPT sign-in newAccount")
            try:
                await self.codex.authenticate(new_account=new_account, attempt_id=attempt_id)
            except (ModelError, ValueError, OSError) as failure:
                err_data = failure.data if isinstance(failure, ModelError) else None
                raise RpcError(-32000, str(failure), data=err_data) from None
            state = self.read()
            state["providers"][SUBSCRIPTION] = {"codex_transport": "oauth"}
            models = self.codex.catalog()
            if models:
                defaults = state.get("defaults", {})
                active_provider = defaults.get("providerId")
                active_model = defaults.get("modelId")
                if not active_provider or (
                    active_provider == SUBSCRIPTION and all(row["id"] != active_model for row in models)
                ):
                    state["defaults"] = {"providerId": SUBSCRIPTION, "modelId": models[0]["id"]}
            self.write(state)
            return self.change(provider_id)
        if method == "providers/config/read":
            state = self.read()
            profile = state["providers"].get(provider_id, {})
            base_url = profile.get("base_url") or provider.base_url
            values: dict[str, object] = {"BASE_URL": base_url, "MODEL": profile.get("model")}
            if provider_id == SUBSCRIPTION:
                values["CODEX_TRANSPORT"] = "oauth"
            fields_out = []
            for row in self.settings(provider_id):
                if row["secret"]:
                    is_set = bool(profile.get("credential"))
                    if not is_set and provider_id == SUBSCRIPTION:
                        is_set = self.configured(SUBSCRIPTION, state)
                    field_val = None
                else:
                    field_val = values.get(row["name"])
                    is_set = bool(field_val)
                fields_out.append({
                    "key": row["name"],
                    "value": field_val,
                    "isSet": is_set,
                    "isSecret": row["secret"],
                    "required": row["required"],
                })
            return {"fields": fields_out}
        if method == "providers/config/delete":
            async with self.lock:
                if provider_id == SUBSCRIPTION:
                    await self.codex.logout()
                state = self.read()
                state["providers"].pop(provider_id, None)
                if state.get("defaults", {}).get("providerId") == provider_id:
                    state["defaults"] = {}
                self.write(state)
            return self.change(provider_id)
        if method == "providers/supported-models/list":
            try:
                models = await self.refresh(provider_id) if self.configured(provider_id) else []
            except ModelError as failure:
                raise RpcError(-32000, str(failure), data=failure.data) from None
            return {"providerId": provider_id, "models": [item["id"] for item in models]}
        if method == "providers/readiness/check":
            if provider_id == SUBSCRIPTION:
                if self.codex.configured():
                    try:
                        return {"ready": bool(await self.codex.models()), "transport": "oauth"}
                    except (ModelError, ValueError, OSError) as failure:
                        result = {"ready": False, "transport": "oauth", "error": str(failure)}
                        if isinstance(failure, ModelError) and failure.data:
                            result["data"] = failure.data
                        return result
                return {"ready": False, "transport": "oauth"}
            return {"ready": self.configured(provider_id)}
        raise RpcError(-32601, "This PartiCraft Agent does not support the requested provider operation")
