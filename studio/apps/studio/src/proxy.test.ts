import type { Session } from 'electron';
import http from 'node:http';
import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  buildProxyBypassRules,
  configureProxy,
  ensureLoopbackNoProxy,
  fetchLoopback,
  LOOPBACK_NO_PROXY_HOSTS,
  normalizeLoopbackUrl,
  sanitizeNoProxyEntry,
} from './proxy';

function createMockSession() {
  const setProxy = vi.fn<Session['setProxy']>().mockResolvedValue(undefined);
  return {
    session: { setProxy } as Pick<Session, 'setProxy'>,
    setProxy,
  };
}

afterEach(() => {
  vi.unstubAllEnvs();
});

describe('proxy configuration', () => {
  it('applies proxy rules with mandatory loopback bypass to both Electron sessions', async () => {
    const defaultSession = createMockSession();
    const rendererSession = createMockSession();
    const env: Record<string, string | undefined> = {
      HTTPS_PROXY: 'https://proxy.example:8443',
      NO_PROXY: 'intranet.corp,localhost',
    };

    await configureProxy(defaultSession.session, rendererSession.session, env);

    expect(defaultSession.setProxy).toHaveBeenCalledOnce();
    expect(rendererSession.setProxy).toHaveBeenCalledOnce();
    const config = defaultSession.setProxy.mock.calls[0][0];
    expect(config.proxyRules).toBe('https://proxy.example:8443');
    for (const host of ['intranet.corp', 'localhost', '127.0.0.1', '[::1]', '::1', '<local>']) {
      expect(config.proxyBypassRules).toContain(host);
    }
    expect(rendererSession.setProxy.mock.calls[0][0]).toBe(config);
    expect(env.NO_PROXY).toContain('127.0.0.1');
    expect(env.no_proxy).toContain('::1');
    expect(env.NO_PROXY).not.toContain('[::1]');
    expect(env.NO_PROXY).not.toContain('<local>');
  });

  it('sanitizes Windows/Clash NO_PROXY entries for POSIX/httpx while preserving Chromium bypass rules', () => {
    expect(LOOPBACK_NO_PROXY_HOSTS).toEqual(['127.0.0.1', 'localhost', '::1']);
    const env: Record<string, string | undefined> = {
      NO_PROXY: 'localhost;127.*;192.168.*;10.*;[::1];[fe80::1];<local>;*.example.com;intranet.corp',
      no_proxy: '<LOCAL>;[::1]:8080;.internal.local;192.168.1.0/24',
    };

    const bypass = buildProxyBypassRules(env);
    expect(bypass).toContain('<local>');
    expect(bypass).toContain('[::1]');

    const sanitized = ensureLoopbackNoProxy(env);
    const tokens = sanitized.split(',');
    expect(tokens).toEqual([
      'localhost',
      '::1',
      'fe80::1',
      '.example.com',
      'intranet.corp',
      '.internal.local',
      '192.168.1.0/24',
      '127.0.0.1',
    ]);
    expect(env.NO_PROXY).toBe(sanitized);
    expect(env.no_proxy).toBe(sanitized);
    expect(sanitized).not.toContain('[::1]');
    expect(sanitized).not.toContain('<local>');
    expect(sanitized).not.toContain('127.*');
    expect(sanitized).not.toContain('192.168.*');
    expect(sanitized).not.toContain(';');

    expect(sanitizeNoProxyEntry('[::1]')).toBe('::1');
    expect(sanitizeNoProxyEntry('[fe80::1]')).toBe('fe80::1');
    expect(sanitizeNoProxyEntry('[::1]:8080')).toBeNull();
    expect(sanitizeNoProxyEntry('<local>')).toBeNull();
    expect(sanitizeNoProxyEntry('127.*')).toBeNull();
    expect(sanitizeNoProxyEntry('*.example.com')).toBe('.example.com');
    expect(sanitizeNoProxyEntry('.example.com')).toBe('.example.com');
    expect(sanitizeNoProxyEntry('localhost:18788')).toBe('localhost:18788');
    expect(sanitizeNoProxyEntry('*')).toBe('*');
  });

  it('supports HTTP_PROXY and ALL_PROXY while always bypassing loopback', async () => {
    const defaultSession = createMockSession();
    const rendererSession = createMockSession();

    await configureProxy(defaultSession.session, rendererSession.session, {
      ALL_PROXY: 'socks5://127.0.0.1:7890',
    });

    expect(defaultSession.setProxy).toHaveBeenCalledWith({
      proxyRules: 'socks5://127.0.0.1:7890',
      proxyBypassRules: '<local>;127.0.0.1;localhost;[::1];::1',
    });
    expect(rendererSession.setProxy).toHaveBeenCalledWith({
      proxyRules: 'socks5://127.0.0.1:7890',
      proxyBypassRules: '<local>;127.0.0.1;localhost;[::1];::1',
    });
  });

  it('enforces loopback bypass rules on system proxy even when no env proxy is set', async () => {
    const defaultSession = createMockSession();
    const rendererSession = createMockSession();

    await configureProxy(defaultSession.session, rendererSession.session, {});

    expect(defaultSession.setProxy).toHaveBeenCalledWith({
      mode: 'system',
      proxyBypassRules: '<local>;127.0.0.1;localhost;[::1];::1',
    });
    expect(rendererSession.setProxy).toHaveBeenCalledWith({
      mode: 'system',
      proxyBypassRules: '<local>;127.0.0.1;localhost;[::1];::1',
    });
  });

  it('normalizes localhost and IPv6 loopback URLs to explicit IPv4 127.0.0.1', () => {
    expect(normalizeLoopbackUrl('http://localhost:18788/v1/jobs')).toBe(
      'http://127.0.0.1:18788/v1/jobs'
    );
    expect(normalizeLoopbackUrl('http://[::1]:18788/v1/jobs')).toBe(
      'http://127.0.0.1:18788/v1/jobs'
    );
    expect(normalizeLoopbackUrl('http://fixture.invalid/v1/jobs')).toBe(
      'http://fixture.invalid/v1/jobs'
    );
  });

  it('connects directly to 127.0.0.1 via fetchLoopback even when blackhole VPN proxies are set', async () => {
    vi.stubEnv('HTTP_PROXY', 'http://127.0.0.1:1');
    vi.stubEnv('HTTPS_PROXY', 'http://127.0.0.1:1');
    vi.stubEnv('ALL_PROXY', 'http://127.0.0.1:1');
    vi.stubEnv('NO_PROXY', '');

    const server = http.createServer((req, res) => {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ ok: true, path: req.url }));
    });
    await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve));
    const { port } = server.address() as { port: number };
    try {
      const response = await fetchLoopback(`http://localhost:${port}/v1/jobs`);
      expect(response.ok).toBe(true);
      expect(await response.json()).toEqual({ ok: true, path: '/v1/jobs' });
      expect(ensureLoopbackNoProxy(process.env)).toContain('127.0.0.1');
    } finally {
      await new Promise<void>((resolve) => server.close(() => resolve()));
    }
  });
});
