import { bootReceipt } from './bootReceipt';
import type { IpcMainInvokeEvent } from 'electron';
import {
  app,
  App,
  BrowserWindow,
  dialog,
  globalShortcut,
  Menu,
  MenuItem,
  nativeTheme,
  powerSaveBlocker,
  screen,
  Tray,
} from 'electron';
import installExtension, { REACT_DEVELOPER_TOOLS } from 'electron-devtools-installer';
import fsSync from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { format as formatUrl, URLSearchParams } from 'node:url';
import { normalizeAcpHttpBaseUrl } from '../acp/url';
import { DesktopFileAccess, isAuthorizedFileAccessRequest } from '../desktopFileAccess';
import { type AgentServeLease } from '../agentServeLeaseRegistry';
import { connectRemoteBackend } from '../remoteBackends';
import { errorMessage } from '../utils/conversionUtils';
import { leaseBackendOrigin } from '../utils/csp';
import log from '../utils/logger';
import { openExternalUrl } from '../utils/openExternalUrl';
import { loadRecentDirs } from '../utils/recentDirs';
import { buildAppDisplayName } from '../utils/appVersion';
import { getKeyboardShortcuts } from '../utils/settings';
import { resolveWorkingDir } from '../utils/workingDir';
import { preprocessingOnly } from '../tianix/bootstrap';
import { ensureSolverPortsReady } from '../tianix/solverProcess';
import { ensureWorkflowBridge, agentServeLeases } from './agentProcess';
import { startIndependentAgent } from './independentAgentProcess';
import { attachTaskbar } from './taskbar';
import {
  BackendCertificateTrustRegistration,
  trustBackendCertificate,
} from './certificateTrust';
import {
  appConfig,
  ExternalBackend,
  GENERATED_SECRET,
  getActiveExternalBackend,
  getAppUrl,
  version,
} from './configuration';
import { jobHost } from './jobs';
import { quitCoordinator } from './lifecycle';
import { menuT } from './menus';
import { pendingDeepLinks, reactReadyWindows } from './protocol';
import {
  getConfiguredPartiCraftLocale,
  getSettings,
  updateSettings,
} from './settings';
import { getGpuRenderState } from './gpuConfig';

const windowMap = new Map<number, BrowserWindow>();
export const appWindows = new Map<string, BrowserWindow>();
export const desktopFileAccess = new DesktopFileAccess();

export function requireRegularRendererWindow(event: IpcMainInvokeEvent): BrowserWindow {
  const senderWindow = BrowserWindow.fromWebContents(event.sender);
  const senderFrame = event.senderFrame;
  if (
    !senderWindow ||
    !senderFrame ||
    !isAuthorizedFileAccessRequest(
      {
        isRegisteredWindow: windowMap.get(senderWindow.id) === senderWindow,
        isMainFrame: senderFrame === event.sender.mainFrame,
        rendererUrl: senderFrame.url,
      },
      getAppUrl()
    )
  ) {
    throw new Error('This renderer is not authorized for local file access');
  }
  return senderWindow;
}

export function getRegularWindows(): BrowserWindow[] {
  return [...windowMap.values()].filter((w) => !w.isDestroyed());
}

export const windowPowerSaveBlockers = new Map<number, number>(); // windowId -> blockerId
// Track pending initial messages per window
export const pendingInitialMessages = new Map<number, string>(); // windowId -> initialMessage
export const pendingInitialMessageNoAutoSubmit = new Set<number>(); // windowIds whose initialMessage should NOT auto-submit

interface CreateChatOptions {
  initialMessage?: string;
  initialMessageNoAutoSubmit?: boolean;
  dir?: string;
  resumeSessionId?: string;
  viewType?: string;
  recipeDeeplink?: string;
  recipeId?: string;
  scheduledJobId?: string;
  recipeParameters?: Record<string, string>;
}

