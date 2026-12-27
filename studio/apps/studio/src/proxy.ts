import type { ProxyConfig, Session } from 'electron';
import http from 'node:http';

export type ProxySession = Pick<Session, 'setProxy'>;
export type ProxyEnvironment = Record<string, string | undefined>;

export const LOOPBACK_NO_PROXY_HOSTS = [
  '127.0.0.1',
  'localhost',
  '::1',
] as const;

export const LOOPBACK_PROXY_BYPASS_RULES = [
  '<local>',
  '127.0.0.1',
  'localhost',
  '[::1]',
  '::1',
] as const;

const BRACKETED_IPV6_RE = /^\[([0-9a-fA-F:]+)\]$/;
const IPV6_LITERAL_RE = /^[0-9a-fA-F:]+$/;
const IPV6_CIDR_RE = /^([0-9a-fA-F:]+)\/(\d{1,3})$/;
const IPV4_CIDR_RE = /^((?:\d{1,3}\.){3}\d{1,3})\/(\d{1,2})$/;
const IPV4_HOST_RE = /^(?:\d{1,3}\.){3}\d{1,3}(?::\d{1,5})?$/;
const LEADING_WILDCARD_DOMAIN_RE = /^\*(\.[a-z0-9-]+(?:\.[a-z0-9-]+)*(?::\d{1,5})?)$/i;
const STANDARD_HOST_OR_SUFFIX_RE = /^\.?[a-z0-9_-]+(?:\.[a-z0-9_-]+)*(?::\d{1,5})?$/i;
const SCHEME_PREFIX_RE = /^[a-z][a-z0-9+.-]*:\/\//i;

function parseHostList(raw?: string): string[] {
  return (raw ?? '')
    .split(/[;,]/)
    .map((entry) => entry.trim())
    .filter(Boolean);
}

function countColons(value: string): number {
  let count = 0;
  for (let i = 0; i < value.length; i += 1) {
    if (value[i] === ':') count += 1;
  }
  return count;
}

/**
 * Sanitize a single NO_PROXY token for POSIX / Node / Python httpx compatibility.
 * Strips Chromium/WinINET tokens (`<local>`, `127.*`), unwraps bare `[ipv6]` into
 * standard `::1`/`fe80::1`, and normalizes `*.example.com` into `.example.com`.
 */
export function sanitizeNoProxyEntry(rawEntry: string): string | null {
  let item = rawEntry.trim();
  if (!item || /\s/.test(item)) return null;

  if (item.toLowerCase() === '<local>' || (item.startsWith('<') && item.endsWith('>'))) {
    return null;
  }

  if (item === '*') return '*';

  const bracketedIpv6 = BRACKETED_IPV6_RE.exec(item);
  if (bracketedIpv6 && countColons(bracketedIpv6[1]) >= 2) {
    item = bracketedIpv6[1];
  }

  const leadingWildcard = LEADING_WILDCARD_DOMAIN_RE.exec(item);
  if (leadingWildcard) {
    item = leadingWildcard[1];
  }

  if (item.includes('*')) return null;

  if (SCHEME_PREFIX_RE.test(item)) {
    try {
      const parsed = new URL(item);
      return parsed.hostname ? item : null;
    } catch {
      return null;
    }
  }

  if (item.includes('[') || item.includes(']')) return null;

  if (countColons(item) >= 2) {
    const ipv6Cidr = IPV6_CIDR_RE.exec(item);
    if (ipv6Cidr) {
      const prefix = Number.parseInt(ipv6Cidr[2], 10);
      if (prefix > 128) return null;
      try {
        new URL(`http://[${ipv6Cidr[1]}]`);
        return item;
      } catch {
        return null;
      }
    }
    if (IPV6_LITERAL_RE.test(item)) {
      try {
        new URL(`http://[${item}]`);
        return item;
      } catch {
        return null;
      }
    }
    return null;
  }

  const ipv4Cidr = IPV4_CIDR_RE.exec(item);
  if (ipv4Cidr) {
    const prefix = Number.parseInt(ipv4Cidr[2], 10);
    if (prefix > 32) return null;
    try {
      new URL(`http://${ipv4Cidr[1]}`);
      return item;
    } catch {
      return null;
    }
  }

  if (IPV4_HOST_RE.test(item)) {
    try {
      new URL(`http://${item}`);
      return item;
    } catch {
      return null;
    }
  }

  if (STANDARD_HOST_OR_SUFFIX_RE.test(item)) {
    const candidate = item.startsWith('.') ? `sub${item}` : item;
    try {
      const parsed = new URL(`http://${candidate}`);
      return parsed.hostname ? item : null;
    } catch {
      return null;
    }
  }

  return null;
}

