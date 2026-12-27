import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { queueLaunchArchive, takeLaunchArchive } from './launchArchives';
import { registerProtocolHandlers } from './protocol';

const { app, bootstrap, createChat, error, windows } = vi.hoisted(() => ({
  app: {
    isPackaged: false,
    getPath: vi.fn(),
    setAsDefaultProtocolClient: vi.fn(),
    requestSingleInstanceLock: vi.fn(),
    quit: vi.fn(),
    on: vi.fn(),
    whenReady: vi.fn(async () => {}),
  },
  bootstrap: { preprocessingOnly: false, dataRoot: '', projectsRoot: '' },
  createChat: vi.fn(),
  windows: vi.fn((): unknown[] => []),
  error: vi.fn(),
}));
vi.mock('electron', () => ({ app, BrowserWindow: {} }));
vi.mock('../tianix/bootstrap', () => bootstrap);
vi.mock('../utils/logger', () => ({ default: { error } }));
vi.mock('../utils/conversionUtils', () => ({ errorMessage: String }));
vi.mock('../utils/recentDirs', () => ({ loadRecentDirs: () => [] }));
vi.mock('./configuration', () => ({ parseArgs: vi.fn() }));
vi.mock('./windows', () => ({ createChat, createNewWindow: vi.fn(), getRegularWindows: windows }));

const skip = 'PARTICRAFT_SKIP_PROTOCOL_REGISTRATION';
const token = 'PartiCraft-Isolated-Protocol-v1';
let base: string;
let marker: string;

beforeEach(() => {
  vi.clearAllMocks();
  base = fs.mkdtempSync(path.join(os.tmpdir(), 'protocol-'));
  const user = path.join(base, 'user');
  bootstrap.preprocessingOnly = false;
  bootstrap.dataRoot = path.join(base, 'data');
  bootstrap.projectsRoot = path.join(base, 'projects');
  for (const dir of [user, bootstrap.dataRoot, bootstrap.projectsRoot]) fs.mkdirSync(dir);
  marker = path.join(user, 'PartiCraft-Compare-Seeded.flag');
  fs.writeFileSync(marker, token);
  vi.stubEnv('ENABLE_PLAYWRIGHT', undefined);
  vi.stubEnv(skip, '1');
  vi.stubEnv('PARTICRAFT_USER_DATA_DIR', user + path.sep);
  vi.stubEnv('TIANIX_DATA_DIR', bootstrap.dataRoot);
  vi.stubEnv('TIANIX_PROJECTS_DIR', bootstrap.projectsRoot);
  app.getPath.mockReturnValue(user);
  app.requestSingleInstanceLock.mockReturnValue(true);
});

afterEach(() => {
  vi.unstubAllEnvs();
  vi.restoreAllMocks();
  fs.rmSync(base, { recursive: true });
});

it.each([undefined, '0', 'true', '1 ', '01'])('registers both schemes for %s', (value) => {
  vi.stubEnv(skip, value);
  expect(registerProtocolHandlers()).toBe(true);
  expect(app.getPath).not.toHaveBeenCalled();
  expect(app.setAsDefaultProtocolClient.mock.calls).toEqual([['particraft'], ['tianix']]);
  expect(app.requestSingleInstanceLock).toHaveBeenCalledOnce();
});

function expectBlocked() {
  expect(registerProtocolHandlers()).toBe(false);
  expect(error).toHaveBeenCalledOnce();
  expect(app.quit).toHaveBeenCalledOnce();
  expect(app.setAsDefaultProtocolClient).not.toHaveBeenCalled();
  expect(app.requestSingleInstanceLock).not.toHaveBeenCalled();
}

it.each(['PARTICRAFT_USER_DATA_DIR', 'TIANIX_DATA_DIR', 'TIANIX_PROJECTS_DIR'])(
  'requires %s',
  (key) => {
    vi.stubEnv(key, undefined);
    expectBlocked();
  }
);

it.each(['relative', 'mismatch', 'shared', 'missing', 'unreadable'])('blocks %s', (reason) => {
  if (reason === 'relative') vi.stubEnv('TIANIX_DATA_DIR', 'data');
  if (reason === 'mismatch') app.getPath.mockReturnValue(base);
  if (reason === 'shared') {
    bootstrap.projectsRoot = bootstrap.dataRoot;
    vi.stubEnv('TIANIX_PROJECTS_DIR', bootstrap.dataRoot);
  }
  if (reason === 'missing') fs.unlinkSync(marker);
  if (reason === 'unreadable')
    vi.spyOn(fs, 'readFileSync').mockImplementationOnce(() => {
      throw new Error('EACCES');
    });
  expectBlocked();
});

