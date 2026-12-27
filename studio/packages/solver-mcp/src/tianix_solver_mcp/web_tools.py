"""AI Agent tools for online web search and public webpage reading."""
from __future__ import annotations

from html.parser import HTMLParser
import ipaddress
import json
import os
from pathlib import Path
import re
from urllib.error import HTTPError, URLError
from urllib.parse import quote_plus, urlparse
from urllib.request import ProxyHandler, Request, build_opener, getproxies

from tianix_solver_sdk.integration import ensure_loopback_no_proxy

from .environment_tools import _conversation_context


WEB_TOOLS = [
    (
        'web_search',
        '联网搜索公开网页、工程标准与主尺度参数，返回标题、链接与摘要。',
        {
            'type': 'object',
            'properties': {
                'query': {
                    'type': 'string',
                    'minLength': 1,
                    'maxLength': 300,
                },
                'max_results': {
                    'type': 'integer',
                    'minimum': 1,
                    'maximum': 10,
                    'default': 6,
                },
            },
            'required': ['query'],
            'additionalProperties': False,
        },
    ),
    (
        'fetch_web_page',
        '读取公开 HTTP/HTTPS 网页正文。',
        {
            'type': 'object',
            'properties': {
                'url': {
                    'type': 'string',
                    'minLength': 8,
                    'maxLength': 2048,
                },
                'max_chars': {
                    'type': 'integer',
                    'minimum': 500,
                    'maximum': 20000,
                    'default': 6000,
                },
            },
            'required': ['url'],
            'additionalProperties': False,
        },
    ),
]

WEB_TOOL_NAMES = frozenset(name for name, _, _ in WEB_TOOLS)

_DEFAULT_UA = (
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
    'AppleWebKit/537.36 (KHTML, like Gecko) '
    'Chrome/131.0.0.0 Safari/537.36'
)


def assert_public_web_url(raw_url: str) -> str:
    candidate = str(raw_url or '').strip()
    parsed = urlparse(candidate)
    if parsed.scheme not in ('http', 'https') or not parsed.hostname:
        raise ValueError('无效的网页 URL，仅支持公开的 http:// 或 https:// 链接')
    if parsed.username or parsed.password:
        raise ValueError('不支持包含认证凭据的 URL')
    host = parsed.hostname.strip().lower().strip('[]')
    if (
        host in {'localhost', '0.0.0.0', '::1', '::'}
        or host.endswith('.localhost')
        or host.endswith('.local')
        or host.endswith('.internal')
    ):
        raise ValueError('出于安全限制，禁止访问本地回环或内网地址')
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None and (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    ):
        raise ValueError('出于安全限制，禁止访问本地回环或内网地址')
    return candidate


def _post_bridge(route: str, payload: dict) -> dict:
    url = (os.environ.get('MPM_STUDIO_BRIDGE_URL') or '').strip()
    token = (os.environ.get('MPM_STUDIO_BRIDGE_TOKEN') or '').strip()
    if not url or not token:
        raise RuntimeError('DESKTOP_BRIDGE_UNAVAILABLE')
    request = Request(
        url.rstrip('/') + route,
        data=json.dumps(payload).encode('utf-8'),
        headers={
            'Authorization': f'Bearer {token}',
            'Content-Type': 'application/json',
        },
        method='POST',
    )
    opener = build_opener(ProxyHandler({}))
    try:
        with opener.open(request, timeout=28) as response:
            return json.load(response)
    except HTTPError as exc:
        try:
            err_body = json.load(exc)
            message = err_body.get('error') or str(exc)
        except Exception:
            message = str(exc)
        raise ValueError(message) from exc
    except URLError as exc:
        raise ValueError(f'无法连接 PartiCraft 桌面联网服务：{exc.reason}') from exc


class _ReadableTextParser(HTMLParser):
    _SKIP_TAGS = frozenset({'script', 'style', 'noscript', 'svg', 'iframe', 'nav', 'footer'})
    _BLOCK_TAGS = frozenset({'p', 'div', 'li', 'tr', 'h1', 'h2', 'h3', 'h4', 'br', 'section', 'article'})

    def __init__(self) -> None:
        super().__init__()
        self._skip_depth = 0
        self._in_title = False
        self.title_parts: list[str] = []
        self.chunks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower = tag.lower()
        if lower in self._SKIP_TAGS:
            self._skip_depth += 1
        elif lower == 'title':
            self._in_title = True
        elif self._skip_depth == 0 and lower in self._BLOCK_TAGS:
            self.chunks.append('\n')

    def handle_endtag(self, tag: str) -> None:
        lower = tag.lower()
        if lower in self._SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
        elif lower == 'title':
            self._in_title = False
        elif self._skip_depth == 0 and lower in self._BLOCK_TAGS:
            self.chunks.append('\n')

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title_parts.append(data)
        elif self._skip_depth == 0:
            self.chunks.append(data)


def _public_opener():
    ensure_loopback_no_proxy()
    proxies = getproxies()
    return build_opener(ProxyHandler(proxies)) if proxies else build_opener()


