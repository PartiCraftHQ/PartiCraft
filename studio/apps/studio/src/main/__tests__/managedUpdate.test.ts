import { createHash, generateKeyPairSync, sign } from 'node:crypto';
import { EventEmitter } from 'node:events';
import {
  existsSync,
  mkdirSync,
  mkdtempDisposableSync,
  readFileSync,
  readdirSync,
  writeFileSync,
} from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { Readable } from 'node:stream';
import { net } from 'electron';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { createBootReceipt } from '../bootReceipt';
import { GithubUpdateService } from '../githubUpdateService';
import { assetRequest, downloadComponent } from '../updateDownload';
import { findInstall, planUpdate, VerificationError } from '../updateManifest';

const mock = vi.hoisted(() => ({
  dir: '',
  spawn: vi.fn(),
  unref: vi.fn(),
  idle: vi.fn(),
  quit: vi.fn(),
  open: vi.fn(),
}));
vi.mock('node:child_process', () => ({ default: { spawn: mock.spawn }, spawn: mock.spawn }));
vi.mock('../configuration', () => ({ version: '1.0.0' }));
vi.mock('../settings', () => ({ getSettings: () => ({}) }));
vi.mock('../jobs', () => ({ jobHost: { idleForUpdate: mock.idle } }));
vi.mock('../lifecycle', () => ({ quitCoordinator: { request: mock.quit } }));
vi.mock('electron', () => ({
  app: { getPath: () => mock.dir },
  BrowserWindow: { getAllWindows: () => [] },
  shell: { openPath: mock.open },
  net: {
    fetch: async () =>
      Response.json({
        tag_name: 'v1.1.0',
        assets: [{ name: 'Setup.exe', browser_download_url: installerUrl }],
        html_url: 'https://github.com/PartiCraftHQ/PartiCraft/releases/tag/v1.1.0',
      }),
  },
}));

const installerUrl =
  'https://github.com/PartiCraftHQ/PartiCraft/releases/download/v1.1.0/Setup.exe';
const keys = generateKeyPairSync('ed25519');
const der = keys.publicKey.export({ format: 'der', type: 'spki' });
const active = {
  schema: 1,
  install_id: 'install',
  active_slot: 'A',
  rollback_slot: 'B',
  state: 'committed',
  version: '1.0.0',
  base_id: 'base',
  solver_abi_hash: 'abi',
  solver_build_id: 'build',
  open_tree_hash: 'old',
  public_key_ed25519_b64: der.subarray(-32).toString('base64'),
};
const component = (name: string) => ({
  name,
  size: 4,
  sha256: createHash('sha256').update('data').digest('hex'),
});
const manifest = {
  schema: 1,
  product: 'PartiCraft',
  channel: 'stable',
  platform: 'win32-x64',
  repo: 'PartiCraftHQ/PartiCraft',
  tag: 'v1.1.0',
  version: '1.1.0',
  min_base_version: '1.0.0',
  allowed_base_ids: ['base'],
  required_solver_abi_hash: 'abi',
  solver_build_id: 'build',
  open_tree_hash: 'new',
  components: {
    open: component('open.zip'),
    solver: component('solver.zip'),
    full: component('Setup.exe'),
  },
};
const raw = Buffer.from(JSON.stringify(manifest, null, 2) + '\n');
const signature = Buffer.from(sign(null, raw, keys.privateKey).toString('base64'));
const request = vi.fn<typeof fetch>();
let temp: ReturnType<typeof mkdtempDisposableSync>;
let service: GithubUpdateService;

