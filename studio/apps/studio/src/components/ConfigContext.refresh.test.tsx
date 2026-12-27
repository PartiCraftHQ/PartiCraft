import { act, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';

vi.mock('../acp/config', () => ({
  acpReadAllConfig: vi.fn().mockResolvedValue({ model: 'configured-deepseek' }),
  acpReadConfig: vi.fn(),
  acpRemoveConfig: vi.fn(),
  acpUpsertConfig: vi.fn(),
}));
vi.mock('../acp/providers', () => ({ acpListProviderDetails: vi.fn().mockResolvedValue([]) }));
vi.mock('../acp/extensions', () => ({
  getConfiguredExtensions: vi.fn().mockResolvedValue({ extensions: [], warnings: [] }),
  addConfigExtension: vi.fn(),
  removeConfigExtension: vi.fn(),
  setConfigExtensionEnabled: vi.fn(),
}));
vi.mock('./settings/extensions', () => ({
  pruneDeprecatedBundledExtensions: vi.fn(async (value: unknown) => value),
  syncBundledExtensions: vi.fn().mockResolvedValue(undefined),
}));

afterEach(() => {
  vi.doUnmock('./configurationContextValue');
  vi.unstubAllGlobals();
});

it('keeps an existing provider connected to a consumer refreshed during a conversation', async () => {
  // Vite refreshes the mixed Provider/hook module while unchanged dependencies
  // stay cached. Keep exactly that dependency boundary across two generations.
  const stableContext = await import('./configurationContextValue');
  vi.doMock('./configurationContextValue', () => stableContext);
  const first = await import('./ConfigContext');
  vi.resetModules();
  const refreshed = await import('./ConfigContext');
  function Consumer() {
    return <span>{String(refreshed.useConfig().config.model ?? 'loading')}</span>;
  }
  render(
    <first.ConfigProvider>
      <Consumer />
    </first.ConfigProvider>
  );
  expect(await screen.findByText('configured-deepseek')).toBeVisible();
  await act(async () => {});
});

it('still diagnoses a genuinely absent provider', async () => {
  const { useConfig } = await import('./ConfigContext');
  function Unwrapped() {
    useConfig();
    return null;
  }
  expect(() => render(<Unwrapped />)).toThrow('useConfig must be used within a ConfigProvider');
});

it('loads the independent agent extension inventory without synchronizing legacy extensions', async () => {
  vi.stubGlobal('appConfig', { get: (key: string) => key === 'PARTICRAFT_INDEPENDENT_AGENT' });
  const { getConfiguredExtensions } = await import('../acp/extensions');
  const { pruneDeprecatedBundledExtensions, syncBundledExtensions } =
    await import('./settings/extensions');
  vi.mocked(getConfiguredExtensions)
    .mockClear()
    .mockResolvedValueOnce({
      extensions: [],
      warnings: ['Extension inventory loaded'],
    });
  vi.mocked(pruneDeprecatedBundledExtensions).mockClear();
  vi.mocked(syncBundledExtensions).mockClear();
  const { ConfigProvider, useConfig } = await import('./ConfigContext');
  function Consumer() {
    return <span>{useConfig().extensionWarnings.join(' ')}</span>;
  }
  render(
    <ConfigProvider>
      <Consumer />
    </ConfigProvider>
  );
  expect(await screen.findByText('Extension inventory loaded')).toBeVisible();
  expect(getConfiguredExtensions).toHaveBeenCalledTimes(1);
  expect(pruneDeprecatedBundledExtensions).not.toHaveBeenCalled();
  expect(syncBundledExtensions).not.toHaveBeenCalled();
});
