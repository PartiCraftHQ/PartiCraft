import { EventEmitter } from 'node:events';
import { mkdtempDisposableSync, readFileSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  DEFAULT_GITHUB_REPO,
  GithubUpdateService,
  resolveReleaseMirrorBase,
  resolveRepoSlug,
} from '../githubUpdateService';
import { registerUpdateIpc } from '../ipc/updates';

const mock = vi.hoisted(() => ({
  userData: '',
  power: null as unknown as EventEmitter,
  request: vi.fn<typeof fetch>(),
  spawn: vi.fn(),
  useElectronNet: true,
  send: vi.fn(),
  destroyedSend: vi.fn(),
  open: vi.fn(),
  handlers: new Map<string, (...args: unknown[]) => unknown>(),
}));
vi.mock('../configuration', () => ({ version: ' V1.9.19 ' }));
vi.mock('../../tianix/bootstrap', () => ({ unifiedSolverLauncher: 'mpm-solver.exe' }));
vi.mock('node:child_process', () => ({ default: { spawn: mock.spawn }, spawn: mock.spawn }));
vi.mock('electron', () => ({
  app: { getPath: () => mock.userData },
  get powerMonitor() {
    return mock.power;
  },
  get net() {
    return mock.useElectronNet ? { fetch: mock.request } : undefined;
  },
  BrowserWindow: {
    getAllWindows: () => [
      { isDestroyed: () => false, webContents: { isDestroyed: () => false, send: mock.send } },
      { isDestroyed: () => true, webContents: { send: mock.destroyedSend } },
      {
        isDestroyed: () => false,
        webContents: { isDestroyed: () => true, send: mock.destroyedSend },
      },
    ],
  },
  shell: { openExternal: mock.open },
  ipcMain: {
    handle: (channel: string, fn: (...args: unknown[]) => unknown) =>
      mock.handlers.set(channel, fn),
  },
}));

const period = 4 * 60 * 60 * 1000;
const installerName = 'PartiCraft-UnifiedMPM-v1.9.21-Setup.exe';
const installerSha = 'a'.repeat(64);
const installerSize = 104_857_600;
const url = 'https://github.com/PartiCraftHQ/PartiCraft/releases/tag/v1.9.21';
const installer = `https://github.com/PartiCraftHQ/PartiCraft/releases/download/v1.9.21/${installerName}`;
const mirrorBase = 'https://dl.particraft.net/releases/';
const mirrorLatestUrl = `${mirrorBase}latest.json`;
const mirrorInfoUrl = `${mirrorBase}v1.9.21/release-info.json`;
const mirrorNotesUrl = `${mirrorBase}v1.9.21/release-notes.md`;
const mirrorInstallerUrl = `${mirrorBase}v1.9.21/${installerName}`;

const payload = {
  tag_name: 'v1.9.21',
  html_url: url,
  published_at: '2026-12-20T09:00:00Z',
  body: '- **CAD.** Faster imports',
  assets: [
    { name: 'Other.exe', browser_download_url: url + '/other.exe' },
    { name: 'PartiCraft-Setup.exe', state: 'starter', browser_download_url: url + '/bad.exe' },
    { name: 'PartiCraft-Setup.exe', draft: true, browser_download_url: url + '/draft.exe' },
    {
      name: installerName,
      state: 'uploaded',
      size: installerSize,
      digest: `sha256:${installerSha}`,
      browser_download_url: installer,
    },
  ],
};

// Matches the exact manifest published by PartiCraftHQ/PartiCraft/.github/workflows/mirror-oss.yml
// (absolute asset url, no path/notesPath/draft/prerelease fields).
const mirrorPayload = {
  schemaVersion: 1,
  repo: DEFAULT_GITHUB_REPO,
  tag: 'v1.9.21',
  version: '1.9.21',
  body: '- **CAD.** Faster imports',
  publishedAt: '2026-12-20T09:00:00Z',
  assets: [
    {
      name: installerName,
      size: installerSize,
      sha256: installerSha,
      url: mirrorInstallerUrl,
    },
  ],
};

function withResponseUrl(response: Response, finalUrl: string): Response {
  Object.defineProperty(response, 'url', { value: finalUrl });
  return response;
}

const ok = () => Response.json(payload, { headers: { ETag: 'W/"release"' } });
const mirrorOk = (body: unknown = mirrorPayload, etag = 'W/"mirror-release"') =>
  Response.json(body, {
    headers: {
      ETag: etag,
      'Cache-Control': 'no-cache',
      'Content-Type': 'application/json',
    },
  });
const mirrorHeadOk = (size = installerSize, sha = installerSha) =>
  withResponseUrl(
    new Response(null, {
      status: 200,
      headers: {
        'Content-Length': String(size),
        'Content-Type': 'application/octet-stream',
        'Cache-Control': 'max-age=3600',
        'x-oss-meta-sha256': sha,
      },
    }),
    mirrorInstallerUrl
  );

let dir: ReturnType<typeof mkdtempDisposableSync>;
let service: GithubUpdateService;
let settings: string;

