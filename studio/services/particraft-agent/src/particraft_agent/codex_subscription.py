"""Authorized ChatGPT plan usage through Sign in with ChatGPT and Responses."""

import asyncio
import base64
import binascii
from collections.abc import Callable, Iterable, Mapping
from copy import deepcopy
from dataclasses import dataclass
import hashlib
import hmac
import html
import json
import math
import os
from pathlib import Path
import re
import secrets
import tempfile
import time
from urllib.parse import parse_qs, urlencode, urlsplit
from uuid import uuid4
import webbrowser

import httpx

from ._brand import ACCENT, FAVICON_SVG, INK, LOGO_SVG
from .media import (
    HttpErrorInfo,
    classify_http_error_reason,
    extract_http_error_info,
    format_http_error_detail,
)
from .model import ModelError, ModelTurn
from .telemetry import note_attempt, note_usage, measure_request_segments
from .model_protocol import error_payload, normalize_usage, sanitize_tool_schema_for_provider


ISSUER = "https://auth.openai.com"
RESOURCE = "https://api.openai.com/v1"
ACCOUNTS = f"{ISSUER}/api/accounts"
CALLBACK = "/auth/callback"
DYNAMIC_CLIENT = "dynamic_agent_client"
WORKSPACE_SCOPE_DENIED = "3p_login_workspace_scope_denied"
PLAN_SCOPE = "chatgpt.tokens.use.direct"
SCOPES = f"openid profile email offline_access resource.invoke {PLAN_SCOPE}"
TOOL_NAMESPACE = "particraft"
CLOCK_SKEW_LEEWAY_SECONDS = 60.0
OAUTH_HTTP_TIMEOUT = httpx.Timeout(connect=15.0, read=30.0, write=15.0, pool=15.0)
_RETRYABLE_GET_STATUS_CODES = frozenset({429, 500, 502, 503, 504})

CODEX_PLAN_BADGES = ("PLUS", "PRO", "PRO MAX", "TEAM", "ENTERPRISE")
DEFAULT_CODEX_MODELS: tuple[dict, ...] = (
    {
        "id": "gpt-5.3-codex",
        "name": "GPT-5.3 Codex",
        "reasoning": True,
        "reasoningLevels": ["low", "medium", "high", "xhigh"],
        "defaultReasoningLevel": "medium",
        "serviceTiers": ["default", "priority"],
    },
    {
        "id": "gpt-5.2-codex",
        "name": "GPT-5.2 Codex",
        "reasoning": True,
        "reasoningLevels": ["low", "medium", "high", "xhigh"],
        "defaultReasoningLevel": "medium",
        "serviceTiers": ["default", "priority"],
    },
    {
        "id": "gpt-5",
        "name": "GPT-5",
        "reasoning": True,
        "reasoningLevels": ["low", "medium", "high"],
        "defaultReasoningLevel": "medium",
        "serviceTiers": ["default", "priority"],
    },
    {
        "id": "codex-mini-latest",
        "name": "Codex Mini",
        "reasoning": True,
        "reasoningLevels": ["low", "medium", "high"],
        "defaultReasoningLevel": "medium",
        "serviceTiers": ["default", "priority"],
    },
)

_NON_CHAT_DATA_MODEL_TOKENS = (
    "embedding",
    "whisper",
    "tts",
    "moderation",
    "dall-e",
    "gpt-image",
    "babbage",
    "davinci",
    "realtime",
    "audio",
    "transcribe",
)

_GPT_VERSION_RE = re.compile(r"^gpt-(\d+)(?:\.(\d+))?(?:[a-z]*)?(?:-(.+))?$")
_O_VERSION_RE = re.compile(r"^o(\d+)(?:\.(\d+))?(?:-(.+))?$")


def _codex_model_tier(rest: str | None) -> int:
    if not rest:
        return 30
    tokens = {tok for tok in re.split(r"[-_.\s]+", rest.casefold()) if tok}
    if "nano" in tokens:
        return 5
    if "mini" in tokens:
        return 10
    if "luna" in tokens:
        return 20
    if "astra" in tokens:
        return 60
    if "pro" in tokens:
        return 55
    if "codex" in tokens:
        return 50
    if "sol" in tokens:
        return 45
    if "terra" in tokens:
        return 40
    return 30


def _codex_model_sort_key(item: dict, original_index: int) -> tuple[int, int, int, int, int, int]:
    model_id = str(item.get("id") or "").strip().casefold()
    match = _GPT_VERSION_RE.match(model_id)
    if match:
        major = int(match.group(1))
        minor = int(match.group(2) or 0)
        tier = _codex_model_tier(match.group(3))
        return (0, -major, -minor, -1, -tier, original_index)
    match = _O_VERSION_RE.match(model_id)
    if match:
        major = int(match.group(1))
        minor = int(match.group(2) or 0)
        tier = _codex_model_tier(match.group(3))
        return (0, -major, -minor, 0, -tier, original_index)
    return (1, 0, 0, 0, 0, original_index)


def _sort_codex_catalog_models(entries: list[dict]) -> list[dict]:
    if len(entries) <= 1:
        return entries
    indexed = list(enumerate(entries))
    indexed.sort(key=lambda pair: _codex_model_sort_key(pair[1], pair[0]))
    return [entry for _, entry in indexed]

_SECRET_JWT_RE = re.compile(r"eyJ[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]*")
_SECRET_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+")
_SECRET_PREFIX_RE = re.compile(r"\b(?:sk|rk|rt|at|oa)-[A-Za-z0-9_-]{8,}|\b(?:rt|at)_[A-Za-z0-9_-]{8,}")
_SECRET_PARAM_RE = re.compile(
    r"(?i)\b(code|code_verifier|access_token|refresh_token|id_token|client_secret)\s*([=:])\s*([^\s&\"',;]+)"
)

# The one-shot listener may close before the browser fetches a linked icon.
_FAVICON_URI = "data:image/svg+xml;base64," + base64.b64encode(FAVICON_SVG).decode("ascii")


def _clone_default_models() -> list[dict]:
    return deepcopy(list(DEFAULT_CODEX_MODELS))


def sanitize_oauth_diagnostic(text: str, *, secrets_to_scrub: Iterable[str] = ()) -> str:
    """Redact OAuth codes, verifiers, JWTs, and bearer/refresh tokens from diagnostic messages."""
    if not isinstance(text, str) or not text:
        return ""
    cleaned = text
    for secret_val in secrets_to_scrub:
        if isinstance(secret_val, str) and len(secret_val) >= 4:
            cleaned = cleaned.replace(secret_val, "[REDACTED]")
    cleaned = _SECRET_JWT_RE.sub("[REDACTED_JWT]", cleaned)
    cleaned = _SECRET_BEARER_RE.sub("Bearer [REDACTED]", cleaned)
    cleaned = _SECRET_PREFIX_RE.sub("[REDACTED_TOKEN]", cleaned)
    cleaned = _SECRET_PARAM_RE.sub(r"\1\2[REDACTED]", cleaned)
    cleaned = " ".join(cleaned.split()).strip()
    if len(cleaned) > 360:
        cleaned = cleaned[:359].rstrip() + "…"
    return cleaned


def _extract_oauth_http_detail(body: bytes, *, secrets_to_scrub: Iterable[str] = ()) -> str:
    if not body:
        return ""
    raw = body.decode("utf-8", errors="replace").strip()
    if not raw:
        return ""
    detail = ""
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            err = parsed.get("error")
            err_desc = parsed.get("error_description")
            if isinstance(err, str) and err.strip():
                if isinstance(err_desc, str) and err_desc.strip():
                    desc = err_desc.strip()
                    detail = desc if desc.lower().startswith(err.strip().lower()) else f"{err.strip()}: {desc}"
                else:
                    detail = err.strip()
            elif isinstance(err, dict):
                code = str(err.get("code") or err.get("type") or "").strip()
                msg = str(err.get("message") or err.get("detail") or "").strip()
                if code and msg and not msg.lower().startswith(code.lower()):
                    detail = f"{code}: {msg}"
                else:
                    detail = msg or code
            if not detail:
                detail = str(parsed.get("error_description") or parsed.get("message") or parsed.get("detail") or "").strip()
    except ValueError:
        detail = raw
    return sanitize_oauth_diagnostic(detail, secrets_to_scrub=secrets_to_scrub)


def _required(data, key):
    value = data.get(key)
    if not isinstance(value, str) or not value:
        raise ValueError(f"Missing {key}")
    return value


def _encode(data):
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _decode(value):
    return base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)


def _is_finite_timestamp(value: object) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return math.isfinite(float(value))


