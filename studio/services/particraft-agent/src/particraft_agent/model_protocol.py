"""Neutral model turns and utilities for the streaming HTTP providers."""

from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, MutableMapping
from contextlib import asynccontextmanager
import ctypes
from ctypes import wintypes
from dataclasses import dataclass, field
import importlib.util
import ipaddress
import json
import os
import re
import time
from urllib.parse import urlsplit, urlunsplit

import httpx

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_LOOPBACK_NO_PROXY_TOKENS = ("127.0.0.1", "localhost", "::1")
_NO_PROXY_SPLIT_RE = re.compile(r"[,;\s]+")
_WININET_ENTRY_SPLIT_RE = re.compile(r"[;\s]+")
_INTERNET_SETTINGS_KEY = r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"
_PAC_CACHE_TTL_SECONDS = 15.0
_PAC_CACHE: dict[tuple[str, str], tuple[float, dict[str, str]]] = {}


def is_loopback_url(url: str | None) -> bool:
    if not url or not isinstance(url, str):
        return False
    host = (urlsplit(url.strip()).hostname or "").lower()
    return host in LOOPBACK_HOSTS


def normalize_loopback_url(url: str) -> str:
    """Rewrite localhost URLs to IPv4 127.0.0.1 so Windows never hits ::1 refusal."""
    if not url or not isinstance(url, str):
        return url
    parts = urlsplit(url.strip())
    host = (parts.hostname or "").lower()
    if host != "localhost":
        return url.strip()
    netloc = "127.0.0.1"
    if parts.port is not None:
        netloc = f"127.0.0.1:{parts.port}"
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


def _parse_port(port_text: str) -> int | None:
    if not port_text or not port_text.isascii() or not port_text.isdigit():
        return None
    port = int(port_text)
    if 1 <= port <= 65535:
        return port
    return None


def _canonical_ipv4(text: str) -> str | None:
    try:
        return str(ipaddress.IPv4Address(text))
    except ValueError:
        return None


def _canonical_ipv6(text: str) -> str | None:
    try:
        return str(ipaddress.IPv6Address(text))
    except ValueError:
        return None


def _is_valid_domain_host(host: str) -> bool:
    leading_dot = host.startswith(".")
    bare = host[1:] if leading_dot else host
    if not bare or bare.startswith(".") or bare.endswith(".") or ".." in bare:
        return False
    labels = bare.split(".")
    all_digits = True
    for label in labels:
        if not label or label.startswith("-") or label.endswith("-"):
            return False
        for ch in label:
            code = ord(ch)
            if code <= 32 or code == 127 or ch in "/\\:?#@[]<>()*'\",;":
                return False
        if not (label.isascii() and label.isdigit()):
            all_digits = False
    if all_digits:
        return False
    return True


def _normalize_no_proxy_token(raw_token: str) -> str | None:
    token = raw_token.strip().strip("'\"")
    if not token:
        return None
    if token == "*":
        return "*"
    for ch in token:
        code = ord(ch)
        if code <= 32 or code == 127 or ch in "<>\\?#@":
            return None

    if "://" in token:
        scheme_part, _, rest = token.partition("://")
        scheme = scheme_part.lower()
        if scheme not in ("all", "http", "https") or not rest or rest.rstrip("/").endswith(":"):
            return None
        try:
            parts = urlsplit(f"{scheme}://{rest}")
            port = parts.port
        except ValueError:
            return None
        if parts.path not in ("", "/") or parts.query or parts.fragment or parts.username or parts.password:
            return None
        if port is not None and not (1 <= port <= 65535):
            return None
        raw_host = parts.hostname or ""
        if not raw_host or raw_host == "*":
            return None
        port_suffix = f":{port}" if port is not None else ""
        ipv6_host = _canonical_ipv6(raw_host)
        if ipv6_host is not None:
            return f"{scheme}://[{ipv6_host}]{port_suffix}"
        ipv4_host = _canonical_ipv4(raw_host)
        if ipv4_host is not None:
            return f"{scheme}://{ipv4_host}{port_suffix}"
        wildcard_prefix = ""
        check_host = raw_host
        if raw_host.startswith("*."):
            wildcard_prefix = "*."
            check_host = raw_host[2:]
        elif raw_host.startswith("*"):
            wildcard_prefix = "*"
            check_host = raw_host[1:]
        if "*" in check_host or not _is_valid_domain_host(check_host):
            return None
        domain_out = "localhost" if check_host.lower() == "localhost" and not wildcard_prefix else check_host
        return f"{scheme}://{wildcard_prefix}{domain_out}{port_suffix}"

    if "/" in token:
        addr_part, _, prefix_part = token.partition("/")
        if addr_part.startswith("[") and addr_part.endswith("]"):
            addr_part = addr_part[1:-1]
        if "%25" in addr_part:
            addr_part = addr_part.replace("%25", "%")
        try:
            net = ipaddress.ip_network(f"{addr_part}/{prefix_part}", strict=False)
        except ValueError:
            return None
        if net.num_addresses == 1:
            return str(net.network_address)
        return None

    if token.startswith("["):
        if token.endswith("]"):
            inner = token[1:-1].strip()
            if "%25" in inner:
                inner = inner.replace("%25", "%")
            return _canonical_ipv6(inner)
        return None

    if "[" in token or "]" in token:
        return None

    bare_ipv6 = _canonical_ipv6(token.replace("%25", "%") if "%25" in token else token)
    if bare_ipv6 is not None:
        return bare_ipv6

    if token.count(":") > 1:
        return None

    if token.startswith("*."):
        token = token[1:]
    elif token.startswith("*"):
        token = token[1:]
    if not token or "*" in token:
        return None

    host_part = token
    port_suffix = ""
    if ":" in token:
        host_part, _, port_str = token.partition(":")
        port_val = _parse_port(port_str)
        if port_val is None or not host_part:
            return None
        port_suffix = f":{port_val}"

    ipv4_host = _canonical_ipv4(host_part)
    if ipv4_host is not None:
        return f"{ipv4_host}{port_suffix}"

    if not _is_valid_domain_host(host_part):
        return None
    if host_part.lower() == "localhost":
        return f"localhost{port_suffix}"
    return f"{host_part}{port_suffix}"


