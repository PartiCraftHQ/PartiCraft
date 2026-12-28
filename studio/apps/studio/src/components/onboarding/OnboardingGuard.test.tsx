import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import OnboardingGuard from './OnboardingGuard';
import { IntlTestWrapper } from '../../i18n/test-utils';
import {
  acpFetchSupportedProviderModels,
  acpGetProviderDetails,
  acpListProviderDetails,
  acpReadDefaults,
  acpSaveDefaults,
} from '../../acp/providers';
import type { CudaSetupTask, EnvironmentReport } from '../../compute/types';
import type { ProviderDetails } from '../../types/providers';

const { navigate, config, upsert } = vi.hoisted(() => ({
  navigate: vi.fn(),
  config: {} as { telemetry_enabled?: boolean },
  upsert: vi.fn().mockResolvedValue(undefined),
}));
vi.mock('react-router', () => ({ useNavigate: () => navigate }));
vi.mock('../ConfigContext', () => ({ useConfig: () => ({ config, upsert }) }));
vi.mock('../ModelAndProviderContext', () => ({
  useModelAndProvider: () => ({ refreshCurrentModelAndProvider: vi.fn() }),
}));
vi.mock('../../acp/providers', () => ({
  acpGetProviderDetails: vi.fn(),
  acpFetchSupportedProviderModels: vi.fn(),
  acpListProviderDetails: vi.fn(),
  acpReadDefaults: vi.fn(),
  acpRefreshProviderDetails: vi.fn(),
  acpSaveDefaults: vi.fn(),
}));
vi.mock('./ProviderSelector', () => ({
  default: ({ onConfigured }: { onConfigured: (name: string) => Promise<void> }) => (
    <button type="button" onClick={() => void onConfigured('custom_deepseek')}>
      Online provider setup
    </button>
  ),
}));
vi.mock('../../utils/analytics', () => ({
  trackOnboardingStarted: vi.fn(),
  trackOnboardingCompleted: vi.fn(),
  trackOnboardingProviderSelected: vi.fn(),
  trackTelemetryPreference: vi.fn(),
  setTelemetryEnabled: vi.fn(),
}));

const provider: ProviderDetails = {
  name: 'custom_deepseek',
  is_configured: true,
  is_available: true,
  visible_in_setup: true,
  deprecated: false,
  provider_type: 'Custom',
  uses_acp: false,
  metadata: {
    name: 'custom_deepseek',
    display_name: 'DeepSeek',
    default_model: 'deepseek-flash',
    description: '',
    model_doc_link: '',
    known_models: [],
    config_keys: [],
  },
};
const ready: EnvironmentReport = {
  graphics: 'software',
  results: 'ready',
  freeDiskBytes: 64 * 2 ** 30,
  solver: 'not-configured',
  cuda: 'ready',
};
const checkEnvironment = vi.fn<() => Promise<EnvironmentReport>>();
const startCudaSetup = vi.fn<() => Promise<CudaSetupTask>>();
const originalElectron = window.electron;

function renderGuard() {
  return render(
    <IntlTestWrapper>
      <OnboardingGuard>
        <div>Workspace ready</div>
      </OnboardingGuard>
    </IntlTestWrapper>
  );
}

beforeEach(() => {
  vi.stubGlobal('appConfig', { get: () => undefined });
  config.telemetry_enabled = false;
  window.electron = {
    ...originalElectron,
    getTelemetryEnabled: vi.fn().mockResolvedValue(null),
    setTelemetryEnabled: vi.fn().mockResolvedValue(undefined),
    compute: { ...originalElectron.compute, checkEnvironment, startCudaSetup },
  };
  vi.mocked(acpReadDefaults).mockResolvedValue({ providerId: null, modelId: null });
  vi.mocked(acpListProviderDetails).mockResolvedValue([provider]);
  vi.mocked(acpGetProviderDetails).mockResolvedValue(provider);
  vi.mocked(acpFetchSupportedProviderModels).mockResolvedValue(['deepseek-flash']);
  vi.mocked(acpSaveDefaults).mockResolvedValue(undefined);
  checkEnvironment.mockResolvedValue(ready);
});