export const createChat = async (
  app: App,
  options: CreateChatOptions = {}
): Promise<BrowserWindow | undefined> => {
  const {
    initialMessage,
    initialMessageNoAutoSubmit,
    dir,
    resumeSessionId,
    viewType,
    recipeDeeplink,
    recipeId,
    scheduledJobId,
    recipeParameters,
  } = options;
  const settings = getSettings();

  let externalBackend: ExternalBackend | null;
  try {
    externalBackend = getActiveExternalBackend(settings);
  } catch (error) {
    dialog.showMessageBoxSync({
      type: 'error',
      title: 'External Backend Misconfigured',
      message: 'The external backend environment is invalid.',
      detail: errorMessage(error),
      buttons: ['Quit'],
    });
    app.quit();
    return;
  }

  if (externalBackend?.certFingerprint) {
    const url = externalBackend.url;
    const usesHttps = (() => {
      try {
        return new URL(url).protocol === 'https:';
      } catch {
        return false;
      }
    })();

    if (!usesHttps) {
      const response = dialog.showMessageBoxSync({
        type: 'error',
        title: 'External Backend Misconfigured',
        message: 'Certificate fingerprint requires an HTTPS external backend URL.',
        detail: 'Use an https:// URL or remove the configured certificate fingerprint.',
        buttons: ['Disable External Backend & Retry', 'Quit'],
        defaultId: 0,
        cancelId: 1,
      });

      if (response === 0) {
        updateSettings((s) => {
          if (s.externalAgent) {
            s.externalAgent.enabled = false;
          }
        });
        return createChat(app, options);
      }

      app.quit();
      return;
    }
  }

  const serverSecret = externalBackend ? externalBackend.secret : GENERATED_SECRET;
  let workingDir = resolveWorkingDir(externalBackend?.workingDir, dir, os.homedir());
  let agentServeLease: AgentServeLease | null = null;

  if (externalBackend) {
    let externalCertificateTrust: BackendCertificateTrustRegistration | null = null;

    try {
      const externalBaseUrl = normalizeAcpHttpBaseUrl(externalBackend.url);
      const externalBase = new URL(externalBaseUrl);
      if (externalBase.protocol === 'https:') {
        externalCertificateTrust = trustBackendCertificate(
          externalBase.hostname,
          externalBackend.certFingerprint ?? null
        );
      }

      const externalBackendCheck = await connectRemoteBackend({
        baseUrl: externalBaseUrl,
        serverSecret,
        pinnedHostname: externalBackend.certFingerprint ? externalBase.hostname : null,
      });
      if (!externalBackendCheck.ok) {
        externalCertificateTrust?.release();
        log.error(`External backend check failed: ${externalBackendCheck.failure}`);
        const canDisableExternalBackend = externalBackend.source === 'settings';
        const response = dialog.showMessageBoxSync({
          type: 'error',
          title: 'External Backend Unreachable',
          message: `Could not connect to external backend at ${externalBaseUrl}`,
          detail: externalBackendCheck.failure ?? undefined,
          buttons: canDisableExternalBackend
            ? ['Disable External Backend & Retry', 'Quit']
            : ['Quit'],
          defaultId: 0,
          cancelId: canDisableExternalBackend ? 1 : 0,
        });

        if (canDisableExternalBackend && response === 0) {
          updateSettings((s) => {
            if (s.externalAgent) {
              s.externalAgent.enabled = false;
            }
          });
          return createChat(app, options);
        }

        app.quit();
        return;
      }

      const resolvedAcpUrl = externalBackendCheck.acpUrl;
      if (!resolvedAcpUrl) {
        throw new Error('External backend check did not resolve an ACP endpoint');
      }

      const originLease = leaseBackendOrigin(resolvedAcpUrl);
      const leaseCertificateTrust = externalCertificateTrust;
      externalCertificateTrust = null;
      agentServeLease = agentServeLeases.createExternal(resolvedAcpUrl, serverSecret, async () => {
        originLease.release();
        leaseCertificateTrust?.release();
      });
    } catch (error) {
      externalCertificateTrust?.release();
      log.error('External ACP backend is misconfigured', error);
      const canDisableExternalBackend = externalBackend.source === 'settings';
      const response = dialog.showMessageBoxSync({
        type: 'error',
        title: 'External Backend Misconfigured',
        message: 'The external backend URL is invalid.',
        detail: errorMessage(error),
        buttons: canDisableExternalBackend
          ? ['Disable External Backend & Retry', 'Quit']
          : ['Quit'],
        defaultId: 0,
        cancelId: canDisableExternalBackend ? 1 : 0,
      });

      if (canDisableExternalBackend && response === 0) {
        updateSettings((s) => {
          if (s.externalAgent) {
            s.externalAgent.enabled = false;
          }
        });
        return createChat(app, options);
      }

      app.quit();
      return;
    }
  } else {
    try {
      await ensureSolverPortsReady();
      const appUrl = getAppUrl();
      // Chromium sends the file scheme as the Origin of packaged WebSockets.
      const agentOrigin = appUrl.protocol === 'file:' ? 'file://' : appUrl.origin;
      const bridge = await ensureWorkflowBridge();
      const backend = await startIndependentAgent(
        workingDir,
        agentOrigin,
        serverSecret,
        bridge.env
      );
      const originLease = leaseBackendOrigin(backend.acpUrl);
      const cleanup = backend.cleanup;
      backend.cleanup = async () => {
        try {
          await cleanup();
        } finally {
          originLease.release();
        }
      };
      agentServeLease = agentServeLeases.create(backend, serverSecret);
    } catch (error) {
      if (quitCoordinator.isQuitting()) return;
      log.error('PartiCraft Agent failed to start', error);
      dialog.showMessageBoxSync({ type: 'error', title: 'PartiCraft 启动失败',
        message: 'PartiCraft Agent 启动失败。', detail: errorMessage(error), buttons: ['OK'] });
      app.quit();
      return;
    }
  }

  const cleanupUnregisteredAgentServeLease = async () => {
    if (!agentServeLease) {
      return;
    }

    const lease = agentServeLease;
    agentServeLease = null;
    await agentServeLeases.cleanupLease(lease);
  };

  let mainWindow: BrowserWindow;
  try {
    const workArea = screen.getPrimaryDisplay().workArea;
    const scale = Math.min(1, (workArea.width * 0.86) / 1440, (workArea.height * 0.88) / 900);
    const width = Math.min(workArea.width, Math.max(480, Math.round(1440 * scale)));
    const height = Math.min(workArea.height, Math.max(400, Math.round(900 * scale)));
    const startupBackgroundByTheme: Record<string, string> = {
      light: '#ffffff',
      paper: '#f6f4ee',
      slate: '#141619',
      dark: '#09090b',
    };
    const startupBackgroundColor = settings.useSystemTheme
      ? nativeTheme.shouldUseDarkColors
        ? '#09090b'
        : '#ffffff'
      : (startupBackgroundByTheme[settings.theme] ?? '#09090b');

    const windowTitle = buildAppDisplayName(version, preprocessingOnly);
    mainWindow = new BrowserWindow({
      title: windowTitle,
      show: false,
      titleBarStyle: 'hidden',
      titleBarOverlay: false,
      trafficLightPosition: undefined,
      vibrancy: undefined,
      frame: true,
      x: workArea.x + Math.round((workArea.width - width) / 2),
      y: workArea.y + Math.round((workArea.height - height) / 2),
      width,
      height,
      minWidth: Math.min(480, width),
      minHeight: Math.min(400, height),
      backgroundColor: startupBackgroundColor,
      resizable: true,
      icon: app.isPackaged
        ? path.join(process.resourcesPath, 'images/particraft.ico')
        : path.join(app.getAppPath(), 'src/images/particraft.ico'),
      webPreferences: {
        spellcheck: settings.spellcheckEnabled ?? true,
        preload: path.join(__dirname, 'preload.js'),
        webSecurity: true,
        nodeIntegration: false,
        contextIsolation: true,
        backgroundThrottling: false,
        additionalArguments: [
          JSON.stringify({
            ...appConfig,
            PARTICRAFT_INDEPENDENT_AGENT: externalBackend === null,
            GPU_RENDER_SETTINGS: getGpuRenderState(settings),
            STARTUP_THEME: settings.theme,
            STARTUP_USE_SYSTEM_THEME: settings.useSystemTheme,
            PARTICRAFT_LOCALE: getConfiguredPartiCraftLocale(),
            PARTICRAFT_WORKING_DIR: workingDir,
            PARTICRAFT_VERSION: version,
            PARTICRAFT_EXTERNAL_BACKEND: externalBackend !== null,
            PARTICRAFT_EXTERNAL_BACKEND_URL: externalBackend?.url ?? '',
            PARTICRAFT_EXTERNAL_BACKEND_SOURCE: externalBackend?.source ?? '',
            REQUEST_DIR: dir,
            recipeDeeplink: recipeDeeplink,
            recipeId: recipeId,
            recipeParameters: recipeParameters,
            scheduledJobId: scheduledJobId,
            SECURITY_ML_MODEL_MAPPING: process.env.SECURITY_ML_MODEL_MAPPING,
            SECURITY_PROMPT_ENABLED_OVERRIDE: process.env.SECURITY_PROMPT_ENABLED_OVERRIDE,
            SECURITY_COMMAND_CLASSIFIER_ENABLED_OVERRIDE:
              process.env.SECURITY_COMMAND_CLASSIFIER_ENABLED_OVERRIDE,
          }),
        ],
        partition: 'persist:particraft',
      },
    });
  } catch (error) {
    await cleanupUnregisteredAgentServeLease();
    throw error;
  }

  attachTaskbar(mainWindow);
  if (agentServeLease) {
    const lease = agentServeLease;
    mainWindow.once('closed', () => {
      void agentServeLeases.releaseWindow(mainWindow.id);
    });
    agentServeLeases.attachWindow(mainWindow.id, lease);
    agentServeLease = null;
  }

  if (!app.isPackaged) {
    installExtension(REACT_DEVELOPER_TOOLS, {
      loadExtensionOptions: { allowFileAccess: true },
      session: mainWindow.webContents.session,
    })
      .then(() => log.info('added react dev tools'))
      .catch((err) => log.info('failed to install react dev tools:', err));
  }

  mainWindow.webContents.on('render-process-gone', (_event, details) => {
    // Keep a diagnostic without logging chat contents, URLs or credentials.
    // Never retry the Agent's last action: it may already have submitted a job.
    log.warn('主界面渲染进程已退出；原生模型和独立后台任务保持原状态。', {
      windowId: mainWindow.id,
      reason: details.reason,
      exitCode: details.exitCode,
    });
  });

  mainWindow.webContents.session.setSpellCheckerLanguages(['en-US', 'en-GB']);
  mainWindow.webContents.on('context-menu', (_event, params) => {
    // Chat images provide their own purpose-specific native menu. A leftover
    // text selection must not open a second Cut/Copy menu over it.
    if (params.mediaType === 'image') return;
    const menu = new Menu();
    const hasSpellingSuggestions = params.dictionarySuggestions.length > 0 || params.misspelledWord;

    if (hasSpellingSuggestions) {
      for (const suggestion of params.dictionarySuggestions) {
        menu.append(
          new MenuItem({
            label: suggestion,
            click: () => mainWindow.webContents.replaceMisspelling(suggestion),
          })
        );
      }

      if (params.misspelledWord) {
        menu.append(
          new MenuItem({
            label: menuT('Add to dictionary'),
            click: () =>
              mainWindow.webContents.session.addWordToSpellCheckerDictionary(params.misspelledWord),
          })
        );
      }

      if (params.selectionText) {
        menu.append(new MenuItem({ type: 'separator' }));
      }
    }
    if (params.selectionText) {
      menu.append(
        new MenuItem({
          label: menuT('Cut'),
          accelerator: 'CmdOrCtrl+X',
          role: 'cut',
        })
      );
      menu.append(
        new MenuItem({
          label: menuT('Copy'),
          accelerator: 'CmdOrCtrl+C',
          role: 'copy',
        })
      );
    }

    // Only show paste in editable fields (text inputs)
    if (params.isEditable) {
      menu.append(
        new MenuItem({
          label: menuT('Paste'),
          accelerator: 'CmdOrCtrl+V',
          role: 'paste',
        })
      );
    }

    if (menu.items.length > 0) {
      menu.popup();
    }
  });

  // Handle new window creation for links (fallback for any links not handled by onClick)
  mainWindow.webContents.setWindowOpenHandler(({ url }) => {
    void openExternalUrl(url, mainWindow, getConfiguredPartiCraftLocale()).catch((error) => {
      log.error('Failed to open external URL:', error);
    });
    return { action: 'deny' };
  });

  // Handle new-window events (alternative approach for external links)
  // Use type assertion for non-standard Electron event
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  mainWindow.webContents.on('new-window' as any, function (event: any, url: string) {
    event.preventDefault();
    void openExternalUrl(url, mainWindow, getConfiguredPartiCraftLocale()).catch((error) => {
      log.error('Failed to open external URL:', error);
    });
  });

  const windowId = mainWindow.id;
  const url = getAppUrl();

  let appPath = '/';
  const routeMap: Record<string, string> = {
    chat: '/',
    pair: '/pair',
    settings: '/settings',
    sessions: '/sessions',
    schedules: '/schedules',
    recipes: '/recipes',
    skills: '/skills',
    permission: '/permission',
    ConfigureProviders: '/configure-providers',
  };

  if (viewType) {
    appPath = routeMap[viewType] || '/';
  }
  if (
    appPath === '/' &&
    (recipeDeeplink !== undefined || recipeId !== undefined || initialMessage)
  ) {
    appPath = '/pair';
  }

  let searchParams = new URLSearchParams();
  if (resumeSessionId) {
    searchParams.set('resumeSessionId', resumeSessionId);
    if (appPath === '/') {
      appPath = '/pair';
    }
  }

  // PartiCraft's react app uses HashRouter, so the path + search params follow a #/
  url.hash = `${appPath}?${searchParams.toString()}`;
  let formattedUrl = formatUrl(url);
  log.info('Opening URL: ', formattedUrl);
  mainWindow.once('ready-to-show', () => {
    if (!mainWindow.isDestroyed()) {
      mainWindow.show();
    }
  });

  await desktopFileAccess.bindWindow(windowId, workingDir);
  if (mainWindow.isDestroyed()) {
    desktopFileAccess.unbindWindow(windowId);
    return;
  }
  windowMap.set(windowId, mainWindow);

  jobHost.attach(mainWindow);
  // Handle window closure
  mainWindow.on('closed', () => {
    windowMap.delete(windowId);
    desktopFileAccess.unbindWindow(windowId);

    pendingInitialMessages.delete(windowId);
    pendingDeepLinks.delete(windowId);
    reactReadyWindows.delete(windowId);

    if (windowPowerSaveBlockers.has(windowId)) {
      const blockerId = windowPowerSaveBlockers.get(windowId)!;
      try {
        powerSaveBlocker.stop(blockerId);
        console.log(
          `[Main] Stopped power save blocker ${blockerId} for closing window ${windowId}`
        );
      } catch (error) {
        console.error(
          `[Main] Failed to stop power save blocker ${blockerId} for window ${windowId}:`,
          error
        );
      }
      windowPowerSaveBlockers.delete(windowId);
    }
  });

  if (process.env.PARTICRAFT_BOOT_OK_PATH) {
    const ready = () => bootReceipt.windowReady();
    mainWindow.webContents.once('did-finish-load', ready);
    mainWindow.webContents.on('did-fail-load', (_event, _code, _message, _url, mainFrame) => {
      if (mainFrame) mainWindow.webContents.removeListener('did-finish-load', ready);
    });
  }
  mainWindow.loadURL(formattedUrl);

  // If we have an initial message, store it to send after React is ready
  if (initialMessage) {
    pendingInitialMessages.set(mainWindow.id, initialMessage);
    if (initialMessageNoAutoSubmit) {
      pendingInitialMessageNoAutoSubmit.add(mainWindow.id);
    }
  }

  // Set up local keyboard shortcuts that only work when the window is focused
  mainWindow.webContents.on('before-input-event', (event, input) => {
    if (input.key === 'r' && input.meta) {
      mainWindow.reload();
      event.preventDefault();
    }
  });

  mainWindow.on('app-command', (e, cmd) => {
    if (cmd === 'browser-backward') {
      mainWindow.webContents.send('mouse-back-button-clicked');
      e.preventDefault();
    }
  });

  const broadcastFullScreenState = () => {
    if (!mainWindow.isDestroyed()) {
      mainWindow.webContents.send('fullscreen-change', mainWindow.isFullScreen());
    }
  };
  mainWindow.on('enter-full-screen', broadcastFullScreenState);
  mainWindow.on('leave-full-screen', broadcastFullScreenState);

  // Handle mouse back button (button 3)
  // Use type assertion for non-standard Electron event
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  mainWindow.webContents.on('mouse-up' as any, function (_event: any, mouseButton: number) {
    // MouseButton 3 is the back button.
    if (mouseButton === 3) {
      mainWindow.webContents.send('mouse-back-button-clicked');
    }
  });

  return mainWindow;
};

