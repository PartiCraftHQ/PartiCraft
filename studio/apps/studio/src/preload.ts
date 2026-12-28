import type { ProjectAPI } from './projects/types';
import Electron, { contextBridge, ipcRenderer, webFrame, webUtils } from 'electron';
import { Recipe } from './recipe';
import type { PartiCraftApp } from './types/apps';
import type { Settings, SettingKey } from './utils/settings';
import { defaultSettings, isValidThemeSetting } from './utils/settings';
import type { OpenExternalUrlResult } from './utils/urlSecurity';

// Mapping from settings keys to their old localStorage keys for lazy migration
const localStorageKeyMap: Partial<Record<SettingKey, string>> = {
  theme: 'theme',
  useSystemTheme: 'use_system_theme',
  responseStyle: 'response_style',
  showPricing: 'show_pricing',
  seenAnnouncementIds: 'seenAnnouncementIds',
};

// Parse localStorage value based on the setting key
function parseLocalStorageValue<K extends SettingKey>(
  key: K,
  rawValue: string
): Settings[K] | null {
  try {
    switch (key) {
      case 'theme':
        return (isValidThemeSetting(rawValue) ? rawValue : null) as Settings[K];
      case 'useSystemTheme':
        return (rawValue === 'true') as unknown as Settings[K];
      case 'responseStyle':
        return rawValue as Settings[K];
      case 'showPricing':
        return (rawValue === 'true') as unknown as Settings[K];
      case 'seenAnnouncementIds':
        return JSON.parse(rawValue) as Settings[K];
      default:
        return null;
    }
  } catch {
    return null;
  }
}

interface NotificationData {
  title: string;
  body: string;
}

interface MessageBoxOptions {
  type?: 'none' | 'info' | 'error' | 'question' | 'warning';
  buttons?: string[];
  defaultId?: number;
  cancelId?: number;
  title?: string;
  message: string;
  detail?: string;
  checkboxLabel?: string;
  checkboxChecked?: boolean;
}

interface MessageBoxResponse {
  response: number;
  checkboxChecked?: boolean;
}

interface SaveDialogOptions {
  title?: string;
  defaultPath?: string;
  buttonLabel?: string;
  filters?: Array<{ name: string; extensions: string[] }>;
  message?: string;
  nameFieldLabel?: string;
  showsTagField?: boolean;
}

interface SaveDialogResponse {
  canceled: boolean;
  filePath?: string;
}

interface FileResponse {
  file: string;
  filePath: string;
  error: string | null;
  found: boolean;
}

export interface DirectoryEntry {
  name: string;
  isDirectory: boolean;
}

const config = JSON.parse(process.argv.find((arg) => arg.startsWith('{')) || '{}');

export interface CreateChatWindowOptions {
  query?: string;
  dir?: string;
  version?: string;
  resumeSessionId?: string;
  viewType?: string;
  recipeId?: string;
}

