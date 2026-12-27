"""Transcribe a recording with an online dictation provider or audio-capable AI model."""

from base64 import b64decode, b64encode
from binascii import Error as Base64Error
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
import re
from urllib.parse import urlsplit, urlunsplit

import httpx

from .agent import RpcError
from .model_protocol import create_resilient_async_client, is_loopback_url

MAX_AUDIO_BYTES = 50 * 1024 * 1024
MODEL_AUDIO_BYTES = 10 * 1024 * 1024
TRANSCRIPT_PROMPT = (
    "Transcribe what is spoken verbatim in the original language. "
    "Return only the transcript, without commentary, timestamps, or formatting."
)
GEMINI_AUDIO_MODEL = re.compile(
    r"gemini-(?:(?:2\.[05]|3(?:\.\d+)?)-(?:flash(?:-lite)?|pro)|4-hydrogen)"
    r"(?:-(?:preview|exp|latest|\d{2,4}))*|gemini-flash(?:-lite)?-latest"
)
CHAT_AUDIO_MODEL = re.compile(
    r"(?:gpt-audio(?:-mini)?|gpt-4o(?:-mini)?-audio-preview)(?:-\d{4}-\d{2}-\d{2})?"
)
GEMINI_AUDIO_TYPES = {
    "webm": "audio/webm",
    "ogg": "audio/ogg",
    "mp3": "audio/mpeg",
    "m4a": "audio/m4a",
    "wav": "audio/wav",
}
CHAT_AUDIO_TYPES = {"wav": "wav", "mp3": "mp3"}
MIME_EXTENSIONS = {
    "audio/webm": "webm",
    "audio/ogg": "ogg",
    "audio/mp4": "mp4",
    "audio/mpeg": "mp3",
    "audio/mpga": "mp3",
    "audio/m4a": "m4a",
    "audio/wav": "wav",
    "audio/x-wav": "wav",
    "audio/wave": "wav",
    "audio/vnd.wave": "wav",
}
REMOTE = {
    "openai": ("OpenAI transcription", "OPENAI_API_KEY", "OPENAI_TRANSCRIPTION_MODEL", "whisper-1"),
    "groq": ("Groq transcription", "GROQ_API_KEY", "GROQ_TRANSCRIPTION_MODEL", "whisper-large-v3-turbo"),
    "elevenlabs": ("ElevenLabs transcription", "ELEVENLABS_API_KEY", "ELEVENLABS_TRANSCRIPTION_MODEL", "scribe_v1"),
}
METHODS = {
    "dictation/config",
    "dictation/transcribe",
    "dictation/models/list",
    "dictation/models/download",
    "dictation/models/download-progress",
    "dictation/models/cancel",
    "dictation/models/delete",
}


def _base_endpoint(base: str):
    parsed = urlsplit(base.strip())
    if (
        not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or (
            parsed.scheme != "https"
            and not (parsed.scheme == "http" and parsed.hostname in {"127.0.0.1", "localhost", "::1"})
        )
    ):
        raise RpcError(-32602, "The dictation provider endpoint is invalid.")
    if parsed.hostname == "localhost":
        netloc = f"127.0.0.1:{parsed.port}" if parsed.port is not None else "127.0.0.1"
        parsed = urlsplit(urlunsplit((parsed.scheme, netloc, parsed.path, "", "")))
    return parsed


def _endpoint(provider: str, base: str) -> str:
    parsed = _base_endpoint(base)
    path = parsed.path.rstrip("/")
    if provider == "elevenlabs":
        if not path.endswith("/speech-to-text"):
            path += "/speech-to-text" if path.endswith("/v1") else "/v1/speech-to-text"
    elif not path.endswith("/audio/transcriptions"):
        path = path.removesuffix("/chat/completions").removesuffix("/responses")
        default_root = "/openai/v1" if provider == "groq" else "/v1"
        path = (path or default_root) + "/audio/transcriptions"
    return urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))


@dataclass(frozen=True)
class AudioModel:
    name: str
    endpoint: str
    gemini: bool
    token: str | None = field(repr=False)


