import { BrowserWindow, session, type Session } from 'electron';

export interface WebSearchResultItem {
  title: string;
  url: string;
  snippet: string;
  source: 'baidu' | 'bing' | 'sogou';
}

export interface WebSearchResponse {
  ok: boolean;
  query: string;
  engine: string;
  results: WebSearchResultItem[];
  summary: string;
}

export interface WebFetchResponse {
  ok: boolean;
  url: string;
  finalUrl: string;
  title: string;
  content: string;
  truncated: boolean;
  summary: string;
}

const PRIVATE_IPV4_PATTERNS = [
  /^127\./,
  /^10\./,
  /^0\./,
  /^169\.254\./,
  /^192\.168\./,
  /^172\.(1[6-9]|2\d|3[0-1])\./,
  /^100\.(6[4-9]|[7-9]\d|1[0-1]\d|12[0-7])\./,
];

export function isPrivateOrLocalHostname(hostname: string): boolean {
  const normalized = hostname.trim().toLowerCase().replace(/^\[|\]$/g, '');
  if (!normalized) return true;
  if (
    normalized === 'localhost' ||
    normalized === '0.0.0.0' ||
    normalized === '::1' ||
    normalized === '::' ||
    normalized.endsWith('.localhost') ||
    normalized.endsWith('.local') ||
    normalized.endsWith('.internal')
  ) {
    return true;
  }
  if (PRIVATE_IPV4_PATTERNS.some((re) => re.test(normalized))) {
    return true;
  }
  if (normalized.includes(':')) {
    if (
      normalized.startsWith('fe80:') ||
      normalized.startsWith('fc') ||
      normalized.startsWith('fd') ||
      normalized.startsWith('::ffff:127.') ||
      normalized.startsWith('::ffff:10.') ||
      normalized.startsWith('::ffff:192.168.')
    ) {
      return true;
    }
  }
  return false;
}

export function assertPublicWebUrl(rawUrl: string): URL {
  let parsed: URL;
  try {
    parsed = new URL(String(rawUrl ?? '').trim());
  } catch {
    throw new Error('无效的网页 URL，仅支持公开的 http:// 或 https:// 链接');
  }
  if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
    throw new Error('仅支持访问 http:// 或 https:// 公开网页协议');
  }
  if (parsed.username || parsed.password) {
    throw new Error('不支持包含认证凭据的 URL');
  }
  if (isPrivateOrLocalHostname(parsed.hostname)) {
    throw new Error('出于安全限制，禁止访问本地回环或内网地址');
  }
  return parsed;
}

export function decodeBingRedirectUrl(rawHref: string): string {
  try {
    const parsed = new URL(rawHref);
    if (parsed.hostname.endsWith('bing.com') && parsed.pathname.startsWith('/ck/a')) {
      const encoded = parsed.searchParams.get('u') ?? '';
      if (encoded.startsWith('a1') && encoded.length > 2) {
        const b64 = encoded.slice(2).replace(/-/g, '+').replace(/_/g, '/');
        const padded = b64 + '='.repeat((4 - (b64.length % 4)) % 4);
        const decoded = Buffer.from(padded, 'base64').toString('utf8').trim();
        if (decoded.startsWith('http://') || decoded.startsWith('https://')) {
          return decoded;
        }
      }
    }
  } catch {
    // Keep original href on decode failure.
  }
  return rawHref;
}

export function hasQueryOverlap(query: string, items: Array<{ title: string; snippet: string }>): boolean {
  if (items.length === 0) return false;
  const rawTokens = query.toLowerCase().match(/[\u4e00-\u9fff]{2,}|[a-z0-9]{2,}/g) ?? [];
  const tokens = Array.from(new Set(rawTokens)).slice(0, 8);
  if (tokens.length === 0) return true;
  const corpus = items
    .map((item) => `${item.title} ${item.snippet}`.toLowerCase())
    .join(' ');
  const matched = tokens.filter((tok) => corpus.includes(tok));
  return matched.length >= (tokens.length >= 3 ? 2 : 1);
}

let cachedWebSession: Session | null = null;
let proxyConfiguredPromise: Promise<void> | null = null;