beforeEach(() => {
  temp = mkdtempDisposableSync(path.join(tmpdir(), '更新 测试-'));
  mock.dir = temp.path;
  vi.stubEnv('PARTICRAFT_INSTALL_ROOT', temp.path);
  vi.stubEnv('LOCALAPPDATA', temp.path);
  vi.stubEnv('PARTICRAFT_GITHUB_REPO', undefined);
  vi.stubEnv('PARTICRAFT_GITHUB_API_BASE', undefined);
  vi.stubEnv('PARTICRAFT_RELEASE_MIRROR_BASE', undefined);
  writeFileSync(path.join(temp.path, 'active.json'), JSON.stringify(active));
  writeFileSync(path.join(temp.path, 'updater-helper.exe'), '');
  mock.idle.mockResolvedValue(true);
  mock.quit.mockImplementation(async (_intent, handoff) => {
    await handoff();
    return true;
  });
  mock.spawn.mockImplementation(() => {
    const child = Object.assign(new EventEmitter(), { unref: mock.unref });
    queueMicrotask(() => child.emit('spawn'));
    return child;
  });
  request.mockImplementation(async (input) => {
    const url = String(input);
    return new Response(
      url.endsWith('.sig') ? signature.toString() : url.endsWith('.json') ? raw.toString() : 'data'
    );
  });
  vi.stubGlobal('fetch', request);
  service = new GithubUpdateService();
});
afterEach(() => {
  Reflect.deleteProperty(net, 'request');
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
  vi.clearAllMocks();
  temp.remove();
});

it('discovers the root above an executable only with both installation files', () => {
  vi.stubEnv('PARTICRAFT_INSTALL_ROOT', undefined);
  expect(findInstall(path.join(temp.path, 'slots', 'A'))?.root).toBe(temp.path);
});

it.each([
  [{}, 'L1', 4],
  [{ open_tree_hash: 'new', solver_build_id: 'other' }, 'L2', 4],
  [{ solver_build_id: 'other' }, 'L1+L2', 8],
  [{ solver_abi_hash: 'other' }, 'L1+L2', 8],
  [{ base_id: 'other' }, 'full', 4],
  [{ version: '0.9.0' }, 'full', 4],
  [{ public_key_ed25519_b64: der.toString('base64') }, 'L1', 4],
])('selects the compatible signed components for %o', (patch, layer, size) => {
  expect(planUpdate({ ...active, ...patch }, '1.1.0', raw, signature)).toMatchObject({
    layer,
    size,
  });
});

it('requires the original signed bytes and rejects a missing or malformed signature', () => {
  const changed = Buffer.from(JSON.stringify(manifest));
  expect(() => planUpdate(active, '1.1.0', changed, signature)).toThrow(VerificationError);
  expect(() => planUpdate(active, '1.1.0', raw)).toThrow(VerificationError);
  expect(() => planUpdate(active, '1.1.0', raw, Buffer.from('invalid'))).toThrow(VerificationError);
});

it.each(['../open.zip', 'D:open.zip', 'NUL.zip', 'open.exe'])('rejects unsafe names %s', (name) => {
  const unsafe = { ...manifest, components: { open: component(name) } };
  const bytes = Buffer.from(JSON.stringify(unsafe));
  const sig = Buffer.from(sign(null, bytes, keys.privateKey).toString('base64'));
  expect(() => planUpdate(active, '1.1.0', bytes, sig)).toThrow(VerificationError);
});

it('normalizes Ed25519 SPKI to the raw key and rejects extra DER bytes', () => {
  const setKey = (key: Buffer) =>
    writeFileSync(
      path.join(temp.path, 'active.json'),
      JSON.stringify({ ...active, public_key_ed25519_b64: key.toString('base64') })
    );
  setKey(der);
  expect(findInstall()?.active.public_key_ed25519_b64).toBe(active.public_key_ed25519_b64);
  setKey(Buffer.concat([der, Buffer.from([0])]));
  expect(() => findInstall()).toThrow(VerificationError);
});

it.each(['release-manifest.json', 'release-manifest.json.sig'])(
  'blocks unsigned installer fallback when both origins lack %s',
  async (missing) => {
    vi.stubEnv('PARTICRAFT_RELEASE_MIRROR_BASE', 'https://dl.particraft.net/releases/');
    service = new GithubUpdateService();
    request.mockImplementation(async (url) =>
      String(url).endsWith(missing)
        ? new Response(null, { status: 404 })
        : new Response(raw.toString())
    );
    const { release } = await service.check();
    expect(request.mock.calls.filter(([url]) => String(url).endsWith(missing))).toHaveLength(2);
    expect(release?.transfer).toMatchObject({ phase: 'invalid', missingManifest: true });
    expect(release?.downloadUrl).toBeUndefined();
    await expect(service.resolveOpenReleaseUrl(installerUrl)).resolves.toBeNull();
    await service.prepare('1.1.0');
    await service.apply('1.1.0');
    expect(mock.spawn).not.toHaveBeenCalled();
    expect(mock.open).not.toHaveBeenCalled();
  }
);

