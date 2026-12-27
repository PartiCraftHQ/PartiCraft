import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { IntlTestWrapper } from '../i18n/test-utils';
import { LocalMessageStorage } from './localMessageStorage';

const tempDirs: string[] = [];
let mockUserDataDir = '';

vi.mock('../tianix/solverProcess', () => ({}));
vi.mock('../main/windows', () => ({}));
vi.mock('../main/ipc', () => ({ registerIpcHandlers: vi.fn() }));
vi.mock('../main/lifecycle', () => ({ registerLifecycleHandlers: vi.fn() }));
vi.mock('../main/menu', () => ({ setupMenu: vi.fn() }));
vi.mock('../main/deeplink', () => ({ handleDeepLink: vi.fn() }));

vi.mock('electron', () => ({
  app: {
    getPath: () => mockUserDataDir,
    getAppPath: () => mockUserDataDir,
    isPackaged: false,
    getVersion: () => '1.9.16',
    setName: vi.fn(),
    setPath: vi.fn(),
    setAppUserModelId: vi.fn(),
    on: vi.fn(),
    whenReady: vi.fn(() => Promise.resolve()),
    setAsDefaultProtocolClient: vi.fn(),
    requestSingleInstanceLock: vi.fn(() => true),
  },
  BrowserWindow: { getAllWindows: () => [] },
  ipcMain: { handle: vi.fn(), on: vi.fn() },
  powerMonitor: { on: vi.fn() },
  session: {
    defaultSession: { setPermissionRequestHandler: vi.fn() },
    fromPartition: vi.fn(() => ({ webRequest: { onHeadersReceived: vi.fn() } })),
  },
}));

function makeTempDir(prefix: string): string {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), prefix));
  tempDirs.push(dir);
  return dir;
}

afterEach(() => {
  cleanup();
  localStorage.clear();
  vi.restoreAllMocks();
  while (tempDirs.length > 0) {
    fs.rmSync(tempDirs.pop()!, { recursive: true, force: true });
  }
});

describe('PartiCraft canonical storage & locale cleanliness', () => {
  it('ProjectHintsModal shows the project hints file path and when instructions apply', async () => {
    const readProjectHints = vi.fn(async () => ({
      file: '# Project notes',
      filePath: '/project/.tianixhints',
      error: null,
      found: true,
    }));
    const writeProjectHints = vi.fn(async () => true);
    const originalElectron = window.electron;
    window.electron = {
      ...originalElectron,
      readProjectHints,
      writeProjectHints,
    };

    try {
      const { ProjectHintsModal } = await import(
        '../components/settings/chat/ProjectHintsModal'
      );
      render(<ProjectHintsModal directory="/project" setIsProjectHintsModalOpen={vi.fn()} />, {
        wrapper: IntlTestWrapper,
      });

      expect(await screen.findByText('Project hints file found at /project/.tianixhints')).toBeVisible();
      expect(screen.getByText('Project instructions take effect in subsequent turns.')).toBeVisible();
      expect(readProjectHints).toHaveBeenCalledTimes(1);
    } finally {
      window.electron = originalElectron;
    }
  });

  it('RENDERER_PARTITION stays locked to persist:particraft', async () => {
    const { RENDERER_PARTITION } = await import('../main/application');
    expect(RENDERER_PARTITION).toBe('persist:particraft');
  });

  it('LocalMessageStorage persists and clears particraft-chat-history', () => {
    LocalMessageStorage.addMessage('hello mpm');
    expect(LocalMessageStorage.getRecentMessages()).toEqual(['hello mpm']);
    expect(localStorage.getItem('particraft-chat-history')).toContain('hello mpm');
    LocalMessageStorage.clearHistory();
    expect(localStorage.getItem('particraft-chat-history')).toBeNull();
  });

  it('getSettings and writeSettingsFile preserve externalAgent configuration', async () => {
    mockUserDataDir = makeTempDir('particraft-settings-');
    const settingsPath = path.join(mockUserDataDir, 'settings.json');
    fs.writeFileSync(
      settingsPath,
      JSON.stringify({
        externalAgent: { enabled: true, url: 'http://127.0.0.1:41234', secret: 'tok' },
      }),
      'utf8'
    );

    const { getSettings, writeSettingsFile } = await import('../main/settings');
    const loaded = getSettings();
    expect(loaded.externalAgent).toEqual({
      enabled: true,
      url: 'http://127.0.0.1:41234',
      secret: 'tok',
    });

    writeSettingsFile(loaded);
    const persisted = JSON.parse(fs.readFileSync(settingsPath, 'utf8')) as Record<string, unknown>;
    expect(persisted.externalAgent).toEqual({
      enabled: true,
      url: 'http://127.0.0.1:41234',
      secret: 'tok',
    });
  });

  it('all 16 locale message JSON files contain zero occurrences of retired upstream brand names', () => {
    const retiredRe = new RegExp(['goo' + 'se', 'free' + 'cad'].join('|'), 'i');
    const messagesDir = path.resolve(__dirname, '../i18n/messages');
    const files = fs.readdirSync(messagesDir).filter((f) => f.endsWith('.json'));
    expect(files.length).toBe(16);
    for (const file of files) {
      const content = fs.readFileSync(path.join(messagesDir, file), 'utf8');
      expect(content, `${file} must not contain retired brand tokens`).not.toMatch(retiredRe);
    }
  });
});
