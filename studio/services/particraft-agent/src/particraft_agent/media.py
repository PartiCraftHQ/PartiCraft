"""Image compression, vision capability detection, and private-key sanitization."""

from __future__ import annotations

import base64
import binascii
from collections.abc import Iterable
from dataclasses import dataclass
import html
import io
import json
from pathlib import Path
import os
import re
from urllib.parse import unquote
import zlib

try:
    from tianix_solver_sdk.error_sanitize import sanitize_credentials
except ImportError:  # Standalone Agent installations can omit the solver SDK.
    sanitize_credentials = None


_TEXT_ONLY_MODEL_RE = re.compile(
    r"^(?:deepseek-coder|gpt-3\.5|text-davinci|text-curie|text-babbage|text-ada)",
    re.IGNORECASE,
)


def sanitize_message(message: dict) -> dict:
    """Remove internal metadata and reasoning without provider provenance."""
    if "reasoning_content" not in message and not any(
        isinstance(key, str) and key.startswith("_") for key in message
    ):
        return message
    return {
        key: value for key, value in message.items()
        if key != "reasoning_content" and not (isinstance(key, str) and key.startswith("_"))
    }


def supports_vision(protocol: str, hostname: str | None, model_name: str) -> bool:
    """Best-effort check for whether the configured endpoint accepts image blocks.

    Modern endpoints (including DeepSeek Flash/V4, OpenAI, Anthropic, Gemini, etc.)
    accept image blocks directly; endpoints that reject image_url return HTTP 400
    and Model.complete() automatically retries text-only and caches the scope.
    """
    if protocol in {"anthropic", "gemini"}:
        return True
    name = (model_name or "").strip().lower()
    if name and _TEXT_ONLY_MODEL_RE.search(name):
        return False
    return True


def compress_image_b64(
    data_b64: str,
    mime_type: str = "image/png",
    *,
    max_side: int = 1280,
    quality: int = 82,
    max_raw_bytes: int = 160 * 1024,
    prefer_png: bool = False,
) -> dict | None:
    """Decode and downscale a base64 image into a compact payload."""
    if not isinstance(data_b64, str) or not data_b64:
        return None
    try:
        raw = base64.b64decode(data_b64, validate=False)
    except (binascii.Error, ValueError):
        return None
    if not raw:
        return None

    is_gif = mime_type == "image/gif" or raw[:6] in (b"GIF87a", b"GIF89a")
    out_mime = (
        "image/gif"
        if is_gif
        else (mime_type if mime_type in {"image/png", "image/jpeg", "image/webp"} else "image/png")
    )
    try:
        from PIL import Image, ImageOps

        with Image.open(io.BytesIO(raw)) as opened:
            is_animated_gif = is_gif and (getattr(opened, "is_animated", False) or getattr(opened, "n_frames", 1) > 1)
            if is_animated_gif and prefer_png:
                # UI preview: preserve full animated GIF frames without flattening to Frame 0 JPEG.
                if len(raw) <= 8 * 1024 * 1024:
                    orig_w, orig_h = opened.size
                    return {
                        "mimeType": "image/gif",
                        "data": base64.b64encode(raw).decode("ascii"),
                        "width": orig_w,
                        "height": orig_h,
                        "origWidth": orig_w,
                        "origHeight": orig_h,
                        "sizeBytes": len(raw),
                        "animated": True,
                    }
            if is_gif and not is_animated_gif and len(raw) <= max_raw_bytes and max(opened.size) <= max_side:
                orig_w, orig_h = opened.size
                return {
                    "mimeType": "image/gif",
                    "data": base64.b64encode(raw).decode("ascii"),
                    "width": orig_w,
                    "height": orig_h,
                    "origWidth": orig_w,
                    "origHeight": orig_h,
                    "sizeBytes": len(raw),
                }
            if is_animated_gif and not prefer_png and len(raw) <= max_raw_bytes and max(opened.size) <= max_side:
                orig_w, orig_h = opened.size
                return {
                    "mimeType": "image/gif",
                    "data": base64.b64encode(raw).decode("ascii"),
                    "width": orig_w,
                    "height": orig_h,
                    "origWidth": orig_w,
                    "origHeight": orig_h,
                    "sizeBytes": len(raw),
                    "animated": True,
                }
            image = ImageOps.exif_transpose(opened)
            orig_w, orig_h = image.size
            width, height = orig_w, orig_h
            needs_resize = max(orig_w, orig_h) > max_side
            needs_reencode = needs_resize or len(raw) > max_raw_bytes or out_mime not in {"image/jpeg", "image/png", "image/webp"}

            if not needs_reencode:
                out_bytes = raw
            else:
                if needs_resize:
                    scale = max_side / float(max(orig_w, orig_h))
                    width = max(1, int(round(orig_w * scale)))
                    height = max(1, int(round(orig_h * scale)))
                    image = image.resize((width, height), Image.Resampling.LANCZOS)
                out_bytes = b""
                if prefer_png and out_mime == "image/png":
                    png_buffer = io.BytesIO()
                    image.save(png_buffer, format="PNG", optimize=True)
                    png_bytes = png_buffer.getvalue()
                    if len(png_bytes) <= max_raw_bytes:
                        out_bytes = png_bytes
                        out_mime = "image/png"
                if not out_bytes:
                    if image.mode in {"RGBA", "LA"} or (image.mode == "P" and "transparency" in image.info):
                        rgba = image.convert("RGBA")
                        background = Image.new("RGB", rgba.size, (255, 255, 255))
                        background.paste(rgba, mask=rgba.getchannel("A"))
                        rgb = background
                    else:
                        rgb = image.convert("RGB")
                    buffer = io.BytesIO()
                    rgb.save(buffer, format="JPEG", quality=quality, optimize=True)
                    out_bytes = buffer.getvalue()
                    out_mime = "image/jpeg"
        return {
            "mimeType": out_mime,
            "data": base64.b64encode(out_bytes).decode("ascii"),
            "width": width,
            "height": height,
            "origWidth": orig_w,
            "origHeight": orig_h,
            "sizeBytes": len(out_bytes),
        }
    except Exception:
        if len(raw) > 512 * 1024:
            return None
        return {
            "mimeType": out_mime,
            "data": base64.b64encode(raw).decode("ascii"),
            "sizeBytes": len(raw),
        }


def extract_tool_images(outcome: object) -> tuple[object, list[dict], list[dict]]:
    """Strip large base64 image blobs from an MCP tool outcome.

    Returns:
      - sanitized_outcome: safe, compact dict for LLM text tool-content and ACP rawOutput
      - model_images: compressed images suitable for vision-capable model requests
      - ui_images: compact preview images with metadata for ACP tool_call_update content
    """
    if not isinstance(outcome, dict) or not isinstance(outcome.get("content"), list):
        return outcome, [], []

    has_image = any(
        isinstance(block, dict) and block.get("type") == "image" and isinstance(block.get("data"), str)
        for block in outcome["content"]
    )
    if not has_image:
        return outcome, [], []

    sanitized_blocks: list[dict] = []
    model_images: list[dict] = []
    ui_images: list[dict] = []

    for block in outcome["content"]:
        if not isinstance(block, dict) or block.get("type") != "image" or not isinstance(block.get("data"), str):
            sanitized_blocks.append(block)
            continue

        mime = block.get("mimeType") if isinstance(block.get("mimeType"), str) else "image/png"
        meta = block.get("_meta") if isinstance(block.get("_meta"), dict) else None
        annotations = block.get("annotations") if isinstance(block.get("annotations"), dict) else None
        source_path = meta.get("particraft/source_path") if meta else None
        source_label = Path(source_path).name if isinstance(source_path, str) and source_path else mime

        model_img = compress_image_b64(block["data"], mime, max_side=1280, quality=84, max_raw_bytes=180 * 1024)
        ui_img = compress_image_b64(
            block["data"],
            mime,
            max_side=1600,
            quality=92,
            max_raw_bytes=420 * 1024,
            prefer_png=True,
        )

        dims = ""
        if model_img and model_img.get("origWidth") and model_img.get("origHeight"):
            dims = f" ({model_img['origWidth']}x{model_img['origHeight']})"
        elif ui_img and ui_img.get("origWidth") and ui_img.get("origHeight"):
            dims = f" ({ui_img['origWidth']}x{ui_img['origHeight']})"

        sanitized_blocks.append({
            "type": "text",
            "text": f"[Image loaded: {source_label}{dims}]",
        })

        if model_img:
            entry = {"mimeType": model_img["mimeType"], "data": model_img["data"]}
            if isinstance(source_path, str) and source_path:
                entry["sourcePath"] = source_path
            model_images.append(entry)

        if ui_img:
            ui_block: dict = {
                "type": "image",
                "data": ui_img["data"],
                "mimeType": ui_img["mimeType"],
            }
            if annotations is not None:
                ui_block["annotations"] = annotations
            if meta is not None:
                ui_block["_meta"] = meta
            ui_images.append(ui_block)

    sanitized = {**outcome, "content": sanitized_blocks}
    return sanitized, model_images, ui_images