// Define the API types in a single place
type ElectronAPI = {
  updates: import('./utils/appUpdates').AppUpdatesAPI;
  sessionHistory: import('./sessionHistory').SessionHistoryAPI;
  tokenUsage: import('./tokenUsage').TokenUsageAPI;
  chatImages: import('./chatImages').ChatImageAPI;
  jobs: import('./jobs/types').JobsAPI;
  projects: ProjectAPI;
  workflow: import('./workflow/types').WorkflowAPI;
  geometry: import('./geometry/types').NativeGeometryAPI;
  precisionCad: import('./geometry/precisionCad').PrecisionCadApi;
  compute: import('./compute/types').ComputeAPI;
  platform: string;
  arch: string;
  reactReady: () => void;
  getConfig: () => Record<string, unknown>;
  hideWindow: () => void;
  directoryChooser: () => Promise<Electron.OpenDialogReturnValue>;
  createChatWindow: (options?: CreateChatWindowOptions) => void;
  logInfo: (txt: string) => void;
  showNotification: (data: NotificationData) => void;
  taskbar: {
    complete: (sessionId: string, runId: string) => void;
    viewSession: (sessionId: string | null) => void;
  };
  showMessageBox: (options: MessageBoxOptions) => Promise<MessageBoxResponse>;
  showSaveDialog: (options: SaveDialogOptions) => Promise<SaveDialogResponse>;
  reloadApp: () => void;
  selectFileOrDirectory: (defaultPath?: string) => Promise<string | null>;
  selectImportSessionFile: () => Promise<{
    filePath: string;
    contents: string;
    error?: string;
  } | null>;
  getBinaryPath: (binaryName: string) => Promise<string>;
  selectRecipeFile: () => Promise<FileResponse | null>;
  readProjectHints: () => Promise<FileResponse>;
  writeProjectHints: (content: string) => Promise<boolean>;
  writeFile: (directory: string, content: string) => Promise<boolean>;
  writeBinaryFile: (filePath: string, bytes: Uint8Array) => Promise<boolean>;
  ensureDirectory: (dirPath: string) => Promise<boolean>;
  listFiles: (dirPath: string, extension?: string) => Promise<string[]>;
  listDirectoryEntries: (dirPath: string) => Promise<DirectoryEntry[]>;
  getAllowedExtensions: () => Promise<string[]>;
  getPathForFile: (file: File) => string;
  storeFileAttachment: (name: string, bytes: Uint8Array) => Promise<string>;
  readStoredAttachmentImage: (filePath: string) => Promise<{ dataUrl: string; filePath: string }>;
  setMenuBarIcon: (show: boolean) => Promise<boolean>;
  getMenuBarIconState: () => Promise<boolean>;
  setZoomFactor: (factor: number) => void;
  getZoomFactor: () => number;
  getSetting: <K extends SettingKey>(key: K) => Promise<Settings[K]>;
  setSetting: <K extends SettingKey>(key: K, value: Settings[K]) => Promise<void>;
  getSecretKey: () => Promise<string | null>;
  getAcpUrl: () => Promise<string | null>;
  setWakelock: (enable: boolean) => Promise<boolean>;
  getWakelockState: () => Promise<boolean>;
  getTelemetryEnabled: () => Promise<boolean | null>;
  setTelemetryEnabled: (enabled: boolean) => Promise<void>;
  setSpellcheck: (enable: boolean) => Promise<boolean>;
  getSpellcheckState: () => Promise<boolean>;
  openNotificationsSettings: () => Promise<boolean>;
  isAnyWindowFocused: () => Promise<boolean>;
  isWindowFocused: () => Promise<boolean>;
  getIsFullScreen: () => Promise<boolean>;
  onMouseBackButtonClicked: (callback: () => void) => void;
  offMouseBackButtonClicked: (callback: () => void) => void;
  on: (
    channel: string,
    callback: (event: Electron.IpcRendererEvent, ...args: unknown[]) => void
  ) => void;
  off: (
    channel: string,
    callback: (event: Electron.IpcRendererEvent, ...args: unknown[]) => void
  ) => void;
  emit: (channel: string, ...args: unknown[]) => void;
  broadcastThemeChange: (themeData: {
    mode: string;
    useSystemTheme: boolean;
    theme: string;
    tokensUpdated?: boolean;
  }) => void;
  openTianixResource: (resource: 'help' | 'licenses' | 'logs') => Promise<void>;
  openExternal: (url: string) => Promise<OpenExternalUrlResult>;
  getVersion: () => string;
  // Recipe warning functions
  closeWindow: () => void;
  minimizeWindow: () => void;
  showApplicationMenu: (menu: string, anchor: { x: number; y: number }) => Promise<boolean>;
  toggleMaximizeWindow: () => Promise<boolean>;
  isWindowMaximized: () => Promise<boolean>;
  hasAcceptedRecipeBefore: (recipe: Recipe) => Promise<boolean>;
  recordRecipeHash: (recipe: Recipe) => Promise<boolean>;
  openDirectoryInExplorer: (directoryPath: string) => Promise<boolean>;
  launchApp: (app: PartiCraftApp) => Promise<void>;
  refreshApp: (app: PartiCraftApp) => Promise<void>;
  closeApp: (appName: string) => Promise<void>;
  addRecentDir: (dir: string) => Promise<boolean>;
  listRecentDirs: () => Promise<string[]>;
  listGitWorktreeDirs: (dir: string) => Promise<string[]>;
  getGitBranchInfo: (dir: string) => Promise<{ branch: string } | null>;
  listGitBranches: (dir: string) => Promise<string[]>;
  switchGitBranch: (dir: string, branch: string) => Promise<{ success: boolean; error?: string }>;
};

type AppConfigAPI = {
  get: (key: string) => unknown;
  getAll: () => Record<string, unknown>;
};