def _verify_rsa_pkcs1_sha256(signing_input: bytes, signed: bytes, key: Mapping[str, object]) -> bool:
    n_val = key.get("n")
    e_val = key.get("e")
    if not isinstance(n_val, str) or not isinstance(e_val, str):
        return False
    modulus = int.from_bytes(_decode(n_val), "big")
    exponent = int.from_bytes(_decode(e_val), "big")
    size = (modulus.bit_length() + 7) // 8
    if not (256 <= size <= 1024 and modulus % 2 == 1 and 3 <= exponent < 2**32 and exponent % 2 == 1):
        return False
    if len(signed) != size or int.from_bytes(signed, "big") >= modulus:
        return False
    digest = bytes.fromhex("3031300d060960864801650304020105000420") + hashlib.sha256(signing_input).digest()
    expected = b"\x00\x01" + b"\xff" * (size - len(digest) - 3) + b"\x00" + digest
    recovered = pow(int.from_bytes(signed, "big"), exponent, modulus).to_bytes(size, "big")
    return hmac.compare_digest(recovered, expected)


def _verify_identity(
    token: str,
    keys: dict,
    audience: str,
    nonce: str,
    *,
    leeway: float = CLOCK_SKEW_LEEWAY_SECONDS,
) -> str:
    try:
        if not isinstance(token, str) or not token or len(token) > 16384:
            raise ValueError("Invalid JWT length")
        parts = token.split(".")
        if len(parts) != 3:
            raise ValueError("Malformed JWT structure")
        header, payload, signature = parts
        metadata = json.loads(_decode(header))
        if not isinstance(metadata, dict) or metadata.get("alg") != "RS256":
            raise ValueError("Unsupported signature algorithm")
        kid = _required(metadata, "kid")
        jwk_items = keys.get("keys") if isinstance(keys, Mapping) else None
        if not isinstance(jwk_items, list):
            raise ValueError("Invalid JWKS payload")
        candidates = []
        for item in jwk_items:
            if not isinstance(item, Mapping):
                continue
            if item.get("kid") != kid or item.get("kty") != "RSA":
                continue
            if item.get("alg", "RS256") != "RS256" or item.get("use", "sig") != "sig":
                continue
            candidates.append(item)
        if not candidates:
            raise ValueError("Signing key ID not found in JWKS")

        signed = _decode(signature)
        signing_input = f"{header}.{payload}".encode("ascii")
        verified_sig = False
        for candidate in candidates:
            if _verify_rsa_pkcs1_sha256(signing_input, signed, candidate):
                verified_sig = True
                break
        if not verified_sig:
            raise ValueError("Invalid identity signature")

        claims = json.loads(_decode(payload))
        if not isinstance(claims, dict):
            raise ValueError("Invalid JWT claims object")
        raw_iss = claims.get("iss")
        if not isinstance(raw_iss, str) or raw_iss.rstrip("/") != ISSUER.rstrip("/"):
            raise ValueError("Unmatched issuer")
        raw_aud = claims.get("aud")
        audiences = raw_aud if isinstance(raw_aud, list) else [raw_aud]
        if audience not in audiences or claims.get("nonce") != nonce:
            raise ValueError("Unmatched audience or nonce")
        if len(audiences) > 1 and claims.get("azp") != audience:
            raise ValueError("Unmatched authorized party")
        if "azp" in claims and claims["azp"] != audience:
            raise ValueError("Unmatched authorized party")

        now = time.time()
        exp = claims.get("exp")
        if not _is_finite_timestamp(exp):
            raise ValueError("Invalid exp claim")
        if float(exp) + leeway <= now:
            raise ValueError("Expired identity token")

        nbf = claims.get("nbf")
        if nbf is not None:
            if not _is_finite_timestamp(nbf) or float(nbf) - leeway > now:
                raise ValueError("Identity token not yet valid")

        iat = claims.get("iat")
        if iat is not None:
            if not _is_finite_timestamp(iat) or float(iat) - leeway > now:
                raise ValueError("Identity token issued in the future")

        return _required(claims, "sub")
    except (AttributeError, binascii.Error, KeyError, TypeError, ValueError) as exc:
        reason = sanitize_oauth_diagnostic(str(exc), secrets_to_scrub=(token, nonce))
        suffix = f" ({reason})" if reason else ""
        raise ModelError(f"ChatGPT 登录身份令牌校验未通过{suffix} (ChatGPT returned an invalid sign-in identity)") from None