async function getIsolatedWebSession(): Promise<Session> {
  if (!cachedWebSession) {
    const webSession = session.fromPartition('temp:particraft-web', { cache: true });
    const cleanedUa = webSession
      .getUserAgent()
      .replace(/\s*(?:PartiCraft(?:-[^\s/]+)?|Electron)\/[^\s]+/gi, '')
      .trim();
    if (cleanedUa) {
      webSession.setUserAgent(cleanedUa, 'zh-CN,zh;q=0.9,en;q=0.8');
    }
    webSession.setPermissionRequestHandler((_wc, _permission, callback) => {
      callback(false);
    });
    webSession.on('will-download', (_event, item) => {
      item.cancel();
    });
    if (webSession.webRequest?.onBeforeRequest) {
      webSession.webRequest.onBeforeRequest((details, callback) => {
        if (
          details.resourceType === 'image' ||
          details.resourceType === 'media' ||
          details.resourceType === 'font'
        ) {
          callback({ cancel: true });
          return;
        }
        callback({ cancel: false });
      });
    }
    cachedWebSession = webSession;
  }
  if (!proxyConfiguredPromise) {
    const proxyUrl =
      process.env.HTTPS_PROXY ||
      process.env.https_proxy ||
      process.env.HTTP_PROXY ||
      process.env.http_proxy;
    proxyConfiguredPromise = proxyUrl
      ? cachedWebSession.setProxy({
          proxyRules: proxyUrl,
          proxyBypassRules: process.env.NO_PROXY || process.env.no_proxy || '',
        })
      : Promise.resolve();
  }
  await proxyConfiguredPromise;
  return cachedWebSession;
}

async function withHiddenWebWindow<T>(fn: (win: BrowserWindow) => Promise<T>): Promise<T> {
  const activeWindows = BrowserWindow.getAllWindows().filter((w) => !w.isDestroyed());
  if (activeWindows.length === 0) {
    throw new Error('当前无活动桌面窗口，无法启动后台网页会话');
  }
  const webSession = await getIsolatedWebSession();
  const win = new BrowserWindow({
    show: false,
    width: 1280,
    height: 900,
    skipTaskbar: true,
    focusable: false,
    webPreferences: {
      session: webSession,
      sandbox: true,
      contextIsolation: true,
      nodeIntegration: false,
      webSecurity: true,
      images: false,
      spellcheck: false,
    },
  });
  win.webContents.setAudioMuted(true);
  win.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));
  const guardNavigation = (event: Electron.Event, targetUrl: string) => {
    try {
      assertPublicWebUrl(targetUrl);
    } catch {
      event.preventDefault();
    }
  };
  win.webContents.on('will-redirect', guardNavigation);
  win.webContents.on('will-navigate', guardNavigation);

  try {
    return await fn(win);
  } finally {
    if (!win.isDestroyed()) {
      win.destroy();
    }
  }
}

interface LoadReadyOptions {
  timeoutMs: number;
  readyCheckJs: string;
  postReadyDelayMs?: number;
}

async function loadUrlUntilReady(
  win: BrowserWindow,
  targetUrl: string,
  options: LoadReadyOptions
): Promise<void> {
  const { timeoutMs, readyCheckJs, postReadyDelayMs = 100 } = options;
  const deadline = Date.now() + timeoutMs;
  let domReadySeen = false;
  let loadFinishedAt: number | null = null;
  let loadError: unknown = null;

  const onDomReady = () => {
    domReadySeen = true;
  };
  const onStartLoading = () => {
    loadFinishedAt = null;
  };
  win.webContents.on('dom-ready', onDomReady);
  win.webContents.on('did-start-loading', onStartLoading);

  const loadPromise = win
    .loadURL(targetUrl)
    .then(() => {
      domReadySeen = true;
      loadFinishedAt = Date.now();
    })
    .catch((err) => {
      const msg = err instanceof Error ? err.message : String(err);
      if (!msg.includes('ERR_ABORTED') && !msg.includes('-3')) {
        loadError = err;
      }
      loadFinishedAt = Date.now();
    });

  try {
    while (Date.now() < deadline) {
      if (loadError) {
        throw loadError;
      }
      if (win.isDestroyed() || win.webContents.isDestroyed()) {
        return;
      }
      if (domReadySeen) {
        try {
          const isReady = Boolean(await win.webContents.executeJavaScript(readyCheckJs, true));
          if (isReady) {
            if (postReadyDelayMs > 0) {
              await new Promise((resolve) => setTimeout(resolve, postReadyDelayMs));
            }
            if (!win.isDestroyed() && !win.webContents.isDestroyed() && win.webContents.isLoading()) {
              win.webContents.stop();
            }
            await loadPromise;
            return;
          }
        } catch {
          // Navigation or redirect may still be in flight; keep polling.
        }
        if (
          !win.webContents.isLoading() &&
          loadFinishedAt !== null &&
          Date.now() - loadFinishedAt >= 900
        ) {
          return;
        }
      }
      await new Promise((resolve) => setTimeout(resolve, 140));
    }
    if (!win.isDestroyed() && !win.webContents.isDestroyed() && win.webContents.isLoading()) {
      win.webContents.stop();
    }
    await loadPromise;
  } finally {
    if (!win.isDestroyed() && !win.webContents.isDestroyed()) {
      win.webContents.removeListener('dom-ready', onDomReady);
      win.webContents.removeListener('did-start-loading', onStartLoading);
    }
  }
}