afterEach(() => {
  cleanup();
  localStorage.clear();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  window.electron = originalElectron;
  vi.resetAllMocks();
});

describe('Telemetry preference migration', () => {
  it.each([true, false])('migrates the saved choice %s once after setup', async (enabled) => {
    localStorage.setItem('particraft.onboarding.completed', 'true');
    config.telemetry_enabled = enabled;
    renderGuard();
    await screen.findByText('Workspace ready');
    expect(window.electron.setTelemetryEnabled).toHaveBeenCalledTimes(1);
    expect(window.electron.setTelemetryEnabled).toHaveBeenCalledWith(enabled);
  });

  it.each([true, false])('preserves the current desktop choice %s', async (enabled) => {
    localStorage.setItem('particraft.onboarding.completed', 'true');
    config.telemetry_enabled = !enabled;
    vi.mocked(window.electron.getTelemetryEnabled).mockResolvedValue(enabled);
    renderGuard();
    await screen.findByText('Workspace ready');
    expect(window.electron.getTelemetryEnabled).toHaveBeenCalledTimes(1);
    expect(window.electron.setTelemetryEnabled).not.toHaveBeenCalled();
  });

  it('ignores the default false before setup finishes', async () => {
    renderGuard();
    await screen.findByRole('button', { name: 'Online provider setup' });
    expect(window.electron.getTelemetryEnabled).not.toHaveBeenCalled();
    expect(window.electron.setTelemetryEnabled).not.toHaveBeenCalled();
  });

  it('waits for the saved choice to load', async () => {
    localStorage.setItem('particraft.onboarding.completed', 'true');
    delete config.telemetry_enabled;
    renderGuard();
    await screen.findByText('Workspace ready');
    expect(window.electron.getTelemetryEnabled).not.toHaveBeenCalled();
  });

  it('skips the pending write after unmount', async () => {
    localStorage.setItem('particraft.onboarding.completed', 'true');
    renderGuard().unmount();
    await Promise.resolve();
    expect(window.electron.setTelemetryEnabled).not.toHaveBeenCalled();
  });
});