function parseSanitizedNoProxyList(raw?: string): string[] {
  const sanitized: string[] = [];
  for (const entry of parseHostList(raw)) {
    const normalized = sanitizeNoProxyEntry(entry);
    if (normalized) sanitized.push(normalized);
  }
  return sanitized;
}

function mergeUniqueCaseInsensitive(existing: string[], required: readonly string[]): string[] {
  const merged: string[] = [];
  const seen = new Set<string>();
  for (const item of [...existing, ...required]) {
    const key = item.toLowerCase();
    if (!seen.has(key)) {
      seen.add(key);
      merged.push(item);
    }
  }
  return merged;
}

export function buildLoopbackNoProxyValue(...rawValues: Array<string | undefined>): string {
  const existing = rawValues.flatMap((raw) => parseSanitizedNoProxyList(raw));
  return mergeUniqueCaseInsensitive(existing, LOOPBACK_NO_PROXY_HOSTS).join(',');
}

/**
 * Guarantee loopback addresses are excluded from HTTP/HTTPS/ALL proxies for Node,
 * Python, Rust, and Electron child processes regardless of VPN/system proxy state.
 */
export function ensureLoopbackNoProxy(environment: ProxyEnvironment = process.env): string {
  const merged = buildLoopbackNoProxyValue(environment.NO_PROXY, environment.no_proxy);
  environment.NO_PROXY = merged;
  environment.no_proxy = merged;
  return merged;
}

export function buildProxyBypassRules(environment: ProxyEnvironment = process.env): string {
  const existing = [
    ...parseHostList(environment.NO_PROXY),
    ...parseHostList(environment.no_proxy),
  ];
  return mergeUniqueCaseInsensitive(existing, LOOPBACK_PROXY_BYPASS_RULES).join(';');
}

export async function configureProxy(
  defaultSession: ProxySession,
  rendererSession: ProxySession,
  environment: ProxyEnvironment = process.env
): Promise<void> {
  const mergedBypass = buildProxyBypassRules(environment);
  ensureLoopbackNoProxy(environment);

  const proxyUrl =
    environment.HTTPS_PROXY ||
    environment.https_proxy ||
    environment.HTTP_PROXY ||
    environment.http_proxy ||
    environment.ALL_PROXY ||
    environment.all_proxy;

  const proxyConfig: ProxyConfig = proxyUrl
    ? {
        proxyRules: proxyUrl,
        proxyBypassRules: mergedBypass,
      }
    : {
        mode: 'system',
        proxyBypassRules: mergedBypass,
      };

  console.log(
    proxyUrl
      ? '[Main] Configuring proxy with loopback bypass'
      : '[Main] Enforcing loopback bypass rules on system proxy'
  );
  await Promise.all([
    defaultSession.setProxy(proxyConfig),
    rendererSession.setProxy(proxyConfig),
  ]);
  console.log('[Main] Proxy configured successfully');
}

export function isLoopbackHostname(hostname: string): boolean {
  const lower = hostname.toLowerCase();
  return (
    lower === '127.0.0.1' ||
    lower === 'localhost' ||
    lower === '::1' ||
    lower === '[::1]' ||
    lower === '0.0.0.0'
  );
}

/**
 * Rewrite localhost / IPv6 loopback URLs to explicit IPv4 127.0.0.1 so Node never
 * stalls or fails on Windows when local Python/Agent daemons bind IPv4 127.0.0.1.
 */
export function normalizeLoopbackUrl(rawUrl: string): string {
  try {
    const parsed = new URL(rawUrl);
    const lower = parsed.hostname.toLowerCase();
    if (lower === 'localhost' || lower === '::1' || lower === '[::1]') {
      parsed.hostname = '127.0.0.1';
      return parsed.toString();
    }
    return rawUrl;
  } catch {
    return rawUrl;
  }
}