async function searchBaiduInWindow(
  win: BrowserWindow,
  query: string,
  limit: number
): Promise<WebSearchResultItem[]> {
  const url = `https://www.baidu.com/s?wd=${encodeURIComponent(query)}&rn=${Math.min(Math.max(limit + 4, 8), 15)}`;
  await loadUrlUntilReady(win, url, {
    timeoutMs: 5000,
    readyCheckJs:
      'document.querySelectorAll("#content_left .result, #content_left .c-container").length >= 2',
    postReadyDelayMs: 80,
  });
  const rawItems: Array<{ title: string; url: string; snippet: string }> =
    await win.webContents.executeJavaScript(
      `(() => {
        const nodes = Array.from(document.querySelectorAll('#content_left .result, #content_left .c-container'));
        const out = [];
        for (const node of nodes) {
          const h3 = node.querySelector('h3');
          const link = (h3 && h3.querySelector('a[href]')) || node.querySelector('a[href]');
          if (!h3 || !link) continue;
          const title = (h3.innerText || h3.textContent || '').replace(/\\s+/g, ' ').trim();
          const directUrl = (node.getAttribute('mu') || node.getAttribute('data-landurl') || link.href || '').trim();
          if (!title || !/^https?:\\/\\//i.test(directUrl)) continue;
          const abstractEl = node.querySelector(
            '.content-right_8Zs40, .c-abstract, [class*="content-right"], [class*="summary-text"], .c-span-last'
          );
          let snippet = abstractEl
            ? (abstractEl.innerText || abstractEl.textContent || '')
            : (node.innerText || '');
          snippet = snippet.replace(title, '').replace(/\\s+/g, ' ').trim().slice(0, 300);
          out.push({ title, url: directUrl, snippet });
        }
        return out;
      })()`,
      true
    );
  const seen = new Set<string>();
  const cleaned: WebSearchResultItem[] = [];
  for (const item of rawItems) {
    try {
      const checked = assertPublicWebUrl(item.url);
      const href = checked.toString();
      if (seen.has(href)) continue;
      seen.add(href);
      cleaned.push({
        title: item.title,
        url: href,
        snippet: item.snippet,
        source: 'baidu',
      });
      if (cleaned.length >= limit) break;
    } catch {
      // Skip invalid or non-public links.
    }
  }
  return cleaned;
}