_SECRET_PEM_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"
)
_SECRET_JWT_RE = re.compile(r"eyJ[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]*")
_DIGEST_QUOTED_VALUE_PATTERN = (
    r""""(?:\\[^\r\n]|[^"\\\r\n])*\""""
    r"""|'(?:\\[^\r\n]|[^'\\\r\n])*'"""
    r"""|\\"(?:\\\\\\"|\\\\\\\\|\\[^"\\\r\n]|[^"\\\r\n])*\\\""""
    r"""|\\'(?:\\\\\\'|\\\\\\\\|\\[^'\\\r\n]|[^'\\\r\n])*\\'"""
)
_SECRET_AUTH_HEADER_RE = re.compile(
    r"""(?i)(\bAuthorization\\*['"]?\s*[:=]\s*\\*['"]?)"""
    r"""(?:(?:Bearer|Basic|Token)\s+[^\s"',;\\，。；！？、（）]+"""
    r"""|Digest\s+(?=\S)(?:=\s*(?:""" + _DIGEST_QUOTED_VALUE_PATTERN + r""")|=(?!\s*\\?["'])|[^"'\r\n;\\=])+)"""
)
_SECRET_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+")
_SECRET_KEY_PREFIX_RE = re.compile(
    r"\b(?:sk|rk|rt|at|oa|xai|gsk)-[A-Za-z0-9_-]{4,}"
    r"|\bAIza[0-9A-Za-z_-]{12,}"
    r"|\b(?:rt|at)_[A-Za-z0-9_-]{6,}"
    r"|\bgh[pousr]_[A-Za-z0-9_]{20,}"
    r"|\bgithub_pat_[A-Za-z0-9_]{20,}"
    r"|\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"
    r"|\bxox[baprs]-[A-Za-z0-9-]{16,}"
    r"|\bhf_[A-Za-z0-9]{20,}"
    r"|\bphc_[A-Za-z0-9]{20,}"
)
_SECRET_URL_CREDS_RE = re.compile(r"(?i)(https?://)([^/\s:@]+:[^/\s@]+@)")
PRIVATE_FIELDS = {
    "api_key", "apikey", "api-key", "x-api-key", "x-goog-api-key", "access_token",
    "accesstoken", "refresh_token", "refreshtoken", "id_token", "idtoken",
    "auth_token", "authtoken", "bridge_token", "bridgetoken", "session_token",
    "sessiontoken", "bearer_token", "bearertoken", "api_token", "apitoken",
    "client_token", "clienttoken", "secret_token", "secrettoken",
    "token", "authorization", "password", "passwd", "secret",
    "client_secret", "access_key", "secret_key", "private_key", "code_verifier",
}
_NON_SECRET_TOKEN_LOOKAHEAD = (
    r"(?!(?:be|input[_-]?|output[_-]?|total[_-]?|prompt[_-]?|completion[_-]?"
    r"|cached[_-]?|reasoning[_-]?|max[_-]?)token(?![A-Za-z0-9_.-]))"
)
_PRIVATE_FIELD_RE = re.compile(
    r"(?i)^" + _NON_SECRET_TOKEN_LOOKAHEAD +
    r"(?:[a-z0-9_.-]*?(?:api[_-]?key|apikey|access[_-]?key|secret[_-]?key|private[_-]?key"
    r"|client[_-]?secret|token|secret|password|passwd|authorization|code_verifier))$"
)
_SECRET_KEY_STEM = (
    _NON_SECRET_TOKEN_LOOKAHEAD +
    r"(?:[A-Za-z0-9_.-]*?(?:api[_-]?key|apikey|access[_-]?key|secret[_-]?key|private[_-]?key"
    r"|client[_-]?secret|token|secret|password|passwd|authorization|code_verifier))"
)
_SECRET_CLI_FLAG_RE = re.compile(
    r"(?i)(--" + _SECRET_KEY_STEM + r")(\s+|=)"
    r"""(?:(\\+["']).*?(?:\3|$)|"(?:\\.|[^"\\])*(?:"|$)|'(?:\\.|[^'\\])*(?:'|$)|(?!--)[^\s&"',;]+)"""
)
_SECRET_PARAM_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9_.-])(" + _SECRET_KEY_STEM +
    r")(\\*['\"]?\s*[:=](?!=)\s*)"
    r"""(?:(\\+["']).*?(?:\3|$)|"(?:\\.|[^"\\])*(?:"|$)|"""
    r"""'(?:\\.|[^'\\])*(?:'|$)|[^\s&"',;，。；！？、（）]+)""",
    re.MULTILINE,
)
# Match absolute local paths, file:/// URLs, and Windows/POSIX UNC paths without
# touching URLs like https://... or artifact://... or relative project paths.
_LOCAL_PATH_RE = re.compile(
    r"""(?i)(?:(?<![\w./\\])file:///?|[a-z]:\\+|(?<![a-z0-9_])[a-z]:/+"""
    r"""|(?<![\w./\\])(?:/(?:Users|home|tmp|var)/|\\\\[^\\/\s]+[\\/])"""
    r"""|(?:^|(?<=[\s"'=(<\[,;（，；：])|(?<![a-z0-9_.+-]:)(?<=:))//[^\\/\s]+[\\/])"""
    r"""[^\r\n"'<>|;,，。；：！？、“”]*"""
)
# Unquoted directory names may contain spaces. A following size statement
# belongs to the diagnostic, provided it is past the last path separator.
_SIZE_SUFFIX_RE = re.compile(r"[ \t]+(?=(?:[\u4e00-\u9fff]+[ \t]*)?\d+(?:\.\d+)?[ \t]*(?:[kmgt]i?)?B(?![a-z0-9_.]))", re.I)
_ASCII_B64_CRLF_TRANS = str.maketrans("", "", "\r\n")
_STRICT_BASE64_RE = re.compile(r"^[A-Za-z0-9+/]+={0,2}$")
_MAX_VERIFIED_RASTER_B64_CHARS = 96 * 1024 * 1024
_BMP_DIB_HEADER_SIZES = frozenset({12, 40, 52, 56, 108, 124})
_PNG_COLOR_BIT_DEPTHS: dict[int, frozenset[int]] = {
    0: frozenset({1, 2, 4, 8, 16}),
    2: frozenset({8, 16}),
    3: frozenset({1, 2, 4, 8}),
    4: frozenset({8, 16}),
    6: frozenset({8, 16}),
}
_JPEG_SOF_MARKERS = frozenset({
    0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
    0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF,
})
_JPEG_PROGRESSIVE_RESYNC_MARKERS = frozenset({0xC4, 0xCC, 0xDA, 0xDB, 0xDD, 0xFE})
_TIFF_TYPE_SIZES: dict[int, int] = {
    1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1,
    7: 1, 8: 2, 9: 4, 10: 8, 11: 4, 12: 8,
}
_RASTER_MIME_MAP: dict[str, frozenset[str]] = {
    "png": frozenset({"image/png", "image/x-png", "image/apng"}),
    "jpeg": frozenset({"image/jpeg", "image/jpg", "image/pjpeg"}),
    "gif": frozenset({"image/gif"}),
    "webp": frozenset({"image/webp"}),
    "bmp": frozenset({"image/bmp", "image/x-bmp", "image/x-ms-bmp"}),
    "ico": frozenset({"image/x-icon", "image/vnd.microsoft.icon", "image/ico", "image/icon"}),
    "tiff": frozenset({"image/tiff", "image/x-tiff"}),
}
_B64_NO_SPACE_BODY = r"[A-Za-z0-9+/]+(?:\r?\n[A-Za-z0-9+/]+)*(?:(?:\r?\n)?=(?:(?:\r?\n)?=)?)?"
_IMAGE_DATA_URI_FULL_RE = re.compile(
    r"(?i)^data:(image/[A-Za-z0-9.+-]+);base64,(" + _B64_NO_SPACE_BODY + r")\r?\n?$"
)
_IMAGE_DATA_URI_INLINE_RE = re.compile(
    r"""(?i)(?<![A-Za-z0-9_.-])data:(image/[A-Za-z0-9.+-]+);base64,([A-Za-z0-9+/]+={0,2})(?:$|(?=[\s"'<>)\]},;]))"""
)
_RASTER_MAGIC_B64_HEAD = (
    r"(?:iVBORw0KGg[o-r]|/9j/|R0lGOD[dl]h|UklGR|Qk[0-3]"
    r"|SUkqA[A-P]|TU0AK[g-v]|AAABA[A-P]|AAACA[A-P])"
)
_FORGED_RASTER_MAGIC_B64_RE = re.compile(
    r"(?<![A-Za-z0-9+/])" + _RASTER_MAGIC_B64_HEAD + r"[A-Za-z0-9+/]*={0,2}"
)
_DRIVE_PATH_PATTERN = r"""(?:[a-z]:\\+|(?<![A-Za-z0-9_])[a-z]:/+)[^\x00-\x1f\x7f\s"'<>|;,]+"""
_FORGED_RASTER_GLUED_PATH_AT_RE = re.compile(
    _RASTER_MAGIC_B64_HEAD
    + r"""[A-Za-z0-9+/=]*?((?i:file:///?[^\r\n"'<>|;,]*|[a-z]:[\\/]+[^\r\n"'<>|;,]*"""
    + r"""|/(?:Users|home|tmp|var|etc|private|root)/[^\r\n"'<>|;,]*"""
    + r"""|\\\\[^\\/\s]+[\\/][^\r\n"'<>|;,]*|(?<!:)//[^\\/\s"'<>|;,]+[\\/][^\r\n"'<>|;,]*))"""
)
_GLUED_DATA_URI_PATH_RE = re.compile(
    r"""(?i)(data:image/[A-Za-z0-9.+-]+;base64,[A-Za-z0-9+/=]*?)"""
    r"""(file:///?[^\r\n"'<>|;,]*|[a-z]:[\\/]+[^\r\n"'<>|;,]*|/(?:Users|home|tmp|var|etc|private|root)/[^\r\n"'<>|;,]*|(?<!:)//[^\\/\s+\[\]]+[\\/][^\r\n"'<>|;,+\[\]]*)"""
)
_GLUED_INNER_PATH_RE = re.compile(
    r"""(?i)(file:///?[^\r\n"'<>|;,]*|(?:[a-z]:\\+|(?<![A-Za-z0-9_])[a-z]:/+)[^\r\n"'<>|;,]*|/(?:Users|home|tmp|var|etc|private|root)/[^\r\n"'<>|;,]*|(?<!:)//[^\\/\s+\[\]]+[\\/][^\r\n"'<>|;,+\[\]]*)"""
)
_UNBOUNDED_EMBEDDED_KEY_RE = re.compile(
    r"(?:sk|rk|xai|gsk)-(?:ant-|proj-|live-|test-)[A-Za-z0-9_-]{10,}"
    r"|gh[pousr]_[A-Za-z0-9_]{20,}"
    r"|github_pat_[A-Za-z0-9_]{20,}"
    r"|xox[baprs]-[A-Za-z0-9-]{16,}"
    r"|hf_[A-Za-z0-9]{20,}"
    r"|phc_[A-Za-z0-9]{20,}"
)
_DOTDOT_SEGMENT_RE = re.compile(r"^\.\.(?:$|[\s)\]}:;,\"'>])")
_SECRET_URL_QUERY_RE = re.compile(
    r"(?i)([?&#](?:key|[A-Za-z0-9_.-]*(?:api[_-]?key|apikey|access[_-]?key|token|secret|password|passwd)|code)=)([^&\s\"'#，。；！？、（）]+)"
)
_PATH_TARGET_RE = re.compile(
    r"""(?i)(?:file:///?[^\s"'<>|;,]+"""
    + r"""|""" + _DRIVE_PATH_PATTERN
    + r"""|(?:(?<![A-Za-z0-9_./\\])|(?<=:))/(?:Users|home|tmp|var|etc|private|root)/[^\s"'<>|;,]+"""
    + r"""|\\\\[^\\/\s]+[\\/][^\s"'<>|;,]+"""
    + r"""|(?:^|(?<=[\s"'=(<\[,;?&]))//[A-Za-z0-9._-]+/[A-Za-z0-9._-]+)"""
)


