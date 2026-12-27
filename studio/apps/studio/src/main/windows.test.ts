import { EventEmitter } from 'node:events';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const mocks = vi.hoisted(() => ({
  getSettings: vi.fn(),
  updateSettings: vi.fn(),
  getActiveExternalBackend: vi.fn(),
  connectRemoteBackend: vi.fn(),
  startIndependentAgent: vi.fn(),
  ensureSolverPortsReady: vi.fn(),
  ensureWorkflowBridge: vi.fn(),
  leaseBackendOrigin: vi.fn(),
  trustBackendCertificate: vi.fn(),
  createLease: vi.fn(),
  createExternalLease: vi.fn(),
  attachWindowLease: vi.fn(),
  releaseWindowLease: vi.fn(),
  cleanupLease: vi.fn(),
  bindWindow: vi.fn(),
  unbindWindow: vi.fn(),
  attachTaskbar: vi.fn(),
  jobHostAttach: vi.fn(),
  dialogShowMessageBoxSync: vi.fn(),
  browserWindowCtorArgs: [] as Array<Record<string, unknown>>,
}));

class MockBrowserWindow extends EventEmitter {
  static nextId = 100;
  id: number;
  webContents = Object.assign(new EventEmitter(), {
    session: {
      setSpellCheckerLanguages: vi.fn(),
    },
    setWindowOpenHandler: vi.fn(),
    send: vi.fn(),
    mainFrame: { url: 'http://localhost:5173' },
  });
  loadURL = vi.fn();
  show = vi.fn();
  focus = vi.fn();
  isDestroyed = vi.fn(() => false);
  isVisible = vi.fn(() => true);
  isFullScreen = vi.fn(() => false);
  reload = vi.fn();

  constructor(options: Record<string, unknown>) {
    super();
    this.id = MockBrowserWindow.nextId++;
    mocks.browserWindowCtorArgs.push(options);
  }

  static getAllWindows = vi.fn(() => []);
  static fromWebContents = vi.fn(() => null);
}

vi.mock('electron', () => ({
  app: {
    isPackaged: true,
    getAppPath: () => 'C:/Apps/PartiCraft/resources/app',
    quit: vi.fn(),
  },
  BrowserWindow: MockBrowserWindow,
  dialog: { showMessageBoxSync: mocks.dialogShowMessageBoxSync },
  globalShortcut: { unregisterAll: vi.fn(), register: vi.fn() },
  Menu: { buildFromTemplate: vi.fn(() => ({})) },
  MenuItem: vi.fn(),
  nativeTheme: { shouldUseDarkColors: true },
  powerSaveBlocker: { stop: vi.fn() },
  screen: {
    getPrimaryDisplay: () => ({
      workArea: { x: 0, y: 0, width: 1920, height: 1080 },
      workAreaSize: { width: 1920, height: 1080 },
    }),
  },
  Tray: vi.fn(),
}));

vi.mock('electron-devtools-installer', () => ({
  default: vi.fn().mockResolvedValue(undefined),
  REACT_DEVELOPER_TOOLS: 'react-dev-tools',
}));

vi.mock('../desktopFileAccess', () => ({
  DesktopFileAccess: class {
    bindWindow = mocks.bindWindow;
    unbindWindow = mocks.unbindWindow;
  },
  isAuthorizedFileAccessRequest: () => true,
}));

vi.mock('../remoteBackends', () => ({
  connectRemoteBackend: mocks.connectRemoteBackend,
}));

vi.mock('../utils/csp', () => ({
  leaseBackendOrigin: mocks.leaseBackendOrigin,
}));