let activeLauncherWindow: BrowserWindow | null = null;

export const createLauncher = () => {
  if (activeLauncherWindow && !activeLauncherWindow.isDestroyed()) {
    activeLauncherWindow.focus();
    return activeLauncherWindow;
  }

  const launcherWindow = new BrowserWindow({
    width: 600,
    height: 80,
    frame: false,
    transparent: false,
    backgroundColor: '#ffffff',
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),
      nodeIntegration: false,
      contextIsolation: true,
      additionalArguments: [
        JSON.stringify({
          ...appConfig,
          PARTICRAFT_LOCALE: getConfiguredPartiCraftLocale(),
        }),
      ],
      partition: 'persist:particraft',
    },
    skipTaskbar: true,
    alwaysOnTop: true,
    resizable: false,
    movable: true,
    minimizable: false,
    maximizable: false,
    fullscreenable: false,
    hasShadow: true,
    vibrancy: undefined,
  });

  // Center on screen
  const primaryDisplay = screen.getPrimaryDisplay();
  const { width, height } = primaryDisplay.workAreaSize;
  const windowBounds = launcherWindow.getBounds();

  launcherWindow.setPosition(
    Math.round(width / 2 - windowBounds.width / 2),
    Math.round(height / 3 - windowBounds.height / 2)
  );

  // Load launcher window content
  const url = getAppUrl();

  url.hash = '/launcher';
  launcherWindow.loadURL(formatUrl(url));
  activeLauncherWindow = launcherWindow;

  launcherWindow.on('closed', () => {
    reactReadyWindows.delete(launcherWindow.id);
    activeLauncherWindow = null;
  });

  // Destroy window when it loses focus
  launcherWindow.on('blur', () => {
    launcherWindow.destroy();
  });

  return launcherWindow;
};