def _contains_high_confidence_secret(text: str) -> bool:
    return bool(
        _SECRET_PEM_RE.search(text)
        or _SECRET_AUTH_HEADER_RE.search(text)
        or _SECRET_BEARER_RE.search(text)
        or _SECRET_KEY_PREFIX_RE.search(text)
        or _SECRET_PARAM_RE.search(text)
    )


def _has_glued_unverified_path(text: str) -> bool:
    if "data:image/" in text.lower():
        for m in _GLUED_DATA_URI_PATH_RE.finditer(text):
            b64_start = m.start() + m.group(0).index(",") + 1
            lead = re.match(r"[A-Za-z0-9+/]+={0,2}", text[b64_start:])
            if not (lead and m.start(2) < b64_start + lead.end() and is_verified_raster_base64(lead.group(0))):
                return True
    for m in _FORGED_RASTER_GLUED_PATH_AT_RE.finditer(text):
        b64_m = _FORGED_RASTER_MAGIC_B64_RE.match(text, m.start())
        if not (b64_m and m.start(1) < b64_m.end() and is_verified_raster_base64(b64_m.group(0))):
            return True
    return False


def _text_has_redaction_target(text: str) -> bool:
    if not text:
        return False
    if _contains_high_confidence_secret(text) or _UNBOUNDED_EMBEDDED_KEY_RE.search(text):
        return True
    if _SECRET_JWT_RE.search(text) or _SECRET_URL_CREDS_RE.search(text) or _SECRET_CLI_FLAG_RE.search(text) or _SECRET_URL_QUERY_RE.search(text):
        return True
    if _PATH_TARGET_RE.search(text) or _has_glued_unverified_path(text):
        return True
    if "%" in text:
        decoded = unquote(text)
        if decoded != text and (_PATH_TARGET_RE.search(decoded) or _has_glued_unverified_path(decoded)):
            return True
    return False


def _safe_zlib_decompress(payload: bytes, max_bytes: int = 1024 * 1024) -> bytes | None:
    try:
        decomp = zlib.decompressobj()
        out = decomp.decompress(payload, max_bytes + 1)
        if len(out) > max_bytes or decomp.unconsumed_tail:
            return None
        tail = decomp.flush(max_bytes + 1 - len(out))
        if len(out) + len(tail) > max_bytes or not decomp.eof:
            return None
        return out + tail
    except zlib.error:
        return None


def _verify_png_text_chunk(ctype: bytes, chunk_bytes: bytes) -> bool:
    nul = chunk_bytes.find(0)
    if nul <= 0 or nul > 79:
        return False
    keyword = chunk_bytes[:nul].decode("latin1")
    rest = chunk_bytes[nul + 1:]
    if ctype == b"tEXt":
        body_text = rest.decode("latin1")
    elif ctype == b"zTXt":
        if not rest or rest[0] != 0:
            return False
        raw_txt = _safe_zlib_decompress(rest[1:])
        if raw_txt is None:
            return False
        body_text = raw_txt.decode("latin1")
    else:  # iTXt
        if len(rest) < 4:
            return False
        comp_flag = rest[0]
        comp_method = rest[1]
        if comp_flag not in (0, 1) or (comp_flag == 1 and comp_method != 0):
            return False
        p1 = rest.find(0, 2)
        if p1 < 0:
            return False
        p2 = rest.find(0, p1 + 1)
        if p2 < 0:
            return False
        raw_body = rest[p2 + 1:]
        if comp_flag == 1:
            decomp_body = _safe_zlib_decompress(raw_body)
            if decomp_body is None:
                return False
            raw_body = decomp_body
        body_text = raw_body.decode("utf-8", errors="replace")
    combined = f"{keyword}={body_text}\n{body_text}"
    return not _text_has_redaction_target(combined)