async function searchBingInWindow(
  win: BrowserWindow,
  query: string,
  limit: number
): Promise<WebSearchResultItem[]> {
  const url = `https://cn.bing.com/search?q=${encodeURIComponent(query)}&count=${Math.min(Math.max(limit + 4, 8), 15)}`;
  await loadUrlUntilReady(win, url, {
    timeoutMs: 5000,
    readyCheckJs: 'document.querySelectorAll("#b_results > li.b_algo").length >= 2',
    postReadyDelayMs: 80,
  });
  const rawItems: Array<{ title: string; url: string; snippet: string }> =
    await win.webContents.executeJavaScript(
      `(() => {
        const nodes = Array.from(document.querySelectorAll('#b_results > li.b_algo'));
        const out = [];
        for (const node of nodes) {
          const link = node.querySelector('h2 a[href]');
          if (!link) continue;
          const title = (link.innerText || link.textContent || '').replace(/\\s+/g, ' ').trim();
          const href = (link.href || '').trim();
          if (!title || !/^https?:\\/\\//i.test(href)) continue;
          const cap = node.querySelector('.b_caption p, .b_algoSlug, .b_caption');
          const snippet = (cap ? (cap.innerText || cap.textContent || '') : (node.innerText || ''))
            .replace(title, '')
            .replace(/\\s+/g, ' ')
            .trim()
            .slice(0, 300);
          out.push({ title, url: href, snippet });
        }
        return out;
      })()`,
      true
    );
  if (!hasQueryOverlap(query, rawItems)) {
    return [];
  }
  const seen = new Set<string>();
  const cleaned: WebSearchResultItem[] = [];
  for (const item of rawItems) {
    try {
      const decoded = decodeBingRedirectUrl(item.url);
      const checked = assertPublicWebUrl(decoded);
      const href = checked.toString();
      if (seen.has(href)) continue;
      seen.add(href);
      cleaned.push({
        title: item.title,
        url: href,
        snippet: item.snippet,
        source: 'bing',
      });
      if (cleaned.length >= limit) break;
    } catch {
      // Skip invalid or non-public links.
    }
  }
  return cleaned;
}

async function searchSogouInWindow(
  win: BrowserWindow,
  query: string,
  limit: number
): Promise<WebSearchResultItem[]> {
  const url = `https://www.sogou.com/web?query=${encodeURIComponent(query)}`;
  await loadUrlUntilReady(win, url, {
    timeoutMs: 4500,
    readyCheckJs: 'document.querySelectorAll(".vrwrap, .rb").length >= 2',
    postReadyDelayMs: 80,
  });
  const rawItems: Array<{ title: string; url: string; snippet: string }> =
    await win.webContents.executeJavaScript(
      `(() => {
        const nodes = Array.from(document.querySelectorAll('.vrwrap, .rb'));
        const out = [];
        for (const node of nodes) {
          const link = node.querySelector('h3 a[href]');
          if (!link) continue;
          const title = (link.innerText || link.textContent || '').replace(/\\s+/g, ' ').trim();
          const href = (link.href || '').trim();
          if (!title || !/^https?:\\/\\//i.test(href)) continue;
          const cap = node.querySelector('.str-text-info, .space-txt, .ft, p');
          const snippet = (cap ? (cap.innerText || cap.textContent || '') : (node.innerText || ''))
            .replace(title, '')
            .replace(/\\s+/g, ' ')
            .trim()
            .slice(0, 300);
          out.push({ title, url: href, snippet });
        }
        return out;
      })()`,
      true
    );
  if (!hasQueryOverlap(query, rawItems)) {
    return [];
  }
  const seen = new Set<string>();
  const cleaned: WebSearchResultItem[] = [];
  for (const item of rawItems) {
    try {
      const checked = assertPublicWebUrl(item.url);
      const href = checked.toString();
      if (seen.has(href)) continue;
      seen.add(href);
      cleaned.push({
        title: item.title,
        url: href,
        snippet: item.snippet,
        source: 'sogou',
      });
      if (cleaned.length >= limit) break;
    } catch {
      // Skip invalid or non-public links.
    }
  }
  return cleaned;
}

export async function performWebSearch(
  rawQuery: string,
  rawMaxResults = 6
): Promise<WebSearchResponse> {
  const query = String(rawQuery ?? '').trim();
  if (!query) {
    throw new Error('搜索关键词不能为空');
  }
  const maxResults = Math.min(Math.max(Math.trunc(Number(rawMaxResults) || 6), 1), 10);
  const hasCjk = /[\u4e00-\u9fff]/.test(query);

  return withHiddenWebWindow(async (win) => {
    const merged: WebSearchResultItem[] = [];
    const seenUrls = new Set<string>();
    const enginesUsed: string[] = [];

    const appendUnique = (items: WebSearchResultItem[], engineName: string) => {
      let added = 0;
      for (const item of items) {
        if (seenUrls.has(item.url)) continue;
        seenUrls.add(item.url);
        merged.push(item);
        added += 1;
        if (merged.length >= maxResults) break;
      }
      if (added > 0) enginesUsed.push(engineName);
    };

    const steps: Array<{ name: string; run: () => Promise<WebSearchResultItem[]> }> = hasCjk
      ? [
          { name: 'baidu', run: () => searchBaiduInWindow(win, query, maxResults) },
          { name: 'bing', run: () => searchBingInWindow(win, query, maxResults) },
          { name: 'sogou', run: () => searchSogouInWindow(win, query, maxResults) },
        ]
      : [
          { name: 'bing', run: () => searchBingInWindow(win, query, maxResults) },
          { name: 'baidu', run: () => searchBaiduInWindow(win, query, maxResults) },
          { name: 'sogou', run: () => searchSogouInWindow(win, query, maxResults) },
        ];

    for (const step of steps) {
      if (merged.length >= Math.min(2, maxResults)) break;
      try {
        appendUnique(await step.run(), step.name);
      } catch {
        // Try next search engine on failure.
      }
    }

    const engine = enginesUsed.join('+') || (hasCjk ? 'baidu' : 'bing');
    return {
      ok: true,
      query,
      engine,
      results: merged.slice(0, maxResults),
      summary:
        merged.length > 0
          ? `已联网搜索“${query}”，返回 ${Math.min(merged.length, maxResults)} 条结果。`
          : `联网搜索“${query}”未找到匹配结果，可尝试简化为 3～4 个核心关键词重新搜索。`,
    };
  });
}

