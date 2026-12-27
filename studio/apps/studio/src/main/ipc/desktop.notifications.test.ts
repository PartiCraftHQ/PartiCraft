import { beforeEach, describe, expect, it, vi } from 'vitest';
import { registerDesktopIpc } from './desktop';

const mock = vi.hoisted(() => ({
  handlers: new Map<string, (...args: unknown[]) => void>(),
  queries: new Map<string, (...args: unknown[]) => unknown>(),
  focused: null as null | { isDestroyed: () => boolean; webContents: { isDestroyed: () => boolean; send: ReturnType<typeof vi.fn> } },
  enabled: true,
  senderMissing: false,
  notification: vi.fn(), show: vi.fn(), click: vi.fn(),
  senderWindow: { isMinimized: vi.fn(() => true), isFocused: vi.fn(() => true), isDestroyed: vi.fn(() => false), restore: vi.fn(), show: vi.fn(), focus: vi.fn() },
}));
vi.mock('electron', () => ({
  app: { on: vi.fn() },
  BrowserWindow: { getFocusedWindow: () => mock.focused, getAllWindows: () => [], fromWebContents: () => mock.senderMissing ? null : mock.senderWindow },
  ipcMain: { on: (name: string, callback: (...args: unknown[]) => void) => mock.handlers.set(name, callback), handle: (name: string, callback: (...args: unknown[]) => unknown) => mock.queries.set(name, callback) },
  Menu: {}, shell: {},
  Notification: class {
    constructor(options: unknown) { mock.notification(options); }
    on(name: string, listener: () => void) { if (name === 'click') mock.click.mockImplementation(listener); }
    show() { mock.show(); }
  },
}));
vi.mock('../../utils/conversionUtils', () => ({ formatAppName: vi.fn() }));
vi.mock('../../utils/logger', () => ({ default: {} }));
vi.mock('../../utils/recentDirs', () => ({ loadRecentDirs: vi.fn() }));
vi.mock('../../utils/retiredApps', () => ({ isRetiredPartiCraftChatApp: vi.fn() }));
vi.mock('../../utils/workingDir', () => ({ resolveWorkingDir: vi.fn() }));
vi.mock('../agentProcess', () => ({ agentServeLeases: {} }));
vi.mock('../configuration', () => ({ appConfig: {}, getAppUrl: vi.fn(), version: 'test' }));
vi.mock('../lifecycle', () => ({ quitCoordinator: {} }));
vi.mock('../settings', () => ({ getConfiguredPartiCraftLocale: vi.fn(), getSettings: () => ({ enableNotifications: mock.enabled }) }));
vi.mock('../windows', () => ({ appWindows: new Map(), createChat: vi.fn(), createNewWindow: vi.fn() }));
vi.mock('../taskbar', () => ({ registerTaskbarIpc: vi.fn() }));

beforeEach(() => {
  vi.clearAllMocks(); mock.handlers.clear(); mock.queries.clear(); mock.focused = null; mock.enabled = true; mock.senderMissing = false;
  mock.senderWindow.isFocused.mockReturnValue(true); mock.senderWindow.isDestroyed.mockReturnValue(false);
  registerDesktopIpc();
});
const notify = (data = { title: 'PartiCraft finished the task.', body: 'Click here to bring PartiCraft back into focus.' }) => mock.handlers.get('notify')!({ sender: { id: 42 } }, data);

describe('background completion delivery', () => {
  it('queries the sender window instead of any other focused software window', () => {
    const query = mock.queries.get('is-window-focused')!;
    const event = { sender: { id: 42 } };
    mock.senderWindow.isFocused.mockReturnValue(false);
    mock.focused = { isDestroyed: () => false, webContents: { isDestroyed: () => false, send: vi.fn() } };
    expect(query(event)).toBe(false);
    mock.senderWindow.isFocused.mockReturnValue(true);
    expect(query(event)).toBe(true);
    mock.senderWindow.isDestroyed.mockReturnValue(true);
    expect(query(event)).toBe(false);
    mock.senderMissing = true;
    expect(query(event)).toBe(false);
    expect(mock.senderWindow.focus).not.toHaveBeenCalled();
  });
  it('delivers only a short generic title to the currently focused software window', () => {
    const send = vi.fn();
    mock.focused = { isDestroyed: () => false, webContents: { isDestroyed: () => false, send } };
    notify({ title: 'PartiCraft finished the task.', body: 'private conversation content must never be relayed' });
    expect(send).toHaveBeenCalledExactlyOnceWith('task-completion-notice', { id: expect.stringMatching(/^42:/), title: 'PartiCraft finished the task.' });
    expect(mock.notification).not.toHaveBeenCalled();
    expect(mock.senderWindow.focus).not.toHaveBeenCalled();
    expect(mock.senderWindow.show).not.toHaveBeenCalled();
    expect(mock.senderWindow.restore).not.toHaveBeenCalled();
  });

  it('uses the OS notification when no software window is focused, activating only on an explicit click', () => {
    notify();
    expect(mock.notification).toHaveBeenCalledOnce();
    expect(mock.show).toHaveBeenCalledOnce();
    expect(mock.senderWindow.focus).not.toHaveBeenCalled();
    mock.click();
    expect(mock.senderWindow.restore).toHaveBeenCalledOnce();
    expect(mock.senderWindow.show).toHaveBeenCalledOnce();
    expect(mock.senderWindow.focus).toHaveBeenCalledOnce();
  });

  it('honors disabled notifications for local and OS delivery', () => {
    mock.enabled = false;
    const send = vi.fn();
    mock.focused = { isDestroyed: () => false, webContents: { isDestroyed: () => false, send } };
    notify(); mock.focused = null; notify();
    expect(send).not.toHaveBeenCalled();
    expect(mock.notification).not.toHaveBeenCalled();
  });

  it('keeps separate IDs for simultaneous completions and rejects malformed notifications', () => {
    const send = vi.fn();
    mock.focused = { isDestroyed: () => false, webContents: { isDestroyed: () => false, send } };
    notify(); notify();
    expect(send.mock.calls[0][1].id).not.toBe(send.mock.calls[1][1].id);
    mock.handlers.get('notify')!({ sender: { id: 42 } }, { title: {}, body: 'invalid' });
    expect(send).toHaveBeenCalledTimes(2);
  });
});
