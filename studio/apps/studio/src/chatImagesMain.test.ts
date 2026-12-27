import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import type { BrowserWindow, IpcMainInvokeEvent, MenuItemConstructorOptions } from 'electron';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

const mocks = vi.hoisted(() => ({
  handlers: new Map<string, (...args: unknown[]) => unknown>(),
  menu: [] as MenuItemConstructorOptions[],
  popup: vi.fn(),
  reveal: vi.fn(),
}));
vi.mock('electron', () => ({
  app: {
    isReady: () => true,
    whenReady: vi.fn().mockResolvedValue(undefined),
  },
  ipcMain: {
    handle: (name: string, callback: (...args: unknown[]) => unknown) =>
      mocks.handlers.set(name, callback),
  },
  protocol: {
    handle: vi.fn(),
    registerSchemesAsPrivileged: vi.fn(),
  },
  Menu: {
    buildFromTemplate: (items: MenuItemConstructorOptions[]) => {
      mocks.menu = items;
      return { popup: mocks.popup };
    },
  },
  shell: { showItemInFolder: mocks.reveal },
}));
import { registerChatImages } from './chatImagesMain';

let root: string;
const copyImageAt = vi.fn();
const window = {
  getContentBounds: () => ({ width: 1200, height: 900 }),
  isDestroyed: () => false,
  webContents: { copyImageAt },
} as unknown as BrowserWindow;
const event = { sender: { getZoomFactor: () => 1 } } as unknown as IpcMainInvokeEvent;
const invoke = (name: string, value: unknown) =>
  mocks.handlers.get(`chat-image:${name}`)!(event, value);

beforeEach(() => {
  root = fs.mkdtempSync(path.join(os.tmpdir(), 'particraft-chat-images-'));
  fs.mkdirSync(path.join(root, 'reports'));
  mocks.handlers.clear();
  mocks.menu = [];
  vi.clearAllMocks();
});
afterEach(() => {
  const resolved = path.resolve(root);
  if (
    !resolved.startsWith(path.resolve(os.tmpdir()) + path.sep) ||
    !path.basename(resolved).startsWith('particraft-chat-images-')
  )
    throw new Error('Unexpected image test cleanup target');
  fs.rmSync(resolved, { recursive: true, force: true });
});
function register() {
  const resolve = vi.fn((directory: string, sessionId: string, filePath: string) => {
    if (directory !== root || sessionId !== 'session-a' || filePath !== 'reports/压力.png')
      throw new Error('not authorized');
    return path.join(root, filePath);
  });
  const authorize = vi.fn(() => window);
  registerChatImages(resolve, authorize, () => 'zh-CN');
  return { resolve, authorize };
}

it('reads image bytes only after the current session artifact authority approves them', async () => {
  fs.writeFileSync(path.join(root, 'reports/压力.png'), Buffer.from([137, 80, 78, 71]));
  const { resolve, authorize } = register();
  const file = { directory: root, sessionId: 'session-a', filePath: 'reports/压力.png' };
  expect(await invoke('read', file)).toEqual({
    filePath: path.join(root, file.filePath),
    dataUrl: 'data:image/png;base64,iVBORw==',
  });
  expect(authorize).toHaveBeenCalledWith(event);
  expect(resolve).toHaveBeenCalledWith(root, 'session-a', file.filePath);
  await expect(invoke('read', { ...file, sessionId: 'other-session' })).rejects.toThrow(
    'not authorized'
  );
});

it('native menu copies the actual rendered image and revalidates before revealing the source', async () => {
  const { resolve } = register();
  const file = { directory: root, sessionId: 'session-a', filePath: 'reports/压力.png' };
  await invoke('menu', { x: 100.1, y: 200.9, file });
  expect(mocks.menu.map((item) => item.label)).toEqual(['复制图片', '在文件夹中显示']);
  expect(copyImageAt).not.toHaveBeenCalled();
  (mocks.menu[0].click as () => void)();
  expect(copyImageAt).toHaveBeenCalledWith(100, 201);
  (mocks.menu[1].click as () => void)();
  expect(mocks.reveal).toHaveBeenCalledWith(path.join(root, file.filePath));
  expect(resolve).toHaveBeenCalledTimes(2);
});

it('inline or remote rendered images remain copyable without granting filesystem authority', async () => {
  const { resolve } = register();
  await invoke('menu', { x: 10, y: 20 });
  expect(mocks.menu[1].enabled).toBe(false);
  (mocks.menu[0].click as () => void)();
  expect(copyImageAt).toHaveBeenCalledWith(10, 20);
  expect(resolve).not.toHaveBeenCalled();
  await invoke('menu', {
    x: 10,
    y: 20,
    file: { directory: 'outside', sessionId: 'other', filePath: 'secret.png' },
  });
  expect(mocks.menu[1].enabled).toBe(false);
  expect(mocks.reveal).not.toHaveBeenCalled();
});

it('rejects invalid pointer positions and never copies or reveals on an untrusted sender', async () => {
  registerChatImages(
    () => path.join(root, 'reports/压力.png'),
    () => {
      throw new Error('untrusted');
    },
    () => 'en-US'
  );
  await expect(invoke('menu', { x: 10, y: 20 })).rejects.toThrow('untrusted');
  register();
  await expect(invoke('menu', { x: -1, y: 20 })).rejects.toThrow('位置');
  await expect(invoke('menu', { x: 2000, y: 20 })).rejects.toThrow('位置');
  expect(copyImageAt).not.toHaveBeenCalled();
  expect(mocks.reveal).not.toHaveBeenCalled();
});