class Dictation:
    def __init__(
        self,
        runtime_root: Path,
        lookup: Callable[[str], tuple[str, str] | None],
        read_preference: Callable[[str], object] | None = None,
        *,
        active_model: Callable[[], tuple[str, str, str, str | None] | None] | None = None,
    ):
        self.runtime_root = Path(runtime_root)
        self.lookup = lookup
        self.read_preference = read_preference
        self.active_model = active_model

    @staticmethod
    def handles(method: str) -> bool:
        return method in METHODS

    def _preference(self, key: str, default: str) -> str:
        value = self.read_preference(key) if self.read_preference else None
        return value.strip() if isinstance(value, str) and value.strip() else default

    def _config(self) -> dict:
        providers: dict[str, dict] = {}
        for provider, (description, key, model_key, default_model) in REMOTE.items():
            credential = self.lookup(provider)
            providers[provider] = {
                "configured": bool(credential and all(credential)),
                "description": description,
                "usesProviderConfig": provider == "openai",
                "configKey": key,
                "modelConfigKey": model_key,
                "defaultModel": default_model,
                "selectedModel": self._preference(model_key, default_model),
            }
        model = self._audio_model()
        providers["model"] = {
            "configured": model is not None,
            "usesProviderConfig": True,
            "description": "Current AI model with audio input",
        }
        if model:
            providers["model"].update(defaultModel=model.name, selectedModel=model.name)
        return {"providers": providers}

    def _audio_model(self) -> AudioModel | None:
        active = self.active_model() if self.active_model else None
        if not active:
            return None
        provider, name, base, token = active
        gemini = provider == "google"
        if gemini:
            model_id = name.removeprefix("models/")
            if not GEMINI_AUDIO_MODEL.fullmatch(model_id):
                return None
        elif provider not in {"openai", "particraft_compatible"} or not CHAT_AUDIO_MODEL.fullmatch(name):
            return None
        try:
            parsed = _base_endpoint(base)
        except (RpcError, ValueError):
            return None
        if not token and (gemini or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}):
            return None
        path = parsed.path.rstrip("/")
        if gemini:
            if not re.search(r"/v1(?:beta|alpha)?$", path):
                path += "/v1beta"
            path += f"/models/{model_id}:generateContent"
        elif not path.endswith("/chat/completions"):
            path += "/chat/completions"
        return AudioModel(name, urlunsplit((parsed.scheme, parsed.netloc, path, "", "")), gemini, token)

    async def dispatch(self, method: str, params: dict):
        if method == "dictation/config":
            return self._config()
        if method == "dictation/models/list":
            return {"models": []}
        if method == "dictation/transcribe":
            return {"text": await self._transcribe(params)}
        if method == "dictation/models/download-progress":
            return {"progress": None}
        if method == "dictation/models/cancel":
            return {}
        raise RpcError(
            -32602,
            "Local offline dictation models have been removed; use an online dictation provider or an audio-capable AI model.",
        )

    async def _transcribe(self, params: dict) -> str:
        provider, encoded, mime = (params.get(key) for key in ("provider", "audio", "mimeType"))
        if not isinstance(provider, str) or provider not in {"model", *REMOTE}:
            raise RpcError(-32602, "The selected dictation provider is unavailable.")
        model = self._audio_model() if provider == "model" else None
        if provider == "model" and not model:
            raise RpcError(-32602, "The current AI model does not support dictation. Choose an audio-capable model.")
        content_type = mime.split(";", 1)[0].lower().strip() if isinstance(mime, str) else ""
        extension = MIME_EXTENSIONS.get(content_type)
        if not extension:
            raise RpcError(-32602, "This recording format is unsupported.")
        limit = 25 * 1024 * 1024 if provider in {"openai", "groq"} else MAX_AUDIO_BYTES
        if model:
            limit = MODEL_AUDIO_BYTES
        if not isinstance(encoded, str) or not encoded or len(encoded) > (limit + 2) // 3 * 4:
            raise RpcError(-32602, "The audio recording is empty or too large.")
        try:
            recording = b64decode(encoded, validate=True)
        except (ValueError, Base64Error):
            raise RpcError(-32602, "The audio recording is invalid.") from None
        if not recording or len(recording) > limit:
            raise RpcError(-32602, "The audio recording is empty or too large.")
        if model:
            return await self._transcribe_model(model, recording, extension)
        return await self._remote(provider, recording, extension, content_type)

    async def _transcribe_model(self, model: AudioModel, recording: bytes, extension: str) -> str:
        media = GEMINI_AUDIO_TYPES if model.gemini else CHAT_AUDIO_TYPES
        if extension not in media:
            raise RpcError(-32602, "The current audio model requires WAV or MP3 audio input.")
        data = b64encode(recording).decode("ascii")
        if model.gemini:
            headers = {"x-goog-api-key": model.token}
            payload = {
                "contents": [
                    {
                        "role": "user",
                        "parts": [
                            {"text": TRANSCRIPT_PROMPT},
                            {"inline_data": {"mime_type": media[extension], "data": data}},
                        ],
                    }
                ]
            }
        else:
            headers = {"Authorization": f"Bearer {model.token}"} if model.token else {}
            payload = {
                "model": model.name,
                "modalities": ["text"],
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": TRANSCRIPT_PROMPT},
                            {"type": "input_audio", "input_audio": {"format": media[extension], "data": data}},
                        ],
                    }
                ],
            }
        try:
            loopback = is_loopback_url(model.endpoint)
            async with create_resilient_async_client(
                timeout=90.0, follow_redirects=False, trust_env=not loopback, client_cls=httpx.AsyncClient
            ) as client:
                response = await client.post(model.endpoint, headers=headers, json=payload)
                if not response.is_success:
                    raise RpcError(-32603, f"The dictation model returned HTTP {response.status_code}.")
                result = response.json()
            if model.gemini:
                candidate = result["candidates"][0]
                if candidate.get("finishReason") not in (None, "STOP"):
                    raise ValueError("Unfinished transcript")
                parts = [
                    part["text"]
                    for part in candidate["content"]["parts"]
                    if "text" in part and not part.get("thought")
                ]
                if not parts:
                    raise ValueError("Missing transcript")
                return "".join(parts).strip()
            choice = result["choices"][0]
            if choice.get("finish_reason") not in (None, "stop") or choice["message"].get("refusal"):
                raise ValueError("Unfinished transcript")
            return choice["message"]["content"].strip()
        except (AttributeError, httpx.HTTPError, IndexError, KeyError, TypeError, ValueError):
            raise RpcError(-32603, "The dictation model did not return a complete transcript.") from None

    async def _remote(self, provider: str, recording: bytes, extension: str, mime: str) -> str:
        credential = self.lookup(provider)
        if not credential or not all(credential):
            raise RpcError(-32602, "The selected dictation provider has no configured credential.")
        base, key = credential
        _, _, model_key, default_model = REMOTE[provider]
        model = self._preference(model_key, default_model)
        headers = {"xi-api-key": key} if provider == "elevenlabs" else {"Authorization": "Bearer " + key}
        fields = {"model_id" if provider == "elevenlabs" else "model": model}
        try:
            endpoint_url = _endpoint(provider, base)
            loopback = is_loopback_url(endpoint_url)
            async with create_resilient_async_client(
                timeout=90.0, follow_redirects=False, trust_env=not loopback, client_cls=httpx.AsyncClient
            ) as client:
                response = await client.post(
                    endpoint_url,
                    headers=headers,
                    data=fields,
                    files={"file": ("audio." + extension, recording, mime)},
                )
                if not response.is_success:
                    raise RpcError(-32603, f"The dictation provider returned HTTP {response.status_code}.")
            text = response.json().get("text")
            if not isinstance(text, str):
                raise RpcError(-32603, "The dictation provider did not return a transcript.")
            return text.strip()
        except (httpx.HTTPError, ValueError, AttributeError) as error:
            raise RpcError(-32603, "The dictation provider could not complete the transcription.") from error