const electronAPI: ElectronAPI = {
  updates: {
    getState: () => ipcRenderer.invoke('updates:get-state'),
    check: () => ipcRenderer.invoke('updates:check'),
    setAutoCheck: (enabled) => ipcRenderer.invoke('updates:set-auto-check', enabled),
    prepare: (version) => ipcRenderer.invoke('updates:prepare', version),
    apply: (version) => ipcRenderer.invoke('updates:apply', version),
    openRelease: (url) => ipcRenderer.invoke('updates:open-release', url),
    subscribe: (callback) => {
      const listener = (_event: unknown, state: import('./utils/appUpdates').AppUpdateState) =>
        callback(state);
      ipcRenderer.on('updates:state-changed', listener);
      return () => {
        ipcRenderer.removeListener('updates:state-changed', listener);
      };
    },
  },
  tokenUsage: {
    series: (boundaries) => ipcRenderer.invoke('token-usage:series', boundaries),
  },
  sessionHistory: {
    page: (sessionId, before) => ipcRenderer.invoke('session-history:page', sessionId, before),
  },
  jobs: {
    pythonContinuation: command=>ipcRenderer.invoke('jobs:python',command),
    list: (query) => ipcRenderer.invoke('jobs:list', query),
    onNavigate: (callback) => {
      const listener = () => callback();
      ipcRenderer.on('jobs:navigate', listener);
      return () => {
        ipcRenderer.removeListener('jobs:navigate', listener);
      };
    },
    detail: (ref) => ipcRenderer.invoke('jobs:detail', ref),
    action: (ref, action, payload) => ipcRenderer.invoke('jobs:action', ref, action, payload),
    reveal: (ref, kind) => ipcRenderer.invoke('jobs:reveal', ref, kind),
    open: (ref) => ipcRenderer.invoke('jobs:open', ref),
    subscribe: (callback) => {
      const listener = (_event: unknown, update: import('./jobs/types').JobUpdate) =>
        callback(update);
      ipcRenderer.on('jobs:updated', listener);
      return () => {
        ipcRenderer.removeListener('jobs:updated', listener);
      };
    },
  },
  geometry: {
    cancelTasks: (directory, request) =>
      ipcRenderer.invoke('geometry:cancelTasks', directory, request),
    resources: (directory) => ipcRenderer.invoke('geometry:resources', directory),
    resourceHealth: (directory) => ipcRenderer.invoke('geometry:resourceHealth', directory),
    taskFacts: (directory) => ipcRenderer.invoke('geometry:taskFacts', directory),
    state: (directory, known) => ipcRenderer.invoke('geometry:state', directory, known),
    open: (directory, provider, options) =>
      ipcRenderer.invoke('geometry:open', directory, provider, options),
    selectReferences: (directory, ids) =>
      ipcRenderer.invoke('geometry:selectReferences', directory, ids),
    host: (directory, bounds, appearance) =>
      ipcRenderer.invoke('geometry:host', directory, bounds, appearance),
    command: (directory, command) => ipcRenderer.invoke('geometry:command', directory, command),
  },
  precisionCad: {
    cancelDocument: () => ipcRenderer.send('precision-cad:cancel-document'),
    verifyFrame: (directory, sessionId, identity) =>
      ipcRenderer.invoke('precision-cad:verify-frame', directory, sessionId, identity),
    prunePrefetch: (viewer) => ipcRenderer.send('precision-cad:prune-prefetch', viewer),
    releaseFrames: (viewer) => ipcRenderer.send('precision-cad:release', viewer),
    available: () => ipcRenderer.invoke('precision-cad:available'),
    independent: () => ipcRenderer.invoke('precision-cad:independent'),
    importResults: (directory, sessionId) =>
      ipcRenderer.invoke('precision-cad:import-results', directory, sessionId),
    readResults: (directory, sessionId, targetJobId, viewer, revision) =>
      ipcRenderer.invoke('precision-cad:read-results', directory, sessionId, targetJobId, viewer, revision),
    request: (directory, sessionId, request) =>
      ipcRenderer.invoke('precision-cad:request', directory, sessionId, request),
  },
  workflow: {
    extension: () => ipcRenderer.invoke('mpm-workflow:extension'),
    stageAttachments: (paths) => ipcRenderer.invoke('mpm-workflow:attachments', paths),
    read: (dir) => ipcRenderer.invoke('mpm-workflow:read', dir),
    setMode: (dir, mode) => ipcRenderer.invoke('mpm-workflow:mode', dir, mode),
    answer: (dir, id, option, custom, parameterOnly) =>
      ipcRenderer.invoke('mpm-workflow:answer', dir, id, option, custom, parameterOnly),
    beginTurn: (dir) => ipcRenderer.invoke('mpm-workflow:turn', dir),
    invalidateIntent: (dir) => ipcRenderer.invoke('mpm-workflow:invalidate-intent', dir),
    reference: (dir, reference) => ipcRenderer.invoke('mpm-workflow:reference', dir, reference),
    removeReference: (dir, id) => ipcRenderer.invoke('mpm-workflow:remove-reference', dir, id),
    displayed: (dir, revision) => ipcRenderer.invoke('mpm-workflow:displayed', dir, revision),
    resultDisplayed: (dir, revision, error) =>
      ipcRenderer.invoke('mpm-workflow:result-displayed', dir, revision, error),
    resultExported: (dir, revision, outputPath, error) =>
      ipcRenderer.invoke('mpm-workflow:result-exported', dir, revision, outputPath, error),
  },
  compute: {
    checkEnvironment: () => ipcRenderer.invoke('compute:check-environment'),
    getGpuRenderState: () => ipcRenderer.invoke('compute:get-gpu-render-state'),
    configureGpuRendering: (settings) =>
      ipcRenderer.invoke('compute:configure-gpu-rendering', settings),
    relaunchApp: () => ipcRenderer.invoke('compute:relaunch-app'),
    onGpuRenderSettingsChanged: (callback) => {
      const listener = (_event: unknown, state: import('./compute/types').GpuRenderState) =>
        callback(state);
      ipcRenderer.on('gpu-render-settings-changed', listener);
      return () => {
        ipcRenderer.removeListener('gpu-render-settings-changed', listener);
      };
    },
    getCudaSetup: () => ipcRenderer.invoke('compute:get-cuda-setup'),
    startCudaSetup: () => ipcRenderer.invoke('compute:start-cuda-setup'),
    pauseCudaSetup: () => ipcRenderer.invoke('compute:pause-cuda-setup'),
    installations: () => ipcRenderer.invoke('compute:installations'),
    discover: (paths) => ipcRenderer.invoke('compute:discover', paths),
    configureLaunch: (id, configuration) =>
      ipcRenderer.invoke('compute:configure-launch', id, configuration),
    discovery: () => ipcRenderer.invoke('compute:discovery'),
    cancelDiscovery: () => ipcRenderer.invoke('compute:cancel-discovery'),
    select: (dir, id) => ipcRenderer.invoke('compute:select', dir, id),
    state: (dir, revision) => ipcRenderer.invoke('compute:state', dir, revision),
    request: (dir, route, options) => {
      const signal = options?.signal;
      if (signal?.aborted) {
        const err = new Error('结果帧请求已取消。');
        err.name = 'AbortError';
        return Promise.reject(err);
      }
      if (!options) {
        return ipcRenderer.invoke('compute:request', dir, route);
      }
      const requestId = signal ? crypto.randomUUID() : undefined;
      const ipcOptions = {
        ...(options.phase !== undefined ? { phase: options.phase } : {}),
        ...(options.field !== undefined ? { field: options.field } : {}),
        ...(options.phase_fields !== undefined ? { phase_fields: options.phase_fields } : {}),
        ...(options.prefetch !== undefined ? { prefetch: options.prefetch } : {}),
        ...(requestId ? { requestId } : {}),
      };
      if (!signal || !requestId) {
        return ipcRenderer.invoke('compute:request', dir, route, ipcOptions);
      }
      return new Promise((resolve, reject) => {
        const onAbort = () => {
          ipcRenderer.send('compute:abort', requestId);
          const err = new Error('结果帧请求已取消。');
          err.name = 'AbortError';
          reject(err);
        };
        signal.addEventListener('abort', onAbort, { once: true });
        ipcRenderer.invoke('compute:request', dir, route, ipcOptions).then(
          (res) => {
            signal.removeEventListener('abort', onAbort);
            resolve(res);
          },
          (err) => {
            signal.removeEventListener('abort', onAbort);
            reject(err);
          }
        );
      });
    },
  },
  projects: {
    onOpenRequested: (callback) => {
      const listener = (_event: Electron.IpcRendererEvent, fromLaunch?: boolean) =>
        callback(fromLaunch === true);
      ipcRenderer.on('mpm-open-project', listener);
      // Keep the exact listener reference in this isolated world. Passing a
      // callback back through contextBridge to off() creates a different proxy.
      return () => ipcRenderer.removeListener('mpm-open-project', listener);
    },
    onSaveRequested: (callback) => {
      const listener = () => callback();
      ipcRenderer.on('particraft-save-project', listener);
      return () => ipcRenderer.removeListener('particraft-save-project', listener);
    },
    onArchiveAction: (callback) => {
      const listener = (_event: Electron.IpcRendererEvent, action: import('./projects/types').ArchiveAction) =>
        callback(action);
      ipcRenderer.on('particraft-archive', listener);
      return () => ipcRenderer.removeListener('particraft-archive', listener);
    },
    exportConversation: (workingDir, id, title, results) =>
      ipcRenderer.invoke('particraft-project:export-conversation', workingDir, id, title, results),
    openArchive: (temporary, fromLaunch) =>
      ipcRenderer.invoke('particraft-project:open', temporary, fromLaunch),
    createArchive: (name, targetFilePath) =>
      ipcRenderer.invoke('particraft-project:create', name, targetFilePath),
    autoSyncArchive: (directory) => ipcRenderer.invoke('particraft-project:auto-sync', directory),
    saveArchive: (rootPath, copy, results) => ipcRenderer.invoke('particraft-project:save', rootPath, copy, results),
    list: () => ipcRenderer.invoke('mpm-projects:list'),
    open: (rootPath, name) => ipcRenderer.invoke('mpm-projects:open', rootPath, name),
    prepare: (rootPath, options) => ipcRenderer.invoke('mpm-projects:prepare', rootPath, options),
    bind: (directory, sessionId) => ipcRenderer.invoke('mpm-projects:bind', directory, sessionId),
    resolve: (directory) => ipcRenderer.invoke('mpm-projects:resolve', directory),
    revealFile: (directory, sessionId, filePath) =>
      ipcRenderer.invoke('mpm-projects:reveal-file', directory, sessionId, filePath),
    reveal: (rootPath) => ipcRenderer.invoke('mpm-projects:reveal', rootPath),
    rename: (rootPath, name) => ipcRenderer.invoke('mpm-projects:rename', rootPath, name),
    remove: (rootPath, deleteFiles) =>
      ipcRenderer.invoke('mpm-projects:remove', rootPath, deleteFiles),
    export: (rootPath, destination) =>
      ipcRenderer.invoke('mpm-projects:export', rootPath, destination),
    revealConversation: (directory) =>
      ipcRenderer.invoke('mpm-projects:reveal-conversation', directory),
    readState: (directory, knownRevision) =>
      ipcRenderer.invoke('mpm-projects:state', directory, knownRevision),
  },
  platform: process.platform,
  arch: process.arch,
  chatImages: {
    read: (file) => ipcRenderer.invoke('chat-image:read', file),
    mediaUrl: (file) => ipcRenderer.invoke('chat-image:media-url', file),
    menu: (request) => ipcRenderer.invoke('chat-image:menu', request),
  },
  reactReady: () => ipcRenderer.send('react-ready'),
  getConfig: () => {
    if (!config || Object.keys(config).length === 0) {
      console.warn(
        'No config provided by main process. This may indicate an initialization issue.'
      );
    }
    return config;
  },
  hideWindow: () => ipcRenderer.send('hide-window'),
  directoryChooser: () => ipcRenderer.invoke('directory-chooser'),
  createChatWindow: (options?: CreateChatWindowOptions) =>
    ipcRenderer.send('create-chat-window', options || {}),
  logInfo: (txt: string) => ipcRenderer.send('logInfo', txt),
  showNotification: (data: NotificationData) => ipcRenderer.send('notify', data),
  taskbar: {
    complete: (sessionId, runId) => ipcRenderer.send('taskbar:complete', { sessionId, runId }),
    viewSession: (sessionId) => ipcRenderer.send('taskbar:view-session', sessionId),
  },
  showMessageBox: (options: MessageBoxOptions) => ipcRenderer.invoke('show-message-box', options),
  showSaveDialog: (options: SaveDialogOptions) => ipcRenderer.invoke('show-save-dialog', options),
  reloadApp: () => ipcRenderer.send('reload-app'),

  selectFileOrDirectory: (defaultPath?: string) =>
    ipcRenderer.invoke('select-file-or-directory', defaultPath),
  selectImportSessionFile: () => ipcRenderer.invoke('select-import-session-file'),
  getBinaryPath: (binaryName: string) => ipcRenderer.invoke('get-binary-path', binaryName),
  selectRecipeFile: () => ipcRenderer.invoke('select-recipe-file'),
  readProjectHints: () => ipcRenderer.invoke('read-project-hints'),
  writeProjectHints: (content: string) => ipcRenderer.invoke('write-project-hints', content),
  writeFile: (filePath: string, content: string) =>
    ipcRenderer.invoke('write-file', filePath, content),
  writeBinaryFile: (filePath: string, bytes: Uint8Array) =>
    ipcRenderer.invoke('write-binary-file', filePath, bytes),
  ensureDirectory: (dirPath: string) => ipcRenderer.invoke('ensure-directory', dirPath),
  listFiles: (dirPath: string, extension?: string) =>
    ipcRenderer.invoke('list-files', dirPath, extension),
  listDirectoryEntries: (dirPath: string) => ipcRenderer.invoke('list-directory-entries', dirPath),
  getPathForFile: (file: File) => webUtils.getPathForFile(file),
  storeFileAttachment: (name, bytes) => ipcRenderer.invoke('store-file-attachment', name, bytes),
  readStoredAttachmentImage: (filePath) =>
    ipcRenderer.invoke('read-stored-attachment-image', filePath),
  getAllowedExtensions: () => ipcRenderer.invoke('get-allowed-extensions'),
  setMenuBarIcon: (show: boolean) => ipcRenderer.invoke('set-menu-bar-icon', show),
  getMenuBarIconState: () => ipcRenderer.invoke('get-menu-bar-icon-state'),
  setZoomFactor: (factor: number) => {
    if (typeof factor !== 'number' || !Number.isFinite(factor)) return;
    const clamped = Math.min(2, Math.max(0.5, factor));
    webFrame?.setZoomFactor?.(clamped);
  },
  getZoomFactor: () => {
    return typeof webFrame?.getZoomFactor === 'function' ? webFrame.getZoomFactor() : 1;
  },
  getSetting: async <K extends SettingKey>(key: K): Promise<Settings[K]> => {
    try {
      // Check for localStorage value first (lazy migration)
      const localStorageKey = localStorageKeyMap[key];
      if (localStorageKey) {
        const rawValue = localStorage.getItem(localStorageKey);
        if (rawValue !== null) {
          const parsed = parseLocalStorageValue(key, rawValue);
          if (parsed !== null) {
            if (key === 'theme' || key === 'useSystemTheme') {
              // Old renderer-only preferences must also reach the native menus.
              await ipcRenderer.invoke('set-setting', key, parsed);
              localStorage.removeItem(localStorageKey);
            }
            return parsed;
          }
        }
      }
      return await ipcRenderer.invoke('get-setting', key);
    } catch (error) {
      console.error(`Failed to get setting '${key}', using default`, error);
      return defaultSettings[key];
    }
  },
  setSetting: async <K extends SettingKey>(key: K, value: Settings[K]): Promise<void> => {
    if (key === 'autoCheckUpdates') {
      await ipcRenderer.invoke('updates:set-auto-check', value);
      return;
    }
    // Clear any localStorage version when writing
    const localStorageKey = localStorageKeyMap[key];
    if (localStorageKey) {
      localStorage.removeItem(localStorageKey);
    }
    return ipcRenderer.invoke('set-setting', key, value);
  },
  getSecretKey: () => ipcRenderer.invoke('get-secret-key'),
  getAcpUrl: () => ipcRenderer.invoke('get-acp-url'),
  setWakelock: (enable: boolean) => ipcRenderer.invoke('set-wakelock', enable),
  getWakelockState: () => ipcRenderer.invoke('get-wakelock-state'),
  getTelemetryEnabled: () => ipcRenderer.invoke('telemetry:get-enabled'),
  setTelemetryEnabled: (enabled) => ipcRenderer.invoke('telemetry:set-enabled', enabled),
  setSpellcheck: (enable: boolean) => ipcRenderer.invoke('set-spellcheck', enable),
  getSpellcheckState: () => ipcRenderer.invoke('get-spellcheck-state'),
  openNotificationsSettings: () => ipcRenderer.invoke('open-notifications-settings'),
  isAnyWindowFocused: () => ipcRenderer.invoke('is-any-window-focused'),
  isWindowFocused: () => ipcRenderer.invoke('is-window-focused'),
  getIsFullScreen: () => ipcRenderer.invoke('get-is-fullscreen'),
  onMouseBackButtonClicked: (callback: () => void) => {
    // Wrapper that ignores the event parameter.
    const wrappedCallback = (_event: Electron.IpcRendererEvent) => callback();
    ipcRenderer.on('mouse-back-button-clicked', wrappedCallback);
    return wrappedCallback;
  },
  offMouseBackButtonClicked: (callback: () => void) => {
    ipcRenderer.removeListener('mouse-back-button-clicked', callback);
  },
  on: (
    channel: string,
    callback: (event: Electron.IpcRendererEvent, ...args: unknown[]) => void
  ) => {
    ipcRenderer.on(channel, callback);
  },
  off: (
    channel: string,
    callback: (event: Electron.IpcRendererEvent, ...args: unknown[]) => void
  ) => {
    ipcRenderer.off(channel, callback);
  },
  emit: (channel: string, ...args: unknown[]) => {
    ipcRenderer.emit(channel, ...args);
  },
  broadcastThemeChange: (themeData: {
    mode: string;
    useSystemTheme: boolean;
    theme: string;
    tokensUpdated?: boolean;
  }) => {
    ipcRenderer.send('broadcast-theme-change', themeData);
  },
  openTianixResource: (resource) => ipcRenderer.invoke('tianix:open-resource', resource),
  openExternal: (url: string): Promise<OpenExternalUrlResult> => {
    return ipcRenderer.invoke('open-external', url);
  },
  getVersion: (): string => {
    return config.PARTICRAFT_VERSION || ipcRenderer.sendSync('get-app-version') || '';
  },
  closeWindow: () => ipcRenderer.send('close-window'),
  minimizeWindow: () => ipcRenderer.send('minimize-window'),
  showApplicationMenu: (menu, anchor) => ipcRenderer.invoke('show-application-menu', menu, anchor),
  toggleMaximizeWindow: () => ipcRenderer.invoke('toggle-maximize-window'),
  isWindowMaximized: () => ipcRenderer.invoke('is-window-maximized'),
  hasAcceptedRecipeBefore: (recipe: Recipe) =>
    ipcRenderer.invoke('has-accepted-recipe-before', recipe),
  recordRecipeHash: (recipe: Recipe) => ipcRenderer.invoke('record-recipe-hash', recipe),
  openDirectoryInExplorer: (directoryPath: string) =>
    ipcRenderer.invoke('open-directory-in-explorer', directoryPath),
  launchApp: (app: PartiCraftApp) => ipcRenderer.invoke('launch-app', app),
  refreshApp: (app: PartiCraftApp) => ipcRenderer.invoke('refresh-app', app),
  closeApp: (appName: string) => ipcRenderer.invoke('close-app', appName),
  addRecentDir: (dir: string) => ipcRenderer.invoke('add-recent-dir', dir),
  listRecentDirs: () => ipcRenderer.invoke('list-recent-dirs'),
  listGitWorktreeDirs: (dir: string) => ipcRenderer.invoke('list-git-worktree-dirs', dir),
  getGitBranchInfo: (dir: string) => ipcRenderer.invoke('get-git-branch-info', dir),
  listGitBranches: (dir: string) => ipcRenderer.invoke('list-git-branches', dir),
  switchGitBranch: (dir: string, branch: string) =>
    ipcRenderer.invoke('switch-git-branch', dir, branch),
};

function getAppLocale(): unknown {
  const configured = config.PARTICRAFT_LOCALE;
  try {
    return ipcRenderer.sendSync('get-app-locale') ?? configured;
  } catch {
    return configured;
  }
}

const appConfigAPI: AppConfigAPI = {
  get: (key: string) => (key === 'PARTICRAFT_LOCALE' ? getAppLocale() : config[key]),
  getAll: () => ({
    ...config,
    PARTICRAFT_LOCALE: getAppLocale(),
  }),
};

// Expose the APIs
contextBridge.exposeInMainWorld('electron', electronAPI);
contextBridge.exposeInMainWorld('appConfig', appConfigAPI);

// Type declaration for TypeScript
declare global {
  interface Window {
    electron: ElectronAPI;
    appConfig: AppConfigAPI;
  }
}