def _is_httpx_urlpattern_safe(token: str) -> bool:
    if token == "*":
        return True
    if "://" in token:
        pattern = token
    elif _canonical_ipv4(token) is not None:
        pattern = f"all://{token}"
    elif _canonical_ipv6(token) is not None:
        pattern = f"all://[{token}]"
    elif token.lower() == "localhost":
        pattern = f"all://{token}"
    else:
        pattern = f"all://*{token}"
    try:
        parsed = httpx.URL(pattern)
        _ = parsed.port
        if not parsed.host or ("://" in token and parsed.host == "*"):
            return False
        return True
    except Exception:
        return False


def ensure_loopback_no_proxy(env: MutableMapping[str, str] | None = None) -> MutableMapping[str, str]:
    """Sanitize NO_PROXY/no_proxy for httpx URLPattern safety and ensure loopback hosts."""
    target = os.environ if env is None else env
    raw_parts: list[str] = []
    extra_keys: list[str] = []
    for key in list(target.keys()):
        if isinstance(key, str) and key.lower() == "no_proxy":
            val = target.get(key)
            if isinstance(val, str) and val:
                raw_parts.append(val)
            if key not in ("NO_PROXY", "no_proxy"):
                extra_keys.append(key)
    for key in extra_keys:
        target.pop(key, None)

    tokens: list[str] = []
    seen: set[str] = set()
    for part in raw_parts:
        for raw_item in _NO_PROXY_SPLIT_RE.split(part):
            if not raw_item:
                continue
            normalized = _normalize_no_proxy_token(raw_item)
            if normalized is None or not _is_httpx_urlpattern_safe(normalized):
                continue
            dedup_key = normalized.lower()
            if dedup_key not in seen:
                tokens.append(normalized)
                seen.add(dedup_key)

    for loopback_token in _LOOPBACK_NO_PROXY_TOKENS:
        dedup_key = loopback_token.lower()
        if dedup_key not in seen:
            tokens.append(loopback_token)
            seen.add(dedup_key)

    merged = ",".join(tokens)
    target["NO_PROXY"] = merged
    target["no_proxy"] = merged
    return target


def is_socksio_available() -> bool:
    try:
        return importlib.util.find_spec("socksio") is not None
    except (ImportError, ValueError):
        return False


def _parse_wininet_proxy_server(proxy_server: str) -> dict[str, str]:
    raw = (proxy_server or "").strip()
    if not raw:
        return {}
    result: dict[str, str] = {}
    if "=" not in raw:
        if "://" in raw:
            scheme = raw.partition("://")[0].strip().lower()
            if scheme.startswith("socks"):
                result["all"] = raw
            else:
                result["http"] = raw
                result["https"] = raw
        else:
            url = f"http://{raw}"
            result["http"] = url
            result["https"] = url
        return result

    for entry in _WININET_ENTRY_SPLIT_RE.split(raw):
        if "=" not in entry:
            continue
        proto, _, addr = entry.partition("=")
        proto = proto.strip().lower()
        addr = addr.strip()
        if not proto or not addr:
            continue
        if proto in ("http", "https"):
            # WinINET 'https=host:port' tunnels HTTPS via HTTP CONNECT to http://host:port
            # unless an explicit scheme (e.g. https://...) was provided.
            if "://" in addr:
                result[proto] = addr
            else:
                result[proto] = f"http://{addr}"
        elif proto in ("socks", "socks5", "socks5h", "socks4"):
            if "://" in addr:
                socks_url = addr
            elif proto == "socks4":
                socks_url = f"socks4://{addr}"
            elif proto == "socks5h":
                socks_url = f"socks5h://{addr}"
            else:
                socks_url = f"socks5://{addr}"
            result.setdefault("all", socks_url)
    return result


def _parse_pac_proxy_string(pac_proxy: str) -> dict[str, str]:
    raw = (pac_proxy or "").strip()
    if not raw:
        return {}
    result: dict[str, str] = {}
    for segment in raw.split(";"):
        item = segment.strip()
        if not item or item.upper() == "DIRECT":
            continue
        if "=" in item:
            for key, val in _parse_wininet_proxy_server(item).items():
                result.setdefault(key, val)
            continue
        parts = item.split()
        if len(parts) == 1:
            for key, val in _parse_wininet_proxy_server(parts[0]).items():
                result.setdefault(key, val)
        elif len(parts) >= 2:
            kind = parts[0].upper()
            hostport = parts[1].strip()
            if not hostport:
                continue
            if kind in ("PROXY", "HTTP"):
                url = hostport if "://" in hostport else f"http://{hostport}"
                result.setdefault("http", url)
                result.setdefault("https", url)
            elif kind == "HTTPS":
                url = hostport if "://" in hostport else f"https://{hostport}"
                result.setdefault("http", url)
                result.setdefault("https", url)
            elif kind in ("SOCKS", "SOCKS5", "SOCKS5H", "SOCKS4"):
                if "://" in hostport:
                    url = hostport
                elif kind == "SOCKS5H":
                    url = f"socks5h://{hostport}"
                elif kind == "SOCKS4":
                    url = f"socks4://{hostport}"
                else:
                    url = f"socks5://{hostport}"
                result.setdefault("all", url)
        if "http" in result or "https" in result:
            break
    return result