function isMockedFetch(): boolean {
  const candidate = globalThis.fetch as unknown as { mock?: unknown; _isMockFunction?: boolean };
  return Boolean(candidate && (candidate.mock !== undefined || candidate._isMockFunction));
}

function normalizeHeaders(headers?: HeadersInit): Record<string, string> {
  const result: Record<string, string> = {};
  if (!headers) return result;
  if (headers instanceof Headers) {
    headers.forEach((value, key) => {
      result[key] = value;
    });
    return result;
  }
  if (Array.isArray(headers)) {
    for (const [key, value] of headers) {
      result[key] = value;
    }
    return result;
  }
  for (const [key, value] of Object.entries(headers)) {
    if (value !== undefined) result[key] = String(value);
  }
  return result;
}

/**
 * Direct IPv4 loopback HTTP client that completely bypasses system/VPN/env proxies
 * (HTTP_PROXY, HTTPS_PROXY, ALL_PROXY, undici EnvHttpProxyAgent) when targeting
 * local HTTP services on 127.0.0.1. Delegates to globalThis.fetch for non-loopback
 * URLs or when fetch is stubbed in tests.
 */
export async function fetchLoopback(rawUrl: string, init?: RequestInit): Promise<Response> {
  ensureLoopbackNoProxy(process.env);
  const urlString = normalizeLoopbackUrl(rawUrl);

  let parsed: URL;
  try {
    parsed = new URL(urlString);
  } catch {
    return globalThis.fetch(urlString, init);
  }

  if (parsed.protocol !== 'http:' || !isLoopbackHostname(parsed.hostname) || isMockedFetch()) {
    return globalThis.fetch(urlString, init);
  }

  return new Promise<Response>((resolve, reject) => {
    const method = (init?.method ?? 'GET').toUpperCase();
    const headers = normalizeHeaders(init?.headers);
    const body =
      init?.body === undefined || init?.body === null
        ? undefined
        : typeof init.body === 'string'
          ? Buffer.from(init.body, 'utf8')
          : init.body instanceof Uint8Array
            ? Buffer.from(init.body)
            : init.body instanceof ArrayBuffer
              ? Buffer.from(init.body)
              : Buffer.from(String(init.body), 'utf8');

    if (body !== undefined && !('content-length' in Object.fromEntries(Object.keys(headers).map((k) => [k.toLowerCase(), true])))) {
      headers['Content-Length'] = String(body.byteLength);
    }

    const signal = init?.signal ?? undefined;
    if (signal?.aborted) {
      reject(signal.reason instanceof Error ? signal.reason : new Error('The operation was aborted.'));
      return;
    }

    const req = http.request(
      {
        protocol: 'http:',
        hostname: '127.0.0.1',
        port: parsed.port ? Number(parsed.port) : 80,
        path: `${parsed.pathname}${parsed.search}`,
        method,
        headers,
        family: 4,
        agent: false,
      },
      (res) => {
        const chunks: Buffer[] = [];
        res.on('data', (chunk: Buffer | string) => {
          chunks.push(typeof chunk === 'string' ? Buffer.from(chunk) : chunk);
        });
        res.on('end', () => {
          cleanupAbort();
          const buffer = Buffer.concat(chunks);
          const status = res.statusCode ?? 500;
          const responseHeaders = new Headers();
          for (const [key, value] of Object.entries(res.headers)) {
            if (Array.isArray(value)) {
              for (const item of value) responseHeaders.append(key, item);
            } else if (value !== undefined) {
              responseHeaders.set(key, value);
            }
          }
          resolve(
            new Response(status === 204 || status === 304 ? null : buffer, {
              status,
              statusText: res.statusMessage ?? '',
              headers: responseHeaders,
            })
          );
        });
        res.on('error', (error) => {
          cleanupAbort();
          reject(error);
        });
      }
    );

    const onAbort = () => {
      const reason =
        signal?.reason instanceof Error ? signal.reason : new Error('The operation was aborted.');
      req.destroy(reason);
    };
    const cleanupAbort = () => {
      signal?.removeEventListener('abort', onAbort);
    };

    if (signal) {
      signal.addEventListener('abort', onAbort, { once: true });
    }

    req.on('error', (error) => {
      cleanupAbort();
      reject(error);
    });

    if (body !== undefined) {
      req.write(body);
    }
    req.end();
  });
}