function enableMirror() {
  vi.stubEnv('PARTICRAFT_RELEASE_MIRROR_BASE', mirrorBase);
  service = new GithubUpdateService();
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.stubEnv('PARTICRAFT_GITHUB_REPO', undefined);
  vi.stubEnv('PARTICRAFT_GITHUB_API_BASE', undefined);
  vi.stubEnv('PARTICRAFT_RELEASE_MIRROR_BASE', undefined);
  dir = mkdtempDisposableSync(path.join(tmpdir(), 'particraft-updates-'));
  mock.userData = dir.path;
  mock.power = new EventEmitter();
  mock.spawn.mockImplementation(() => Object.assign(new EventEmitter(), { unref: vi.fn() }));
  mock.handlers.clear();
  mock.request.mockReset().mockImplementation(async () => ok());
  settings = path.join(dir.path, 'settings.json');
  writeFileSync(settings, '{"language":"ja"}');
  service = new GithubUpdateService();
});

afterEach(() => {
  service.stop();
  vi.clearAllMocks();
  vi.useRealTimers();
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
  mock.useElectronNet = true;
  dir.remove();
});

describe('release checks', () => {
  it.each([404, 503])('only contacts GitHub by default on HTTP %i', async (status) => {
    mock.request.mockResolvedValueOnce(new Response(null, { status }));
    const state = await service.check({ manual: true });
    expect(state.manualCheckError).toBe('failed');
    expect(mock.request.mock.calls.map(([target]) => target)).toEqual([
      'https://api.github.com/repos/PartiCraftHQ/PartiCraft/releases/latest',
    ]);
  });

  it('uses the platform fetch fallback and ignores corrupt cache data', async () => {
    mock.useElectronNet = false;
    const fallback = vi.fn(async () => ok());
    vi.stubGlobal('fetch', fallback);
    writeFileSync(path.join(dir.path, 'github-release-cache.json'), '{');
    expect(await service.check()).toMatchObject({ updateAvailable: true });
    expect(fallback).toHaveBeenCalledTimes(1);
    expect(mock.request).not.toHaveBeenCalled();
  });

  it('checks after 5s and every 4h, sends only to live windows and selects the installer', async () => {
    service.start();
    service.start();
    await vi.dynamicImportSettled();
    expect(mock.spawn).toHaveBeenCalledWith('mpm-solver.exe', ['--sync-policy'], {
      stdio: 'ignore',
      windowsHide: true,
    });
    const child = mock.spawn.mock.results[0].value;
    expect(child.unref).toHaveBeenCalledOnce();
    child.emit('error', new Error('solver unavailable'));
    await vi.advanceTimersByTimeAsync(4999);
    expect(mock.request).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1);
    expect(mock.request).toHaveBeenCalledWith(
      'https://api.github.com/repos/PartiCraftHQ/PartiCraft/releases/latest',
      expect.objectContaining({
        signal: expect.anything(),
        headers: {
          Accept: 'application/vnd.github+json',
          'X-GitHub-Api-Version': '2022-11-28',
          'User-Agent': 'PartiCraft-Studio/1.9.19',
        },
      })
    );
    expect(service.getState()).toMatchObject({
      checking: false,
      updateAvailable: true,
      manualCheckError: null,
      release: {
        source: 'github',
        url,
        version: '1.9.21',
        downloadUrl: installer,
        assetName: installerName,
        assetSize: installerSize,
        assetSha256: installerSha,
        notes: { items: [{ lead: 'CAD.', detail: 'Faster imports' }] },
      },
    });
    expect(mock.send).toHaveBeenLastCalledWith('updates:state-changed', service.getState());
    expect(mock.destroyedSend).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(period);
    expect(mock.request).toHaveBeenCalledTimes(2);
    expect(mock.spawn).toHaveBeenCalledOnce();
    service.stop();
    expect(mock.power.listenerCount('resume')).toBe(0);
    await vi.advanceTimersByTimeAsync(period);
    expect(mock.request).toHaveBeenCalledTimes(2);
  });

  it('persists the switch, permits manual checks when disabled and checks once on late resume', async () => {
    writeFileSync(settings, '{"autoCheckUpdates":false,"language":"ja"}');
    service.start();
    await vi.dynamicImportSettled();
    expect(mock.spawn).toHaveBeenCalledOnce();
    await vi.advanceTimersByTimeAsync(period + 5000);
    mock.power.emit('resume');
    expect(mock.request).not.toHaveBeenCalled();
    await service.check({ manual: true });
    service.setAutoCheck(true);
    expect(JSON.parse(readFileSync(settings, 'utf8'))).toMatchObject({
      autoCheckUpdates: true,
      language: 'ja',
    });
    await vi.advanceTimersByTimeAsync(5000);
    mock.power.emit('resume');
    expect(mock.request).toHaveBeenCalledTimes(2);
    vi.setSystemTime(Date.now() + period + 1);
    mock.power.emit('resume');
    mock.power.emit('resume');
    await vi.advanceTimersByTimeAsync(0);
    expect(mock.request).toHaveBeenCalledTimes(3);
    service.setAutoCheck(false);
    await vi.advanceTimersByTimeAsync(period);
    mock.power.emit('resume');
    expect(mock.request).toHaveBeenCalledTimes(3);
    expect(new GithubUpdateService().getState().autoCheckUpdates).toBe(false);
  });

  it('revalidates cached ETags across launches and never reuses them for another repository', async () => {
    const initial = await service.check();
    await vi.advanceTimersByTimeAsync(1234);
    mock.request.mockResolvedValueOnce(new Response(null, { status: 304 }));
    const restarted = await new GithubUpdateService().check();
    expect(mock.request.mock.calls[1][1]?.headers).toHaveProperty('If-None-Match', 'W/"release"');
    expect(restarted.release).toEqual(initial.release);
    expect(restarted.checkedAt).toBe(initial.checkedAt! + 1234);
    vi.stubEnv('PARTICRAFT_GITHUB_REPO', 'another/repo');
    mock.request.mockResolvedValueOnce(new Response(null, { status: 304 }));
    const changed = await new GithubUpdateService().check({ manual: true });
    expect(mock.request.mock.calls[2][1]?.headers).not.toHaveProperty('If-None-Match');
    expect(mock.request).toHaveBeenCalledTimes(3);
    expect(changed).toMatchObject({ updateAvailable: false, manualCheckError: 'failed' });
  });

  it.each([
    { draft: true },
    { prerelease: true },
    { tag_name: null },
    { tag_name: 'v2.1.x' },
    { tag_name: 'v1.9.19' },
    { tag_name: 'v1.9.18' },
    { html_url: 'https://github.com.invalid/release' },
    { html_url: 'https://github.com/EvilOrg/PartiCraft/releases/tag/v1.9.21' },
    { html_url: 'https://github.com/PartiCraftHQ/PartiCraft/releases/tag/v1.9.20' },
    { html_url: 'https://github.com/PartiCraftHQ/PartiCraft/releases/tag/v1.9.21?next=evil' },
  ])('does not announce %j from GitHub and does not bypass to mirror', async (patch) => {
    enableMirror();
    mock.request.mockResolvedValueOnce(Response.json({ ...payload, ...patch }));
    expect(await service.check()).toMatchObject({ updateAvailable: false, manualCheckError: null });
    expect(mock.request).toHaveBeenCalledTimes(1);
  });

  it('rejects GitHub asset download URLs from a different repo, tag or filename', async () => {
    mock.request.mockResolvedValueOnce(
      Response.json({
        ...payload,
        assets: [
          {
            name: installerName,
            state: 'uploaded',
            browser_download_url: `https://github.com/EvilOrg/PartiCraft/releases/download/v1.9.21/${installerName}`,
          },
          {
            name: installerName,
            state: 'uploaded',
            browser_download_url: `https://github.com/PartiCraftHQ/PartiCraft/releases/download/v1.9.20/${installerName}`,
          },
          {
            name: installerName,
            state: 'uploaded',
            browser_download_url:
              'https://github.com/PartiCraftHQ/PartiCraft/releases/download/v1.9.21/Other.exe',
          },
        ],
      })
    );
    const state = await service.check();
    expect(state.updateAvailable).toBe(true);
    expect(state.release?.downloadUrl).toBeUndefined();
    expect(state.release?.assetName).toBeUndefined();
  });

  it.each([403, 404, 429, 500, 0])(
    'is quiet in the background and reports only manual failures when both sources fail (%i)',
    async (status) => {
      enableMirror();
      mock.request.mockImplementation(async () => {
        if (!status) throw new Error('Offline');
        return new Response(null, { status });
      });
      expect(await service.check()).toMatchObject({
        manualCheckError: null,
        checking: false,
        checkedAt: null,
      });
      expect(await service.check({ manual: true })).toMatchObject({
        manualCheckError: 'failed',
        checking: false,
      });
      mock.request.mockResolvedValueOnce(ok());
      expect((await service.check()).manualCheckError).toBeNull();
    }
  );

  it('shares one pending check across dual sources and preserves the manual failure signal', async () => {
    enableMirror();
    mock.request.mockRejectedValue(new DOMException('Deadline', 'TimeoutError'));
    const background = service.check();
    const manual = service.check({ manual: true });
    expect(await manual).toMatchObject({ manualCheckError: 'failed' });
    expect(background).toBe(manual);
    expect(mock.request).toHaveBeenCalledTimes(2);
    expect(mock.request.mock.calls[0][0]).toBe(
      'https://api.github.com/repos/PartiCraftHQ/PartiCraft/releases/latest'
    );
    expect(mock.request.mock.calls[1][0]).toBe(mirrorLatestUrl);
  });

  it('does not turn a failed dual-source recheck into a fresh up-to-date result', async () => {
    enableMirror();
    mock.request.mockResolvedValueOnce(
      Response.json({
        ...payload,
        tag_name: 'v1.9.19',
        html_url: 'https://github.com/PartiCraftHQ/PartiCraft/releases/tag/v1.9.19',
      })
    );
    expect((await service.check()).checkedAt).not.toBeNull();
    mock.request.mockRejectedValueOnce(new Error('GitHub offline'));
    mock.request.mockRejectedValueOnce(new Error('Mirror offline'));
    expect(await service.check()).toMatchObject({ checkedAt: null, manualCheckError: null });
  });

  it('resolves settings in priority order and supports custom enterprise GitHub API and asset hosts', async () => {
    const config = { repository: { url: 'git+https://github.com/owner/project.git' } };
    expect(resolveRepoSlug(config)).toBe('owner/project');
    expect(resolveRepoSlug({ repository: 'git@github.com:a/b.git' })).toBe('a/b');
    expect(resolveRepoSlug({ repository: 'bad/value/!' })).toBe(DEFAULT_GITHUB_REPO);
    vi.stubEnv('PARTICRAFT_GITHUB_REPO', '../evil');
    expect(resolveRepoSlug({ ...config, particraft: { githubRepo: 'custom/app' } })).toBe(
      'custom/app'
    );
    expect(resolveReleaseMirrorBase()).toBe('');
    const mirrorConfig = { particraft: { releaseMirrorBase: mirrorBase } };
    expect(resolveReleaseMirrorBase(mirrorConfig)).toBe(mirrorBase);
    vi.stubEnv('PARTICRAFT_RELEASE_MIRROR_BASE', 'http://insecure.test/releases');
    expect(resolveReleaseMirrorBase({})).toBe('');
    vi.stubEnv('PARTICRAFT_RELEASE_MIRROR_BASE', 'https://user:pass@dl.particraft.net/releases');
    expect(resolveReleaseMirrorBase({})).toBe('');
    vi.stubEnv('PARTICRAFT_RELEASE_MIRROR_BASE', 'https://mirror.example.test/releases%2fsub');
    expect(resolveReleaseMirrorBase({})).toBe('');
    vi.stubEnv('PARTICRAFT_RELEASE_MIRROR_BASE', 'https://mirror.example.test/releases');
    expect(resolveReleaseMirrorBase(mirrorConfig)).toBe('https://mirror.example.test/releases/');
    vi.stubEnv('PARTICRAFT_RELEASE_MIRROR_BASE', undefined);

    vi.stubEnv('PARTICRAFT_GITHUB_REPO', 'desktop/app');
    vi.stubEnv('PARTICRAFT_GITHUB_API_BASE', 'https://code.test/api/v3/');
    service = new GithubUpdateService();
    registerUpdateIpc(service);
    const call = (key: string, arg?: unknown) => mock.handlers.get('updates:' + key)!(null, arg);
    const customPage = 'https://code.test/desktop/app/releases/tag/v1.9.21';
    const customAsset = `https://code.test/desktop/app/releases/download/v1.9.21/${installerName}`;
    mock.request.mockImplementation(async (target, init) => {
      const href = String(target);
      if (href === 'https://code.test/api/v3/repos/desktop/app/releases/latest') {
        return withResponseUrl(
          Response.json({
            ...payload,
            html_url: customPage,
            assets: [
              {
                name: installerName,
                state: 'uploaded',
                size: installerSize,
                digest: `sha256:${installerSha}`,
                browser_download_url: customAsset,
              },
            ],
          }),
          href
        );
      }
      if (href === customAsset && init?.method === 'HEAD') {
        return withResponseUrl(
          new Response(null, { status: 200, headers: { 'Content-Length': String(installerSize) } }),
          `https://objects.code.test/signed/${installerName}`
        );
      }
      return new Response(null, { status: 404 });
    });
    const checked = await service.check();
    expect(checked.release?.url).toBe(customPage);
    expect(checked.release?.downloadUrl).toBe(customAsset);
    expect(await call('open-release', customAsset)).toBe(true);
    expect(mock.open).toHaveBeenCalledWith(customAsset);
  });

  it('restricts IPC strictly to the current primary links and blocks direct fallback URLs', async () => {
    enableMirror();
    registerUpdateIpc(service);
    const call = (key: string, arg?: unknown) => mock.handlers.get('updates:' + key)!(null, arg);
    expect(call('get-state')).toEqual(service.getState());
    expect(call('set-auto-check', false)).toMatchObject({ autoCheckUpdates: false });
    expect(() => call('set-auto-check', 'false')).toThrow(TypeError);
    expect(await call('check')).toMatchObject({ updateAvailable: true });
    for (const bad of [
      'javascript:alert(1)',
      'http://github.com/a',
      'http://dl.particraft.net/releases/v1.9.21/PartiCraft-UnifiedMPM-v1.9.21-Setup.exe',
      'https://github.com.evil.test/',
      'https://github.com@evil.test/',
      'https://github.com:444/a',
      'https://github.com/another/repo',
      'https://dl.particraft.net/other/Setup.exe',
      'https://dl.particraft.net/releases/../other/Setup.exe',
      'https://dl.particraft.net/releases/v1.9.21%2fPartiCraft-UnifiedMPM-v1.9.21-Setup.exe',
      'https://dl.particraft.net/releases/v1.9.21/sub/PartiCraft-UnifiedMPM-v1.9.21-Setup.exe',
      'https://dl.particraft.net.evil.test/releases/v1.9.21/Setup.exe',
      'https://dl.particraft.net@evil.test/releases/v1.9.21/Setup.exe',
      // Direct fallback mirror URLs must be rejected by IPC so callers cannot bypass verification.
      mirrorInstallerUrl,
      mirrorNotesUrl,
      undefined,
    ]) {
      expect(await call('open-release', bad)).toBe(false);
    }
    expect(mock.open).not.toHaveBeenCalled();
    expect(await call('open-release', url)).toBe(true);
    expect(mock.open).toHaveBeenCalledWith(url);
  });

  it('passes only snapshots through the real preload bridge and releases event listeners', async () => {
    registerUpdateIpc(service);
    const exposed: Record<string, unknown> = {};
    const renderer = new EventEmitter();
    mock.send.mockImplementation((channel, snapshot) =>
      renderer.emit(channel, { sender: 'main' }, snapshot)
    );
    vi.doMock('electron', () => ({
      default: {},
      contextBridge: {
        exposeInMainWorld: (name: string, api: unknown) => {
          exposed[name] = api;
        },
      },
      ipcRenderer: Object.assign(renderer, {
        invoke: async (channel: string, ...args: unknown[]) =>
          mock.handlers.get(channel)!(null, ...args),
      }),
    }));
    try {
      await import('../../preload');
      const bridge = exposed.electron as typeof globalThis.window.electron;
      const listener = vi.fn();
      const stop = bridge.updates.subscribe(listener);
      expect(await bridge.updates.getState()).toEqual(service.getState());
      const result = await bridge.updates.check();
      expect(listener).toHaveBeenLastCalledWith(result);
      expect(await bridge.updates.openRelease(url)).toBe(true);
      expect((await bridge.updates.setAutoCheck(false)).autoCheckUpdates).toBe(false);
      stop();
      expect(renderer.listenerCount('updates:state-changed')).toBe(0);
      await bridge.setSetting('autoCheckUpdates', true);
      expect(service.getState().autoCheckUpdates).toBe(true);
    } finally {
      vi.doUnmock('electron');
      mock.send.mockReset();
    }
  });
});