class _WinHttpAutoProxyOptions(ctypes.Structure):
    _fields_ = [
        ("dwFlags", wintypes.DWORD),
        ("dwAutoDetectFlags", wintypes.DWORD),
        ("lpszAutoConfigUrl", wintypes.LPCWSTR),
        ("lpvReserved", ctypes.c_void_p),
        ("dwReserved", wintypes.DWORD),
        ("fAutoLogonIfChallenged", wintypes.BOOL),
    ]


class _WinHttpProxyInfo(ctypes.Structure):
    _fields_ = [
        ("dwAccessType", wintypes.DWORD),
        ("lpszProxy", ctypes.c_void_p),
        ("lpszProxyBypass", ctypes.c_void_p),
    ]


def _resolve_winhttp_pac_proxy(
    auto_config_url: str,
    target_url: str = "https://auth.openai.com",
) -> dict[str, str]:
    if os.name != "nt" or not auto_config_url or not target_url:
        return {}
    cache_key = (auto_config_url, target_url)
    now = time.monotonic()
    cached = _PAC_CACHE.get(cache_key)
    if cached is not None and now - cached[0] < _PAC_CACHE_TTL_SECONDS:
        return dict(cached[1])

    session = None
    proxy_info = _WinHttpProxyInfo()
    winhttp = None
    kernel32 = None
    try:
        winhttp = ctypes.windll.winhttp
        kernel32 = ctypes.windll.kernel32

        open_fn = winhttp.WinHttpOpen
        open_fn.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD]
        open_fn.restype = ctypes.c_void_p

        timeout_fn = winhttp.WinHttpSetTimeouts
        timeout_fn.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]
        timeout_fn.restype = wintypes.BOOL

        get_proxy_fn = winhttp.WinHttpGetProxyForUrl
        get_proxy_fn.argtypes = [
            ctypes.c_void_p,
            wintypes.LPCWSTR,
            ctypes.POINTER(_WinHttpAutoProxyOptions),
            ctypes.POINTER(_WinHttpProxyInfo),
        ]
        get_proxy_fn.restype = wintypes.BOOL

        close_fn = winhttp.WinHttpCloseHandle
        close_fn.argtypes = [ctypes.c_void_p]
        close_fn.restype = wintypes.BOOL

        global_free = kernel32.GlobalFree
        global_free.argtypes = [ctypes.c_void_p]
        global_free.restype = ctypes.c_void_p

        # WINHTTP_ACCESS_TYPE_NO_PROXY = 1, WINHTTP_AUTOPROXY_CONFIG_URL = 0x00000002
        session = open_fn("PartiCraft/1.0", 1, None, None, 0)
        if not session:
            _PAC_CACHE[cache_key] = (now, {})
            return {}
        timeout_fn(session, 1500, 1500, 1500, 1500)
        options = _WinHttpAutoProxyOptions(
            dwFlags=0x00000002,
            dwAutoDetectFlags=0,
            lpszAutoConfigUrl=auto_config_url,
            lpvReserved=None,
            dwReserved=0,
            fAutoLogonIfChallenged=True,
        )
        ok = get_proxy_fn(session, target_url, ctypes.byref(options), ctypes.byref(proxy_info))
        if not ok:
            _PAC_CACHE[cache_key] = (now, {})
            return {}
        parsed: dict[str, str] = {}
        if proxy_info.lpszProxy:
            proxy_str = ctypes.wstring_at(proxy_info.lpszProxy)
            parsed = _parse_pac_proxy_string(proxy_str)
        if parsed and proxy_info.lpszProxyBypass:
            bypass_str = ctypes.wstring_at(proxy_info.lpszProxyBypass).strip()
            if bypass_str:
                parsed["no"] = bypass_str
        _PAC_CACHE[cache_key] = (now, dict(parsed))
        return parsed
    except Exception:
        return {}
    finally:
        try:
            if kernel32 is not None:
                if proxy_info.lpszProxy:
                    kernel32.GlobalFree(ctypes.c_void_p(proxy_info.lpszProxy))
                if proxy_info.lpszProxyBypass:
                    kernel32.GlobalFree(ctypes.c_void_p(proxy_info.lpszProxyBypass))
            if winhttp is not None and session:
                winhttp.WinHttpCloseHandle(ctypes.c_void_p(session))
        except Exception:
            pass