describe('PartiCraft first launch', () => {
  it('requires AI setup despite a legacy local-mode preference', async () => {
    localStorage.setItem('particraft.onboarding.local-workspace', 'true');
    renderGuard();

    expect(await screen.findByRole('button', { name: 'Online provider setup' })).toBeTruthy();
    expect(screen.queryByRole('button', { name: /local workspace/i })).toBeNull();
    expect(screen.queryByText('Workspace ready')).toBeNull();
    expect(checkEnvironment).not.toHaveBeenCalled();
  });

  it('requires a successful environment check after AI setup and remembers completion', async () => {
    let completeCheck!: (value: EnvironmentReport) => void;
    checkEnvironment.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          completeCheck = resolve;
        })
    );
    const view = renderGuard();
    fireEvent.click(await screen.findByRole('button', { name: 'Online provider setup' }));

    expect(await screen.findByText('Connected to DeepSeek')).toBeTruthy();
    expect(acpSaveDefaults).toHaveBeenCalledWith('custom_deepseek', 'deepseek-flash');
    const enter = screen.getByRole<HTMLButtonElement>('button', { name: 'Get Started' });
    expect(enter.disabled).toBe(true);
    expect(screen.queryByText('Workspace ready')).toBeNull();
    await act(() => completeCheck(ready));

    expect(enter.disabled).toBe(false);
    expect(screen.getByText('Computing environment is ready')).toBeTruthy();
    expect(screen.queryByText('Free space for project data')).toBeNull();
    fireEvent.click(enter);
    expect(await screen.findByText('Workspace ready')).toBeTruthy();
    view.unmount();

    renderGuard();
    expect(screen.getByText('Workspace ready')).toBeTruthy();
    expect(acpReadDefaults).toHaveBeenCalledTimes(1);
    expect(checkEnvironment).toHaveBeenCalledTimes(1);
  });

  it('checks credentials and environment even with startup provider and model defaults', async () => {
    vi.stubGlobal('appConfig', {
      get: (key: string) =>
        ({
          PARTICRAFT_DEFAULT_PROVIDER: 'custom_deepseek',
          PARTICRAFT_DEFAULT_MODEL: 'deepseek-flash',
        })[key],
    });
    renderGuard();
    expect(screen.queryByText('Workspace ready')).toBeNull();
    expect(await screen.findByText('Computing environment is ready')).toBeTruthy();
    expect(acpFetchSupportedProviderModels).toHaveBeenCalledWith(
      'custom_deepseek',
      expect.anything()
    );
  });

  it('does not accept previously saved credentials after connection verification fails', async () => {
    vi.mocked(acpReadDefaults).mockResolvedValue({
      providerId: 'custom_deepseek',
      modelId: 'deepseek-flash',
    });
    vi.mocked(acpFetchSupportedProviderModels).mockRejectedValue(new Error('Unauthorized'));
    renderGuard();
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'Could not verify this AI configuration.'
    );
    expect(screen.queryByText('Workspace ready')).toBeNull();
    expect(checkEnvironment).not.toHaveBeenCalled();
  });

  it('blocks an environment error and a report with missing essential runtime until recheck passes', async () => {
    vi.mocked(acpReadDefaults).mockResolvedValue({
      providerId: 'custom_deepseek',
      modelId: 'deepseek-flash',
    });
    checkEnvironment
      .mockRejectedValueOnce(new Error('Unreachable'))
      .mockResolvedValueOnce({ ...ready, graphics: 'missing' });
    renderGuard();

    expect(await screen.findByText(/could not finish the environment check/i)).toBeTruthy();
    const enter = screen.getByRole<HTMLButtonElement>('button', { name: 'Get Started' });
    expect(enter.disabled).toBe(true);
    fireEvent.click(screen.getByRole('button', { name: 'Check again' }));
    expect(await screen.findByText('Computing environment is unavailable')).toBeTruthy();
    expect(enter.disabled).toBe(true);
    expect(localStorage.getItem('particraft.onboarding.completed')).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: 'Check again' }));
    expect(await screen.findByText('Computing environment is ready')).toBeTruthy();
    expect(enter.disabled).toBe(false);
  });

  it('lets users continue without CUDA on unsupported hardware even without a usable viewport', async () => {
    checkEnvironment.mockResolvedValue({ ...ready, cuda: 'unsupported', graphics: 'unavailable' });
    renderGuard();
    fireEvent.click(await screen.findByRole('button', { name: 'Online provider setup' }));

    expect(await screen.findByText('Computing environment has limited functionality')).toBeTruthy();
    expect(screen.getByText(/CUDA requires a compatible NVIDIA GPU/)).toBeTruthy();
    expect(screen.queryByTestId('onboarding-cuda-download')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Get Started' }));
    expect(await screen.findByText('Workspace ready')).toBeTruthy();
    expect(startCudaSetup).not.toHaveBeenCalled();
  });

  it('allows retry and entry to the workspace while showing actual background progress', async () => {
    checkEnvironment.mockResolvedValue({ ...ready, cuda: 'missing' });
    startCudaSetup.mockRejectedValueOnce(new Error('Offline')).mockResolvedValueOnce({
      id: 'first-cuda-setup',
      state: 'running',
      phase: 'downloading',
      downloaded: 50,
      total: 100,
      percent: 50,
      activeMirror: 'aliyun-cn',
    });
    renderGuard();
    fireEvent.click(await screen.findByRole('button', { name: 'Online provider setup' }));

    fireEvent.click(await screen.findByTestId('onboarding-cuda-download'));
    expect(await screen.findByText(/CUDA setup failed/)).toBeTruthy();
    expect(
      screen.getByRole<HTMLButtonElement>('button', { name: 'Skip for now, enter workspace' })
        .disabled
    ).toBe(false);
    await act(() => fireEvent.click(screen.getByTestId('onboarding-cuda-download')));
    expect(startCudaSetup).toHaveBeenCalledTimes(2);
    expect(screen.queryByTestId('onboarding-cuda-download')).toBeNull();
    expect(screen.getByRole('progressbar', { value: { now: 50 } })).toBeTruthy();
    expect(screen.getByTestId('cuda-active-mirror')).toHaveTextContent('Aliyun mirror');
    fireEvent.click(screen.getByRole('button', { name: 'Get Started' }));
    expect(await screen.findByText('Workspace ready')).toBeTruthy();
  });

  it('allows retry after a stalled startup check and never opens projects during the wait', async () => {
    vi.useFakeTimers();
    vi.mocked(acpReadDefaults).mockImplementationOnce(() => new Promise(() => {}));
    renderGuard();
    expect(screen.getByRole('heading', { name: 'Checking AI setup…' })).toBeTruthy();
    expect(screen.queryByText('Workspace ready')).toBeNull();
    await act(() => vi.advanceTimersByTimeAsync(65_000));
    expect(screen.getByRole('button', { name: 'Retry' })).toBeTruthy();
    await act(() => fireEvent.click(screen.getByRole('button', { name: 'Retry' })));
    expect(screen.getByRole('button', { name: 'Online provider setup' })).toBeTruthy();
  });

  it('does not show a false error alert on first launch when an env default provider is unconfigured', async () => {
    vi.stubGlobal('appConfig', {
      get: (key: string) =>
        ({
          PARTICRAFT_DEFAULT_PROVIDER: 'openai',
          PARTICRAFT_DEFAULT_MODEL: 'gpt-4o',
        })[key],
    });
    const unconfiguredOpenAi: ProviderDetails = {
      ...provider,
      name: 'openai',
      is_configured: false,
      metadata: { ...provider.metadata, name: 'openai', display_name: 'OpenAI' },
    };
    vi.mocked(acpReadDefaults).mockResolvedValue({ providerId: null, modelId: null });
    vi.mocked(acpGetProviderDetails).mockResolvedValue(unconfiguredOpenAi);
    vi.mocked(acpListProviderDetails).mockResolvedValue([unconfiguredOpenAi]);

    renderGuard();

    expect(await screen.findByRole('button', { name: 'Online provider setup' })).toBeTruthy();
    expect(screen.queryByRole('alert')).toBeNull();
    expect(screen.queryByText(/Could not verify this AI configuration/i)).toBeNull();
    expect(checkEnvironment).not.toHaveBeenCalled();
  });

  it('centers "Skip for now" and forces computing environment verification before entering workspace', async () => {
    vi.stubGlobal('appConfig', {
      get: (key: string) => (key === 'PARTICRAFT_INDEPENDENT_AGENT' ? true : undefined),
    });
    let completeCheck!: (value: EnvironmentReport) => void;
    checkEnvironment.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          completeCheck = resolve;
        })
    );

    renderGuard();

    // Wait for welcome (provider) screen before querying Skip for now
    expect(await screen.findByRole('button', { name: 'Online provider setup' })).toBeTruthy();
    const skipButton = screen.getByRole('button', { name: 'Skip for now' });
    expect(skipButton).toBeTruthy();
    expect(skipButton.parentElement?.className).toContain('justify-center');
    expect(screen.queryByRole('button', { name: /Open local project/i })).toBeNull();

    fireEvent.click(skipButton);

    // Must NOT enter workspace directly; must enter environment check stage first
    expect(screen.queryByText('Workspace ready')).toBeNull();
    expect(
      await screen.findByText(/AI setup skipped/i)
    ).toBeTruthy();
    const enter = screen.getByRole<HTMLButtonElement>('button', { name: 'Get Started' });
    expect(enter.disabled).toBe(true);
    expect(checkEnvironment).toHaveBeenCalledTimes(1);

    await act(() => completeCheck(ready));
    expect(enter.disabled).toBe(false);
    expect(screen.getByText('Computing environment is ready')).toBeTruthy();

    fireEvent.click(enter);
    expect(await screen.findByText('Workspace ready')).toBeTruthy();
  });
});