it.each([
  { key: '', base_id: 'base' },
  { key: undefined, base_id: 'old' },
  { key: '  ', base_id: 'old' },
])('offers only the release page without a pinned key (%o)', async ({ key, base_id }) => {
  const unsigned = { ...active, base_id, public_key_ed25519_b64: key };
  writeFileSync(path.join(temp.path, 'active.json'), JSON.stringify(unsigned));
  expect(() => planUpdate(unsigned, '1.1.0', raw, signature)).toThrow(VerificationError);
  const { release } = await service.check();
  const page = 'https://github.com/PartiCraftHQ/PartiCraft/releases/tag/v1.1.0';
  expect(release?.url).toBe(page);
  expect(release?.downloadUrl).toBeUndefined();
  await expect(service.resolveOpenReleaseUrl(installerUrl)).resolves.toBeNull();
  await expect(service.resolveOpenReleaseUrl(page)).resolves.toBe(page);
  await service.prepare('1.1.0');
  await service.apply('1.1.0');
  expect(request).not.toHaveBeenCalled();
  expect(mock.spawn).not.toHaveBeenCalled();
  expect(mock.open).not.toHaveBeenCalled();
  expect(mock.quit).not.toHaveBeenCalled();
});

it('never switches to an installer when the signature fails', async () => {
  request
    .mockResolvedValueOnce(new Response(raw.toString()))
    .mockResolvedValueOnce(new Response('wrong'));
  const state = await service.check();
  expect(state.release?.transfer?.phase).toBe('invalid');
  await service.prepare('1.1.0');
  expect(request).toHaveBeenCalledTimes(2);
  expect(mock.open).not.toHaveBeenCalled();
});

it('validates every redirect before sending the next request', async () => {
  const get = assetRequest(
    ['https://github.com/path/'],
    new Set(['https://release-assets.githubusercontent.com']),
    request
  );
  request
    .mockResolvedValueOnce(Response.redirect('https://release-assets.githubusercontent.com/file'))
    .mockResolvedValueOnce(Response.redirect('http://untrusted.test/file'));
  await expect(get('open.zip')).rejects.toThrow(VerificationError);
  expect(request).toHaveBeenCalledTimes(2);
});

it.each(['evil', 'oversized'])('deletes the invalid partial transfer for %s', async (data) => {
  await expect(
    downloadComponent(temp.path, manifest.components.open, async () => new Response(data), vi.fn())
  ).rejects.toThrow(VerificationError);
  expect(existsSync(path.join(temp.path, 'open.zip.part'))).toBe(false);
  expect(existsSync(path.join(temp.path, 'open.zip'))).toBe(false);
});

it('resumes a short response and checks the complete file hash', async () => {
  const get = assetRequest(['https://github.com/path/'], new Set(), request);
  request.mockResolvedValueOnce(new Response('da')).mockResolvedValueOnce(
    new Response('ta', {
      status: 206,
      headers: { 'content-range': 'bytes 2-3/4' },
    })
  );
  const download = () => downloadComponent(temp.path, manifest.components.open, get, vi.fn());
  await expect(download()).rejects.toThrow('Interrupted');
  expect(readFileSync(await download(), 'utf8')).toBe('data');
  expect(request.mock.calls[1][1]?.headers).toEqual({ Range: 'bytes=2-' });
});