def read_windows_registry_proxies(target_url: str = "https://auth.openai.com") -> dict[str, str]:
    """Read active Windows WinINET/PAC system proxy settings directly from HKCU registry."""
    if os.name != "nt":
        return {}
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _INTERNET_SETTINGS_KEY) as key:
            def _query(value_name: str):
                try:
                    val, _ = winreg.QueryValueEx(key, value_name)
                    return val
                except OSError:
                    return None

            proxy_enable = _query("ProxyEnable")
            proxy_server = _query("ProxyServer")
            proxy_override = _query("ProxyOverride")
            auto_config_url = _query("AutoConfigURL")
    except Exception:
        return {}

    enabled = False
    if isinstance(proxy_enable, int):
        enabled = proxy_enable != 0
    elif isinstance(proxy_enable, (bytes, bytearray)) and proxy_enable:
        enabled = any(b != 0 for b in proxy_enable)
    elif isinstance(proxy_enable, str) and proxy_enable.strip().isdigit():
        enabled = int(proxy_enable.strip()) != 0

    if enabled and isinstance(proxy_server, str) and proxy_server.strip():
        parsed = _parse_wininet_proxy_server(proxy_server)
        if parsed and isinstance(proxy_override, str) and proxy_override.strip():
            parsed["no"] = proxy_override.strip()
        return parsed

    if isinstance(auto_config_url, str) and auto_config_url.strip():
        pac_parsed = _resolve_winhttp_pac_proxy(auto_config_url.strip(), target_url)
        if pac_parsed and "no" not in pac_parsed and isinstance(proxy_override, str) and proxy_override.strip():
            pac_parsed["no"] = proxy_override.strip()
        return pac_parsed

    return {}


def _normalize_proxy_entry(raw_value: str | None, *, allow_socks: bool) -> str | None:
    if not isinstance(raw_value, str):
        return None
    text = raw_value.strip()
    if not text:
        return None
    if "://" not in text:
        text = f"http://{text}"
    scheme_part, _, rest = text.partition("://")
    scheme = scheme_part.strip().lower()
    if not rest.strip():
        return None
    if scheme.startswith("socks"):
        if not allow_socks:
            return None
        if scheme == "socks":
            scheme = "socks5"
            text = f"socks5://{rest}"
        elif scheme not in ("socks5", "socks5h"):
            return None
        else:
            text = f"{scheme}://{rest}"
    elif scheme in ("http", "https"):
        text = f"{scheme}://{rest}"
    else:
        return None

    try:
        parsed = httpx.URL(text)
        _ = parsed.port
        if not parsed.host:
            return None
    except Exception:
        return None
    return text


def _read_env_proxy_var(env: Mapping[str, str], var_base: str) -> str | None:
    lower_name = var_base.lower()
    upper_name = var_base.upper()
    for exact in (lower_name, upper_name):
        val = env.get(exact)
        if isinstance(val, str) and val.strip():
            return val.strip()
    for key, val in env.items():
        if isinstance(key, str) and key.lower() == lower_name and isinstance(val, str) and val.strip():
            return val.strip()
    return None


def _no_proxy_token_to_mount_pattern(token: str) -> str:
    if "://" in token:
        return token
    if _canonical_ipv6(token) is not None:
        return f"all://[{token}]"
    host_only = token.partition(":")[0] if ":" in token else token
    if _canonical_ipv4(host_only) is not None:
        return f"all://{token}"
    if host_only.lower() == "localhost":
        return f"all://{token}"
    return f"all://*{token}"


def resolve_effective_proxy_mounts(
    env: Mapping[str, str] | None = None,
    *,
    registry_proxies: Mapping[str, str] | None = None,
    socks_available: bool | None = None,
) -> dict[str, str | None]:
    """Build httpx mount patterns combining env vars + Windows system proxy without NO_PROXY short-circuiting."""
    source_env = os.environ if env is None else env
    allow_socks = is_socksio_available() if socks_available is None else bool(socks_available)

    env_http = _normalize_proxy_entry(_read_env_proxy_var(source_env, "http_proxy"), allow_socks=allow_socks)
    env_https = _normalize_proxy_entry(_read_env_proxy_var(source_env, "https_proxy"), allow_socks=allow_socks)
    env_all = _normalize_proxy_entry(_read_env_proxy_var(source_env, "all_proxy"), allow_socks=allow_socks)

    need_registry = env_http is None or env_https is None
    if registry_proxies is not None:
        reg: Mapping[str, str] = registry_proxies
    elif need_registry:
        reg = read_windows_registry_proxies()
    else:
        reg = {}

    reg_http = _normalize_proxy_entry(reg.get("http"), allow_socks=allow_socks)
    reg_https = _normalize_proxy_entry(reg.get("https"), allow_socks=allow_socks)
    reg_all = _normalize_proxy_entry(reg.get("all"), allow_socks=allow_socks)

    raw_no_parts: list[str] = []
    for key, val in source_env.items():
        if isinstance(key, str) and key.lower() == "no_proxy" and isinstance(val, str) and val:
            raw_no_parts.append(val)
    reg_no = reg.get("no")
    if isinstance(reg_no, str) and reg_no:
        raw_no_parts.append(reg_no)

    bypass_all = False
    no_proxy_tokens: list[str] = []
    seen_tokens: set[str] = set()
    for part in raw_no_parts:
        for raw_item in _NO_PROXY_SPLIT_RE.split(part):
            if not raw_item:
                continue
            normalized = _normalize_no_proxy_token(raw_item)
            if normalized is None or not _is_httpx_urlpattern_safe(normalized):
                continue
            if normalized == "*":
                bypass_all = True
                continue
            dedup = normalized.lower()
            if dedup not in seen_tokens:
                no_proxy_tokens.append(normalized)
                seen_tokens.add(dedup)

    for loopback_token in _LOOPBACK_NO_PROXY_TOKENS:
        dedup = loopback_token.lower()
        if dedup not in seen_tokens:
            no_proxy_tokens.append(loopback_token)
            seen_tokens.add(dedup)

    mounts: dict[str, str | None] = {}
    if not bypass_all:
        eff_http = env_http
        if eff_http is None and env_all is None:
            eff_http = reg_http
        eff_https = env_https
        if eff_https is None and env_all is None:
            eff_https = reg_https
        eff_all = env_all
        if eff_all is None and eff_http is None and eff_https is None:
            eff_all = reg_all

        if eff_http is not None:
            mounts["http://"] = eff_http
        if eff_https is not None:
            mounts["https://"] = eff_https
        if eff_all is not None:
            mounts["all://"] = eff_all

    for token in no_proxy_tokens:
        mounts[_no_proxy_token_to_mount_pattern(token)] = None

    return mounts