def _verify_png_bytes(data: bytes) -> bool:
    n = len(data)
    if n < 57 or data[:8] != b"\x89PNG\r\n\x1a\n":
        return False
    view = memoryview(data)
    pos = 8
    chunk_idx = 0
    seen_idat = False
    idat_bytes = 0
    checked_zlib_hdr = False
    while pos < n:
        if pos + 12 > n:
            return False
        length = int.from_bytes(view[pos:pos + 4], "big")
        if length > 0x7FFFFFFF or pos + 12 + length > n:
            return False
        ctype = bytes(view[pos + 4:pos + 8])
        if not all((65 <= b <= 90) or (97 <= b <= 122) for b in ctype):
            return False
        chunk_view = view[pos + 8:pos + 8 + length]
        calc_crc = zlib.crc32(chunk_view, zlib.crc32(ctype)) & 0xFFFFFFFF
        expected_crc = int.from_bytes(view[pos + 8 + length:pos + 12 + length], "big")
        if calc_crc != expected_crc:
            return False
        if chunk_idx == 0:
            if ctype != b"IHDR" or length != 13:
                return False
            width = int.from_bytes(chunk_view[0:4], "big")
            height = int.from_bytes(chunk_view[4:8], "big")
            bit_depth = chunk_view[8]
            color_type = chunk_view[9]
            comp = chunk_view[10]
            filt = chunk_view[11]
            interlace = chunk_view[12]
            allowed_depths = _PNG_COLOR_BIT_DEPTHS.get(color_type)
            if (
                width <= 0 or width > 0x7FFFFFFF
                or height <= 0 or height > 0x7FFFFFFF
                or allowed_depths is None
                or bit_depth not in allowed_depths
                or comp != 0
                or filt != 0
                or interlace not in (0, 1)
            ):
                return False
        else:
            if ctype == b"IHDR":
                return False
            if ctype == b"IDAT":
                seen_idat = True
                idat_bytes += length
                if not checked_zlib_hdr and length >= 2:
                    b0 = chunk_view[0]
                    b1 = chunk_view[1]
                    if (b0 & 0x0F) != 8 or (b0 >> 4) > 7 or ((b0 * 256 + b1) % 31) != 0:
                        return False
                    checked_zlib_hdr = True
            elif ctype in (b"tEXt", b"zTXt", b"iTXt"):
                if not _verify_png_text_chunk(ctype, bytes(chunk_view)):
                    return False
            elif ctype == b"IEND":
                if length != 0 or pos + 12 != n:
                    return False
                return seen_idat and idat_bytes >= 6 and checked_zlib_hdr
        pos += 12 + length
        chunk_idx += 1
    return False


def _verify_jpeg_bytes(data: bytes) -> bool:
    n = len(data)
    if n < 20 or data[0] != 0xFF or data[1] != 0xD8 or data[2] != 0xFF or data[-2:] != b"\xff\xd9":
        return False
    pos = 2
    seen_sof = False
    is_progressive = False
    while pos < n:
        if data[pos] != 0xFF:
            return False
        while pos < n and data[pos] == 0xFF:
            pos += 1
        if pos >= n:
            return False
        marker = data[pos]
        pos += 1
        if marker in (0x00, 0xD8):
            return False
        if marker == 0xD9:
            return False  # EOI before any SOS scan
        if marker == 0x01 or 0xD0 <= marker <= 0xD7:
            continue
        if marker < 0xC0 or marker == 0xFF or pos + 2 > n:
            return False
        seg_len = int.from_bytes(data[pos:pos + 2], "big")
        if seg_len < 2 or pos + seg_len > n:
            return False
        if marker in _JPEG_SOF_MARKERS:
            if seg_len < 8:
                return False
            precision = data[pos + 2]
            height = int.from_bytes(data[pos + 3:pos + 5], "big")
            width = int.from_bytes(data[pos + 5:pos + 7], "big")
            num_comp = data[pos + 7]
            if (
                precision not in (8, 12, 16)
                or height <= 0
                or width <= 0
                or not (1 <= num_comp <= 4)
                or seg_len != 8 + 3 * num_comp
            ):
                return False
            seen_sof = True
            if marker in (0xC2, 0xCA):
                is_progressive = True
            pos += seg_len
        elif marker == 0xDA:  # SOS
            if not seen_sof or seg_len < 6:
                return False
            ns = data[pos + 2]
            if not (1 <= ns <= 4) or seg_len != 6 + 2 * ns:
                return False
            pos += seg_len
            # Scan entropy-coded stream: every 0xFF must be followed by 0x00, 0xFF, D0..D7, or final D9
            while True:
                ff_pos = data.find(0xFF, pos)
                if ff_pos < 0 or ff_pos + 1 >= n:
                    return False
                nxt = data[ff_pos + 1]
                if nxt == 0x00 or 0xD0 <= nxt <= 0xD7:
                    pos = ff_pos + 2
                    continue
                k = ff_pos + 1
                while k < n and data[k] == 0xFF:
                    k += 1
                if k >= n:
                    return False
                m_after = data[k]
                if m_after == 0xD9:
                    return k == n - 1
                if 0xD0 <= m_after <= 0xD7:
                    pos = k + 1
                    continue
                if is_progressive and m_after in _JPEG_PROGRESSIVE_RESYNC_MARKERS:
                    pos = k - 1
                    break
                return False
        else:
            if marker == 0xFE:
                comment_txt = data[pos + 2:pos + seg_len].decode("latin1")
                if _text_has_redaction_target(comment_txt):
                    return False
            pos += seg_len
    return False


def _skip_gif_subblocks(data: bytes, pos: int) -> int:
    n = len(data)
    while pos < n:
        sub_len = data[pos]
        pos += 1
        if sub_len == 0:
            return pos
        pos += sub_len
        if pos > n:
            return -1
    return -1


def _verify_gif_bytes(data: bytes) -> bool:
    n = len(data)
    if n < 26 or data[:6] not in (b"GIF87a", b"GIF89a"):
        return False
    ls_w = int.from_bytes(data[6:8], "little")
    ls_h = int.from_bytes(data[8:10], "little")
    if ls_w <= 0 or ls_h <= 0:
        return False
    packed = data[10]
    gct_size = 3 * (1 << ((packed & 0x07) + 1)) if (packed & 0x80) else 0
    pos = 13 + gct_size
    if pos >= n:
        return False
    seen_image = False
    while pos < n:
        intro = data[pos]
        pos += 1
        if intro == 0x21:  # Extension
            if pos >= n:
                return False
            ext_label = data[pos]
            pos += 1
            ext_start = pos
            pos = _skip_gif_subblocks(data, pos)
            if pos < 0:
                return False
            if ext_label in (0xFE, 0x01):
                if _text_has_redaction_target(data[ext_start:pos].decode("latin1")):
                    return False
        elif intro == 0x2C:  # Image Descriptor
            if pos + 9 > n:
                return False
            iw = int.from_bytes(data[pos + 4:pos + 6], "little")
            ih = int.from_bytes(data[pos + 6:pos + 8], "little")
            if iw <= 0 or ih <= 0:
                return False
            ipacked = data[pos + 8]
            pos += 9
            if ipacked & 0x80:
                pos += 3 * (1 << ((ipacked & 0x07) + 1))
            if pos >= n:
                return False
            lzw_min = data[pos]
            pos += 1
            if not (1 <= lzw_min <= 12) or pos >= n or data[pos] == 0:
                return False
            pos = _skip_gif_subblocks(data, pos)
            if pos < 0:
                return False
            seen_image = True
        elif intro == 0x3B:  # Trailer
            return seen_image and pos == n
        else:
            return False
    return False


def _verify_webp_bytes(data: bytes) -> bool:
    n = len(data)
    if n < 20 or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        return False
    riff_size = int.from_bytes(data[4:8], "little")
    if riff_size + 8 != n:
        return False
    pos = 12
    chunk_idx = 0
    seen_bitstream = False
    while pos < n:
        if pos + 8 > n:
            return False
        fourcc = data[pos:pos + 4]
        if not all(32 <= b <= 126 for b in fourcc):
            return False
        csize = int.from_bytes(data[pos + 4:pos + 8], "little")
        payload_start = pos + 8
        payload_end = payload_start + csize
        if payload_end > n:
            return False
        if chunk_idx == 0 and fourcc not in (b"VP8 ", b"VP8L", b"VP8X"):
            return False
        if fourcc == b"VP8 ":
            if csize < 10 or (data[payload_start] & 1) != 0 or data[payload_start + 3:payload_start + 6] != b"\x9d\x01\x2a":
                return False
            w = int.from_bytes(data[payload_start + 6:payload_start + 8], "little") & 0x3FFF
            h = int.from_bytes(data[payload_start + 8:payload_start + 10], "little") & 0x3FFF
            if w <= 0 or h <= 0:
                return False
            seen_bitstream = True
        elif fourcc == b"VP8L":
            if csize < 5 or data[payload_start] != 0x2F:
                return False
            bits = int.from_bytes(data[payload_start + 1:payload_start + 5], "little")
            if (bits >> 29) != 0:
                return False
            seen_bitstream = True
        elif fourcc == b"VP8X":
            if csize != 10:
                return False
        elif fourcc == b"ANMF":
            if csize < 16:
                return False
            seen_bitstream = True
        pad = csize & 1
        if pad:
            if payload_end >= n or data[payload_end] != 0:
                return False
        pos = payload_end + pad
        chunk_idx += 1
    return pos == n and seen_bitstream


