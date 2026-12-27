import { app, BrowserWindow, ipcMain, Menu, Notification, shell } from 'electron';
import { randomUUID } from 'node:crypto';
import path from 'node:path';
import { format as formatUrl, URLSearchParams } from 'node:url';
import type { PartiCraftApp } from '../../types/apps';
import { formatAppName } from '../../utils/conversionUtils';
import log from '../../utils/logger';
import { loadRecentDirs } from '../../utils/recentDirs';
import { isRetiredPartiCraftChatApp } from '../../utils/retiredApps';
import { resolveWorkingDir } from '../../utils/workingDir';
import { agentServeLeases } from '../agentProcess';
import { appConfig, getAppUrl, version } from '../configuration';
import { quitCoordinator } from '../lifecycle';
import { getConfiguredPartiCraftLocale, getSettings } from '../settings';
import { appWindows, createChat, createNewWindow } from '../windows';
import { registerTaskbarIpc } from '../taskbar';

export function registerDesktopIpc() {
  registerTaskbarIpc();
  app.on('activate', () => {
    if (BrowserWindow.getAllWindows().length === 0) {
      createNewWindow(app);
    }
  });

  ipcMain.on('create-chat-window', (event, options = {}) => {
    const { query, dir, resumeSessionId, viewType, recipeId } = options;

    let resolvedDir = dir;
    if (!resolvedDir?.trim()) {
      const recentDirs = loadRecentDirs();
      resolvedDir = recentDirs.length > 0 ? recentDirs[0] : undefined;
    }

    const isFromLauncher = query && !resumeSessionId && !viewType && !recipeId;

    if (isFromLauncher) {
      const senderWindow = BrowserWindow.fromWebContents(event.sender);
      const launcherWindowId = senderWindow?.id;
      const allWindows = BrowserWindow.getAllWindows();

      const existingWindows = allWindows.filter(
        (win) => !win.isDestroyed() && win.id !== launcherWindowId
      );

      if (existingWindows.length > 0) {
        const targetWindow = existingWindows[0];
        targetWindow.show();
        targetWindow.focus();
        targetWindow.webContents.send('set-initial-message', query);
        return;
      }
    }

    createChat(app, {
      initialMessage: query,
      dir: resolvedDir,
      resumeSessionId,
      viewType,
      recipeId,
    });
  });

  ipcMain.on('close-window', (event) => {
    const window = BrowserWindow.fromWebContents(event.sender);
    if (window && !window.isDestroyed()) {
      window.close();
    }
  });
  ipcMain.on('minimize-window', (event) => {
    const window = BrowserWindow.fromWebContents(event.sender);
    if (window && !window.isDestroyed()) window.minimize();
  });
  ipcMain.handle(
    'show-application-menu',
    (event, requestedMenu: string, anchor: { x: number; y: number }) => {
      const window = BrowserWindow.fromWebContents(event.sender);
      if (!window || window.isDestroyed()) return false;
      const menu = Menu.getApplicationMenu();
      if (!menu) return false;
      const aliases: Record<string, string[]> = {
        File: ['File', '文件'],
        Edit: ['Edit', '编辑'],
        View: ['View', '查看', '视图'],
        Window: ['Window', '窗口'],
        Help: ['Help', '帮助'],
      };
      const labels = aliases[requestedMenu];
      const submenu = Array.isArray(labels)
        ? menu.items.find((candidate) => labels.includes(candidate.label))?.submenu
        : undefined;
      if (!submenu || !Number.isFinite(anchor?.x) || !Number.isFinite(anchor?.y)) return false;
      // The renderer reports CSS pixels. Electron places the menu in content-relative DIPs.
      const zoom = event.sender.getZoomFactor();
      const { width, height } = window.getContentBounds();
      const x = Math.max(0, Math.min(width, Math.round(anchor.x * zoom)));
      const y = Math.max(0, Math.min(height, Math.round(anchor.y * zoom)));
      submenu.popup({ window, x, y });
      return true;
    }
  );
  ipcMain.handle('toggle-maximize-window', (event) => {
    const window = BrowserWindow.fromWebContents(event.sender);
    if (!window || window.isDestroyed()) return false;
    if (window.isMaximized()) window.unmaximize();
    else window.maximize();
    return window.isMaximized();
  });
  ipcMain.handle('is-window-maximized', (event) => {
    const window = BrowserWindow.fromWebContents(event.sender);
    return !!window && !window.isDestroyed() && window.isMaximized();
  });
  ipcMain.handle('is-window-focused', (event) => {
    const window = BrowserWindow.fromWebContents(event.sender);
    return !!window && !window.isDestroyed() && window.isFocused();
  });

  ipcMain.on('notify', (event, data) => {
    try {
      if (getSettings().enableNotifications !== true) return;
      // Validate notification data
      if (!data || typeof data !== 'object') {
        console.error('Invalid notification data');
        return;
      }

      // Validate title and body
      if (typeof data.title !== 'string' || typeof data.body !== 'string') {
        console.error('Invalid notification title or body');
        return;
      }

      // Limit the length of title and body
      const MAX_LENGTH = 1000;
      if (data.title.length > MAX_LENGTH || data.body.length > MAX_LENGTH) {
        console.error('Notification title or body too long');
        return;
      }

      // Remove any HTML tags for security
      const sanitizeText = (text: string) => text.replace(/<[^>]*>/g, '');

      const focused = BrowserWindow.getFocusedWindow();
      if (focused && !focused.isDestroyed() && !focused.webContents.isDestroyed()) {
        // Completion is an announcement in the window the user is working in.
        // Do not activate the source window or change either window's route.
        // Only the generic title is relayed, never conversation/tool contents.
        focused.webContents.send('task-completion-notice', {
          id: `${event.sender.id}:${randomUUID()}`,
          title: sanitizeText(data.title).slice(0, 160),
        });
        return;
      }

      const notification = new Notification({
        title: sanitizeText(data.title),
        body: sanitizeText(data.body),
      });

      // Add click handler to focus the window
      notification.on('click', () => {
        const window = BrowserWindow.fromWebContents(event.sender);
        if (window) {
          if (window.isMinimized()) {
            window.restore();
          }
          window.show();
          window.focus();
        }
      });

      notification.show();
    } catch (error) {
      console.error('Error showing notification:', error);
    }
  });

  ipcMain.on('logInfo', (_event, info) => {
    try {
      // Validate log info
      if (info === undefined || info === null) {
        console.error('Invalid log info: undefined or null');
        return;
      }

      // Convert to string if not already
      const logMessage = String(info);

      // Limit log message length
      const MAX_LENGTH = 10000; // 10KB limit
      if (logMessage.length > MAX_LENGTH) {
        console.error('Log message too long');
        return;
      }

      // Log the sanitized message
      log.info('from renderer:', logMessage);
    } catch (error) {
      console.error('Error logging info:', error);
    }
  });

  ipcMain.on('broadcast-theme-change', (event, themeData) => {
    const senderWindow = BrowserWindow.fromWebContents(event.sender);
    const allWindows = BrowserWindow.getAllWindows();

    allWindows.forEach((window) => {
      if (window.id !== senderWindow?.id) {
        window.webContents.send('theme-changed', themeData);
      }
    });
  });

  ipcMain.on('reload-app', (event) => {
    // Get the window that sent the event
    const window = BrowserWindow.fromWebContents(event.sender);
    if (window) {
      window.reload();
    }
  });

  // Handle app restart
  ipcMain.on('restart-app', () => {
    void quitCoordinator.request('restart');
  });

  // Handler for getting app version
  ipcMain.on('get-app-version', (event) => {
    event.returnValue = app.getVersion();
  });

  ipcMain.on('get-app-locale', (event) => {
    event.returnValue = getConfiguredPartiCraftLocale();
  });

  ipcMain.handle('open-directory-in-explorer', async (_event, path: string) => {
    try {
      return !!(await shell.openPath(path));
    } catch (error) {
      console.error('Error opening directory in explorer:', error);
      return false;
    }
  });

  ipcMain.handle('launch-app', async (event, particraftApp: PartiCraftApp) => {
    try {
      if (isRetiredPartiCraftChatApp(particraftApp)) {
        throw new Error('This built-in Chat app is no longer supported.');
      }

      const launchingWindow = BrowserWindow.fromWebContents(event.sender);
      if (!launchingWindow) {
        throw new Error('Could not find launching window');
      }

      const launchingWindowId = launchingWindow.id;
      const launchingAgentServeLease = agentServeLeases.get(launchingWindowId);
      if (!launchingAgentServeLease) {
        throw new Error('No backend lease found for launching window');
      }

      const launchingWorkingDir = await launchingWindow.webContents
        .executeJavaScript(
          `window.appConfig ? window.appConfig.get('PARTICRAFT_WORKING_DIR') : null`
        )
        .catch((error) => {
          console.warn('Failed to get working directory from launching window:', error);
          return undefined;
        });
      const workingDir = resolveWorkingDir(
        typeof launchingWorkingDir === 'string' ? launchingWorkingDir : undefined,
        undefined,
        app.getPath('home')
      );
      const appWindow = new BrowserWindow({
        title: formatAppName(particraftApp.name),
        width: particraftApp.width ?? 800,
        height: particraftApp.height ?? 600,
        resizable: particraftApp.resizable ?? true,
        useContentSize: true,
        webPreferences: {
          preload: path.join(__dirname, 'preload.js'),
          nodeIntegration: false,
          contextIsolation: true,
          webSecurity: true,
          additionalArguments: [
            JSON.stringify({
              ...appConfig,
              PARTICRAFT_LOCALE: getConfiguredPartiCraftLocale(),
              PARTICRAFT_WORKING_DIR: workingDir,
              PARTICRAFT_VERSION: version,
            }),
          ],
          partition: 'persist:particraft',
        },
      });

      agentServeLeases.attachWindow(appWindow.id, launchingAgentServeLease);

      appWindows.set(particraftApp.name, appWindow);

      appWindow.on('closed', () => {
        void agentServeLeases.releaseWindow(appWindow.id);
        appWindows.delete(particraftApp.name);
      });

      const extensionName = particraftApp.mcpServers?.[0] ?? '';

      const url = getAppUrl();

      const searchParams = new URLSearchParams();
      searchParams.set('resourceUri', particraftApp.uri);
      searchParams.set('extensionName', extensionName);
      searchParams.set('appName', particraftApp.name);
      searchParams.set('workingDir', workingDir);

      url.hash = `/standalone-app?${searchParams.toString()}`;
      await appWindow.loadURL(formatUrl(url));
      appWindow.show();
    } catch (error) {
      console.error('Failed to launch app:', error);
      throw error;
    }
  });

  ipcMain.handle('refresh-app', async (_event, particraftApp: PartiCraftApp) => {
    try {
      const appWindow = appWindows.get(particraftApp.name);
      if (!appWindow || appWindow.isDestroyed()) {
        console.log(`App window for '${particraftApp.name}' not found or destroyed, skipping refresh`);
        return;
      }

      // Bring to front first
      if (appWindow.isMinimized()) {
        appWindow.restore();
      }
      appWindow.show();
      appWindow.focus();

      // Then reload
      await appWindow.webContents.reload();
    } catch (error) {
      console.error('Failed to refresh app:', error);
      throw error;
    }
  });

  ipcMain.handle('close-app', async (_event, appName: string) => {
    try {
      const appWindow = appWindows.get(appName);
      if (!appWindow || appWindow.isDestroyed()) {
        console.log(`App window for '${appName}' not found or destroyed, skipping close`);
        return;
      }

      appWindow.close();
    } catch (error) {
      console.error('Failed to close app:', error);
      throw error;
    }
  });
}