def _build_httpx_client_from_mounts(
    mounts_map: Mapping[str, str | None],
    *,
    timeout: httpx.Timeout | float,
    follow_redirects: bool,
    client_cls: type[httpx.AsyncClient] = httpx.AsyncClient,
) -> httpx.AsyncClient:
    try:
        default_transport = httpx.AsyncHTTPTransport(trust_env=True)
        mount_transports: dict[str, httpx.AsyncBaseTransport | None] = {}
        for pattern, proxy_url in mounts_map.items():
            if proxy_url is None:
                mount_transports[pattern] = None
            else:
                mount_transports[pattern] = httpx.AsyncHTTPTransport(proxy=proxy_url, trust_env=True)
        client = client_cls(
            timeout=timeout,
            follow_redirects=follow_redirects,
            transport=default_transport,
            mounts=mount_transports,
            trust_env=False,
        )
        client._trust_env = True
        return client
    except (httpx.InvalidURL, ImportError, ValueError, TypeError):
        return client_cls(timeout=timeout, follow_redirects=follow_redirects, trust_env=False)


class _ManagedClientEntry:
    def __init__(self, client: httpx.AsyncClient, signature: tuple[tuple[str, str | None], ...] | None):
        self.client = client
        self.signature = signature
        self.active = 0
        self.retired = False


class ProxyAwareAsyncClient:
    """AsyncClient wrapper that hot-reloads effective env/Windows system proxy mounts on signature changes."""

    def __init__(
        self,
        *,
        timeout: httpx.Timeout | float = 20.0,
        follow_redirects: bool = False,
        trust_env: bool = True,
        transport: httpx.AsyncBaseTransport | None = None,
        client_cls: type[httpx.AsyncClient] = httpx.AsyncClient,
    ):
        self.timeout = httpx.Timeout(timeout)
        self.follow_redirects = follow_redirects
        self._trust_env = bool(trust_env)
        self._custom_transport = transport
        self._client_cls = client_cls
        self._closed = False
        self._retired: list[_ManagedClientEntry] = []
        is_real_httpx = isinstance(client_cls, type) and issubclass(client_cls, httpx.AsyncClient)
        self._dynamic = False
        if self._trust_env and transport is None and is_real_httpx:
            self._dynamic = True

        if not self._dynamic:
            if transport is not None:
                inner = client_cls(
                    timeout=timeout,
                    follow_redirects=follow_redirects,
                    transport=transport,
                    trust_env=self._trust_env,
                )
            else:
                inner = client_cls(
                    timeout=timeout,
                    follow_redirects=follow_redirects,
                    trust_env=self._trust_env,
                )
            self._entry = _ManagedClientEntry(inner, None)
        else:
            ensure_loopback_no_proxy()
            mounts_map = resolve_effective_proxy_mounts()
            signature = tuple(sorted(mounts_map.items()))
            inner = _build_httpx_client_from_mounts(
                mounts_map,
                timeout=timeout,
                follow_redirects=follow_redirects,
                client_cls=client_cls,
            )
            self._entry = _ManagedClientEntry(inner, signature)

    @property
    def is_closed(self) -> bool:
        return self._closed

    @property
    def _transport(self):
        return getattr(self._entry.client, "_transport", None)

    @property
    def _mounts(self):
        return getattr(self._entry.client, "_mounts", {})

    async def _acquire_entry(self) -> _ManagedClientEntry:
        if self._closed:
            raise RuntimeError("Cannot send a request, as the client has been closed.")
        to_close: list[httpx.AsyncClient] = []
        if self._dynamic:
            mounts_map = resolve_effective_proxy_mounts()
            signature = tuple(sorted(mounts_map.items()))
            if signature != self._entry.signature:
                ensure_loopback_no_proxy()
                old_entry = self._entry
                old_entry.retired = True
                new_inner = _build_httpx_client_from_mounts(
                    mounts_map,
                    timeout=self.timeout,
                    follow_redirects=self.follow_redirects,
                    client_cls=self._client_cls,
                )
                self._entry = _ManagedClientEntry(new_inner, signature)
                if old_entry.active <= 0:
                    to_close.append(old_entry.client)
                else:
                    self._retired.append(old_entry)
        entry = self._entry
        entry.active += 1
        for retired_client in to_close:
            try:
                await retired_client.aclose()
            except Exception:
                pass
        return entry

    async def _release_entry(self, entry: _ManagedClientEntry) -> None:
        entry.active = max(0, entry.active - 1)
        if entry.retired and entry.active == 0:
            if entry in self._retired:
                self._retired.remove(entry)
            try:
                await entry.client.aclose()
            except Exception:
                pass

    async def request(self, method: str, url: httpx.URL | str, **kwargs) -> httpx.Response:
        entry = await self._acquire_entry()
        try:
            return await entry.client.request(method, url, **kwargs)
        finally:
            await self._release_entry(entry)

    async def get(self, url: httpx.URL | str, **kwargs) -> httpx.Response:
        entry = await self._acquire_entry()
        try:
            return await entry.client.get(url, **kwargs)
        finally:
            await self._release_entry(entry)

    async def post(self, url: httpx.URL | str, **kwargs) -> httpx.Response:
        entry = await self._acquire_entry()
        try:
            return await entry.client.post(url, **kwargs)
        finally:
            await self._release_entry(entry)

    async def put(self, url: httpx.URL | str, **kwargs) -> httpx.Response:
        entry = await self._acquire_entry()
        try:
            return await entry.client.put(url, **kwargs)
        finally:
            await self._release_entry(entry)

    async def patch(self, url: httpx.URL | str, **kwargs) -> httpx.Response:
        entry = await self._acquire_entry()
        try:
            return await entry.client.patch(url, **kwargs)
        finally:
            await self._release_entry(entry)

    async def delete(self, url: httpx.URL | str, **kwargs) -> httpx.Response:
        entry = await self._acquire_entry()
        try:
            return await entry.client.delete(url, **kwargs)
        finally:
            await self._release_entry(entry)

    async def head(self, url: httpx.URL | str, **kwargs) -> httpx.Response:
        entry = await self._acquire_entry()
        try:
            return await entry.client.head(url, **kwargs)
        finally:
            await self._release_entry(entry)

    async def options(self, url: httpx.URL | str, **kwargs) -> httpx.Response:
        entry = await self._acquire_entry()
        try:
            return await entry.client.options(url, **kwargs)
        finally:
            await self._release_entry(entry)

    @asynccontextmanager
    async def stream(self, method: str, url: httpx.URL | str, **kwargs) -> AsyncIterator[httpx.Response]:
        entry = await self._acquire_entry()
        try:
            async with entry.client.stream(method, url, **kwargs) as response:
                yield response
        finally:
            await self._release_entry(entry)

    async def aclose(self) -> None:
        if self._closed:
            return
        self._closed = True
        clients = [self._entry.client] + [item.client for item in self._retired]
        self._retired.clear()
        for inner in clients:
            try:
                await inner.aclose()
            except Exception:
                pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb) -> None:
        await self.aclose()


