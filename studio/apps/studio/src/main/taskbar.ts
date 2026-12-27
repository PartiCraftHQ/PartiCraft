import { app, BrowserWindow, ipcMain, nativeImage } from 'electron';
import path from 'node:path';
import { appDisplayName, appUserModelId } from '../tianix/bootstrap';
import { TaskbarCompletions } from './taskbarState';
import { getConfiguredPartiCraftLocale } from './settings';

const completions = new TaskbarCompletions();
const windows = new Set<BrowserWindow>();
const digits: Record<string, string[]> = {
  '0': ['111', '101', '101', '101', '111'],
  '1': ['010', '110', '010', '010', '111'],
  '2': ['111', '001', '111', '100', '111'],
  '3': ['111', '001', '111', '001', '111'],
  '4': ['101', '101', '111', '001', '001'],
  '5': ['111', '100', '111', '001', '111'],
  '6': ['111', '100', '111', '101', '111'],
  '7': ['111', '001', '010', '010', '010'],
  '8': ['111', '101', '111', '101', '111'],
  '9': ['111', '101', '111', '001', '111'],
  '+': ['000', '010', '111', '010', '000'],
};

function badge(count: number) {
  const size = 32;
  const pixels = Buffer.alloc(size * size * 4);
  for (let y = 0; y < size; y++)
    for (let x = 0; x < size; x++) {
      if (Math.hypot(x - 15.5, y - 15.5) > 15.5) continue;
      const offset = (y * size + x) * 4;
      pixels.set([0xb7, 0x7d, 0x15, 255], offset); // Windows native BGRA.
    }
  const label = count > 99 ? '9+' : String(count);
  const left = (size - (label.length * 8 - 2)) / 2;
  for (let d = 0; d < label.length; d++)
    for (let y = 0; y < 5; y++)
      for (let x = 0; x < 3; x++) {
        if (digits[label[d]][y][x] !== '1') continue;
        for (let dy = 0; dy < 2; dy++)
          for (let dx = 0; dx < 2; dx++)
            pixels.set(
              [255, 255, 255, 255],
              ((11 + y * 2 + dy) * size + left + d * 8 + x * 2 + dx) * 4
            );
      }
  return nativeImage.createFromBitmap(pixels, { width: size, height: size, scaleFactor: 2 });
}

function refresh() {
  const count = completions.count;
  if (process.platform === 'win32') {
    const overlay = count ? badge(count) : null;
    const description = getConfiguredPartiCraftLocale()?.startsWith('zh')
      ? `${count} 项任务已完成，待查看`
      : `${count} completed tasks to review`;
    for (const window of windows)
      if (!window.isDestroyed()) window.setOverlayIcon(overlay, count ? description : '');
  } else app.setBadgeCount(count);
}

export function attachTaskbar(window: BrowserWindow): void {
  windows.add(window);
  if (process.platform === 'win32')
    window.setAppDetails({
      appId: appUserModelId,
      appIconPath: app.isPackaged
        ? path.join(process.resourcesPath, 'images/particraft.ico')
        : path.join(app.getAppPath(), 'src/images/particraft.ico'),
      appIconIndex: 0,
      relaunchDisplayName: appDisplayName,
    });
  window.on('focus', () => {
    completions.focus(window.id);
    refresh();
  });
  window.once('closed', () => {
    windows.delete(window);
    completions.close(window.id);
    refresh();
  });
  refresh();
}

export function registerTaskbarIpc(): void {
  ipcMain.on('taskbar:complete', (event, data: unknown) => {
    const window = BrowserWindow.fromWebContents(event.sender);
    if (!window || !windows.has(window) || !data || typeof data !== 'object') return;
    const { sessionId, runId } = data as Record<string, unknown>;
    if (
      typeof sessionId !== 'string' ||
      typeof runId !== 'string' ||
      !sessionId ||
      !runId ||
      sessionId.length > 200 ||
      runId.length > 200
    )
      return;
    completions.complete(window.id, sessionId, runId, window.isFocused());
    refresh();
  });
  ipcMain.on('taskbar:view-session', (event, sessionId: unknown) => {
    const window = BrowserWindow.fromWebContents(event.sender);
    if (
      !window ||
      !windows.has(window) ||
      (sessionId !== null && (typeof sessionId !== 'string' || sessionId.length > 200))
    )
      return;
    completions.view(window.id, sessionId, window.isFocused());
    refresh();
  });
}