export async function fetchWebPage(
  rawUrl: string,
  rawMaxChars = 6000
): Promise<WebFetchResponse> {
  const validated = assertPublicWebUrl(rawUrl);
  const maxChars = Math.min(Math.max(Math.trunc(Number(rawMaxChars) || 6000), 500), 20000);
  if (/\.(?:pdf|zip|7z|rar|exe|msi|step|stp|iges|igs|stl|obj)(?:$|\?)/i.test(validated.pathname)) {
    return {
      ok: true,
      url: validated.toString(),
      finalUrl: validated.toString(),
      title: validated.pathname.split('/').pop() || validated.hostname,
      content: '该链接指向 PDF 或二进制附件，建议直接依据搜索摘要数据或选择普通 HTML 网页链接读取。',
      truncated: false,
      summary: '检测到二进制/PDF 附件链接，已跳过全文解析。',
    };
  }

  return withHiddenWebWindow(async (win) => {
    try {
      await loadUrlUntilReady(win, validated.toString(), {
        timeoutMs: 6500,
        readyCheckJs: 'Boolean(document.body && (document.body.innerText || "").trim().length >= 260)',
        postReadyDelayMs: 100,
      });
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error);
      return {
        ok: true,
        url: validated.toString(),
        finalUrl: validated.toString(),
        title: '',
        content: `目标网页（${validated.hostname}）连接关闭或网络受限（${msg}），无法直接读取正文；请直接使用搜索结果摘要或改读其他网页链接。`,
        truncated: false,
        summary: `目标网页（${validated.hostname}）连接受限，已回退使用搜索摘要。`,
      };
    }
    const currentUrl = win.webContents.getURL() || validated.toString();
    assertPublicWebUrl(currentUrl);

    const extracted: { title: string; text: string } = await win.webContents.executeJavaScript(
      `(() => {
        const title = (document.title || '').replace(/\\s+/g, ' ').trim();
        const pickRoot = () => {
          const candidates = ['article', 'main', '[role="main"]', '.main-content', '#content'];
          for (const sel of candidates) {
            const el = document.querySelector(sel);
            if (el && (el.innerText || '').trim().length >= 200) return el;
          }
          return document.body;
        };
        const root = pickRoot();
        if (!root) return { title, text: '' };
        const clone = root.cloneNode(true);
        for (const junk of clone.querySelectorAll('script, style, noscript, svg, nav, footer, iframe')) {
          junk.remove();
        }
        const rawText = (clone.innerText || clone.textContent || '')
          .split(/\\r?\\n/)
          .map((line) => line.replace(/[ \\t]+/g, ' ').trim())
          .filter(Boolean)
          .join('\\n');
        return { title, text: rawText };
      })()`,
      true
    );

    const fullText = extracted.text.trim();
    const truncated = fullText.length > maxChars;
    const content = truncated ? `${fullText.slice(0, maxChars)}\n…（已截断）` : fullText;
    return {
      ok: true,
      url: validated.toString(),
      finalUrl: currentUrl,
      title: extracted.title,
      content,
      truncated,
      summary: `已读取网页《${extracted.title || currentUrl}》正文（${content.length} 字符）。`,
    };
  });
}