it('verifies signed assets and resumes through manual Electron redirects', async () => {
  const dir = path.join(temp.path, 'PartiCraft', 'updates', '1.1.0');
  mkdirSync(dir, { recursive: true });
  writeFileSync(path.join(dir, 'open.zip.part'), 'da');
  const abort = vi.fn();
  const cdn = 'https://release-assets.githubusercontent.com/';
  const received: Headers[] = [];
  const netRequest = vi.fn(({ url }: { url: string }) => {
    const headers = new Headers();
    const req = new EventEmitter();
    return Object.assign(req, {
      abort,
      setHeader: headers.set.bind(headers),
      end() {
        const name = new URL(url).pathname.split('/').pop()!;
        if (!url.startsWith(cdn)) return req.emit('redirect', 302, 'GET', cdn + name, {});
        received.push(headers);
        const part = name === 'open.zip';
        const data = part ? Buffer.from('ta') : name.endsWith('.sig') ? signature : raw;
        const incoming = Readable.from([data.subarray(0, 1), data.subarray(1)]);
        return req.emit('response', Object.assign(incoming, {
          statusCode: part ? 206 : 200,
          headers: part ? { 'content-range': 'bytes 2-3/4' } : {},
        }));
      },
    });
  });
  Object.assign(net, { request: netRequest });
  expect((await service.check()).release?.transfer?.phase).toBe('available');
  await service.prepare('1.1.0');
  expect(service.getState().release?.transfer?.phase).toBe('ready');
  expect(readFileSync(path.join(dir, 'open.zip'), 'utf8')).toBe('data');
  expect(request).not.toHaveBeenCalled();
  expect(netRequest).toHaveBeenCalledWith(expect.objectContaining({ redirect: 'manual', credentials: 'omit' }));
  expect(received.map((headers) => headers.get('range'))).toEqual([null, null, 'bytes=2-']);
  expect(received[0].get('user-agent')).toBe('PartiCraft-Studio/1.0.0');
  expect(abort).toHaveBeenCalledTimes(3);
});

it('keeps a verified update while busy and hands off only after a new idle check', async () => {
  mock.idle.mockResolvedValueOnce(false).mockResolvedValueOnce(false);
  await service.check();
  await service.prepare('1.1.0');
  expect(service.getState().release?.transfer?.phase).toBe('busy');
  await service.apply('1.1.0');
  expect(service.getState().release?.transfer?.phase).toBe('busy');
  expect(mock.quit).not.toHaveBeenCalled();
  await service.apply('1.1.0');
  const dir = path.join(temp.path, 'PartiCraft', 'updates', '1.1.0');
  const file = path.join(dir, 'update-plan.json');
  expect(JSON.parse(readFileSync(file, 'utf8'))).toEqual({
    target_version: '1.1.0',
    manifest_path: path.join(dir, 'release-manifest.json'),
    sig_path: path.join(dir, 'release-manifest.json.sig'),
    open_zip: path.join(dir, 'open.zip'),
    solver_zip: '',
  });
  expect(readFileSync(path.join(dir, 'release-manifest.json'))).toEqual(raw);
  expect(mock.spawn).toHaveBeenCalledWith(
    path.join(temp.path, 'updater-helper.exe'),
    ['--install-root', temp.path, '--plan', file, '--wait-pid', String(process.pid), '--relaunch'],
    { detached: true, stdio: 'ignore', windowsHide: true }
  );
  expect(mock.unref).toHaveBeenCalledOnce();
});

it.each(['base', 'old'])(
  'rejects a removed key before downloading for base %s',
  async (base_id) => {
    const file = path.join(temp.path, 'active.json');
    writeFileSync(file, JSON.stringify({ ...active, base_id }));
    await service.check();
    writeFileSync(file, JSON.stringify({ ...active, base_id, public_key_ed25519_b64: '' }));
    await service.prepare('1.1.0');
    expect(request).toHaveBeenCalledTimes(2);
    expect(service.getState().release?.transfer?.phase).toBe('invalid');
  }
);

it('rechecks the pinned key after the installer idle probe', async () => {
  const file = path.join(temp.path, 'active.json');
  writeFileSync(file, JSON.stringify({ ...active, base_id: 'old' }));
  await service.check();
  await service.prepare('1.1.0');
  mock.idle.mockImplementationOnce(async () => {
    writeFileSync(file, JSON.stringify({ ...active, base_id: 'old', public_key_ed25519_b64: '' }));
    return true;
  });
  await service.apply('1.1.0');
  expect(service.getState().release?.transfer?.phase).toBe('invalid');
  expect(mock.open).not.toHaveBeenCalled();
});