def create_resilient_async_client(
    *,
    timeout: httpx.Timeout | float,
    follow_redirects: bool = False,
    trust_env: bool = True,
    transport: httpx.AsyncBaseTransport | None = None,
    client_cls: type[httpx.AsyncClient] = httpx.AsyncClient,
) -> httpx.AsyncClient | ProxyAwareAsyncClient:
    """Create an async HTTP client immune to NO_PROXY registry short-circuits, missing socksio, and runtime proxy switches."""
    is_real_httpx = isinstance(client_cls, type) and issubclass(client_cls, httpx.AsyncClient)
    if not trust_env:
        if transport is not None:
            return client_cls(timeout=timeout, follow_redirects=follow_redirects, transport=transport, trust_env=False)
        return client_cls(timeout=timeout, follow_redirects=follow_redirects, trust_env=False)
    if transport is not None or not is_real_httpx:
        if transport is not None:
            return client_cls(timeout=timeout, follow_redirects=follow_redirects, transport=transport, trust_env=True)
        return client_cls(timeout=timeout, follow_redirects=follow_redirects, trust_env=True)
    return ProxyAwareAsyncClient(
        timeout=timeout,
        follow_redirects=follow_redirects,
        trust_env=True,
        client_cls=client_cls,
    )


class ModelError(Exception):
    """A model request failed or produced an unsupported response."""

    def __init__(self, message: str, *, data: dict | None = None):
        super().__init__(message)
        self.data = data


@dataclass
class ModelTurn:
    content: str
    calls: list[dict]
    finish_reason: str
    # Required by some providers for later calls. Never put this in messages or public history.
    replay: object = field(default=None, repr=False)
    usage: dict[str, int] | None = None
    truncation_feedback: str | None = None
    resolved_model: str | None = None
    # Physical network attempt telemetry (counts/status/retry reason only; never prompt text).
    attempts: list[dict[str, object]] | None = None


Replay = Mapping[int, object]
EmitText = Callable[[str], Awaitable[None]]