describe('dual-source Hong Kong mirror fallback and security hardening', () => {
  beforeEach(enableMirror);

  it.each(['offline', 403, 404, 429, 500])(
    'falls back to Hong Kong mirror using real mirror-oss.yml absolute-url manifest when GitHub fails (%s)',
    async (failure) => {
      registerUpdateIpc(service);
      const call = (key: string, arg?: unknown) => mock.handlers.get('updates:' + key)!(null, arg);
      mock.request.mockImplementation(async (target, init) => {
        const href = String(target);
        if (href.startsWith('https://api.github.com') || href.startsWith('https://github.com')) {
          if (failure === 'offline') throw new Error('ECONNRESET');
          return new Response(null, { status: failure as number });
        }
        if (href === mirrorLatestUrl) return withResponseUrl(mirrorOk(), mirrorLatestUrl);
        if (href === mirrorInstallerUrl && init?.method === 'HEAD') return mirrorHeadOk();
        if (href === mirrorNotesUrl && init?.method === 'HEAD') {
          return withResponseUrl(
            new Response(null, {
              status: 200,
              headers: { 'Content-Type': 'text/plain; charset=utf-8', 'Cache-Control': 'max-age=3600' },
            }),
            mirrorNotesUrl
          );
        }
        return new Response(null, { status: 404 });
      });

      const state = await service.check({ manual: true });
      expect(state).toMatchObject({
        updateAvailable: true,
        manualCheckError: null,
        release: {
          source: 'mirror',
          version: '1.9.21',
          url: mirrorNotesUrl,
          downloadUrl: mirrorInstallerUrl,
          assetName: installerName,
          assetSize: installerSize,
          assetSha256: installerSha,
          notes: { items: [{ lead: 'CAD.', detail: 'Faster imports' }] },
        },
      });
      expect(state.checkedAt).not.toBeNull();

      // Direct GitHub fallback URLs must be rejected by IPC when primary source is mirror.
      expect(await call('open-release', installer)).toBe(false);
      expect(await call('open-release', url)).toBe(false);
      expect(mock.open).not.toHaveBeenCalled();

      expect(await call('open-release', mirrorInstallerUrl)).toBe(true);
      expect(mock.open).toHaveBeenLastCalledWith(mirrorInstallerUrl);
      expect(await call('open-release', mirrorNotesUrl)).toBe(true);
      expect(mock.open).toHaveBeenLastCalledWith(mirrorNotesUrl);
    }
  );

  it('fetches separate mirror release-notes.md when latest.json omits body and caches ETag for 304', async () => {
    const minimalLatest = {
      schemaVersion: 1,
      repo: DEFAULT_GITHUB_REPO,
      tag: 'v1.9.21',
      version: '1.9.21',
      publishedAt: '2026-12-20T09:00:00Z',
      assets: [
        {
          name: installerName,
          size: installerSize,
          sha256: installerSha,
          url: mirrorInstallerUrl,
        },
      ],
    };
    mock.request.mockImplementation(async (target) => {
      const href = String(target);
      if (href.startsWith('https://api.github.com')) throw new Error('GitHub blocked');
      if (href === mirrorLatestUrl) {
        return withResponseUrl(mirrorOk(minimalLatest, 'W/"mirror-v1"'), mirrorLatestUrl);
      }
      if (href === mirrorNotesUrl) {
        return withResponseUrl(
          new Response('## Highlights\n- **Mirror.** Offline notes loaded\n', {
            status: 200,
            headers: { 'Content-Type': 'text/plain; charset=utf-8' },
          }),
          mirrorNotesUrl
        );
      }
      return new Response(null, { status: 404 });
    });

    const first = await service.check();
    expect(first.release).toMatchObject({
      source: 'mirror',
      url: mirrorNotesUrl,
      downloadUrl: mirrorInstallerUrl,
      notes: { items: [{ lead: 'Mirror.', detail: 'Offline notes loaded' }] },
    });

    mock.request.mockImplementation(async (target, init) => {
      const href = String(target);
      if (href.startsWith('https://api.github.com')) throw new Error('GitHub blocked');
      if (href === mirrorLatestUrl) {
        expect(init?.headers).toHaveProperty('If-None-Match', 'W/"mirror-v1"');
        return withResponseUrl(new Response(null, { status: 304 }), mirrorLatestUrl);
      }
      throw new Error(`Unexpected fetch: ${href}`);
    });
    const second = await new GithubUpdateService().check();
    expect(second.release).toEqual(first.release);
  });

  it('accepts GitHub download HEAD redirects to trusted GitHub asset domains', async () => {
    registerUpdateIpc(service);
    const call = (key: string, arg?: unknown) => mock.handlers.get('updates:' + key)!(null, arg);

    mock.request.mockResolvedValueOnce(ok());
    await service.check();

    for (const cdnHost of [
      'https://objects.githubusercontent.com/github-production-release-asset-2e65be/123?X-Amz-Signature=ok',
      'https://release-assets.githubusercontent.com/github-production-release-asset/456',
      'https://github-releases.githubusercontent.com/789',
    ]) {
      mock.open.mockClear();
      mock.request.mockImplementationOnce(async (target, init) => {
        expect(String(target)).toBe(installer);
        expect(init?.method).toBe('HEAD');
        return withResponseUrl(
          new Response(null, { status: 200, headers: { 'Content-Length': String(installerSize) } }),
          cdnHost
        );
      });
      expect(await call('open-release', installer)).toBe(true);
      expect(mock.open).toHaveBeenCalledWith(installer);
    }
  });

  it('falls back to verified Hong Kong mirror installer when GitHub download is blocked or redirects to untrusted host', async () => {
    registerUpdateIpc(service);
    const call = (key: string, arg?: unknown) => mock.handlers.get('updates:' + key)!(null, arg);

    mock.request.mockResolvedValueOnce(ok());
    const state = await service.check();
    expect(state.release?.source).toBe('github');

    // Scenario A: GitHub download blocked (network error) -> verifies real mirror-oss.yml release-info.json + HEAD headers.
    mock.request.mockImplementation(async (target, init) => {
      const href = String(target);
      if (href === installer && init?.method === 'HEAD') {
        throw new Error('GitHub download blocked in China');
      }
      if (href === mirrorInfoUrl) return withResponseUrl(mirrorOk(), mirrorInfoUrl);
      if (href === mirrorInstallerUrl && init?.method === 'HEAD') return mirrorHeadOk();
      return new Response(null, { status: 404 });
    });

    expect(await call('open-release', installer)).toBe(true);
    expect(mock.open).toHaveBeenLastCalledWith(mirrorInstallerUrl);

    // Scenario B: GitHub download redirected to an untrusted external host -> switches to verified mirror.
    mock.open.mockClear();
    mock.request.mockImplementation(async (target, init) => {
      const href = String(target);
      if (href === installer && init?.method === 'HEAD') {
        return withResponseUrl(new Response(null, { status: 200 }), 'https://evil.test/fake.exe');
      }
      if (href === mirrorInfoUrl) return withResponseUrl(mirrorOk(), mirrorInfoUrl);
      if (href === mirrorInstallerUrl && init?.method === 'HEAD') return mirrorHeadOk();
      return new Response(null, { status: 404 });
    });

    expect(await call('open-release', installer)).toBe(true);
    expect(mock.open).toHaveBeenLastCalledWith(mirrorInstallerUrl);
  });

  it('refuses untrusted GitHub download redirect when mirror fallback is unavailable', async () => {
    registerUpdateIpc(service);
    const call = (key: string, arg?: unknown) => mock.handlers.get('updates:' + key)!(null, arg);

    mock.request.mockResolvedValueOnce(ok());
    await service.check();

    mock.request.mockImplementation(async (target, init) => {
      const href = String(target);
      if (href === installer && init?.method === 'HEAD') {
        return withResponseUrl(new Response(null, { status: 200 }), 'https://evil.test/fake.exe');
      }
      return new Response(null, { status: 404 });
    });

    expect(await call('open-release', installer)).toBe(false);
    expect(mock.open).not.toHaveBeenCalled();
  });

  it.each([
    ['manifest sha256 mismatch', mirrorOk({ ...mirrorPayload, assets: [{ ...mirrorPayload.assets[0], sha256: 'b'.repeat(64) }] }), mirrorHeadOk()],
    ['manifest size mismatch', mirrorOk({ ...mirrorPayload, assets: [{ ...mirrorPayload.assets[0], size: installerSize + 1 }] }), mirrorHeadOk()],
    ['HEAD Content-Length mismatch', mirrorOk(), mirrorHeadOk(installerSize + 5, installerSha)],
    ['HEAD x-oss-meta-sha256 mismatch', mirrorOk(), mirrorHeadOk(installerSize, 'c'.repeat(64))],
    ['HEAD malformed Content-Length', mirrorOk(), withResponseUrl(new Response(null, { status: 200, headers: { 'Content-Length': 'abc' } }), mirrorInstallerUrl)],
    ['HEAD malformed x-oss-meta-sha256', mirrorOk(), withResponseUrl(new Response(null, { status: 200, headers: { 'x-oss-meta-sha256': 'not-hex' } }), mirrorInstallerUrl)],
    ['HEAD untrusted mirror redirect', mirrorOk(), withResponseUrl(new Response(null, { status: 200 }), 'https://evil.test/releases/v1.9.21/Setup.exe')],
  ])(
    'refuses Hong Kong mirror download fallback on integrity mismatch (%s)',
    async (_label, infoResponse, headResponse) => {
      registerUpdateIpc(service);
      const call = (key: string, arg?: unknown) => mock.handlers.get('updates:' + key)!(null, arg);

      mock.request.mockResolvedValueOnce(ok());
      await service.check();

      mock.request.mockImplementation(async (target, init) => {
        const href = String(target);
        if (href === installer && init?.method === 'HEAD') {
          throw new Error('GitHub download blocked');
        }
        if (href === mirrorInfoUrl) return withResponseUrl(infoResponse, mirrorInfoUrl);
        if (href === mirrorInstallerUrl && init?.method === 'HEAD') return headResponse;
        return new Response(null, { status: 404 });
      });

      expect(await call('open-release', installer)).toBe(true);
      expect(mock.open).toHaveBeenCalledWith(installer);
    }
  );

  it('requires verified mirror metadata and HEAD before switching release notes to Hong Kong mirror', async () => {
    registerUpdateIpc(service);
    const call = (key: string, arg?: unknown) => mock.handlers.get('updates:' + key)!(null, arg);

    mock.request.mockResolvedValueOnce(ok());
    await service.check();

    // Without valid mirror metadata (404), must NOT switch release notes to mirror even if HEAD returns 200.
    mock.request.mockImplementation(async (target, init) => {
      const href = String(target);
      if (href === url && init?.method === 'HEAD') throw new Error('GitHub blocked');
      if (href === mirrorNotesUrl && init?.method === 'HEAD') {
        return withResponseUrl(new Response(null, { status: 200 }), mirrorNotesUrl);
      }
      return new Response(null, { status: 404 });
    });
    expect(await call('open-release', url)).toBe(true);
    expect(mock.open).toHaveBeenLastCalledWith(url);

    // With matching mirror release-info.json + mirror notes HEAD 200, switches cleanly to mirror notes.
    mock.open.mockClear();
    mock.request.mockImplementation(async (target, init) => {
      const href = String(target);
      if (href === url && init?.method === 'HEAD') throw new Error('GitHub blocked');
      if (href === mirrorInfoUrl) return withResponseUrl(mirrorOk(), mirrorInfoUrl);
      if (href === mirrorNotesUrl && init?.method === 'HEAD') {
        return withResponseUrl(new Response(null, { status: 200 }), mirrorNotesUrl);
      }
      return new Response(null, { status: 404 });
    });
    expect(await call('open-release', url)).toBe(true);
    expect(mock.open).toHaveBeenLastCalledWith(mirrorNotesUrl);
  });

  it('falls back from Hong Kong mirror download to GitHub when mirror download becomes unreachable or tampered', async () => {
    registerUpdateIpc(service);
    const call = (key: string, arg?: unknown) => mock.handlers.get('updates:' + key)!(null, arg);

    mock.request.mockImplementationOnce(async () => {
      throw new Error('GitHub API transient error');
    });
    mock.request.mockResolvedValueOnce(withResponseUrl(mirrorOk(), mirrorLatestUrl));
    const state = await service.check();
    expect(state.release?.source).toBe('mirror');

    mock.request.mockImplementation(async (target, init) => {
      const href = String(target);
      if (href === mirrorInstallerUrl && init?.method === 'HEAD') {
        return mirrorHeadOk(installerSize, 'f'.repeat(64));
      }
      if (href === installer && init?.method === 'HEAD') {
        return withResponseUrl(
          new Response(null, { status: 200, headers: { 'Content-Length': String(installerSize) } }),
          'https://objects.githubusercontent.com/signed/asset'
        );
      }
      return new Response(null, { status: 404 });
    });

    expect(await call('open-release', mirrorInstallerUrl)).toBe(true);
    expect(mock.open).toHaveBeenLastCalledWith(installer);

    // If mirror HEAD is tampered AND GitHub is unreachable, refuse to open the tampered mirror link.
    mock.open.mockClear();
    mock.request.mockImplementation(async (target, init) => {
      const href = String(target);
      if (href === mirrorInstallerUrl && init?.method === 'HEAD') {
        return mirrorHeadOk(installerSize + 99, installerSha);
      }
      if (href === installer && init?.method === 'HEAD') {
        throw new Error('GitHub offline');
      }
      return new Response(null, { status: 404 });
    });
    expect(await call('open-release', mirrorInstallerUrl)).toBe(false);
    expect(mock.open).not.toHaveBeenCalled();
  });

  it('rejects untrusted GitHub API redirects (different origin, different repo, or HTTP downgrade) and falls back to mirror', async () => {
    for (const badRedirect of [
      'https://evil.test/repos/PartiCraftHQ/PartiCraft/releases/latest',
      'https://api.github.com/repos/OtherOrg/FakeRepo/releases/latest',
      'http://api.github.com/repos/PartiCraftHQ/PartiCraft/releases/latest',
    ]) {
      mock.request.mockImplementation(async (target) => {
        const href = String(target);
        if (href.startsWith('https://api.github.com')) {
          return withResponseUrl(ok(), badRedirect);
        }
        if (href === mirrorLatestUrl) return withResponseUrl(mirrorOk(), mirrorLatestUrl);
        return new Response(null, { status: 404 });
      });

      const state = await new GithubUpdateService().check({ manual: true });
      expect(state).toMatchObject({
        updateAvailable: true,
        manualCheckError: null,
        release: {
          source: 'mirror',
          downloadUrl: mirrorInstallerUrl,
        },
      });
    }
  });

  it.each([
    ['draft mirror release', { draft: true }],
    ['prerelease mirror release', { prerelease: true }],
    ['unsupported schemaVersion', { schemaVersion: 2 }],
    ['version and tag mismatch', { version: '1.9.21', tag: 'v1.9.20' }],
    ['wrong repository', { repo: 'EvilOrg/PartiCraft' }],
    ['missing sha256', { assets: [{ name: installerName, size: installerSize, url: mirrorInstallerUrl }] }],
    ['malformed sha256', { assets: [{ name: installerName, size: installerSize, sha256: 'abc', url: mirrorInstallerUrl }] }],
    ['zero asset size', { assets: [{ name: installerName, size: 0, sha256: installerSha, url: mirrorInstallerUrl }] }],
    [
      'installer version mismatch in filename',
      {
        assets: [
          {
            name: 'PartiCraft-UnifiedMPM-v1.9.20-Setup.exe',
            size: installerSize,
            sha256: installerSha,
            url: `${mirrorBase}v1.9.21/PartiCraft-UnifiedMPM-v1.9.20-Setup.exe`,
          },
        ],
      },
    ],
    [
      'asset path traversal',
      {
        assets: [
          {
            name: installerName,
            path: `../v1.9.21/${installerName}`,
            size: installerSize,
            sha256: installerSha,
          },
        ],
      },
    ],
    [
      'asset encoded slash %2f',
      {
        assets: [
          {
            name: installerName,
            url: `${mirrorBase}v1.9.21%2f${installerName}`,
            size: installerSize,
            sha256: installerSha,
          },
        ],
      },
    ],
    [
      'asset double-encoded slash %252f',
      {
        assets: [
          {
            name: installerName,
            url: `${mirrorBase}v1.9.21%252f${installerName}`,
            size: installerSize,
            sha256: installerSha,
          },
        ],
      },
    ],
    [
      'asset nested subdirectory',
      {
        assets: [
          {
            name: installerName,
            url: `${mirrorBase}v1.9.21/sub/${installerName}`,
            size: installerSize,
            sha256: installerSha,
          },
        ],
      },
    ],
    [
      'asset double slash',
      {
        assets: [
          {
            name: installerName,
            url: `${mirrorBase}v1.9.21//${installerName}`,
            size: installerSize,
            sha256: installerSha,
          },
        ],
      },
    ],
    [
      'asset wrong version directory',
      {
        assets: [
          {
            name: installerName,
            url: `${mirrorBase}v1.9.20/${installerName}`,
            size: installerSize,
            sha256: installerSha,
          },
        ],
      },
    ],
    [
      'asset URL with query string',
      {
        assets: [
          {
            name: installerName,
            url: `${mirrorInstallerUrl}?sig=1`,
            size: installerSize,
            sha256: installerSha,
          },
        ],
      },
    ],
    [
      'cross-origin asset URL',
      {
        assets: [
          {
            name: installerName,
            url: `https://evil.test/releases/v1.9.21/${installerName}`,
            size: installerSize,
            sha256: installerSha,
          },
        ],
      },
    ],
    ['cross-origin notesUrl', { notesUrl: 'https://evil.test/releases/v1.9.21/release-notes.md' }],
    ['nested subdir notesUrl', { notesUrl: `${mirrorBase}v1.9.21/sub/release-notes.md` }],
    ['encoded slash notesPath', { notesPath: 'v1.9.21%2frelease-notes.md' }],
    ['non-exe asset only', { assets: [{ name: 'payload.msi', size: 100, sha256: installerSha }] }],
  ])('rejects invalid mirror metadata (%s)', async (_label, patch) => {
    mock.request.mockImplementation(async (target) => {
      if (String(target).startsWith('https://api.github.com')) throw new Error('GitHub offline');
      return withResponseUrl(mirrorOk({ ...mirrorPayload, ...patch }), mirrorLatestUrl);
    });

    expect(await service.check({ manual: true })).toMatchObject({
      updateAvailable: false,
      release: null,
      manualCheckError: 'failed',
    });
  });

  it('rejects insecure, cross-origin or wrong-path redirects on the mirror endpoint', async () => {
    for (const badRedirect of [
      'http://dl.particraft.net/releases/latest.json',
      'https://evil.test/releases/latest.json',
      'https://dl.particraft.net/other/latest.json',
      'https://dl.particraft.net/releases/v1.9.21/release-info.json',
    ]) {
      mock.request.mockImplementation(async (target) => {
        if (String(target).startsWith('https://api.github.com')) throw new Error('GitHub offline');
        return withResponseUrl(mirrorOk(), badRedirect);
      });

      expect(await service.check({ manual: true })).toMatchObject({
        updateAvailable: false,
        release: null,
        manualCheckError: 'failed',
      });
    }
  });
});