it.each(['', 'seededAt=now\nsource=none\n', token + '\n', '\uFEFF' + token])(
  'rejects marker %j',
  (value) => {
    fs.writeFileSync(marker, value);
    expectBlocked();
  }
);

it('keeps the lock and routes startup and second-instance links', async () => {
  const argv = process.argv;
  try {
    process.argv = [...argv, 'particraft://new-session?prompt=first'];
    expect(registerProtocolHandlers()).toBe(true);
    expect(app.requestSingleInstanceLock).toHaveBeenCalledOnce();
    expect(app.setAsDefaultProtocolClient).not.toHaveBeenCalled();
    const handler = app.on.mock.calls.find(([name]) => name === 'second-instance')![1];
    handler({}, ['tianix://new-session?prompt=second']);
    await vi.waitFor(() =>
      expect(createChat.mock.calls.map(([, args]) => args.initialMessage)).toEqual([
        'first',
        'second',
      ])
    );
  } finally {
    process.argv = argv;
  }
});

it.each([false, true])('queues a local PAC once at startup and wakes the window on a second launch (packaged %s)', (packaged) => {
  const original = process.argv;
  const file = path.join(base, '含空格 设备B.PAC');
  fs.writeFileSync(file, 'archive');
  const args = packaged ? ['PartiCraft.exe'] : ['electron.exe', 'main.js'];
  const send = vi.fn();
  const win = { webContents: { send }, focus: vi.fn(), show: vi.fn(), isMinimized: () => false };
  try {
    app.isPackaged = packaged;
    process.argv = [...args, '--', '"' + file + '"', file];
    expect(registerProtocolHandlers()).toBe(true);
    expect(createChat).not.toHaveBeenCalled();
    expect(takeLaunchArchive()).toBe(file);
    expect(takeLaunchArchive()).toBeUndefined();
    windows.mockReturnValueOnce([win]);
    const second = app.on.mock.calls.find(([name]) => name === 'second-instance')![1];
    second({}, [...args, file, file]);
    expect(send).toHaveBeenCalledWith('mpm-open-project', true);
    expect(win.focus).toHaveBeenCalledOnce();
    expect(takeLaunchArchive()).toBe(file);
    expect(takeLaunchArchive()).toBeUndefined();
  } finally {
    app.isPackaged = false;
    process.argv = original;
  }
});

it('rejects scripts, directories, option values, URLs, missing and non-PAC launch paths', () => {
  const script = path.join(base, 'script.pac');
  const dir = path.join(base, 'directory.pac');
  fs.writeFileSync(script, '');
  fs.mkdirSync(dir);
  expect(queueLaunchArchive([
    'electron', script, dir, '--dir', script, '--custom=' + script, 'file://' + script,
    'script.pac', path.join(base, 'missing.pac'), marker,
  ], false)).toBe(false);
  expect(takeLaunchArchive()).toBeUndefined();
});

it.runIf(process.platform === 'win32')('rejects a path relative to the current drive', () => {
  bootstrap.dataRoot = bootstrap.dataRoot.slice(2);
  vi.stubEnv('TIANIX_DATA_DIR', bootstrap.dataRoot);
  expectBlocked();
});

it('quits when another instance holds the lock', () => {
  app.requestSingleInstanceLock.mockReturnValue(false);
  expect(registerProtocolHandlers()).toBe(false);
  expect(app.quit).toHaveBeenCalledOnce();
  expect(app.on).not.toHaveBeenCalled();
  expect(app.setAsDefaultProtocolClient).not.toHaveBeenCalled();
});

it('leaves preprocessing independent of the fixture', () => {
  bootstrap.preprocessingOnly = true;
  fs.unlinkSync(marker);
  expect(registerProtocolHandlers()).toBe(true);
  expect(app.getPath).not.toHaveBeenCalled();
  expect(app.requestSingleInstanceLock).toHaveBeenCalledOnce();
  expect(app.setAsDefaultProtocolClient).not.toHaveBeenCalled();
});