def _verify_bmp_bytes(data: bytes) -> bool:
    n = len(data)
    if n < 26 or data[:2] != b"BM" or data[6:10] != b"\x00\x00\x00\x00":
        return False
    bf_size = int.from_bytes(data[2:6], "little")
    if bf_size != n:
        return False
    bf_off = int.from_bytes(data[10:14], "little")
    dib_size = int.from_bytes(data[14:18], "little")
    if dib_size not in _BMP_DIB_HEADER_SIZES or bf_off < 14 + dib_size or bf_off >= bf_size:
        return False
    if dib_size == 12:
        width = int.from_bytes(data[18:20], "little")
        height = int.from_bytes(data[20:22], "little")
        planes = int.from_bytes(data[22:24], "little")
        bpp = int.from_bytes(data[24:26], "little")
        comp = 0
        bi_size_image = 0
        clr_used = 0
        if width <= 0 or height <= 0 or planes != 1 or bpp not in (1, 4, 8, 24):
            return False
        palette_entry_bytes = 3
    else:
        width = int.from_bytes(data[18:22], "little", signed=True)
        raw_h = int.from_bytes(data[22:26], "little", signed=True)
        if width <= 0 or raw_h == 0 or raw_h == -0x80000000:
            return False
        height = abs(raw_h)
        planes = int.from_bytes(data[26:28], "little")
        bpp = int.from_bytes(data[28:30], "little")
        comp = int.from_bytes(data[30:34], "little")
        bi_size_image = int.from_bytes(data[34:38], "little")
        clr_used = int.from_bytes(data[46:50], "little") if 14 + dib_size >= 54 else 0
        if planes != 1 or bpp not in (1, 2, 4, 8, 16, 24, 32) or comp not in (0, 1, 2, 3, 6):
            return False
        palette_entry_bytes = 4
    max_palette_entries = (1 << bpp) if bpp <= 8 else 0
    if clr_used > max_palette_entries and bpp <= 8:
        return False
    max_header_extra = (max_palette_entries * palette_entry_bytes) + (16 if comp in (3, 6) else 0)
    if bf_off - (14 + dib_size) > max_header_extra:
        return False
    actual_pixels = bf_size - bf_off
    if comp in (0, 3, 6):
        row_stride = ((width * bpp + 31) // 32) * 4
        expected_pixels = row_stride * height
        if dib_size == 124 and actual_pixels > expected_pixels:
            prof_off = int.from_bytes(data[112:116], "little")
            prof_size = int.from_bytes(data[116:120], "little")
            padded_prof = prof_size + ((4 - (prof_size & 3)) & 3)
            if 14 + prof_off != bf_off + expected_pixels or actual_pixels != expected_pixels + padded_prof:
                return False
        elif actual_pixels != expected_pixels:
            return False
        if bi_size_image not in (0, expected_pixels, actual_pixels):
            return False
    else:
        if not ((comp == 1 and bpp == 8) or (comp == 2 and bpp == 4)):
            return False
        if actual_pixels < 2 or data[-2:] != b"\x00\x01":
            return False
        if bi_size_image not in (0, actual_pixels):
            return False
    return True


def _verify_ico_dib_bytes(sub: bytes) -> bool:
    if len(sub) < 44:
        return False
    dib_size = int.from_bytes(sub[0:4], "little")
    if dib_size != 40:
        return False
    w = int.from_bytes(sub[4:8], "little", signed=True)
    h2 = int.from_bytes(sub[8:12], "little", signed=True)
    planes = int.from_bytes(sub[12:14], "little")
    bpp = int.from_bytes(sub[14:16], "little")
    comp = int.from_bytes(sub[16:20], "little")
    clr_used = int.from_bytes(sub[32:36], "little")
    if (
        not (1 <= w <= 256)
        or not (2 <= h2 <= 512)
        or (h2 & 1) != 0
        or planes != 1
        or bpp not in (1, 4, 8, 16, 24, 32)
        or comp != 0
    ):
        return False
    h = h2 // 2
    if bpp <= 8:
        entries = clr_used if 0 < clr_used <= (1 << bpp) else (1 << bpp)
        palette_bytes = entries * 4
    else:
        palette_bytes = 0
    xor_stride = ((w * bpp + 31) // 32) * 4
    and_stride = ((w + 31) // 32) * 4
    return len(sub) == dib_size + palette_bytes + (xor_stride + and_stride) * h


def _verify_ico_bytes(data: bytes) -> bool:
    n = len(data)
    if n < 22:
        return False
    reserved = int.from_bytes(data[0:2], "little")
    ico_type = int.from_bytes(data[2:4], "little")
    count = int.from_bytes(data[4:6], "little")
    if reserved != 0 or ico_type not in (1, 2) or not (1 <= count <= 64):
        return False
    dir_end = 6 + 16 * count
    if dir_end >= n:
        return False
    spans: list[tuple[int, int]] = []
    for idx in range(count):
        base = 6 + 16 * idx
        size = int.from_bytes(data[base + 8:base + 12], "little")
        offset = int.from_bytes(data[base + 12:base + 16], "little")
        if size < 40 or offset < dir_end or offset + size > n:
            return False
        sub = data[offset:offset + size]
        if sub.startswith(b"\x89PNG\r\n\x1a\n"):
            if not _verify_png_bytes(sub):
                return False
        elif not _verify_ico_dib_bytes(sub):
            return False
        spans.append((offset, offset + size))
    spans.sort()
    cursor = dir_end
    for start, end in spans:
        if start > cursor:
            if start - cursor > 3 or any(b != 0 for b in data[cursor:start]):
                return False
        cursor = max(cursor, end)
    return cursor == n


def _read_tiff_int_values(
    data: bytes, endian: str, ttype: int, count: int, inline_or_off: bytes
) -> list[int] | None:
    if ttype not in (3, 4) or count <= 0 or count > 65536:
        return None
    unit = 2 if ttype == 3 else 4
    total = unit * count
    if total <= 4:
        buf = inline_or_off[:total]
    else:
        off = int.from_bytes(inline_or_off, endian)
        if off < 8 or off + total > len(data):
            return None
        buf = data[off:off + total]
    return [int.from_bytes(buf[i * unit:(i + 1) * unit], endian) for i in range(count)]


def _verify_tiff_bytes(data: bytes) -> bool:
    n = len(data)
    if n < 26:
        return False
    if data[:4] == b"II*\x00":
        endian = "little"
    elif data[:4] == b"MM\x00*":
        endian = "big"
    else:
        return False
    ifd_off = int.from_bytes(data[4:8], endian)
    if ifd_off < 8 or ifd_off >= n:
        return False
    spans: list[tuple[int, int]] = [(0, 8)]
    visited: set[int] = set()
    ifd_index = 0
    while ifd_off != 0:
        if ifd_off in visited or len(visited) >= 64 or ifd_off < 8 or ifd_off + 2 > n:
            return False
        visited.add(ifd_off)
        num_entries = int.from_bytes(data[ifd_off:ifd_off + 2], endian)
        ifd_end = ifd_off + 2 + 12 * num_entries + 4
        if not (1 <= num_entries <= 512) or ifd_end > n:
            return False
        spans.append((ifd_off, ifd_end))
        width_vals: list[int] | None = None
        height_vals: list[int] | None = None
        data_offsets: list[int] | None = None
        data_counts: list[int] | None = None
        for idx in range(num_entries):
            ebase = ifd_off + 2 + 12 * idx
            tag = int.from_bytes(data[ebase:ebase + 2], endian)
            ttype = int.from_bytes(data[ebase + 2:ebase + 4], endian)
            tcount = int.from_bytes(data[ebase + 4:ebase + 8], endian)
            raw_val = data[ebase + 8:ebase + 12]
            unit = _TIFF_TYPE_SIZES.get(ttype)
            if unit is None or tcount < 0:
                return False
            val_bytes = unit * tcount
            if val_bytes > 4:
                val_off = int.from_bytes(raw_val, endian)
                if val_off < 8 or val_off + val_bytes > n:
                    return False
                spans.append((val_off, val_off + val_bytes))
                val_slice = data[val_off:val_off + val_bytes]
            else:
                val_slice = raw_val[:val_bytes]
            if ttype == 2 and val_slice:
                if _text_has_redaction_target(val_slice.rstrip(b"\x00").decode("latin1")):
                    return False
            if tag == 256:
                width_vals = _read_tiff_int_values(data, endian, ttype, tcount, raw_val)
            elif tag == 257:
                height_vals = _read_tiff_int_values(data, endian, ttype, tcount, raw_val)
            elif tag in (273, 324):
                data_offsets = _read_tiff_int_values(data, endian, ttype, tcount, raw_val)
            elif tag in (279, 325):
                data_counts = _read_tiff_int_values(data, endian, ttype, tcount, raw_val)
        if ifd_index == 0:
            if (
                not width_vals or len(width_vals) != 1 or width_vals[0] <= 0
                or not height_vals or len(height_vals) != 1 or height_vals[0] <= 0
                or not data_offsets or not data_counts or len(data_offsets) != len(data_counts)
            ):
                return False
        if data_offsets and data_counts:
            if len(data_offsets) != len(data_counts):
                return False
            for d_off, d_cnt in zip(data_offsets, data_counts):
                if d_cnt <= 0 or d_off < 8 or d_off + d_cnt > n:
                    return False
                spans.append((d_off, d_off + d_cnt))
        ifd_off = int.from_bytes(data[ifd_end - 4:ifd_end], endian)
        ifd_index += 1
    spans.sort()
    cursor = 0
    for start, end in spans:
        if start > cursor:
            if any(b != 0 for b in data[cursor:start]):
                return False
        cursor = max(cursor, end)
    if cursor < n:
        if n - cursor > 1 or data[cursor] != 0:
            return False
    try:
        from PIL import Image
    except ImportError:
        return True
    try:
        with Image.open(io.BytesIO(data)) as img:
            img.verify()
    except Exception:
        return False
    return True


def _detect_verified_raster_container(data: bytes) -> str | None:
    if len(data) < 20:
        return None
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png" if _verify_png_bytes(data) else None
    if data.startswith(b"\xff\xd8\xff"):
        return "jpeg" if _verify_jpeg_bytes(data) else None
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "gif" if _verify_gif_bytes(data) else None
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp" if _verify_webp_bytes(data) else None
    if data[:2] == b"BM":
        return "bmp" if _verify_bmp_bytes(data) else None
    if data[:4] in (b"\x00\x00\x01\x00", b"\x00\x00\x02\x00"):
        return "ico" if _verify_ico_bytes(data) else None
    if data.startswith((b"II*\x00", b"MM\x00*")):
        return "tiff" if _verify_tiff_bytes(data) else None
    return None


def is_verified_raster_base64(raw_b64: str, mime: str | None = None) -> bool:
    """Verify strict Base64 framing, complete raster container structure/CRC, and zero credential smuggling."""
    if not isinstance(raw_b64, str) or len(raw_b64) < 24 or len(raw_b64) > _MAX_VERIFIED_RASTER_B64_CHARS:
        return False
    # Layer 1: forbid spaces/tabs and bare '\r'; decode 100% of payload with zero >64 KiB blind spot.
    if " " in raw_b64 or "\t" in raw_b64:
        return False
    if "\r" in raw_b64 and "\r" in raw_b64.replace("\r\n", ""):
        return False
    norm_mime: str | None = None
    if mime is not None:
        if not isinstance(mime, str):
            return False
        norm_mime = mime.strip().lower().split(";", 1)[0].strip()
        if not norm_mime or not norm_mime.startswith("image/") or "svg" in norm_mime or "xml" in norm_mime:
            return False
    compact = raw_b64.translate(_ASCII_B64_CRLF_TRANS)
    n = len(compact)
    if n < 24 or (n & 3) != 0 or not _STRICT_BASE64_RE.fullmatch(compact):
        return False
    try:
        decoded = base64.b64decode(compact, validate=True)
    except (binascii.Error, ValueError):
        return False
    # Layer 2: full binary container structure + checksums + zero trailing bytes + MIME match.
    detected = _detect_verified_raster_container(decoded)
    if detected is None:
        return False
    if norm_mime is not None and norm_mime not in _RASTER_MIME_MAP[detected]:
        return False
    # Layer 3: high-confidence plaintext credential counter-scan on raw Base64 and decoded bytes.
    if _contains_high_confidence_secret(raw_b64) or _contains_high_confidence_secret(decoded.decode("latin1")):
        return False
    return True


def is_private_field(name: object) -> bool:
    if not isinstance(name, str):
        return False
    low = name.strip().lower()
    return low in PRIVATE_FIELDS or bool(_PRIVATE_FIELD_RE.fullmatch(low))


def _normalize_workspace_root(workspace_root: str | Path | None) -> tuple[Path, str] | None:
    if not workspace_root:
        return None
    try:
        resolved = Path(workspace_root).resolve()
    except (OSError, ValueError):
        return None
    norm = resolved.as_posix().rstrip("/")
    if not norm:
        return None
    return resolved, (norm.lower() if os.name == "nt" else norm)


def _strip_file_scheme(raw: str) -> str:
    if not raw.lower().startswith("file://"):
        return raw
    body = unquote(raw[7:])
    # file:///C:/... -> C:/... ; file:///home/... -> /home/...
    if len(body) >= 3 and body[0] == "/" and body[1].isalpha() and body[2] == ":":
        return body[1:]
    if body.startswith("localhost/"):
        body = body[len("localhost"):]
        if len(body) >= 3 and body[0] == "/" and body[1].isalpha() and body[2] == ":":
            return body[1:]
    return body


def _has_lexical_escape(rel_path: str) -> bool:
    depth = 0
    for seg in rel_path.split("/"):
        stripped = seg.rstrip()
        if not stripped or stripped == ".":
            continue
        if _DOTDOT_SEGMENT_RE.match(stripped):
            depth -= 1
            if depth < 0:
                return True
        else:
            depth += 1
    return False


def _split_local_path_suffix(raw: str) -> tuple[str, str]:
    """Peel unbalanced outer closing brackets or trailing ':label' suffixes from a matched path."""
    lower = raw.lower()
    if lower.startswith("file://"):
        start_idx = 7
        if len(raw) > 10 and raw[7] == "/" and raw[8].isalpha() and raw[9] == ":":
            start_idx = 10
        elif lower.startswith("file://localhost/") and len(raw) > 19 and raw[17].isalpha() and raw[18] == ":":
            start_idx = 19
    elif len(raw) >= 2 and raw[0].isalpha() and raw[1] == ":":
        start_idx = 2
    else:
        start_idx = 0

    paren = 0
    wide_paren = 0
    brack = 0
    brace = 0
    seen_sep = False
    size_suffix = _SIZE_SUFFIX_RE.search(raw, max(raw.rfind("/"), raw.rfind("\\")) + 1)
    for idx in range(start_idx, len(raw)):
        ch = raw[idx]
        if size_suffix and idx == size_suffix.start() and not (paren or wide_paren or brack or brace):
            return raw[:idx], raw[idx:]
        if ch in ("/", "\\"):
            seen_sep = True
        elif ch == "(":
            paren += 1
        elif ch == ")":
            if paren == 0:
                return raw[:idx], raw[idx:]
            paren -= 1
        elif ch == "（":
            wide_paren += 1
        elif ch == "）":
            if wide_paren == 0:
                return raw[:idx], raw[idx:]
            wide_paren -= 1
        elif ch == "[":
            brack += 1
        elif ch == "]":
            if brack == 0:
                return raw[:idx], raw[idx:]
            brack -= 1
        elif ch == "{":
            brace += 1
        elif ch == "}":
            if brace == 0:
                return raw[:idx], raw[idx:]
            brace -= 1
        elif ch == ":" and seen_sep:
            next_ch = raw[idx + 1] if idx + 1 < len(raw) else ""
            if next_ch not in ("/", "\\"):
                return raw[:idx], raw[idx:]
    return raw, ""


def _normalize_local_path_core(raw: str, ws_info: tuple[Path, str] | None) -> str:
    if ws_info is None:
        return "[local path]"
    ws_path, ws_prefix = ws_info
    text = _strip_file_scheme(raw)
    # Collapse JSON double-escaped backslashes for prefix matching.
    normalized = text.replace("\\\\", "/").replace("\\", "/")
    # Collapse repeated slashes after drive letter (e.g. C://foo -> C:/foo)
    normalized = re.sub(r"^([A-Za-z]:)/+", r"\1/", normalized)
    cmp_text = normalized.lower() if os.name == "nt" else normalized
    if cmp_text == ws_prefix:
        return "."
    if cmp_text.startswith(ws_prefix + "/"):
        rest = normalized[len(ws_prefix) + 1:]
        # If another absolute path follows in the same matched span, redact it recursively.
        rest = _LOCAL_PATH_RE.sub(lambda m: _normalize_local_path(m.group(0), ws_info), rest)
        # Lexical depth check across '/' segments without splitting on whitespace.
        if _has_lexical_escape(rest):
            return "[local path]"
        candidate = re.sub(r"/+", "/", rest).lstrip("/")
        if candidate:
            try:
                if not (ws_path / candidate).resolve().is_relative_to(ws_path):
                    return "[local path]"
            except (OSError, ValueError):
                return "[local path]"
        return rest or "."
    # Handle exact workspace root followed by whitespace/prose (e.g. "F:/proj done")
    if cmp_text.startswith(ws_prefix) and len(cmp_text) > len(ws_prefix) and cmp_text[len(ws_prefix)].isspace():
        rest = normalized[len(ws_prefix):]
        rest = _LOCAL_PATH_RE.sub(lambda m: _normalize_local_path(m.group(0), ws_info), rest)
        return "." + rest
    return "[local path]"


def _normalize_local_path(raw: str, ws_info: tuple[Path, str] | None) -> str:
    core, suffix = _split_local_path_suffix(raw)
    norm_core = _normalize_local_path_core(core, ws_info)
    if not suffix:
        return norm_core
    norm_suffix = _LOCAL_PATH_RE.sub(lambda m: _normalize_local_path(m.group(0), ws_info), suffix)
    return norm_core + norm_suffix
_HTML_TITLE_RE = re.compile(r"(?is)<title[^>]*>(.*?)</title>")
_HTML_H1_RE = re.compile(r"(?is)<h1[^>]*>(.*?)</h1>")
_HTML_TAG_RE = re.compile(r"(?s)<[^>]+>")

_CREDITS_REASON_RE = re.compile(
    r"insufficient[\s_-]*(?:balance|quota|credits?|funds?)|usage_limit_reached|out of credits|"
    r"credit balance (?:is )?too low|billing_hard_limit_reached|payment required|"
    r"(?:quota|credits?)[ _-](?:is )?exhausted|hit your chatgpt usage limit|余额不足|额度不足|欠费",
    re.IGNORECASE,
)
_RATE_LIMIT_REASON_RE = re.compile(
    r"rate[\s_-]*limit|too many requests|resource_exhausted|频率|限流|并发",
    re.IGNORECASE,
)
_REGION_BLOCKED_RE = re.compile(
    r"unsupported_country_region_territory|country,\s*region,\s*or\s*territory|user location is not supported|region[\s_-]*(?:not[\s_-]*supported|blocked)|geo[\s_-]*block|地区不支持|区域受限",
    re.IGNORECASE,
)
_MODEL_NOT_ALLOWED_RE = re.compile(
    r"model_not_found|model_not_allowed|does not exist or you do not have access|do not have access to model|model.*not.*permitted|无权访问.*模型|模型不存在",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class HttpErrorInfo:
    code: str = ""
    error_type: str = ""
    status: str = ""
    message: str = ""


def _png_has_secret_text_chunk(data: bytes) -> bool:
    n = len(data)
    if n < 20 or data[:8] != b"\x89PNG\r\n\x1a\n":
        return False
    pos = 8
    while pos + 12 <= n:
        length = int.from_bytes(data[pos:pos + 4], "big")
        if length > 0x7FFFFFFF or pos + 12 + length > n:
            break
        ctype = data[pos + 4:pos + 8]
        if ctype in (b"tEXt", b"zTXt", b"iTXt"):
            if not _verify_png_text_chunk(ctype, data[pos + 8:pos + 8 + length]):
                return True
        pos += 12 + length
    return False


def _b64_chunk_contains_encoded_secret(b64_chunk: str) -> bool:
    compact = b64_chunk.translate(_ASCII_B64_CRLF_TRANS).rstrip("=")
    if len(compact) < 16 or len(compact) > _MAX_VERIFIED_RASTER_B64_CHARS:
        return False
    rem = len(compact) & 3
    if rem == 1:
        compact = compact[:-1]
    elif rem:
        compact = compact + ("=" * (4 - rem))
    try:
        decoded = base64.b64decode(compact, validate=False)
    except (binascii.Error, ValueError):
        return False
    return _text_has_redaction_target(decoded.decode("latin1")) or _png_has_secret_text_chunk(decoded)


def _scrub_forged_raster_tokens(
    text: str, preserved_uris: list[str], uri_token_prefix: str
) -> tuple[str, str]:
    match = _FORGED_RASTER_MAGIC_B64_RE.search(text)
    if match is None:
        return text, uri_token_prefix
    out: list[str] = []
    cursor = 0
    while match is not None:
        start, b64_end = match.span()
        out.append(text[cursor:start])
        b64_token = match.group(0)
        if is_verified_raster_base64(b64_token):
            if not uri_token_prefix:
                uri_token_prefix = "__PC_IMAGE_DATA_URI_"
                while uri_token_prefix in text:
                    uri_token_prefix += "_"
            idx = len(preserved_uris)
            preserved_uris.append(b64_token)
            out.append(f"\x00{uri_token_prefix}{idx}\x00")
            cursor = b64_end
        else:
            glued = _FORGED_RASTER_GLUED_PATH_AT_RE.match(text, start)
            glued_end = (glued.end() - len(_split_local_path_suffix(glued.group(1))[1])) if glued else 0
            if _b64_chunk_contains_encoded_secret(b64_token):
                out.append("[REDACTED]")
                cursor = max(b64_end, glued_end)
            elif glued is not None and glued_end > start:
                out.append("[local path]")
                cursor = glued_end
            else:
                out.append(b64_token)
                cursor = b64_end
        match = _FORGED_RASTER_MAGIC_B64_RE.search(text, cursor)
    out.append(text[cursor:])
    return "".join(out), uri_token_prefix


def redact_unverified_image_data(raw_data: str, *, workspace_root: str | Path | None = None) -> str:
    """Redact credentials, glued local/UNC paths, and Base64-encoded secrets in unverified image slots."""
    if not raw_data:
        return raw_data
    ws_info = _normalize_workspace_root(workspace_root)
    cleaned = redact_credentials(raw_data, workspace_root=workspace_root)
    if "/" in cleaned or "\\" in cleaned:
        cleaned = _GLUED_INNER_PATH_RE.sub(
            lambda m: _normalize_local_path(m.group(1), ws_info),
            cleaned,
        )
    if cleaned == raw_data and _b64_chunk_contains_encoded_secret(raw_data):
        return "[REDACTED]"
    return cleaned


def redact_credentials(cleaned: str, *, workspace_root: str | Path | None = None) -> str:
    """Remove credentials without error-specific filtering or truncation."""
    if not cleaned:
        return cleaned
    if len(cleaned) >= 36 and cleaned[:11].lower() == "data:image/":
        full_match = _IMAGE_DATA_URI_FULL_RE.fullmatch(cleaned)
        if full_match and is_verified_raster_base64(full_match.group(2), mime=full_match.group(1)):
            return cleaned

    preserved_uris: list[str] = []
    uri_token_prefix = ""
    if "data:image/" in cleaned.lower() and _IMAGE_DATA_URI_INLINE_RE.search(cleaned):
        uri_token_prefix = "__PC_IMAGE_DATA_URI_"
        while uri_token_prefix in cleaned:
            uri_token_prefix += "_"

        def _stash_data_uri(match: re.Match[str]) -> str:
            if not is_verified_raster_base64(match.group(2), mime=match.group(1)):
                return match.group(0)
            idx = len(preserved_uris)
            preserved_uris.append(match.group(0))
            return f"\x00{uri_token_prefix}{idx}\x00"

        cleaned = _IMAGE_DATA_URI_INLINE_RE.sub(_stash_data_uri, cleaned)

    ws_info = _normalize_workspace_root(workspace_root)
    if "data:image/" in cleaned.lower():
        cleaned = re.sub(
            r"""(?i)(data:image/[A-Za-z0-9.+-]+;base64,)([A-Za-z0-9+/]{16,}={0,2})""",
            lambda m: (
                m.group(1) + "[REDACTED]"
                if not is_verified_raster_base64(m.group(2)) and _b64_chunk_contains_encoded_secret(m.group(2))
                else m.group(0)
            ),
            cleaned,
        )
        if "/" in cleaned or "\\" in cleaned:
            def _scrub_data_uri_path(m: re.Match[str]) -> str:
                b64_start = m.start() + m.group(0).index(",") + 1
                lead = re.match(r"[A-Za-z0-9+/]+={0,2}", cleaned[b64_start:])
                if lead and m.start(2) < b64_start + lead.end() and is_verified_raster_base64(lead.group(0)):
                    return m.group(0)
                return m.group(1) + _normalize_local_path(m.group(2), ws_info)

            cleaned = _GLUED_DATA_URI_PATH_RE.sub(_scrub_data_uri_path, cleaned)
    cleaned, uri_token_prefix = _scrub_forged_raster_tokens(cleaned, preserved_uris, uri_token_prefix)

    cleaned = _SECRET_PEM_RE.sub("[REDACTED_PRIVATE_KEY]", cleaned)
    cleaned = _SECRET_URL_CREDS_RE.sub(r"\1[REDACTED]@", cleaned)
    cleaned = _SECRET_JWT_RE.sub("[REDACTED_JWT]", cleaned)
    cleaned = _SECRET_AUTH_HEADER_RE.sub(r"\1[REDACTED]", cleaned)
    cleaned = _SECRET_BEARER_RE.sub("Bearer [REDACTED]", cleaned)
    cleaned = _SECRET_KEY_PREFIX_RE.sub("[REDACTED_KEY]", cleaned)
    cleaned = _SECRET_CLI_FLAG_RE.sub(r"\1\2[REDACTED]", cleaned)
    cleaned = _SECRET_PARAM_RE.sub(r"\1\2[REDACTED]", cleaned)
    cleaned = _SECRET_URL_QUERY_RE.sub(r"\1[REDACTED]", cleaned)
    if sanitize_credentials is not None:
        cleaned = sanitize_credentials(cleaned)
    cleaned = _LOCAL_PATH_RE.sub(lambda m: _normalize_local_path(m.group(0), ws_info), cleaned)
    if preserved_uris:
        for idx, uri in enumerate(preserved_uris):
            cleaned = cleaned.replace(f"\x00{uri_token_prefix}{idx}\x00", uri)
    return cleaned


def redact_error_text(
    text: str,
    *,
    secrets_to_scrub: Iterable[str] = (),
    max_chars: int = 260,
) -> str:
    """Redact API keys, Bearer tokens, JWTs, URL credentials, and internal stack frames from error text."""
    if not isinstance(text, str) or not text:
        return ""
    cleaned = text
    for secret_val in secrets_to_scrub:
        if isinstance(secret_val, str):
            stripped_secret = secret_val.strip()
            if len(stripped_secret) >= 4:
                cleaned = cleaned.replace(stripped_secret, "[REDACTED]")
    cleaned = redact_credentials(cleaned)
    try:
        from tianix_solver_sdk.error_sanitize import sanitize_public_error_text

        cleaned = sanitize_public_error_text(cleaned)
    except ImportError:
        pass
    cleaned = " ".join(cleaned.split()).strip()
    if max_chars > 0 and len(cleaned) > max_chars:
        cleaned = cleaned[: max_chars - 1].rstrip() + "…"
    return cleaned


def _looks_like_html(text: str, content_type: str) -> bool:
    ct_low = (content_type or "").lower()
    if "text/html" in ct_low or "application/xhtml" in ct_low:
        return True
    sample = text[:600].lstrip().lower()
    return sample.startswith("<!doctype html") or sample.startswith("<html") or "<title" in sample


def _extract_html_summary(text: str) -> str:
    parts: list[str] = []
    title_match = _HTML_TITLE_RE.search(text)
    if title_match:
        raw_title = html.unescape(_HTML_TAG_RE.sub(" ", title_match.group(1)))
        clean_title = " ".join(raw_title.split()).strip()
        if clean_title:
            parts.append(clean_title)
    h1_match = _HTML_H1_RE.search(text)
    if h1_match:
        raw_h1 = html.unescape(_HTML_TAG_RE.sub(" ", h1_match.group(1)))
        clean_h1 = " ".join(raw_h1.split()).strip()
        if clean_h1 and all(clean_h1.lower() not in p.lower() for p in parts):
            parts.append(clean_h1)
    if parts:
        return " — ".join(parts)
    stripped = html.unescape(_HTML_TAG_RE.sub(" ", text[:1200]))
    return " ".join(stripped.split()).strip()


def _extract_from_parsed_json(parsed: object) -> tuple[str, str, str, str]:
    if isinstance(parsed, list):
        for item in parsed:
            if isinstance(item, dict):
                return _extract_from_parsed_json(item)
        return "", "", "", ""
    if not isinstance(parsed, dict):
        return "", "", "", ""

    code = ""
    error_type = ""
    status = ""
    message = ""

    err = parsed.get("error")
    if isinstance(err, dict):
        raw_code = err.get("code")
        error_type = str(err.get("type") or "").strip()
        status = str(err.get("status") or "").strip()
        if isinstance(raw_code, str) and raw_code.strip():
            code = raw_code.strip()
        elif isinstance(raw_code, int) and not isinstance(raw_code, bool):
            # Gemini puts numeric HTTP status in error.code and string enum in error.status / details[].reason
            details = err.get("details")
            detail_reason = ""
            if isinstance(details, list):
                for d_item in details:
                    if isinstance(d_item, dict) and isinstance(d_item.get("reason"), str) and d_item["reason"].strip():
                        detail_reason = d_item["reason"].strip()
                        break
            code = detail_reason or status or error_type or str(raw_code)
        message = str(
            err.get("message")
            or err.get("detail")
            or parsed.get("error_description")
            or parsed.get("message")
            or parsed.get("detail")
            or ""
        ).strip()
    elif isinstance(err, str) and err.strip():
        err_str = err.strip()
        desc = str(parsed.get("error_description") or parsed.get("message") or parsed.get("detail") or "").strip()
        if " " not in err_str and len(err_str) <= 96:
            code = err_str
            message = desc or err_str
        else:
            message = f"{err_str}: {desc}" if desc and not desc.lower().startswith(err_str.lower()) else (desc or err_str)

    if not code:
        top_code = parsed.get("code") or parsed.get("error_code")
        if isinstance(top_code, str) and top_code.strip():
            code = top_code.strip()
    if not error_type and isinstance(parsed.get("type"), str):
        error_type = parsed["type"].strip()
    if not status and isinstance(parsed.get("status"), str):
        status = parsed["status"].strip()
    if not message:
        message = str(
            parsed.get("error_description")
            or parsed.get("message")
            or parsed.get("detail")
            or ""
        ).strip()

    return code, error_type, status, message


def extract_http_error_info(
    body: bytes | str | None,
    content_type: str = "",
    *,
    secrets_to_scrub: Iterable[str] = (),
    max_chars: int = 260,
) -> HttpErrorInfo:
    """Parse structured code/type/status/message from HTTP/SSE error payloads with mandatory redaction."""
    if not body:
        return HttpErrorInfo()
    text = body.decode("utf-8", errors="replace").strip() if isinstance(body, (bytes, bytearray)) else str(body).strip()
    if not text:
        return HttpErrorInfo()

    code = ""
    error_type = ""
    status = ""
    message = ""
    try:
        parsed = json.loads(text)
        code, error_type, status, message = _extract_from_parsed_json(parsed)
        if not message and not code:
            message = text
    except ValueError:
        if _looks_like_html(text, content_type):
            message = _extract_html_summary(text)
            if not code and "cloudflare" in text.lower():
                code = "cloudflare_access_denied"
        else:
            message = text

    return HttpErrorInfo(
        code=redact_error_text(code, secrets_to_scrub=secrets_to_scrub, max_chars=96),
        error_type=redact_error_text(error_type, secrets_to_scrub=secrets_to_scrub, max_chars=96),
        status=redact_error_text(status, secrets_to_scrub=secrets_to_scrub, max_chars=96),
        message=redact_error_text(message, secrets_to_scrub=secrets_to_scrub, max_chars=max_chars),
    )


def format_http_error_detail(info: HttpErrorInfo, *, max_chars: int = 260) -> str:
    """Format a concise single-line detail string combining error code and message when distinct."""
    msg = info.message
    tag = info.code or info.status or info.error_type
    if tag and msg:
        if tag.lower() not in msg.lower() and not tag.isdigit():
            combined = f"{tag}: {msg}"
        else:
            combined = msg
    else:
        combined = msg or tag
    if max_chars > 0 and len(combined) > max_chars:
        return combined[: max_chars - 1].rstrip() + "…"
    return combined


def classify_http_error_reason(status_code: int | None, info: HttpErrorInfo) -> str:
    """Map HTTP status and structured error info to canonical ACP error.data.reason."""
    combined = " ".join(filter(None, (info.code, info.error_type, info.status, info.message)))
    code_low = (info.code or "").lower()
    if code_low == "subscription_sharing_user_not_eligible" or "subscription_sharing_user_not_eligible" in combined.lower():
        return "subscription_not_eligible"
    if _REGION_BLOCKED_RE.search(combined):
        return "region_blocked"
    if status_code == 402 or code_low in {
        "insufficient_quota",
        "insufficient_balance",
        "subscription_sharing_usage_limit_exceeded",
        "subscription_sharing_usage_unavailable",
        "usage_limit_reached",
    } or _CREDITS_REASON_RE.search(combined):
        return "credits_exhausted"
    if status_code == 429 or _RATE_LIMIT_REASON_RE.search(combined):
        return "rate_limited"
    if _MODEL_NOT_ALLOWED_RE.search(combined):
        return "model_not_allowed"
    if status_code in {401, 403} or code_low in {
        "invalid_api_key",
        "authentication_error",
        "permission_denied",
        "unauthenticated",
        "unauthorized",
    }:
        return "auth_failed"
    return "bad_request"


def extract_http_error_detail(
    body: bytes | str | None,
    max_chars: int = 220,
    *,
    content_type: str = "",
    secrets_to_scrub: Iterable[str] = (),
) -> str:
    """Extract a concise, redacted, human-readable provider error message from an HTTP error body."""
    info = extract_http_error_info(
        body,
        content_type=content_type,
        secrets_to_scrub=secrets_to_scrub,
        max_chars=max_chars,
    )
    return format_http_error_detail(info, max_chars=max_chars)