// Track tray instance
let tray: Tray | null = null;

export const destroyTray = () => {
  if (tray) {
    tray.destroy();
    tray = null;
  }
};

const disableTray = () => {
  updateSettings((s) => {
    s.showMenuBarIcon = false;
  });
};

export const createTray = () => {
  destroyTray();

  const possiblePaths = [
    path.join(process.resourcesPath, 'images', 'iconTemplate.png'),
    path.join(process.cwd(), 'src', 'images', 'iconTemplate.png'),
    path.join(__dirname, '..', 'images', 'iconTemplate.png'),
    path.join(__dirname, 'images', 'iconTemplate.png'),
    path.join(process.cwd(), 'images', 'iconTemplate.png'),
  ];

  const iconPath = possiblePaths.find((p) => fsSync.existsSync(p));

  if (!iconPath) {
    console.warn('[Main] Tray icon not found. App will continue without system tray.');
    disableTray();
    return;
  }

  try {
    tray = new Tray(iconPath);
    tray.setToolTip(buildAppDisplayName(version, preprocessingOnly));
    tray.setContextMenu(
      Menu.buildFromTemplate([
        { label: menuT('Show Window'), click: showWindow },
        { type: 'separator' },
        { label: menuT('Quit'), click: () => app.quit() },
      ])
    );

    tray.on('click', showWindow);
  } catch (error) {
    console.error('[Main] Tray creation failed. App will continue without system tray.', error);
    disableTray();
    tray = null;
  }
};

