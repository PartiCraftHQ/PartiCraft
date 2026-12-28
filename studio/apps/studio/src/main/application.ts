import { app, BrowserWindow, dialog, powerMonitor, session } from 'electron';
import { configureProxy } from '../proxy';
import { ensureSolverPortsReady, startSolverService } from '../tianix/solverProcess';
import { buildCSP, shouldApplyRendererCsp } from '../utils/csp';
import log from '../utils/logger';
import { getKeyboardShortcuts } from '../utils/settings';
import { getExternalBackendForCsp, parseArgs } from './configuration';
import { bootReceipt } from './bootReceipt';
import { githubUpdateService } from './githubUpdateService';
import { registerDesktopIpc } from './ipc/desktop';
import { registerUpdateIpc } from './ipc/updates';
import { quitCoordinator } from './lifecycle';
import { installApplicationMenu } from './menus';
import { openUrlHandledLaunch } from './protocol';
import { projectRepository } from './projects';
import { getSettings, updateSettings } from './settings';
import { scheduleStartupStorageCleanup } from './storageCleanup';
import { telemetryPulse } from './telemetryPulse';
import { createNewWindow, createTray, registerGlobalShortcuts } from './windows';

declare const MAIN_WINDOW_VITE_DEV_SERVER_URL: string;

export const RENDERER_PARTITION = 'persist:particraft';

async function appMain() {
  powerMonitor.on('resume', () => {
    for (const window of BrowserWindow.getAllWindows()) {
      if (!window.isDestroyed()) {
        window.webContents.send('system-resume');
      }
    }
  });

  const rendererSession = session.fromPartition(RENDERER_PARTITION);
  await configureProxy(session.defaultSession, rendererSession);
  void telemetryPulse.start();

  // Handle microphone permission requests
  session.defaultSession.setPermissionRequestHandler((_webContents, permission, callback) => {
    console.log('Permission requested:', permission);
    if (permission === 'media') {
      callback(true);
    } else {
      callback(true);
    }
  });

  // Add CSP headers to the renderer's own documents, recomputed on every
  // response so external backend settings take effect without restarting the app.
  rendererSession.webRequest.onHeadersReceived((details, callback) => {
    if (!shouldApplyRendererCsp(details.resourceType)) {
      callback({});
      return;
    }
    const currentSettings = getSettings();
    callback({
      responseHeaders: {
        ...details.responseHeaders,
        'Content-Security-Policy': buildCSP(getExternalBackendForCsp(currentSettings)),
      },
    });
  });

  // Migrate old settings format if needed (one-time migration)
  const settings = getSettings();
  if (!settings.keyboardShortcuts && settings.globalShortcut !== undefined) {
    updateSettings((s) => {
      s.keyboardShortcuts = getKeyboardShortcuts(s);
      delete s.globalShortcut;
    });
  }

  // Register global shortcuts based on settings
  registerGlobalShortcuts();

  session.defaultSession.webRequest.onBeforeSendHeaders((details, callback) => {
    details.requestHeaders['Origin'] = MAIN_WINDOW_VITE_DEV_SERVER_URL
      ? new URL(MAIN_WINDOW_VITE_DEV_SERVER_URL).origin
      : 'http://localhost:5173';
    callback({ cancel: false, requestHeaders: details.requestHeaders });
  });

  if (settings.showMenuBarIcon) {
    createTray();
  }

  const { dirPath } = parseArgs();

  if (!openUrlHandledLaunch) {
    await createNewWindow(app, dirPath);
  } else {
    log.info('[Main] Skipping window creation in appMain - open-url already handled launch');
  }

  installApplicationMenu(settings);
  registerDesktopIpc();
  bootReceipt.ipcReady();
  githubUpdateService.start();
  app.once('will-quit', () => githubUpdateService.stop());
  scheduleStartupStorageCleanup(
    () => app.getPath('userData'),
    () =>
      projectRepository()
        .list()
        .projects.map((project) => project.rootPath)
  );
}

export function scheduleApplicationStartup() {
  registerUpdateIpc();
  app.whenReady().then(async () => {
    try {
      await ensureSolverPortsReady().catch((error) =>
        log.warn('[Main] Failed to pre-resolve local solver ports:', error)
      );
      void startSolverService().catch((error) => log.error(error.message));
      await appMain();
    } catch (error) {
      if (quitCoordinator.isQuitting()) return;
      log.error('PartiCraft window failed to start', error);
      dialog.showErrorBox(
        'PartiCraft 启动失败',
        '无法打开软件窗口。请尝试重新打开。完整诊断已写入应用日志。'
      );
      app.quit();
    }
  });
}
