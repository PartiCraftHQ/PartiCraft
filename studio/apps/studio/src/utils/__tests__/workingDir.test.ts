import { beforeEach, describe, expect, it, vi } from 'vitest';
import { getEffectiveWorkingDir, resolveWorkingDir } from '../workingDir';

describe('resolveWorkingDir', () => {
  it('uses the configured external backend directory when present', () => {
    expect(resolveWorkingDir(' /home/particraft ', 'C:\\Fixtures\\particraft', 'C:\\Fixtures\\particraft')).toBe(
      '/home/particraft'
    );
    expect(resolveWorkingDir(' ', 'C:\\work', 'C:\\Fixtures\\particraft')).toBe('C:\\work');
    expect(resolveWorkingDir(undefined, undefined, 'C:\\Fixtures\\particraft')).toBe('C:\\Fixtures\\particraft');
  });
});

describe('getEffectiveWorkingDir', () => {
  const getSettingMock = vi.fn();
  const appConfigGetMock = vi.fn();

  const mockWindow = (externalBackend: boolean, boundUrl: string, source = 'settings') => {
    appConfigGetMock.mockImplementation((key: string) => {
      if (key === 'PARTICRAFT_EXTERNAL_BACKEND') return externalBackend;
      if (key === 'PARTICRAFT_EXTERNAL_BACKEND_URL') return boundUrl;
      if (key === 'PARTICRAFT_EXTERNAL_BACKEND_SOURCE') return source;
      if (key === 'PARTICRAFT_WORKING_DIR') return '/fixtures/demo/home/workspace';
      return undefined;
    });
  };

  beforeEach(() => {
    getSettingMock.mockReset();
    appConfigGetMock.mockReset();
    (globalThis as Record<string, unknown>).window = {
      appConfig: { get: appConfigGetMock },
      electron: { getSetting: getSettingMock },
    } as unknown as typeof globalThis;
  });

  it('prefers the configured remote directory when bound to the matching external backend', async () => {
    mockWindow(true, 'http://remote:3000/');
    getSettingMock.mockResolvedValue({
      enabled: true,
      url: 'http://remote:3000',
      workingDir: ' /home/particraft/workspace ',
    });
    await expect(getEffectiveWorkingDir()).resolves.toBe('/home/particraft/workspace');
  });

  it('honors the configured remote directory for env-mode backends regardless of enabled/url', async () => {
    mockWindow(true, 'http://env-backend:3000', 'env');
    getSettingMock.mockResolvedValue({
      enabled: false,
      url: 'http://unrelated:4000',
      workingDir: '/home/particraft/workspace',
    });
    await expect(getEffectiveWorkingDir()).resolves.toBe('/home/particraft/workspace');
  });

  it('falls back to the remembered directory for env-mode backends without a configured dir', async () => {
    mockWindow(true, 'http://env-backend:3000', 'env');
    getSettingMock.mockResolvedValue({ enabled: false, workingDir: '   ' });
    await expect(getEffectiveWorkingDir()).resolves.toBe('/fixtures/demo/home/workspace');
  });

  it('ignores the remote directory when the window is bound to the local backend', async () => {
    mockWindow(false, '');
    getSettingMock.mockResolvedValue({ enabled: true, workingDir: '/home/particraft/workspace' });
    await expect(getEffectiveWorkingDir()).resolves.toBe('/fixtures/demo/home/workspace');
  });

  it('falls back to the remembered directory when the bound backend no longer matches settings', async () => {
    mockWindow(true, 'http://server-a:3000');
    getSettingMock.mockResolvedValue({
      enabled: true,
      url: 'http://server-b:3000',
      workingDir: '/home/particraft/workspace',
    });
    await expect(getEffectiveWorkingDir()).resolves.toBe('/fixtures/demo/home/workspace');
  });

  it('falls back to the remembered directory when the external backend is disabled', async () => {
    mockWindow(true, 'http://remote:3000');
    getSettingMock.mockResolvedValue({ enabled: false, workingDir: '/home/particraft/workspace' });
    await expect(getEffectiveWorkingDir()).resolves.toBe('/fixtures/demo/home/workspace');
  });

  it('falls back to the remembered directory when the remote directory is blank', async () => {
    mockWindow(true, 'http://remote:3000');
    getSettingMock.mockResolvedValue({ enabled: true, workingDir: '   ' });
    await expect(getEffectiveWorkingDir()).resolves.toBe('/fixtures/demo/home/workspace');
  });

  it('falls back to the remembered directory when the setting cannot be read', async () => {
    mockWindow(true, 'http://remote:3000');
    getSettingMock.mockRejectedValue(new Error('settings unavailable'));
    await expect(getEffectiveWorkingDir()).resolves.toBe('/fixtures/demo/home/workspace');
  });
});