const showWindow = async () => {
  const windows = BrowserWindow.getAllWindows();

  if (windows.length === 0) {
    log.info('No windows are open, creating a new one...');
    const recentDirs = loadRecentDirs();
    const openDir = recentDirs.length > 0 ? recentDirs[0] : null;
    await createChat(app, { dir: openDir || undefined });
    return;
  }

  const initialOffsetX = 30;
  const initialOffsetY = 30;

  // Iterate over all windows
  windows.forEach((win, index) => {
    const currentBounds = win.getBounds();
    const newX = currentBounds.x + initialOffsetX * index;
    const newY = currentBounds.y + initialOffsetY * index;

    win.setBounds({
      x: newX,
      y: newY,
      width: currentBounds.width,
      height: currentBounds.height,
    });

    if (!win.isVisible()) {
      win.show();
    }

    win.focus();
  });
};

export const createNewWindow = async (app: App, dir?: string | null) => {
  const recentDirs = loadRecentDirs();
  const openDir = dir || (recentDirs.length > 0 ? recentDirs[0] : undefined);
  return await createChat(app, { dir: openDir });
};

export const focusWindow = () => {
  const windows = BrowserWindow.getAllWindows();
  if (windows.length > 0) {
    windows.forEach((win) => {
      win.show();
    });
    windows[windows.length - 1].webContents.send('focus-input');
  } else {
    createNewWindow(app);
  }
};

export const registerGlobalShortcuts = () => {
  globalShortcut.unregisterAll();

  const settings = getSettings();
  const shortcuts = getKeyboardShortcuts(settings);

  if (shortcuts.focusWindow) {
    try {
      globalShortcut.register(shortcuts.focusWindow, () => {
        focusWindow();
      });
    } catch (e) {
      console.error('Error registering focus window hotkey:', e);
    }
  }

  if (shortcuts.quickLauncher) {
    try {
      globalShortcut.register(shortcuts.quickLauncher, () => {
        createLauncher();
      });
    } catch (e) {
      console.error('Error registering launcher hotkey:', e);
    }
  }
};