def _fallback_search_baidu(query: str, max_results: int) -> dict:
    opener = _public_opener()
    search_url = f'https://www.baidu.com/s?wd={quote_plus(query)}&rn={min(max(max_results + 4, 8), 15)}'
    req = Request(
        search_url,
        headers={
            'User-Agent': _DEFAULT_UA,
            'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
            'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
        },
    )
    with opener.open(req, timeout=14) as resp:
        html_text = resp.read().decode('utf-8', errors='replace')

    results: list[dict] = []
    seen: set[str] = set()
    pattern = re.compile(
        r'<div[^>]*class="[^"]*\bc-container\b[^"]*"[^>]*?(?:mu="([^"]+)")?[^>]*>(.*?)</div>\s*</div>',
        re.S | re.I,
    )
    for match in pattern.finditer(html_text):
        mu_url, inner = match.group(1) or '', match.group(2)
        h3_match = re.search(r'<h3[^>]*>(.*?)</h3>', inner, re.S | re.I)
        if not h3_match:
            continue
        href_match = re.search(r'href="(https?://[^"]+)"', h3_match.group(1), re.I)
        target_url = (mu_url or (href_match.group(1) if href_match else '')).strip()
        if not target_url:
            continue
        try:
            assert_public_web_url(target_url)
        except ValueError:
            continue
        if target_url in seen:
            continue
        title = re.sub(r'<[^>]+>', '', h3_match.group(1))
        title = re.sub(r'\s+', ' ', title).strip()
        if not title:
            continue
        text_body = re.sub(r'<script.*?</script>|<style.*?</style>|<[^>]+>', ' ', inner, flags=re.S | re.I)
        snippet = re.sub(r'\s+', ' ', text_body).replace(title, '', 1).strip()[:280]
        seen.add(target_url)
        results.append({
            'title': title,
            'url': target_url,
            'snippet': snippet,
            'source': 'baidu',
        })
        if len(results) >= max_results:
            break

    return {
        'ok': True,
        'query': query,
        'engine': 'baidu-http',
        'results': results,
        'summary': (
            f'已联网搜索“{query}”，返回 {len(results)} 条结果。'
            if results
            else f'联网搜索“{query}”未找到匹配结果，可尝试更换关键词。'
        ),
    }


def _fallback_fetch_page(url: str, max_chars: int) -> dict:
    validated = assert_public_web_url(url)
    opener = _public_opener()
    req = Request(
        validated,
        headers={
            'User-Agent': _DEFAULT_UA,
            'Accept': 'text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.8',
            'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
        },
    )
    with opener.open(req, timeout=15) as resp:
        final_url = resp.geturl() or validated
        assert_public_web_url(final_url)
        raw_bytes = resp.read(2 * 1024 * 1024)
        content_type = resp.headers.get('Content-Type', '')
    charset_match = re.search(r'charset=([A-Za-z0-9._-]+)', content_type, re.I)
    encoding = charset_match.group(1) if charset_match else 'utf-8'
    try:
        decoded = raw_bytes.decode(encoding, errors='replace')
    except LookupError:
        decoded = raw_bytes.decode('utf-8', errors='replace')

    if 'html' in content_type.lower() or '<html' in decoded[:500].lower():
        parser = _ReadableTextParser()
        parser.feed(decoded)
        title = re.sub(r'\s+', ' ', ''.join(parser.title_parts)).strip()
        lines = [
            re.sub(r'[ \t]+', ' ', line).strip()
            for line in ''.join(parser.chunks).splitlines()
        ]
        full_text = '\n'.join(line for line in lines if line)
    else:
        title = ''
        full_text = decoded.strip()

    truncated = len(full_text) > max_chars
    content = f'{full_text[:max_chars]}\n…（已截断）' if truncated else full_text
    return {
        'ok': True,
        'url': validated,
        'finalUrl': final_url,
        'title': title,
        'content': content,
        'truncated': truncated,
        'summary': f'已读取网页《{title or final_url}》正文（{len(content)} 字符）。',
    }


def invoke(name: str, args: dict | None, project_root: Path | None, metadata: dict | None) -> dict:
    payload_args = dict(args or {})
    context = _conversation_context(project_root, metadata)
    if name == 'web_search':
        query = str(payload_args.get('query') or '').strip()
        if not query:
            raise ValueError('搜索关键词 query 不能为空')
        max_results = min(max(int(payload_args.get('max_results') or 6), 1), 10)
        try:
            return _post_bridge(
                '/web-search',
                {**context, 'query': query, 'max_results': max_results},
            )
        except RuntimeError:
            return _fallback_search_baidu(query, max_results)
    if name == 'fetch_web_page':
        url = assert_public_web_url(str(payload_args.get('url') or ''))
        max_chars = min(max(int(payload_args.get('max_chars') or 6000), 500), 20000)
        try:
            return _post_bridge(
                '/web-fetch',
                {**context, 'url': url, 'max_chars': max_chars},
            )
        except RuntimeError:
            return _fallback_fetch_page(url, max_chars)
    raise ValueError(f'未知联网工具：{name}')