vi.mock('../utils/logger', () => ({
  default: { info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));

vi.mock('../utils/openExternalUrl', () => ({
  openExternalUrl: vi.fn().mockResolvedValue(undefined),
}));

vi.mock('../utils/recentDirs', () => ({
  loadRecentDirs: () => [],
}));

vi.mock('../utils/settings', () => ({
  getKeyboardShortcuts: () => ({}),
}));

vi.mock('../utils/workingDir', () => ({
  resolveWorkingDir: (extDir?: string, reqDir?: string, home?: string) =>
    extDir || reqDir || home || 'C:/work',
}));

vi.mock('../tianix/bootstrap', () => ({
  preprocessingOnly: false,
}));

vi.mock('../tianix/solverProcess', () => ({
  ensureSolverPortsReady: mocks.ensureSolverPortsReady,
}));

vi.mock('./agentProcess', () => ({
  ensureWorkflowBridge: mocks.ensureWorkflowBridge,
  agentServeLeases: {
    create: mocks.createLease,
    createExternal: mocks.createExternalLease,
    attachWindow: mocks.attachWindowLease,
    releaseWindow: mocks.releaseWindowLease,
    cleanupLease: mocks.cleanupLease,
  },
}));

vi.mock('./independentAgentProcess', () => ({
  startIndependentAgent: mocks.startIndependentAgent,
}));

vi.mock('./taskbar', () => ({
  attachTaskbar: mocks.attachTaskbar,
}));

vi.mock('./certificateTrust', () => ({
  trustBackendCertificate: mocks.trustBackendCertificate,
}));

vi.mock('./configuration', () => ({
  appConfig: { PARTICRAFT_EDITION: 'full' },
  GENERATED_SECRET: 'generated-local-secret',
  getActiveExternalBackend: mocks.getActiveExternalBackend,
  getAppUrl: () => new URL('http://localhost:5173/index.html'),
  version: '1.9.16',
}));

vi.mock('./jobs', () => ({
  jobHost: { attach: mocks.jobHostAttach },
}));

vi.mock('./lifecycle', () => ({
  quitCoordinator: { isQuitting: () => false },
}));

vi.mock('./menus', () => ({
  menuT: (s: string) => s,
}));

vi.mock('./protocol', () => ({
  pendingDeepLinks: new Map(),
  reactReadyWindows: new Set(),
}));

vi.mock('./settings', () => ({
  getConfiguredPartiCraftLocale: () => 'zh-CN',
  getSettings: mocks.getSettings,
  updateSettings: mocks.updateSettings,
}));

vi.mock('./gpuConfig', () => ({
  getGpuRenderState: () => ({ graphicsBackend: 'auto', restartRequired: false }),
}));

describe('windows createChat backend selection', () => {
  const fakeApp = {
    isPackaged: true,
    getAppPath: () => 'C:/Apps/PartiCraft/resources/app',
    quit: vi.fn(),
  } as unknown as import('electron').App;

  let previousResourcesPath: PropertyDescriptor | undefined;

  beforeEach(() => {
    vi.clearAllMocks();
    mocks.browserWindowCtorArgs.length = 0;
    previousResourcesPath = Object.getOwnPropertyDescriptor(process, 'resourcesPath');
    Object.defineProperty(process, 'resourcesPath', {
      configurable: true,
      value: 'C:/Apps/PartiCraft/resources',
    });
    mocks.getSettings.mockReturnValue({
      theme: 'dark',
      useSystemTheme: false,
      spellcheckEnabled: true,
    });
    mocks.ensureSolverPortsReady.mockResolvedValue({
      solverApiUrl: 'http://127.0.0.1:18788',
      mpmUpstreamUrl: 'http://127.0.0.1:18789',
    });
    mocks.ensureWorkflowBridge.mockResolvedValue({
      env: {
        MPM_STUDIO_BRIDGE_URL: 'http://127.0.0.1:19100',
        MPM_STUDIO_BRIDGE_TOKEN: 'bridge-token',
      },
    });
    mocks.leaseBackendOrigin.mockReturnValue({ release: vi.fn() });
    mocks.trustBackendCertificate.mockReturnValue({
      trust: { fingerprint: null },
      release: vi.fn(),
    });
    mocks.startIndependentAgent.mockResolvedValue({
      acpUrl: 'ws://127.0.0.1:19001/acp/generated-local-secret',
      workingDir: 'C:/work',
      cleanup: vi.fn().mockResolvedValue(undefined),
    });
    mocks.connectRemoteBackend.mockResolvedValue({
      ok: true,
      acpUrl: 'wss://remote-acp.example.com/acp',
    });
    mocks.createLease.mockReturnValue({ id: 'local-lease' });
    mocks.createExternalLease.mockReturnValue({ id: 'external-lease' });
    mocks.bindWindow.mockResolvedValue(undefined);
  });

  afterEach(() => {
    if (previousResourcesPath) {
      Object.defineProperty(process, 'resourcesPath', previousResourcesPath);
    } else {
      delete (process as { resourcesPath?: string }).resourcesPath;
    }
  });

  it('starts the independent Python agent when no external backend is configured', async () => {
    mocks.getActiveExternalBackend.mockReturnValue(null);

    const { createChat } = await import('./windows');
    const win = await createChat(fakeApp, { dir: 'C:/work' });

    expect(win).toBeDefined();
    expect(mocks.startIndependentAgent).toHaveBeenCalledTimes(1);
    expect(mocks.startIndependentAgent).toHaveBeenCalledWith(
      'C:/work',
      'http://localhost:5173',
      'generated-local-secret',
      {
        MPM_STUDIO_BRIDGE_URL: 'http://127.0.0.1:19100',
        MPM_STUDIO_BRIDGE_TOKEN: 'bridge-token',
      }
    );
    expect(mocks.connectRemoteBackend).not.toHaveBeenCalled();

    const webPreferences = mocks.browserWindowCtorArgs[0]?.webPreferences as {
      additionalArguments: string[];
    };
    const injectedConfig = JSON.parse(webPreferences.additionalArguments[0]) as Record<
      string,
      unknown
    >;
    expect(injectedConfig.PARTICRAFT_INDEPENDENT_AGENT).toBe(true);
    expect(injectedConfig.PARTICRAFT_EXTERNAL_BACKEND).toBe(false);
  });

  it('connects to the configured external ACP backend instead of silently masking it behind the independent agent', async () => {
    mocks.getActiveExternalBackend.mockReturnValue({
      source: 'settings',
      url: 'https://remote-acp.example.com:8443',
      secret: 'external-secret-token',
      certFingerprint: 'AA:BB:CC:DD',
      workingDir: 'C:/remote-project',
    });

    const { createChat } = await import('./windows');
    const win = await createChat(fakeApp, { dir: 'C:/work' });

    expect(win).toBeDefined();
    expect(mocks.connectRemoteBackend).toHaveBeenCalledTimes(1);
    expect(mocks.connectRemoteBackend).toHaveBeenCalledWith({
      baseUrl: 'https://remote-acp.example.com:8443',
      serverSecret: 'external-secret-token',
      pinnedHostname: 'remote-acp.example.com',
    });
    expect(mocks.startIndependentAgent).not.toHaveBeenCalled();
    expect(mocks.createExternalLease).toHaveBeenCalledTimes(1);

    const webPreferences = mocks.browserWindowCtorArgs[0]?.webPreferences as {
      additionalArguments: string[];
    };
    const injectedConfig = JSON.parse(webPreferences.additionalArguments[0]) as Record<
      string,
      unknown
    >;
    expect(injectedConfig.PARTICRAFT_INDEPENDENT_AGENT).toBe(false);
    expect(injectedConfig.PARTICRAFT_EXTERNAL_BACKEND).toBe(true);
    expect(injectedConfig.PARTICRAFT_EXTERNAL_BACKEND_URL).toBe('https://remote-acp.example.com:8443');
    expect(injectedConfig.PARTICRAFT_EXTERNAL_BACKEND_SOURCE).toBe('settings');
  });
});