it('rejects local changes before restart', async () => {
  await service.check();
  await service.prepare('1.1.0');
  writeFileSync(path.join(temp.path, 'PartiCraft', 'updates', '1.1.0', 'open.zip'), 'evil');
  await service.apply('1.1.0');
  expect(service.getState().release?.transfer?.phase).toBe('invalid');
  expect(mock.quit).not.toHaveBeenCalled();
});

it.each([true, false])(
  'writes the atomic boot receipt after IPC and load, IPC first=%s',
  (ipcFirst) => {
    const file = path.join(temp.path, 'boot.ok');
    vi.stubEnv('PARTICRAFT_BOOT_OK_PATH', file);
    const { ipcReady, windowReady } = createBootReceipt();
    (ipcFirst ? ipcReady : windowReady)();
    expect(existsSync(file)).toBe(false);
    (ipcFirst ? windowReady : ipcReady)();
    expect(readFileSync(file, 'utf8')).toBe('OK');
    expect(readdirSync(temp.path).some((name) => name.endsWith('.tmp'))).toBe(false);
  }
);

it('only requests the GitHub manifest by default on timeout', async () => {
  request.mockRejectedValueOnce(new Error('timeout'));
  expect((await service.check()).release?.transfer?.phase).toBe('failed');
  expect(request.mock.calls.map(([target]) => target)).toEqual([
    'https://github.com/PartiCraftHQ/PartiCraft/releases/download/v1.1.0/release-manifest.json',
  ]);
});

it('falls back to the exact mirror asset path after an unavailable GitHub response', async () => {
  vi.stubEnv('PARTICRAFT_RELEASE_MIRROR_BASE', 'https://dl.particraft.net/releases/');
  service = new GithubUpdateService();
  request.mockRejectedValueOnce(new Error('timeout'));
  await service.check();
  expect(request.mock.calls[1][0]).toBe(
    'https://dl.particraft.net/releases/v1.1.0/release-manifest.json'
  );
  expect(service.getState().release?.transfer?.layer).toBe('L1');
});

it('uses the verified installer only after the user requests it on an idle machine', async () => {
  writeFileSync(path.join(temp.path, 'active.json'), JSON.stringify({ ...active, base_id: 'old' }));
  mock.open.mockResolvedValue('');
  await service.check();
  await service.prepare('1.1.0');
  expect(mock.open).not.toHaveBeenCalled();
  await service.apply('1.1.0');
  expect(mock.open).toHaveBeenCalledWith(
    path.join(temp.path, 'PartiCraft', 'updates', '1.1.0', 'Setup.exe')
  );
  expect(mock.quit).not.toHaveBeenCalled();
});

it('never downloads or switches desktop slots for a solver-only update', async () => {
  writeFileSync(
    path.join(temp.path, 'active.json'),
    JSON.stringify({ ...active, open_tree_hash: manifest.open_tree_hash, solver_build_id: 'old' })
  );
  expect((await service.check()).release?.transfer?.layer).toBe('L2');
  await service.prepare('1.1.0');
  await service.apply('1.1.0');
  expect(request).toHaveBeenCalledTimes(2);
  expect(mock.quit).not.toHaveBeenCalled();
  expect(mock.spawn).not.toHaveBeenCalled();
});

it('includes both archives when the solver build changes', async () => {
  writeFileSync(
    path.join(temp.path, 'active.json'),
    JSON.stringify({ ...active, solver_build_id: 'old' })
  );
  expect((await service.check()).release?.transfer?.layer).toBe('L1+L2');
  await service.prepare('1.1.0');
  await service.apply('1.1.0');
  const dir = path.join(temp.path, 'PartiCraft', 'updates', '1.1.0');
  expect(JSON.parse(readFileSync(path.join(dir, 'update-plan.json'), 'utf8'))).toMatchObject({
    open_zip: path.join(dir, 'open.zip'),
    solver_zip: path.join(dir, 'solver.zip'),
  });
});