def _store(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
            temporary = Path(file.name)
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        temporary.replace(path)
    except OSError:
        raise ModelError("The ChatGPT account settings could not be saved") from None
    finally:
        if temporary:
            temporary.unlink(missing_ok=True)


def _render_callback_html(
    *,
    ok: bool,
    headline_en: str,
    stage: str = "",
    detail: str = "",
    secrets_to_scrub: Iterable[str] = (),
) -> bytes:
    safe_en = html.escape(headline_en, quote=True)
    if ok:
        title_zh = "登录已完成"
        sub_zh = "请返回 PartiCraft 继续操作，此浏览器标签页可直接关闭。"
        diagnostic_block = ""
    else:
        title_zh = "登录未完成"
        sub_zh = "请返回 PartiCraft 检查网络/代理或账号状态后重试。"
        clean_stage = html.escape(sanitize_oauth_diagnostic(stage, secrets_to_scrub=secrets_to_scrub), quote=True)
        clean_detail = html.escape(sanitize_oauth_diagnostic(detail, secrets_to_scrub=secrets_to_scrub), quote=True)
        rows: list[str] = []
        if clean_stage:
            rows.append(f'<div class="diag-row"><span class="diag-key">STAGE</span><span>{clean_stage}</span></div>')
        if clean_detail:
            rows.append(f'<div class="diag-row"><span class="diag-key">DETAIL</span><span>{clean_detail}</span></div>')
        if rows:
            diagnostic_block = f'<div class="diag">{"".join(rows)}</div>'
        else:
            diagnostic_block = ""

    page = f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer">
<link rel="icon" type="image/svg+xml" href="{_FAVICON_URI}">
<title>PartiCraft · {title_zh}</title>
<style>
  :root {{
    --bg-void: #F5F5F2;
    --logo-ink: {INK};
    --logo-blue: {ACCENT};
    --bg-sheet: #ECECE8;
    --ink-primary: #111315;
    --ink-secondary: #555B64;
    --line-hair: rgba(17, 19, 21, 0.12);
  }}
  @media (prefers-color-scheme: dark) {{
    :root {{
      --bg-void: #0A0B0D;
      --logo-ink: #F2F5FA;
      --logo-blue: #267BFF;
      --bg-sheet: #101215;
      --ink-primary: #F2F3EF;
      --ink-secondary: #8C929C;
      --line-hair: rgba(242, 243, 239, 0.10);
    }}
  }}
  html, body {{
    margin: 0;
    padding: 0;
    background: var(--bg-void);
    color: var(--ink-primary);
    font-family: "HarmonyOS Sans SC", "PingFang SC", "Microsoft YaHei UI", system-ui, -apple-system, sans-serif;
    -webkit-font-smoothing: antialiased;
  }}
  body {{
    min-height: 100vh;
    display: flex;
    align-items: center;
    justify-content: center;
  }}
  main {{
    width: 100%;
    max-width: 460px;
    padding: 48px 32px;
    box-sizing: border-box;
    text-align: center;
  }}
  .logo {{
    display: block;
    width: 148px;
    max-width: 100%;
    height: auto;
    margin: 0 auto 28px;
    user-select: none;
  }}
  h1 {{
    margin: 0 0 8px;
    font-size: 20px;
    font-weight: 600;
    letter-spacing: -0.01em;
    line-height: 1.35;
    color: var(--ink-primary);
  }}
  .en {{
    margin: 0;
    font-family: "JetBrains Mono", ui-monospace, SFMono-Regular, Consolas, monospace;
    font-size: 12px;
    line-height: 1.5;
    color: var(--ink-secondary);
  }}
  .hairline {{
    border: 0;
    border-top: 1px solid var(--line-hair);
    margin: 20px 0;
  }}
  .sub {{
    margin: 0;
    font-size: 14px;
    line-height: 1.65;
    color: var(--ink-secondary);
  }}
  .diag {{
    margin: 0 0 16px;
    padding: 12px 14px;
    background: var(--bg-sheet);
    border: 1px solid var(--line-hair);
    border-radius: 2px;
    text-align: left;
    font-family: "JetBrains Mono", ui-monospace, SFMono-Regular, Consolas, monospace;
    font-size: 12px;
    line-height: 1.6;
    color: var(--ink-primary);
    word-break: break-word;
  }}
  .diag-row + .diag-row {{
    margin-top: 6px;
    padding-top: 6px;
    border-top: 1px solid var(--line-hair);
  }}
  .diag-key {{
    display: inline-block;
    min-width: 58px;
    margin-right: 8px;
    color: var(--ink-secondary);
    font-variant-numeric: tabular-nums;
  }}
</style>
</head>
<body>
  <main>
    {LOGO_SVG}
    <h1>{title_zh}</h1>
    <p class="en">{safe_en}</p>
    <hr class="hairline">
    {diagnostic_block}
    <p class="sub">{sub_zh}</p>
  </main>
</body>
</html>"""
    return page.encode("utf-8")


async def _write_response(writer, status: str, mime: str, body: bytes, *, head: bool = False) -> None:
    header = (
        f"HTTP/1.1 {status}\r\n"
        f"Content-Type: {mime}\r\n"
        f"Content-Length: {len(body)}\r\n"
        "Connection: close\r\n"
        "Cache-Control: no-store\r\n"
        "Content-Security-Policy: default-src 'none'; img-src data:; style-src 'unsafe-inline'\r\n"
        "Referrer-Policy: no-referrer\r\n\r\n"
    ).encode("ascii")
    writer.write(header if head else header + body)
    await writer.drain()


async def _web_no_content(writer) -> None:
    header = (
        "HTTP/1.1 204 No Content\r\n"
        "Content-Length: 0\r\n"
        "Connection: close\r\n"
        "Cache-Control: no-store\r\n"
        "Referrer-Policy: no-referrer\r\n\r\n"
    ).encode("ascii")
    writer.write(header)
    await writer.drain()


async def _web_reply(
    writer,
    status: str,
    headline_en: str,
    *,
    ok: bool | None = None,
    stage: str = "",
    detail: str = "",
    secrets_to_scrub: Iterable[str] = (),
) -> None:
    is_ok = status.startswith("200") if ok is None else bool(ok)
    body = _render_callback_html(
        ok=is_ok,
        headline_en=headline_en,
        stage=stage,
        detail=detail,
        secrets_to_scrub=secrets_to_scrub,
    )
    await _write_response(writer, status, "text/html; charset=utf-8", body)


@dataclass
class _SignInAttempt:
    task: asyncio.Task | None = None
    committed: bool = False
    cancelled: bool = False

    def cancel(self) -> bool:
        if self.committed or self.task is None or self.task.done():
            return False
        if not self.cancelled:
            self.cancelled = True
            self.task.cancel()
        return True


def _workspace_scope_error(request_id: str = "", *, status: int | None = None) -> ModelError:
    message = (
        "OpenAI 拒绝了此 ChatGPT 工作区的第三方登录权限。"
        f"请检查该工作区的登录策略或联系工作区管理员（{WORKSPACE_SCOPE_DENIED}）。"
    )
    data: dict[str, object] = {
        "reason": WORKSPACE_SCOPE_DENIED,
        "errorCode": WORKSPACE_SCOPE_DENIED,
        "providerId": "chatgpt_codex",
        "transport": "oauth",
    }
    if status is not None:
        data["statusCode"] = status
    if re.fullmatch(r"[A-Za-z0-9_-]{1,128}", request_id):
        data["requestId"] = request_id
        message += f" Request ID: {request_id}"
    data["detail"] = message
    return ModelError(message, data=data)


class CodexSubscription:
    def __init__(self, client: httpx.AsyncClient, state_dir: Path, protect: Callable[[bytes, bool], bytes]):
        self.client = client
        self.secret_path = state_dir / "chatgpt-subscription.bin"
        self.host_path = state_dir / "chatgpt-subscription-host"
        self.protect = protect
        self.lock = asyncio.Lock()
        self._active_auth: _SignInAttempt | None = None
        self._auth_attempts: dict[str, _SignInAttempt] = {}
        self._cache_rejected_models: set[str] = set()
        self._tier_rejected_models: set[str] = set()
        self._sticky_header_rejected: bool = False

    def _load(self):
        try:
            with self.secret_path.open("rb") as file:
                data = file.read(4 * 1024 * 1024 + 1)
        except FileNotFoundError:
            return None
        except OSError:
            raise ModelError("The saved ChatGPT session could not be read") from None
        if len(data) > 4 * 1024 * 1024:
            raise ModelError("The saved ChatGPT session could not be read")
        try:
            session = json.loads(self.protect(data, False))
            for name in ("client_id", "subject", "access_token", "refresh_token", "id_token"):
                _required(session, name)
            if session["client_id"] == DYNAMIC_CLIENT:
                raise ValueError("Missing issued client ID")
            if PLAN_SCOPE not in _required(session, "scopes").split():
                raise ValueError("Missing plan permission")
            expires_at = session["expires_at"]
            if isinstance(expires_at, bool) or not isinstance(expires_at, (int, float)):
                raise ValueError("Invalid saved account expiry")
            if not (0 < float(expires_at) < 10**11) or not isinstance(session["models"], list):
                raise ValueError("Invalid saved account data")
            return session
        except Exception:
            raise ModelError("The saved ChatGPT session could not be read") from None

    def _load_optional(self):
        try:
            return self._load()
        except Exception:
            return None

    def _save(self, session):
        _store(self.secret_path, self.protect(json.dumps(session, allow_nan=False).encode("utf-8"), True))

    def configured(self) -> bool:
        return bool(self._load_optional())

    @staticmethod
    def _display_claims(session: dict, token: str = "id_token") -> dict:
        try:
            claims = json.loads(_decode(session[token].split(".")[1]))
        except (IndexError, KeyError, TypeError, ValueError, UnicodeError):
            return {}
        if not isinstance(claims, dict) or claims.get("sub") != session["subject"]:
            return {}
        return claims

    def account_details(self, badge_override: str | None = None) -> dict:
        session = self._load_optional()
        if not session:
            return {}
        claims = self._display_claims(session)
        details = {}
        for key in ("email", "name"):
            value = claims.get(key)
            if isinstance(value, str) and value.strip() and value.isprintable() and len(value) <= 254:
                details[key] = sanitize_oauth_diagnostic(value, secrets_to_scrub=(
                    session["access_token"], session["refresh_token"], session["id_token"],
                ))

        def token_plan(token):
            auth = token.get("https://api.openai.com/auth")
            return auth.get("chatgpt_plan_type") if isinstance(auth, dict) else None

        access = self._display_claims(session, "access_token")
        for plan in (token_plan(claims), token_plan(access), session.get("plan_type")):
            if isinstance(plan, str):
                badge = plan.strip().upper().replace("_", " ")
                badge = {"PROMAX": "PRO MAX", "EDUCATION": "EDU"}.get(badge, badge)
                if badge in (*CODEX_PLAN_BADGES, "FREE", "GO", "BUSINESS", "EDU", "ULTRA", "ULTRA 20X"):
                    return {**details, "plan": "ChatGPT " + badge.title(), "planBadge": badge, "planDetected": True}
        badge = badge_override if badge_override in CODEX_PLAN_BADGES else "CODEX"
        if badge != "CODEX":
            details["plan"] = "ChatGPT " + badge.title()
        return {**details, "planBadge": badge, "planDetected": False}

    async def usage_windows(self) -> list[dict]:
        return (await self.usage_report())[0]

    async def usage_report(self) -> tuple[list[dict], dict]:
        unavailable = {"configured": True, "status": "unavailable"}
        try:
            async with self.lock:
                if not self.configured():
                    return [], {"configured": False, "status": "unavailable"}
                session = await self._current()
            headers = {"Authorization": "Bearer " + session["access_token"]}
            auth = self._display_claims(session).get("https://api.openai.com/auth")
            account = auth.get("chatgpt_account_id") if isinstance(auth, dict) else None
            if isinstance(account, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", account):
                headers["ChatGPT-Account-Id"] = account
            response = await self.client.get(
                "https://chatgpt.com/backend-api/wham/usage", headers=headers,
                timeout=6.0, follow_redirects=False,
            )
            latest = self._load_optional()
            if not latest or any(latest[key] != session[key] for key in ("client_id", "subject", "access_token")):
                return [], {"configured": bool(latest), "status": "unavailable"}
            if response.status_code in (401, 403):
                return [], {"configured": True, "status": "scope_restricted", "unavailableReason": "third_party_oauth_scope"}
            if response.status_code != 200:
                return [], unavailable
            payload = response.json()
            if not isinstance(payload, dict):
                return [], unavailable
            plan = payload.get("plan_type")
            if isinstance(plan, str) and plan.strip() and plan != latest.get("plan_type"):
                latest["plan_type"] = plan
                self._save(latest)
        except (ModelError, httpx.HTTPError, ValueError, OSError, TimeoutError):
            return [], unavailable
        rate = payload.get("rate_limit")
        if not isinstance(rate, dict):
            rate = {}
        windows = {}
        for slot in ("primary_window", "secondary_window"):
            window = rate.get(slot)
            if not isinstance(window, dict):
                continue
            duration = window.get("limit_window_seconds")
            used = window.get("used_percent")
            if type(duration) not in (int, float) or not 0 < duration < math.inf:
                continue
            if type(used) not in (int, float) or not 0 <= used <= 100:
                continue
            seconds = 18000 if duration <= 86400 else 604800
            item = {"seconds": seconds, "usedPercent": used}
            reset = window.get("reset_at")
            after = window.get("reset_after_seconds")
            if type(reset) in (int, float) and 0 < reset < 10**11:
                item["resetAt"] = reset
            elif type(after) in (int, float) and 0 <= after <= duration:
                item["resetAt"] = int(time.time()) + after
            windows[seconds] = item
        return [windows[key] for key in sorted(windows)], {"configured": True, "status": "ok"}

    def catalog(self) -> list[dict]:
        session = self._load_optional()
        if not session:
            return []
        models = deepcopy(session["models"]) or _clone_default_models()
        for model in models:
            if model["id"].lower().startswith(("gpt-", "codex")):
                model.setdefault("serviceTiers", ["default", "priority"])
            if "reasoningLevels" in model or model.get("defaultReasoningLevel") in ("ultra", "persistent"):
                levels = [v for v in model.get("reasoningLevels", []) if v not in ("ultra", "persistent")]
                model["reasoningLevels"] = levels
                if model.get("defaultReasoningLevel") in ("ultra", "persistent"):
                    model["defaultReasoningLevel"] = "high" if "high" in levels else (levels[-1] if levels else "")
        return models

    def model(self, name: str, effort: str | None = None, *, session_id: str | None = None,
              service_tier: str | None = None):
        session = self._load()
        if not session:
            raise ModelError("The model is unavailable with the connected ChatGPT plan")
        available = session.get("models") or _clone_default_models()
        if not any(model["id"] == name for model in available):
            raise ModelError("The model is unavailable with the connected ChatGPT plan")
        return CodexModel(self, name, (session["client_id"], session["subject"]), effort,
                          session_id=session_id, service_tier=service_tier)

    def _host_id(self):
        try:
            value = self.host_path.read_text("ascii").strip()
        except FileNotFoundError:
            value = f"urn:uuid:{uuid4()}"
            _store(self.host_path, value.encode("ascii"))
        except (OSError, UnicodeError):
            raise ModelError("The saved ChatGPT host ID could not be read") from None
        if not value:
            raise ModelError("The saved ChatGPT host ID is empty")
        return value

    @staticmethod
    async def _cancel_auth(attempt: _SignInAttempt | None) -> bool:
        if attempt is None or not attempt.cancel():
            return False
        await asyncio.shield(asyncio.gather(attempt.task, return_exceptions=True))
        return True

    async def cancel_authenticate(self, attempt_id: str) -> bool:
        return await self._cancel_auth(self._auth_attempts.get(attempt_id))

    async def _json_request(self, method: str, url: str, *, secrets_to_scrub: Iterable[str] = (), **kwargs):
        is_get = method.upper() == "GET"
        timeout = kwargs.pop("timeout", OAUTH_HTTP_TIMEOUT)
        for attempt in range(2):
            try:
                response = await self.client.request(
                    method,
                    url,
                    follow_redirects=False,
                    timeout=timeout,
                    **kwargs,
                )
                if is_get and response.status_code in _RETRYABLE_GET_STATUS_CODES and attempt == 0:
                    await asyncio.sleep(0.25)
                    continue
                response.raise_for_status()
                value = response.json()
                if not isinstance(value, dict):
                    raise ValueError("Expected an object")
                return value
            except (httpx.ConnectError, httpx.ConnectTimeout, httpx.ProxyError) as error:
                if attempt == 0:
                    await asyncio.sleep(0.25)
                    continue
                err_type = type(error).__name__
                err_detail = sanitize_oauth_diagnostic(str(error), secrets_to_scrub=secrets_to_scrub)
                suffix = f": {err_detail}" if err_detail else ""
                if isinstance(error, httpx.ProxyError):
                    raise ModelError(
                        f"系统代理连接失败，请检查代理软件（Clash / v2rayN 等）是否已开启且端口正确 ({err_type}{suffix})"
                    ) from None
                if isinstance(error, httpx.ConnectTimeout):
                    raise ModelError(
                        f"连接 OpenAI 认证/订阅服务超时，请检查网络连接或系统代理配置 ({err_type}{suffix})"
                    ) from None
                raise ModelError(
                    f"无法连接 OpenAI 认证/订阅服务，请检查网络连接或系统代理配置 ({err_type}{suffix})"
                ) from None
            except httpx.TimeoutException as error:
                if is_get and attempt == 0:
                    await asyncio.sleep(0.25)
                    continue
                err_type = type(error).__name__
                raise ModelError(
                    f"连接 OpenAI 认证/订阅服务响应超时，请检查网络连接或系统代理配置 ({err_type})"
                ) from None
            except httpx.HTTPStatusError as error:
                status = error.response.status_code
                info = extract_http_error_info(
                    error.response.content,
                    content_type=error.response.headers.get("content-type", ""),
                    secrets_to_scrub=secrets_to_scrub,
                )
                detail = _extract_oauth_http_detail(error.response.content, secrets_to_scrub=secrets_to_scrub) or format_http_error_detail(info)
                detail_suffix = f": {detail}" if detail else ""
                if WORKSPACE_SCOPE_DENIED in f"{info.code} {info.error_type} {detail}".lower():
                    request_id = sanitize_oauth_diagnostic(
                        error.response.headers.get("x-request-id", ""), secrets_to_scrub=secrets_to_scrub
                    )
                    raise _workspace_scope_error(request_id, status=status) from None
                reason = classify_http_error_reason(status, info)
                if reason == "subscription_not_eligible":
                    raise _build_subscription_not_eligible_error(status, detail) from None
                raise ModelError(
                    f"ChatGPT 账户服务返回 HTTP {status}{detail_suffix} (ChatGPT account request returned HTTP {status})",
                    data={
                        "statusCode": status,
                        "reason": reason,
                        "errorCode": info.code or info.error_type or f"http_{status}",
                        "providerId": "chatgpt_codex",
                        "transport": "oauth",
                        "detail": detail,
                    },
                ) from None
            except (httpx.HTTPError, ValueError) as error:
                if is_get and isinstance(error, httpx.HTTPError) and attempt == 0:
                    await asyncio.sleep(0.25)
                    continue
                err_type = type(error).__name__
                err_detail = sanitize_oauth_diagnostic(str(error), secrets_to_scrub=secrets_to_scrub)
                suffix = f": {err_detail}" if err_detail else ""
                raise ModelError(
                    f"OpenAI 认证/订阅服务请求异常，请检查网络或代理配置 ({err_type}{suffix})"
                ) from None
        raise ModelError("无法连接 OpenAI 认证/订阅服务，请检查网络连接或系统代理配置")

    async def _exchange(self, fields: dict, previous: dict | None = None):
        scrub_values = [
            str(v)
            for k, v in fields.items()
            if k in {"code", "code_verifier", "refresh_token"} and isinstance(v, str)
        ]
        result = await self._json_request(
            "POST",
            f"{ACCOUNTS}/oauth/token",
            data={**fields, "resource": RESOURCE},
            secrets_to_scrub=scrub_values,
        )
        try:
            access = _required(result, "access_token")
            expires_in = result["expires_in"]
            if isinstance(expires_in, bool) or not isinstance(expires_in, (int, float)):
                raise ValueError("Invalid token lifetime")
            expires_seconds = float(expires_in)
            if not math.isfinite(expires_seconds) or not (0 < expires_seconds < 10**10):
                raise ValueError("Invalid token lifetime")

            # RFC 6749 §5.1: 'scope' is OPTIONAL if identical to the client-requested scope.
            raw_scope = result.get("scope")
            if raw_scope is None:
                fallback_scope = (previous or {}).get("scopes")
                scopes = fallback_scope if isinstance(fallback_scope, str) and fallback_scope.strip() else SCOPES
            elif isinstance(raw_scope, str):
                scopes = raw_scope
            else:
                raise ValueError("Invalid token scope")

            if PLAN_SCOPE not in scopes.split():
                raise ModelError(
                    "当前 ChatGPT 账号未授予直连订阅权限（缺少 chatgpt.tokens.use.direct），请确认该账号拥有有效 ChatGPT Plus / Pro / Team / Enterprise 订阅权限 (ChatGPT plan usage permission was not granted)"
                )
            refresh = result.get("refresh_token")
            if refresh is not None:
                refresh = _required(result, "refresh_token")
            return {
                "access_token": access,
                "refresh_token": refresh or _required(previous or {}, "refresh_token"),
                "scopes": scopes,
                "expires_at": time.time() + expires_seconds,
            }, result
        except ModelError:
            raise
        except (KeyError, TypeError, ValueError):
            raise ModelError("ChatGPT 返回的账户令牌字段不完整 (ChatGPT returned an incomplete account token)") from None

    async def _catalog(self, token: str) -> list[dict]:
        response = await self._json_request(
            "GET",
            f"{RESOURCE}/models",
            headers={"Authorization": f"Bearer {token}"},
            secrets_to_scrub=(token,),
        )
        raw_models = response.get("models")
        is_standard_data_list = False
        if isinstance(raw_models, list):
            entries = raw_models
        elif isinstance(response.get("data"), list):
            entries = response["data"]
            is_standard_data_list = True
        else:
            raise ModelError("ChatGPT returned an invalid account model catalog")

        models: dict[str, dict] = {}
        allowed_levels = {"none", "minimal", "low", "medium", "high", "xhigh", "max"}
        for item in entries:
            if not isinstance(item, dict):
                continue
            if "visibility" in item and item.get("visibility") != "list":
                continue
            slug = item.get("slug")
            raw_id = slug if isinstance(slug, str) and slug.strip() else item.get("id")
            if not isinstance(raw_id, str) or not raw_id.strip():
                continue
            name = raw_id.strip()
            if is_standard_data_list and not isinstance(slug, str):
                folded = name.casefold()
                if any(bad in folded for bad in _NON_CHAT_DATA_MODEL_TOKENS):
                    continue
            display = item.get("display_name") or item.get("name")
            label = display.strip() if isinstance(display, str) and display.strip() else name
            model: dict = {"id": name, "name": label}
            limit = item.get("context_window", item.get("inputTokenLimit"))
            if type(limit) is int and limit > 0:
                model["contextLimit"] = limit
            tiers = item.get("service_tiers")
            if isinstance(tiers, list) and any((t.get("id") if isinstance(t, dict) else t) == "priority" for t in tiers):
                model["serviceTiers"] = ["default", "priority"]
            levels = item.get("supported_reasoning_levels")
            if isinstance(levels, list):
                values = [entry.get("effort") if isinstance(entry, dict) else entry for entry in levels]
                values = list(
                    dict.fromkeys(value for value in values if isinstance(value, str) and value in allowed_levels)
                )
                if values:
                    model["reasoning"] = True
                    model["reasoningLevels"] = values
                    default = item.get("default_reasoning_level")
                    if default in ("ultra", "persistent"):
                        default = "high" if "high" in values else values[-1]
                    if default in values:
                        model["defaultReasoningLevel"] = default
            models.setdefault(name, model)
        return _sort_codex_catalog_models(list(models.values()))

    async def _current(self, identity: tuple[str, str] | None = None):
        session = self._load()
        if not session:
            raise ModelError("Connect ChatGPT to use your subscription")
        if identity is not None and (session["client_id"], session["subject"]) != identity:
            raise ModelError("The connected ChatGPT account changed")
        if session["expires_at"] <= time.time() + 60:
            updated, _ = await self._exchange(
                {
                    "grant_type": "refresh_token",
                    "client_id": session["client_id"],
                    "refresh_token": session["refresh_token"],
                },
                session,
            )
            session.update(updated)
            self._save(session)
        return session

    async def access_token(self, identity: tuple[str, str]):
        async with self.lock:
            return (await self._current(identity))["access_token"]

    async def models(self):
        async with self.lock:
            session = await self._current()
            identity = (session["client_id"], session["subject"], session["access_token"])
        failure = None
        try:
            fetched = await self._catalog(session["access_token"])
        except ModelError as error:
            fetched = []
            failure = error
        async with self.lock:
            latest = self._load_optional()
            if not latest or (
                latest["client_id"], latest["subject"], latest["access_token"]
            ) != identity:
                return self.catalog()
            if failure is not None:
                data = failure.data or {}
                if data.get("statusCode") in {401, 403} or data.get("reason") == WORKSPACE_SCOPE_DENIED:
                    raise failure
                if not latest["models"]:
                    raise failure
            models = fetched or latest["models"] or _clone_default_models()
            if latest["models"] != models:
                latest["models"] = models
                self._save(latest)
            return models if fetched else self.catalog()

    async def logout(self):
        await self._cancel_auth(self._active_auth)
        async with self.lock:
            session = self._load_optional()
            if session:
                try:
                    response = await self.client.post(
                        f"{ACCOUNTS}/oauth/revoke",
                        data={
                            "token": session["refresh_token"],
                            "token_type_hint": "refresh_token",
                            "client_id": session["client_id"],
                        },
                        follow_redirects=False,
                        timeout=OAUTH_HTTP_TIMEOUT,
                    )
                    response.raise_for_status()
                except httpx.HTTPError:
                    pass
            self.secret_path.unlink(missing_ok=True)

    async def authenticate(self, *, new_account: bool = False, attempt_id: str | None = None):
        if attempt_id is not None and attempt_id in self._auth_attempts:
            raise ModelError("This ChatGPT sign-in attempt is already running")
        if self._active_auth is not None:
            self._active_auth.cancel()
        attempt = _SignInAttempt()
        attempt.task = asyncio.create_task(self._authenticate(attempt, new_account))
        self._active_auth = attempt
        if attempt_id is not None:
            self._auth_attempts[attempt_id] = attempt
        try:
            return await attempt.task
        except asyncio.CancelledError:
            if not attempt.cancelled:
                raise
            raise ModelError(
                "当前 ChatGPT 登录已取消 (ChatGPT sign-in was cancelled)",
                data={"reason": "oauth_cancelled", "providerId": "chatgpt_codex", "transport": "oauth"},
            ) from None
        finally:
            if self._active_auth is attempt:
                self._active_auth = None
            if attempt_id is not None:
                self._auth_attempts.pop(attempt_id, None)

    async def _authenticate(self, attempt: _SignInAttempt, new_account: bool):
        async with self.lock:
            active = self._load_optional()
            host_id = self._host_id()
        previous = None if new_account else active
        state, nonce, verifier = (secrets.token_urlsafe(32) for _ in range(3))
        loop = asyncio.get_running_loop()
        callback: asyncio.Future[dict[str, list[str]]] = loop.create_future()
        complete: asyncio.Future[tuple[bool, str, str]] = loop.create_future()
        sensitive_values: list[str] = [state, nonce, verifier]

        async def receive(reader, writer):
            try:
                async with asyncio.timeout(5):
                    raw_req_line = await reader.readline()
                    if not raw_req_line:
                        return
                    request = raw_req_line.decode("latin-1", errors="replace").strip().split()
                    size = 0
                    while (line := await reader.readline()) not in (b"", b"\r\n", b"\n"):
                        size += len(line)
                        if size > 32768:
                            raise ValueError("Oversized callback")
                if len(request) != 3:
                    await _web_reply(
                        writer,
                        "400 Bad Request",
                        "Invalid ChatGPT sign-in callback.",
                        ok=False,
                        stage="callback_request",
                        detail="本地回调请求格式无效 (Malformed HTTP request line)",
                        secrets_to_scrub=sensitive_values,
                    )
                    return

                method = request[0].upper()
                location = urlsplit(request[1])
                if location.path == "/favicon.ico" and method in ("GET", "HEAD"):
                    await _write_response(writer, "200 OK", "image/svg+xml", FAVICON_SVG, head=method == "HEAD")
                    return
                if method == "HEAD" or location.path == "/favicon.ico":
                    await _web_no_content(writer)
                    return

                fields = parse_qs(location.query, keep_blank_values=True, max_num_fields=24) if method == "GET" else {}
                supplied_state = fields.get("state", [])
                state_valid = False
                if (
                    method == "GET"
                    and location.path == CALLBACK
                    and not location.netloc
                    and len(supplied_state) == 1
                    and secrets.compare_digest(supplied_state[0].encode("utf-8"), state.encode("ascii"))
                ):
                    state_valid = True

                if not state_valid:
                    await _web_reply(
                        writer,
                        "400 Bad Request",
                        "Invalid ChatGPT sign-in callback.",
                        ok=False,
                        stage="state_verification",
                        detail="回调状态参数不匹配或已过期，请返回 PartiCraft 重新点击登录 (Invalid or expired OAuth callback state)",
                        secrets_to_scrub=sensitive_values,
                    )
                    return

                for raw_code in fields.get("code", ()):
                    if isinstance(raw_code, str) and raw_code:
                        sensitive_values.append(raw_code)

                if not callback.done():
                    callback.set_result(fields)

                ok, fail_stage, fail_detail = await asyncio.shield(complete)
                if ok:
                    await _web_reply(
                        writer,
                        "200 OK",
                        "Sign-in complete. Return to PartiCraft.",
                        ok=True,
                        secrets_to_scrub=sensitive_values,
                    )
                else:
                    await _web_reply(
                        writer,
                        "400 Bad Request",
                        "Sign-in failed. Return to PartiCraft.",
                        ok=False,
                        stage=fail_stage,
                        detail=fail_detail,
                        secrets_to_scrub=sensitive_values,
                    )
            except (ConnectionError, IndexError, TimeoutError, UnicodeError, ValueError, asyncio.CancelledError):
                pass
            finally:
                try:
                    writer.close()
                    await writer.wait_closed()
                except (OSError, ConnectionError):
                    pass

        try:
            server = await asyncio.start_server(receive, "127.0.0.1", 0, limit=16384)
        except OSError:
            raise ModelError("无法启动本地 ChatGPT 登录回调监听端口 (The local ChatGPT sign-in listener could not start)") from None

        stage = "authorize_browser"
        async with server:
            port = server.sockets[0].getsockname()[1]
            redirect_uri = f"http://127.0.0.1:{port}{CALLBACK}"
            fields = {
                "client_id": previous["client_id"] if previous else DYNAMIC_CLIENT,
                "ext_agent_host_id": host_id,
                "response_type": "code",
                "redirect_uri": redirect_uri,
                "scope": SCOPES,
                "resource": RESOURCE,
                "state": state,
                "nonce": nonce,
                "code_challenge_method": "S256",
                "code_challenge": _encode(hashlib.sha256(verifier.encode("ascii")).digest()),
            }
            if previous:
                fields["id_token_hint"] = previous["id_token"]
                sensitive_values.append(previous["id_token"])
            else:
                fields["agent_name_hint"] = "PartiCraft"
            try:
                authorize_url = f"{ACCOUNTS}/authorize?{urlencode(fields)}"
                if not await asyncio.to_thread(webbrowser.open, authorize_url):
                    raise ModelError("无法打开系统默认浏览器进入 ChatGPT 登录页 (Could not open the ChatGPT sign-in page)")

                stage = "await_callback"
                submission = await asyncio.wait_for(callback, timeout=600.0)
                stage = "authorization_callback"
                if "error" in submission:
                    raw_err = submission["error"][0] or "access_denied"
                    raw_desc = submission.get("error_description", [""])[0]
                    detail = sanitize_oauth_diagnostic(
                        f"{raw_err}: {raw_desc}" if raw_desc else raw_err,
                        secrets_to_scrub=sensitive_values,
                    )
                    if WORKSPACE_SCOPE_DENIED in detail.lower():
                        request_ids = submission.get("request_id", submission.get("requestId", []))
                        request_id = ""
                        if len(request_ids) == 1:
                            request_id = sanitize_oauth_diagnostic(request_ids[0], secrets_to_scrub=sensitive_values)
                        raise _workspace_scope_error(request_id)
                    error_code = "access_denied"
                    if re.fullmatch(r"[A-Za-z0-9_-]{1,128}", raw_err) and raw_err in detail:
                        error_code = raw_err
                    raise ModelError(
                        f"ChatGPT 网页授权被拒绝或取消 ({detail}) (ChatGPT authorization was denied)",
                        data={
                            "reason": error_code,
                            "errorCode": error_code,
                            "providerId": "chatgpt_codex",
                            "transport": "oauth",
                            "detail": detail,
                        },
                    )

                codes = submission.get("code", [])
                if len(codes) != 1 or not codes[0]:
                    raise ValueError("Missing authorization code")
                code = codes[0]

                identifiers = submission.get("client_id", [])
                if previous:
                    client_id = previous["client_id"]
                    if "client_id" in submission and identifiers != [client_id]:
                        raise ModelError("ChatGPT returned a different client ID for the selected account")
                elif len(identifiers) == 1 and identifiers[0] and identifiers[0] != DYNAMIC_CLIENT:
                    client_id = identifiers[0]
                else:
                    raise ModelError("OpenAI 未签发有效的客户端 ID (OpenAI did not issue a ChatGPT client ID)")

                stage = "token_exchange"
                session, response = await self._exchange(
                    {
                        "grant_type": "authorization_code",
                        "client_id": client_id,
                        "code": code,
                        "code_verifier": verifier,
                        "redirect_uri": redirect_uri,
                    }
                )
                for secret_key in ("access_token", "refresh_token"):
                    val = session.get(secret_key)
                    if isinstance(val, str) and val:
                        sensitive_values.append(val)
                raw_id_tok = response.get("id_token")
                if isinstance(raw_id_tok, str) and raw_id_tok:
                    sensitive_values.append(raw_id_tok)

                stage = "identity_verification"
                id_token = _required(response, "id_token")
                keys = await self._json_request("GET", f"{ISSUER}/.well-known/jwks.json")
                subject = _verify_identity(id_token, keys, client_id, nonce)

                if active and (previous or active["client_id"] == client_id) and active["subject"] != subject:
                    raise ModelError("ChatGPT returned a different sign-in identity for the selected account")

                stage = "save_credentials"
                # Cache reuse requires the same verified account and issued registration.
                fallback_models = _clone_default_models()
                if previous and previous["models"]:
                    fallback_models = previous["models"]
                persisted_session = {
                    **session,
                    "client_id": client_id,
                    "subject": subject,
                    "id_token": id_token,
                    "models": fallback_models,
                }
                async with self.lock:
                    self._save(persisted_session)
                    attempt.committed = True

                stage = "model_catalog"
                try:
                    fetched_models = await self._catalog(session["access_token"])
                except ModelError:
                    # The verified sign-in already succeeded. Keep its own fallback catalog.
                    fetched_models = []
                async with self.lock:
                    latest = self._load_optional()
                    if not latest or (latest["client_id"], latest["subject"]) != (client_id, subject):
                        raise ModelError("The connected ChatGPT account changed")
                    if latest["access_token"] == session["access_token"] and fetched_models:
                        try:
                            self._save({**latest, "models": fetched_models})
                        except ModelError:
                            pass  # The verified credentials and fallback catalog are already durable.
                        else:
                            latest["models"] = fetched_models
                    models = latest["models"]

                if not complete.done():
                    complete.set_result((True, "complete", ""))
                return models
            except ModelError as error:
                safe_msg = sanitize_oauth_diagnostic(str(error), secrets_to_scrub=sensitive_values)
                if not complete.done():
                    complete.set_result((False, stage, safe_msg))
                raise ModelError(safe_msg, data=error.data) from None
            except TimeoutError:
                msg = "等待浏览器完成 ChatGPT 登录超时（10 分钟），请返回 PartiCraft 重新发起登录 (ChatGPT sign-in timed out)"
                if not complete.done():
                    complete.set_result((False, "timeout", msg))
                raise ModelError(msg) from None
            except (OSError, ValueError) as error:
                reason = sanitize_oauth_diagnostic(str(error), secrets_to_scrub=sensitive_values)
                suffix = f" ({reason})" if reason else ""
                msg = f"ChatGPT 登录回调未返回完整的授权参数{suffix} (ChatGPT sign-in did not return the required authorization)"
                if not complete.done():
                    complete.set_result((False, stage, msg))
                raise ModelError(msg) from None
            finally:
                if not complete.done():
                    complete.set_result(
                        (
                            False,
                            stage,
                            "ChatGPT 登录流程未完成，请返回 PartiCraft 重试 (Sign-in did not complete)",
                        )
                    )


def _content_items(content, role):
    if isinstance(content, str):
        return [{"type": "output_text" if role == "assistant" else "input_text", "text": content}] if content else []
    items = []
    for item in content or []:
        if item.get("type") == "text":
            items.append({"type": "output_text" if role == "assistant" else "input_text", "text": item["text"]})
        elif role == "user" and item.get("type") == "image_url":
            items.append({"type": "input_image", "image_url": item["image_url"]["url"]})
        else:
            raise ModelError("ChatGPT received an unsupported message block")
    return items


def _input_image_items(message: dict) -> list[dict]:
    items = []
    for image in message.get("_images") or ():
        if isinstance(image, dict) and isinstance(image.get("data"), str) and isinstance(image.get("mimeType"), str):
            items.append({
                "type": "input_image",
                "image_url": f"data:{image['mimeType']};base64,{image['data']}",
            })
    return items


def _payload(name, messages, tools, replay, *, include_images: bool = True):
    instructions, items = [], []
    pending_tool_images: list[dict] = []

    def flush_tool_images():
        if pending_tool_images:
            items.append({
                "role": "user",
                "content": [
                    {"type": "input_text", "text": "Attached image(s) from the preceding tool result:"},
                    *pending_tool_images,
                ],
            })
            pending_tool_images.clear()

    for message in messages:
        role = message["role"]
        content = message.get("content")
        if role != "tool":
            flush_tool_images()
        if role in {"system", "developer"}:
            instructions.extend(item["text"] for item in _content_items(content, role))
        elif role == "tool":
            items.append({"type": "function_call_output", "call_id": message["tool_call_id"],
                          "output": content if isinstance(content, str) else json.dumps(content, ensure_ascii=False, separators=(",", ":"), sort_keys=True)})
            if include_images:
                pending_tool_images.extend(_input_image_items(message))
        elif role in {"user", "assistant"}:
            if role == "assistant" and replay:
                private = replay.get(id(message))
                if isinstance(private, list):
                    items.extend(private)
            content_items = _content_items(content, role)
            if role == "user" and include_images:
                content_items.extend(_input_image_items(message))
            if content_items:
                items.append({"role": role, "content": content_items})
            for call in message.get("tool_calls") or []:
                function = call["function"]
                raw_args = function["arguments"]
                args_str = raw_args if isinstance(raw_args, str) else json.dumps(raw_args, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
                items.append({"type": "function_call", "call_id": call["id"], "namespace": TOOL_NAMESPACE,
                              "name": function["name"], "arguments": args_str})
        else:
            raise ModelError("ChatGPT received an unsupported conversation role")
    flush_tool_images()
    payload = {"model": name, "input": items, "store": False, "stream": True,
               "include": ["reasoning.encrypted_content"]}
    if instructions:
        payload["instructions"] = "\n\n".join(instructions)
    if tools:
        sanitized_tools = [
            {
                "type": "function",
                **tool["function"],
                "parameters": sanitize_tool_schema_for_provider(tool["function"].get("parameters"), "chat"),
                "strict": False,
            }
            for tool in tools
        ]
        payload["tools"] = [{"type": "namespace", "name": TOOL_NAMESPACE, "description": "PartiCraft tools",
                             "tools": sanitized_tools}]
        payload["tool_choice"] = "auto"
        payload["parallel_tool_calls"] = True
    return payload


def _build_subscription_not_eligible_error(status_code: int | None, detail: str) -> ModelError:
    code = "subscription_sharing_user_not_eligible"
    message = (
        "OpenAI 未向当前 ChatGPT 账号开放第三方应用的订阅额度共享 "
        "(ChatGPT subscription access denied: subscription_sharing_user_not_eligible)"
    )
    data: dict[str, object] = {
        "reason": "subscription_not_eligible",
        "errorCode": code,
        "providerId": "chatgpt_codex",
        "transport": "oauth",
        "detail": detail or code,
    }
    if status_code is not None:
        data["statusCode"] = status_code
    return ModelError(message, data=data)


def _extract_codex_usage(resp_obj: object) -> dict[str, int] | None:
    if not isinstance(resp_obj, Mapping):
        return None
    raw = resp_obj.get("usage")
    if not isinstance(raw, Mapping):
        return None
    details = raw.get("input_tokens_details")
    cached = details.get("cached_tokens") if isinstance(details, Mapping) else None
    return normalize_usage(
        raw.get("input_tokens"),
        raw.get("output_tokens"),
        raw.get("total_tokens"),
        cache_read=cached,
    )


def _extract_codex_model(resp_obj: object) -> str | None:
    if not isinstance(resp_obj, Mapping):
        return None
    raw = resp_obj.get("model")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return None


def _stream_error(event, *, secrets_to_scrub: Iterable[str] = ()):
    response = event.get("response", {}) if isinstance(event, Mapping) else {}
    error = (response.get("error") if isinstance(response, Mapping) else None) or (
        event.get("error") if isinstance(event, Mapping) else None
    ) or event
    info = extract_http_error_info(json.dumps({"error": error}), secrets_to_scrub=secrets_to_scrub)
    code = info.code or info.error_type
    err_msg = info.message
    detail = format_http_error_detail(info)
    if WORKSPACE_SCOPE_DENIED in f"{code} {detail}".lower():
        return _workspace_scope_error()
    if code == "subscription_sharing_user_not_eligible" or "subscription_sharing_user_not_eligible" in detail.lower():
        return _build_subscription_not_eligible_error(403, detail)
    if code in {
        "subscription_sharing_usage_limit_exceeded",
        "subscription_sharing_usage_unavailable",
        "usage_limit_reached",
        "rate_limit_exceeded",
        "insufficient_quota",
    }:
        extra = f" ({err_msg})" if err_msg else ""
        reason = "rate_limited" if code == "rate_limit_exceeded" else "credits_exhausted"
        return ModelError(
            f"ChatGPT subscription model usage is currently unavailable: 当前 ChatGPT 订阅配额或并发已达上限，可在会话底部直接切换其他模型继续或稍后重试{extra}",
            data={
                "reason": reason,
                "errorCode": code,
                "providerId": "chatgpt_codex",
                "transport": "oauth",
                "detail": detail,
            },
        )
    reason = classify_http_error_reason(None, info)
    if detail:
        return ModelError(
            f"The ChatGPT subscription model failed to complete the response: {detail}",
            data={
                "reason": reason,
                "errorCode": code or "stream_error",
                "providerId": "chatgpt_codex",
                "transport": "oauth",
                "detail": detail,
            },
        )
    return ModelError(
        "The ChatGPT subscription model failed to complete the response",
        data={
            "reason": "bad_request",
            "errorCode": "stream_error",
            "providerId": "chatgpt_codex",
            "transport": "oauth",
            "detail": "",
        },
    )


class CodexModel:
    provider_id = "chatgpt_codex"
    reports_turn_status = True
    supports_thought_callback = True

    def __init__(
        self,
        subscription: CodexSubscription,
        name: str,
        identity: tuple[str, str],
        effort: str | None = None,
        *,
        session_id: str | None = None,
        service_tier: str | None = None,
    ):
        self.subscription, self.name, self.identity = subscription, name, identity
        self.effort = effort
        self.service_tier = service_tier if service_tier in ("default", "priority") else None
        self.session_id = session_id.strip() if isinstance(session_id, str) and session_id.strip() else None

    @property
    def replay_scope(self):
        value = "\0".join(self.identity).encode("utf-8")
        return "codex-subscription", self.name, hashlib.sha256(value).hexdigest()

    def sticky_cache_key(self, payload: Mapping[str, object], *, cache_scope: str = "task") -> str:
        """Build a <=64-char deterministic sticky routing/cache key (pc:<32hex>) aligned across body and session-id header."""
        if self.session_id and cache_scope == "task":
            seed = [self.identity[0], self.identity[1], self.name, self.session_id]
        else:
            seed = [cache_scope, self.name, payload.get("instructions"), payload.get("tools")]
        digest = hashlib.sha256(json.dumps(seed, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()[:32]
        return f"pc:{digest}"

    async def complete(
        self,
        messages,
        tools,
        emit,
        *,
        replay: Mapping[int, object] | None = None,
        on_thought=None,
        effort_override: str | None = None,
        cache_scope: str = "task",
    ) -> ModelTurn:
        token = await self.subscription.access_token(self.identity)
        scrub = (token,) if isinstance(token, str) and token else ()
        has_images = any(isinstance(msg, dict) and bool(msg.get("_images")) for msg in messages)
        include_images = True
        attempts: list[dict[str, object]] = []
        next_retry_reason: str | None = None
        rejected_models = getattr(self.subscription, "_cache_rejected_models", set())
        cache_rejected = getattr(self, "_cache_rejected", False) or (self.name in rejected_models)
        cache_enabled = os.getenv("PARTICRAFT_CODEX_PROMPT_CACHE_KEY", "1") != "0" and not cache_rejected
        sticky_header_enabled = (
            cache_enabled
            and cache_scope == "task"
            and os.getenv("PARTICRAFT_CODEX_STICKY_HEADER", "1") != "0"
            and not getattr(self.subscription, "_sticky_header_rejected", False)
        )
        rejected_tiers = getattr(self.subscription, "_tier_rejected_models", set())
        effective_effort = effort_override if effort_override is not None else self.effort
        while True:
            attempt_entry: dict[str, object] = {
                "attempt_id": secrets.token_hex(12),
                "attempt_index": len(attempts),
                "retry_reason": next_retry_reason,
                "include_images": include_images,
                "status_code": None,
            }
            attempts.append(attempt_entry)
            next_retry_reason = None
            content = []
            final = None
            incomplete = None
            incomplete_resp = None
            stream_model: str | None = None
            try:
                payload = _payload(self.name, messages, tools, replay, include_images=include_images)
                if self.service_tier == "priority" and cache_scope != "title" and self.name not in rejected_tiers:
                    payload["service_tier"] = "priority"
                if effective_effort:
                    payload["reasoning"] = {"effort": effective_effort}
                headers = {"Authorization": f"Bearer {token}", "Accept": "text/event-stream"}
                if cache_enabled:
                    cache_key = self.sticky_cache_key(payload, cache_scope=cache_scope)
                    payload["prompt_cache_key"] = cache_key
                    if sticky_header_enabled:
                        headers["session-id"] = cache_key
                note_attempt(attempt_entry)
                async with self.subscription.client.stream(
                    "POST", f"{RESOURCE}/responses", json=payload, follow_redirects=False,
                    headers=headers,
                ) as response:
                    attempt_entry["status_code"] = response.status_code
                    if response.is_error:
                        body_bytes = await response.aread()
                        payload_error = error_payload(body_bytes)
                        note_usage(_extract_codex_usage(payload_error.get("response")) or _extract_codex_usage(payload_error))
                        info = extract_http_error_info(
                            body_bytes,
                            content_type=response.headers.get("content-type", ""),
                            secrets_to_scrub=scrub,
                        )
                        detail = format_http_error_detail(info)
                        if WORKSPACE_SCOPE_DENIED in f"{info.code} {info.error_type} {detail}".lower():
                            request_id = sanitize_oauth_diagnostic(
                                response.headers.get("x-request-id", ""), secrets_to_scrub=scrub,
                            )
                            raise _workspace_scope_error(request_id, status=response.status_code)
                        reason = classify_http_error_reason(response.status_code, info)
                        if reason == "subscription_not_eligible":
                            raise _build_subscription_not_eligible_error(response.status_code, detail)
                        if reason == "credits_exhausted" or response.status_code in {402, 429}:
                            extra = f" ({detail})" if detail else ""
                            raise ModelError(
                                f"ChatGPT model endpoint returned HTTP {response.status_code}: 当前 ChatGPT 订阅额度或请求频率已达上限，可在会话底部切换其他可用模型继续或稍后重试{extra}",
                                data={
                                    "statusCode": response.status_code,
                                    "reason": reason,
                                    "errorCode": info.code or info.error_type or f"http_{response.status_code}",
                                    "providerId": "chatgpt_codex",
                                    "transport": "oauth",
                                    "detail": detail,
                                },
                            )
                        body_low = body_bytes.lower()
                        if response.status_code == 400 and sticky_header_enabled and (
                            b"session-id" in body_low or b"session_id" in body_low
                        ):
                            self.subscription._sticky_header_rejected = True
                            sticky_header_enabled = False
                            next_retry_reason = "transport_retry"
                            continue
                        if response.status_code == 400 and "service_tier" in payload and b"service_tier" in body_low:
                            rejected_tiers.add(self.name)
                            next_retry_reason = "transport_retry"
                            continue
                        if response.status_code == 400 and cache_enabled and b"prompt_cache_key" in body_low:
                            self._cache_rejected = True
                            if hasattr(self.subscription, "_cache_rejected_models"):
                                self.subscription._cache_rejected_models.add(self.name)
                            cache_enabled = False
                            sticky_header_enabled = False
                            next_retry_reason = "transport_retry"
                            continue
                        if response.status_code == 400 and has_images and include_images:
                            include_images = False
                            next_retry_reason = "image_fallback_retry"
                            continue
                        msg = f"ChatGPT model endpoint returned HTTP {response.status_code}"
                        if detail:
                            msg = f"{msg}: {detail}"
                        raise ModelError(
                            msg,
                            data={
                                "statusCode": response.status_code,
                                "reason": reason,
                                "errorCode": info.code or info.error_type or f"http_{response.status_code}",
                                "providerId": "chatgpt_codex",
                                "transport": "oauth",
                                "detail": detail,
                            },
                        )
                    data = []
                    async for line in response.aiter_lines():
                        if line.startswith("data:"):
                            data.append(line[5:].removeprefix(" "))
                            continue
                        if line or not data:
                            continue
                        event = json.loads("\n".join(data))
                        data.clear()
                        kind = event["type"]
                        note_usage(_extract_codex_usage(event.get("response")) or _extract_codex_usage(event))
                        if kind in {"response.output_text.delta", "response.refusal.delta"}:
                            delta = _required(event, "delta")
                            content.append(delta)
                            await emit(delta)
                        elif kind == "response.reasoning_summary_text.delta" and on_thought is not None:
                            t_delta = event.get("delta")
                            if isinstance(t_delta, str) and t_delta:
                                await on_thought(t_delta)
                        elif kind == "response.created":
                            stream_model = _extract_codex_model(event.get("response")) or stream_model
                        elif kind == "response.completed":
                            final = event["response"]
                            if final.get("status") not in (None, "completed"):
                                raise _stream_error(event, secrets_to_scrub=scrub)
                            break
                        elif kind == "response.incomplete":
                            incomplete_resp = event["response"]
                            incomplete = incomplete_resp["incomplete_details"]["reason"]
                            break
                        elif kind in {"response.failed", "error"}:
                            raise _stream_error(event, secrets_to_scrub=scrub)
            except ModelError:
                raise
            except httpx.HTTPStatusError as error:
                info = extract_http_error_info(
                    error.response.content,
                    content_type=error.response.headers.get("content-type", ""),
                    secrets_to_scrub=scrub,
                )
                detail = format_http_error_detail(info)
                reason = classify_http_error_reason(error.response.status_code, info)
                if reason == "subscription_not_eligible":
                    raise _build_subscription_not_eligible_error(error.response.status_code, detail) from None
                msg = f"ChatGPT model endpoint returned HTTP {error.response.status_code}"
                if detail:
                    msg = f"{msg}: {detail}"
                raise ModelError(
                    msg,
                    data={
                        "statusCode": error.response.status_code,
                        "reason": reason,
                        "errorCode": info.code or info.error_type or f"http_{error.response.status_code}",
                        "providerId": "chatgpt_codex",
                        "transport": "oauth",
                        "detail": detail,
                    },
                ) from None
            except httpx.HTTPError as error:
                reason = "stream_timeout" if isinstance(error, httpx.TimeoutException) else "stream_disconnected"
                raise ModelError("ChatGPT 响应流超时或连接中断。请核对已完成的操作后继续。",
                                 data={"reason": reason, "transport": "oauth"}) from None
            except (AttributeError, KeyError, TypeError, ValueError):
                raise ModelError("The ChatGPT model stream failed or contained malformed data",
                                 data={"reason": "stream_incomplete", "transport": "oauth"}) from None
            if incomplete in {"max_output_tokens", "content_filter"}:
                reason = "length" if incomplete == "max_output_tokens" else "content_filter"
                return ModelTurn(
                    "".join(content),
                    [],
                    reason,
                    usage=_extract_codex_usage(incomplete_resp),
                    resolved_model=_extract_codex_model(incomplete_resp) or stream_model,
                    attempts=attempts,
                )
            if final is None:
                raise ModelError("The ChatGPT model stream ended without a complete response",
                                 data={"reason": "stream_incomplete" if incomplete else "stream_disconnected",
                                       "transport": "oauth"})
            try:
                turn = await self._finish(final["output"], content, emit)
                turn.usage = _extract_codex_usage(final)
                turn.resolved_model = _extract_codex_model(final) or stream_model
                turn.attempts = attempts
                return turn
            except (AttributeError, KeyError, TypeError, ValueError):
                raise ModelError("The ChatGPT response contained malformed output") from None
        raise ModelError("The ChatGPT model stream failed or contained malformed data")

    @staticmethod
    async def _finish(output, content, emit):
        calls, remembered, text_items = [], [], []
        refused = False
        for item in output:
            kind = item["type"]
            if kind == "function_call":
                if item.get("namespace") not in (None, TOOL_NAMESPACE):
                    raise ValueError("Unexpected namespace")
                call_id = _required(item, "call_id")
                calls.append({"id": call_id, "type": "function", "function": {
                    "name": _required(item, "name"), "arguments": _required(item, "arguments"),
                }})
            elif kind == "reasoning" and item.get("encrypted_content"):
                remembered.append({key: item[key] for key in ("type", "id", "summary", "encrypted_content")
                                   if key in item})
            elif kind == "message":
                for block in item.get("content", []):
                    if block["type"] == "output_text":
                        text_items.append(block["text"])
                    elif block["type"] == "refusal":
                        text_items.append(block["refusal"])
                        refused = True
        if len({call["id"] for call in calls}) != len(calls) or (calls and refused):
            raise ValueError("Inconsistent function calls")
        if not content and text_items:
            content.extend(text_items)
            await emit("".join(text_items))
        if not calls and not refused:
            messages = [item for item in output if item["type"] == "message"]
            if not "".join(content).strip() or (messages and all(item.get("phase") == "commentary" for item in messages)):
                raise ModelError("ChatGPT 未给出最终答复。已保留工具回执，请核对进度后继续。",
                                 data={"reason": "empty_output", "transport": "oauth"})
        reason = "tool_calls" if calls else "content_filter" if refused else "stop"
        return ModelTurn("".join(content), calls, reason, replay=remembered or None)

    async def summarize_title(self, user_text: str) -> str | None:
        transport = getattr(getattr(self.subscription, "client", None), "_transport", None)
        if isinstance(transport, httpx.MockTransport) and not getattr(self, "allow_mock_title_summary", False):
            return None
        from .title_summarizer import TITLE_SYSTEM_PROMPT, sanitize_llm_title

        snippet = (user_text or "").strip()
        if not snippet:
            return None
        from .context_compiler import compile_context
        messages = compile_context(profile="title", title=[
            {"role": "system", "content": TITLE_SYSTEM_PROMPT},
            {"role": "user", "content": snippet},
        ])

        async def _noop(_chunk: str) -> None:
            return None

        try:
            async with asyncio.timeout(12.0):
                turn = await self.complete(
                    messages, [], _noop, replay={}, effort_override="low", cache_scope="title",
                )
            self._last_title_usage = getattr(turn, "usage", None)
            self._last_title_segments = measure_request_segments(messages[:1], [], messages[1:])
            return sanitize_llm_title(turn.content)
        except Exception:
            return None