def _non_negative_int(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


def error_payload(body: bytes) -> dict:
    """Read optional metering from an error envelope without masking the original error."""
    try:
        payload = json.loads(body)
    except (ValueError, RecursionError):
        return {}
    return payload if isinstance(payload, dict) else {}


def normalize_usage(
    input_tokens: object = None,
    output_tokens: object = None,
    total_tokens: object = None,
    *,
    cache_read: object = None,
    cache_write: object = None,
) -> dict[str, int] | None:
    inp = _non_negative_int(input_tokens)
    out = _non_negative_int(output_tokens)
    tot = _non_negative_int(total_tokens)
    cread = _non_negative_int(cache_read)
    cwrite = _non_negative_int(cache_write)
    if tot is None and (inp is not None or out is not None):
        tot = (inp or 0) + (out or 0)
    if tot is None and cread is None and cwrite is None:
        return None
    usage: dict[str, int] = {}
    if inp is not None:
        usage["inputTokens"] = inp
    if out is not None:
        usage["outputTokens"] = out
    if tot is not None:
        usage["totalTokens"] = tot
    if cread is not None and cread > 0:
        usage["cacheReadTokens"] = cread
    if cwrite is not None and cwrite > 0:
        usage["cacheWriteTokens"] = cwrite
    return usage or None


def merge_usage(accumulated: dict[str, int] | None, item: dict[str, int] | None) -> dict[str, int] | None:
    if not item:
        return accumulated
    if not accumulated:
        return dict(item)
    merged = dict(accumulated)
    for key in ("inputTokens", "outputTokens", "totalTokens", "cacheReadTokens", "cacheWriteTokens"):
        value = _non_negative_int(item.get(key))
        if value is not None:
            merged[key] = merged.get(key, 0) + value
    if "totalTokens" not in merged and ("inputTokens" in merged or "outputTokens" in merged):
        merged["totalTokens"] = merged.get("inputTokens", 0) + merged.get("outputTokens", 0)
    return merged


async def events(lines: AsyncIterator[str]) -> AsyncIterator[str]:
    data: list[str] = []
    async for line in lines:
        if line.startswith("data:"):
            data.append(line[5:].removeprefix(" "))
        elif not line and data:
            event = "\n".join(data)
            data.clear()
            yield event
    if data:
        raise ModelError("The model stream ended within a server-sent event")


_FENCED_JSON_RE = re.compile(r"^\s*```(?:json|javascript|js)?\s*([\s\S]*?)\s*```\s*$", re.IGNORECASE)
_UNSUPPORTED_SCHEMA_KEYS = frozenset({
    "$schema",
    "$defs",
    "definitions",
    "$comment",
    "if",
    "then",
    "else",
    "not",
    "dependentRequired",
    "dependentSchemas",
    "patternProperties",
    "unevaluatedProperties",
})


def parse_tool_arguments(value: object) -> dict | None:
    """Leniently parse tool arguments from JSON strings, empty/null strings, dicts, or fenced JSON."""
    if value is None:
        return {}
    if isinstance(value, dict):
        return value
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    if not stripped or stripped in {"null", "None"}:
        return {}
    fenced = _FENCED_JSON_RE.match(stripped)
    if fenced:
        stripped = fenced.group(1).strip()
        if not stripped or stripped in {"null", "None"}:
            return {}
    try:
        parsed = json.loads(stripped)
    except ValueError:
        return None
    if parsed is None:
        return {}
    if isinstance(parsed, dict):
        return parsed
    return None


def object_args(value: object) -> dict:
    args = parse_tool_arguments(value)
    if args is None:
        raise ModelError("The model sent tool arguments that are not an object")
    return args


def _summarize_schema_branch(branch: dict) -> str:
    b_type = branch.get("type")
    enum_vals = branch.get("enum")
    if isinstance(enum_vals, list) and enum_vals:
        preview = ", ".join(repr(v) for v in enum_vals[:6])
        return f"{b_type or 'enum'}({preview})"
    if b_type == "object" and isinstance(branch.get("properties"), dict) and branch["properties"]:
        keys = ", ".join(list(branch["properties"].keys())[:6])
        return f"object{{{keys}}}"
    if b_type == "array":
        return "array"
    if isinstance(b_type, str) and b_type:
        return b_type
    return "value"


def sanitize_tool_schema_for_provider(schema: object, protocol: str = "chat") -> dict:
    """Flatten oneOf/anyOf, remove unsupported draft keywords, and add properties: {} to bare objects."""
    if not isinstance(schema, dict):
        return {"type": "object", "properties": {}}

    def _clean(node: object) -> dict:
        if not isinstance(node, dict):
            return {}

        merged_all_of_props: dict = {}
        merged_all_of_req: list[str] = []
        if isinstance(node.get("allOf"), list):
            for sub in node["allOf"]:
                if isinstance(sub, dict):
                    sub_clean = _clean(sub)
                    if isinstance(sub_clean.get("properties"), dict):
                        merged_all_of_props.update(sub_clean["properties"])
                    if isinstance(sub_clean.get("required"), list):
                        for req_k in sub_clean["required"]:
                            if isinstance(req_k, str) and req_k not in merged_all_of_req:
                                merged_all_of_req.append(req_k)

        union_branches = None
        if isinstance(node.get("oneOf"), list) and node["oneOf"]:
            union_branches = node["oneOf"]
        elif isinstance(node.get("anyOf"), list) and node["anyOf"]:
            union_branches = node["anyOf"]

        out: dict = {}
        for key, val in node.items():
            if key in _UNSUPPORTED_SCHEMA_KEYS or key in {"oneOf", "anyOf", "allOf"}:
                continue
            if key == "properties" and isinstance(val, dict):
                out["properties"] = {
                    prop_name: ({"type": ["array", "object"], "items": {"type": "array", "items": {"type": "number"}}}
                                if protocol == "gemini" and prop_name == "points_mm" and not prop_schema
                                else _clean(prop_schema))
                    for prop_name, prop_schema in val.items()
                    if isinstance(prop_name, str)
                }
            elif key == "items":
                if isinstance(val, dict):
                    out["items"] = _clean(val)
                elif isinstance(val, list) and val:
                    out["items"] = _clean(val[0])
            elif key == "additionalProperties" and isinstance(val, dict):
                out["additionalProperties"] = _clean(val)
            elif key == "type" and isinstance(val, list):
                non_null = [t for t in val if isinstance(t, str) and t != "null"]
                if len(non_null) == 1:
                    out["type"] = non_null[0]
                elif non_null:
                    # Flatten multi-type array into description-guided permissive value for strict providers
                    type_hint = " | ".join(non_null)
                    prev_desc = str(node.get("description") or "").strip()
                    out["description"] = f"{prev_desc} (accepts {type_hint})".strip()
            else:
                out[key] = val

        # Alias unions may declare a canonical input for providers without anyOf.
        canonical = out.pop("x-model-required", None)
        if isinstance(canonical, dict) and isinstance(out.get("properties"), dict):
            for key, rules in canonical.items():
                if key in out["properties"] and isinstance(rules, dict):
                    out["properties"][key].update(_clean(rules))
                    merged_all_of_req.append(key)
        if merged_all_of_props:
            props = dict(merged_all_of_props)
            if isinstance(out.get("properties"), dict):
                props.update(out["properties"])
            out["properties"] = props
        if merged_all_of_req:
            reqs = list(out.get("required") or [])
            for rk in merged_all_of_req:
                if rk not in reqs:
                    reqs.append(rk)
            if reqs:
                out["required"] = reqs

        if union_branches is not None:
            cleaned_branches = [_clean(b) for b in union_branches if isinstance(b, dict)]
            non_null_branches = [b for b in cleaned_branches if b.get("type") != "null"]
            active_branches = non_null_branches if non_null_branches else cleaned_branches
            parent_desc = str(out.get("description") or "").strip()
            parent_default = out.get("default")
            has_default = "default" in out

            if isinstance(out.get("properties"), dict) and out["properties"]:
                # Already carries explicit merged properties alongside oneOf (e.g. adapt_schema)
                if "type" not in out:
                    branch_summaries = ", ".join(_summarize_schema_branch(b) for b in active_branches)
                    if branch_summaries and branch_summaries not in parent_desc:
                        out["description"] = f"{parent_desc} (accepts: {branch_summaries})".strip()
            elif len(active_branches) == 1:
                chosen = dict(active_branches[0])
                if parent_desc:
                    b_desc = str(chosen.get("description") or "").strip()
                    if b_desc and b_desc not in parent_desc:
                        chosen["description"] = f"{parent_desc} ({b_desc})"
                    else:
                        chosen["description"] = parent_desc
                if has_default and "default" not in chosen:
                    chosen["default"] = parent_default
                out = chosen
            elif active_branches:
                types = [b.get("type") for b in active_branches]
                if all(isinstance(t, str) and t == types[0] for t in types):
                    common_type = types[0]
                    merged: dict = {"type": common_type}
                    if common_type == "string":
                        enums: list = []
                        for b in active_branches:
                            if isinstance(b.get("enum"), list):
                                for ev in b["enum"]:
                                    if ev not in enums:
                                        enums.append(ev)
                            else:
                                enums = []
                                break
                        if enums:
                            merged["enum"] = enums
                    elif common_type == "object":
                        merged_props: dict = {}
                        for b in active_branches:
                            if isinstance(b.get("properties"), dict):
                                merged_props.update(b["properties"])
                        merged["properties"] = merged_props
                    if parent_desc:
                        merged["description"] = parent_desc
                    if has_default:
                        merged["default"] = parent_default
                    out = merged
                else:
                    branch_summaries = " or ".join(_summarize_schema_branch(b) for b in active_branches)
                    desc = f"{parent_desc} (accepts {branch_summaries})".strip() if parent_desc else f"Accepts {branch_summaries}"
                    out = {"description": desc}
                    if protocol == "gemini" and all(isinstance(t, str) for t in types):
                        out["type"] = list(dict.fromkeys(types))
                        for branch in active_branches:
                            if "items" in branch:
                                out["items"] = branch["items"]
                    if has_default:
                        out["default"] = parent_default

        if protocol == "gemini":
            out.pop("additionalProperties", None)
            if "const" in out:
                out["enum"] = [out.pop("const")]
            if "type" not in out:
                if out.get("enum"):
                    value = out["enum"][0]
                    out["type"] = {int: "integer", bool: "boolean", str: "string", float: "number",
                                   list: "array", dict: "object", type(None): "null"}[type(value)]
                elif "items" in out:
                    out["type"] = "array"
                elif any(k in out for k in ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum")):
                    out["type"] = "number"
                else:
                    out["type"] = "object"
            if out["type"] == "array":
                out.setdefault("items", {"type": "string"})
            for key, bound in (("exclusiveMinimum", "minimum"), ("exclusiveMaximum", "maximum")):
                if type(out.get(key)) in (int, float):
                    out[bound] = out.pop(key)
        if out.get("type") == "object" and "properties" not in out and not isinstance(out.get("additionalProperties"), dict):
            out["properties"] = {}
        if "required" in out and isinstance(out.get("properties"), dict):
            valid_props = set(out["properties"].keys())
            if valid_props:
                filtered_req = [r for r in out["required"] if isinstance(r, str) and r in valid_props]
                if filtered_req:
                    out["required"] = filtered_req
                else:
                    out.pop("required", None)
        return out

    result = _clean(schema)
    if result.get("type") != "object":
        result["type"] = "object"
    if "properties" not in result:
        result["properties"] = {}
    return result


def object_result(value: str) -> dict:
    try:
        result = json.loads(value)
    except (TypeError, ValueError):
        return {"result": value}
    return result if isinstance(result, dict) else {"result": result}


def function_call(identifier: str, name: str, arguments: dict) -> dict:
    if not isinstance(identifier, str) or not identifier or not isinstance(name, str) or not name:
        raise ModelError("The model sent an incomplete tool call")
    return {"id": identifier, "type": "function", "function": {
        "name": name, "arguments": json.dumps(arguments, ensure_ascii=False, allow_nan=False),
    }}


def push_content(conversation: list[dict], role: str, key: str, blocks: list[dict]):
    if not blocks:
        return
    if (conversation and conversation[-1]["role"] == role
            and not (key == "parts" and "functionResponse" in conversation[-1][key][0])):
        conversation[-1][key].extend(blocks)
    else:
        conversation.append({"role": role, key: blocks})
