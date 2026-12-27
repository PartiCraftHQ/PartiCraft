import { beforeEach, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import * as Popover from '@radix-ui/react-popover';
import { IntlTestWrapper } from '../../../../i18n/test-utils';
import { SwitchModelModal } from './SwitchModelModal';
import {
  acpListProviderDetails, acpRefreshProviderDetails, acpReadModelThinkingEffort,
  acpSaveServiceTier, acpSetSessionServiceTier,
} from '../../../../acp/providers';
import { notifyProviderConfigurationChanged } from '../../../../acp/providerAvailability';
import type { ProviderDetails } from '../../../../types/providers';
import { getNewChatModel, setNewChatModel } from '../../../../acp/newChatModel';
import {
  setWindowRoutingPolicy,
  getWindowRoutingPolicy,
} from '../../../../acp/windowRoutingPolicy';

const mocks = vi.hoisted(() => ({ change: vi.fn(), policy: vi.fn(), provider: vi.fn() }));
vi.mock('../../../../types/prismVisibility', () => ({ prismVisible: true }));
vi.mock('../../../ModelAndProviderContext', () => ({
  useModelAndProvider: () => ({
    currentModel: 'deepseek-flash',
    currentProvider: 'my-deepseek',
    changeModel: mocks.change,
  }),
}));
vi.mock('../../../../acp/smartRouting', () => ({ acpSetRoutingPolicy: mocks.policy }));
vi.mock('../../../../acp/providers', () => ({
  acpListProviderDetails: vi.fn(async () => [
    {
      name: 'my-deepseek',
      is_configured: true,
      is_available: true,
      metadata: { display_name: 'DeepSeek' },
    },
  ]),
  acpGetCustomProvider: vi.fn(async () => ({
    provider: { catalogProviderId: 'deepseek', engine: 'openai_compatible' },
  })),
  acpReadModelThinkingEffort: vi.fn(async () => ({
    options: [
      { value: 'off', label: 'Off' },
      { value: 'high', label: 'High' },
    ],
    currentValue: 'high',
  })),
  acpSetSessionProviderModel: mocks.provider,
  acpSetSessionServiceTier: vi.fn(async (_sid, tier) => tier),
  acpSaveServiceTier: vi.fn(async () => {}),
  assertProviderUsable: vi.fn(async () => {}),
  acpRefreshProviderDetails: vi.fn(),
  acpSaveThinkingEffort: vi.fn(async () => {}),
  acpSetSessionThinkingEffort: vi.fn(async () => {}),
}));
vi.mock('../modelInterface', () => ({
  fetchModelsForProviders: vi.fn(async () => [
    {
      provider: { name: 'my-deepseek', metadata: { display_name: 'DeepSeek' } },
      models: [
        { name: 'deepseek-flash', provider: 'my-deepseek' },
        { name: 'deepseek-v4-pro', provider: 'my-deepseek' },
      ],
    },
  ]),
}));
vi.mock('../../../../utils/analytics', () => ({ trackModelChanged: vi.fn() }));

beforeEach(() => {
  vi.clearAllMocks();
  setWindowRoutingPolicy({ policy: 'manual' });
  setNewChatModel(null);
  mocks.change.mockResolvedValue(true);
  mocks.policy.mockResolvedValue({});
});

it('offers a minimal nonmodal Smart choice for a configured custom DeepSeek ID', async () => {
  const close = vi.fn();
  setNewChatModel({ name: 'deepseek-v4-pro', provider: 'my-deepseek' });
  render(
    <Popover.Root open modal={false}>
      <Popover.Anchor>
        <button>Model</button>
      </Popover.Anchor>
      <SwitchModelModal
        sessionId="session-1"
        sessionProvider="my-deepseek"
        onClose={close}
        setView={vi.fn()}
        presentation="popover"
        popoverSize={{ width: 320, maxHeight: 400 }}
      />
    </Popover.Root>,
    { wrapper: IntlTestWrapper }
  );
  const smart = await screen.findByRole('radio', { name: /Prism/ });
  expect(screen.getAllByTestId('smart-routing-option')).toEqual([smart]);
  expect(smart.querySelector('svg')).toHaveClass('text-blue-600');
  expect(screen.getByRole('radio', { name: 'DeepSeek Flash DeepSeek' })).not.toHaveClass(
    'text-blue-600'
  );
  expect(document.querySelector('[data-radix-dialog-overlay]')).toBeNull();
  fireEvent.click(smart);
  await waitFor(() => expect(close).toHaveBeenCalled());
  expect(mocks.policy).toHaveBeenCalledWith('session-1', 'smart');
  expect(mocks.change).not.toHaveBeenCalled();
  expect(getNewChatModel()?.name).toBe('deepseek-v4-pro');
  expect(getWindowRoutingPolicy()).toEqual({ policy: 'smart', providerId: 'my-deepseek' });
});

it('does not save Smart as a future preference after the picker owner is gone', async () => {
  let resolve!: () => void;
  mocks.policy.mockReturnValue(
    new Promise<void>((done) => {
      resolve = done;
    })
  );
  const view = render(
    <SwitchModelModal
      sessionId="session-1"
      sessionProvider="my-deepseek"
      onClose={vi.fn()}
      setView={vi.fn()}
    />,
    { wrapper: IntlTestWrapper }
  );
  fireEvent.click(await screen.findByRole('radio', { name: /Prism/ }));
  await waitFor(() => expect(mocks.policy).toHaveBeenCalled());
  view.unmount();
  resolve();
  await Promise.resolve();
  expect(getWindowRoutingPolicy()).toEqual({ policy: 'manual' });
});

const accountProvider: ProviderDetails = {
  name: 'chatgpt_codex',
  is_configured: true,
  is_available: true,
  supports_refresh: true,
  inventory_updated_at: new Date().toISOString(),
  inventory_stale: false,
  visible_in_setup: true,
  deprecated: false,
  provider_type: 'Builtin',
  uses_acp: false,
  metadata: {
    name: 'chatgpt_codex',
    display_name: 'ChatGPT Codex',
    description: '',
    default_model: 'account-first',
    model_doc_link: '',
    config_keys: [],
    known_models: [{ name: 'account-first', display_name: 'Account first' }],
  },
};

it('shows the account inventory on repeated opens without a network refresh', async () => {
  vi.mocked(acpListProviderDetails)
    .mockResolvedValueOnce([accountProvider])
    .mockResolvedValueOnce([accountProvider]);
  for (let index = 0; index < 2; index++) {
    const view = render(<SwitchModelModal sessionId={null} onClose={vi.fn()} setView={vi.fn()} />, {
      wrapper: IntlTestWrapper,
    });
    expect(await screen.findByRole('radio', { name: 'Account first ChatGPT Codex' })).toBeVisible();
    view.unmount();
  }
  expect(acpRefreshProviderDetails).not.toHaveBeenCalled();
});

it('keeps a verified account inventory when its background refresh fails', async () => {
  const provider = { ...accountProvider, inventory_stale: true, last_refresh_error: 'timeout' };
  vi.mocked(acpListProviderDetails).mockResolvedValueOnce([provider]);
  vi.mocked(acpRefreshProviderDetails).mockRejectedValueOnce(new Error('timeout'));
  render(<SwitchModelModal sessionId={null} onClose={vi.fn()} setView={vi.fn()} />, {
    wrapper: IntlTestWrapper,
  });
  await waitFor(() => expect(acpRefreshProviderDetails).toHaveBeenCalled());
  expect(screen.getByRole('radio', { name: 'Account first ChatGPT Codex' })).toBeVisible();
  expect(screen.queryByText(/No available models/)).not.toBeInTheDocument();
});

it('offers retry when the inventory request fails instead of reporting no configured models', async () => {
  vi.spyOn(console, 'error').mockImplementationOnce(() => {});
  vi.mocked(acpListProviderDetails)
    .mockRejectedValueOnce(new Error('temporarily unavailable'))
    .mockResolvedValueOnce([accountProvider]);
  render(<SwitchModelModal sessionId={null} onClose={vi.fn()} setView={vi.fn()} />, {
    wrapper: IntlTestWrapper,
  });
  fireEvent.click(await screen.findByRole('button', { name: 'Retry' }));
  expect(await screen.findByRole('radio', { name: 'Account first ChatGPT Codex' })).toBeVisible();
});

it('updates recentModels setting when switching models from the composer popover', async () => {
  const close = vi.fn();
  const getSetting = vi.fn().mockResolvedValue([]);
  const setSetting = vi.fn().mockResolvedValue(undefined);
  const originalGet = window.electron.getSetting;
  const originalSet = window.electron.setSetting;
  window.electron.getSetting = getSetting;
  window.electron.setSetting = setSetting;
  try {
    render(
      <Popover.Root open modal={false}>
        <Popover.Anchor>
          <button>Model</button>
        </Popover.Anchor>
        <SwitchModelModal
          sessionId="session-1"
          sessionModel="deepseek-flash"
          sessionProvider="my-deepseek"
          onClose={close}
          setView={vi.fn()}
          presentation="popover"
          popoverSize={{ width: 320, maxHeight: 400 }}
        />
      </Popover.Root>,
      { wrapper: IntlTestWrapper }
    );
    fireEvent.click(await screen.findByRole('radio', { name: 'DeepSeek V4 Pro DeepSeek' }));
    await waitFor(() => expect(close).toHaveBeenCalled());
    expect(setSetting).toHaveBeenCalledWith('recentModels', [
      { provider: 'my-deepseek', model: 'deepseek-v4-pro' },
      { provider: 'my-deepseek', model: 'deepseek-flash' },
    ]);
  } finally {
    window.electron.getSetting = originalGet;
    window.electron.setSetting = originalSet;
  }
});

const speedCapability = {
  options: ['low', 'high', 'ultra', 'persistent'].map((value) => ({ value, label: value })),
  currentValue: 'high',
  serviceTier: {
    currentValue: 'default' as const,
    options: [{ value: 'default', label: 'Standard' }, { value: 'priority', label: 'Fast' }],
  },
};

const speedProvider = {
  name: 'chatgpt_codex', is_configured: true, is_available: true,
  metadata: { display_name: 'ChatGPT', known_models: [{ name: 'gpt' }] },
} as ProviderDetails;

function renderSpeedPicker(sessionId: string | null) {
  vi.mocked(acpListProviderDetails).mockResolvedValueOnce([speedProvider]);
  vi.mocked(acpReadModelThinkingEffort).mockResolvedValueOnce(speedCapability);
  return render(
    <SwitchModelModal sessionId={sessionId} sessionProvider="chatgpt_codex" sessionModel="gpt"
      onClose={vi.fn()} setView={vi.fn()} />,
    { wrapper: IntlTestWrapper }
  );
}

it('changes service tier for the next prompt without dimming models or exposing delegated depths', async () => {
  let finish!: () => void;
  vi.mocked(acpSaveServiceTier).mockImplementationOnce(
    () => new Promise<void>((resolve) => { finish = resolve; })
  );
  renderSpeedPicker('speed-session');
  const axis = await screen.findByTestId('service-tier-axis');
  const fast = within(axis).getByRole('button', { name: 'Fast' });
  const model = screen.getByRole('radio');
  const depth = screen.getByTestId('thinking-depth-axis');
  expect(within(depth).getAllByRole('button')).toHaveLength(2);
  expect(depth).not.toHaveTextContent(/ultra|persistent/i);
  fireEvent.click(fast);
  expect(fast).toHaveAttribute('aria-pressed', 'true');
  expect(model).toBeEnabled();
  await waitFor(() => expect(acpSaveServiceTier).toHaveBeenCalledWith('priority'));
  expect(acpSetSessionServiceTier).toHaveBeenCalledExactlyOnceWith('speed-session', 'priority');
  expect(model).toHaveTextContent('Fast');
  await act(async () => finish());
  fireEvent.click(within(axis).getByRole('button', { name: 'Standard' }));
  await waitFor(() => expect(acpSaveServiceTier).toHaveBeenLastCalledWith('default'));
  expect(model).not.toHaveTextContent('Fast');
});

it('keeps the same depth controls during an account refresh and rolls back a rejected preference', async () => {
  renderSpeedPicker(null);
  const depth = await screen.findByTestId('thinking-depth-axis');
  const standard = screen.getByRole('button', { name: 'Standard' });
  vi.mocked(acpSaveServiceTier).mockRejectedValueOnce(new Error('save failed'));
  fireEvent.click(screen.getByRole('button', { name: 'Fast' }));
  await screen.findByRole('alert');
  expect(standard).toHaveAttribute('aria-pressed', 'true');
  expect(acpSetSessionServiceTier).not.toHaveBeenCalled();
  vi.mocked(acpListProviderDetails).mockResolvedValueOnce([speedProvider]);
  let finish!: () => void;
  vi.mocked(acpReadModelThinkingEffort).mockImplementationOnce(
    () => new Promise((resolve) => { finish = () => resolve(speedCapability); })
  );
  act(() => notifyProviderConfigurationChanged());
  expect(screen.getByTestId('thinking-depth-axis')).toBe(depth);
  await act(async () => finish());
  expect(screen.getByTestId('thinking-depth-axis')).toBe(depth);
});

it('filters provider-specific hidden models and renders the selected depth inside a segment', async () => {
  localStorage.setItem('particraft.hiddenModels.my-deepseek', JSON.stringify(['deepseek-v4-pro']));
  try {
    render(<SwitchModelModal sessionId={null} onClose={vi.fn()} setView={vi.fn()} />, { wrapper: IntlTestWrapper });
    const selected = await screen.findByRole('radio', { name: 'DeepSeek Flash DeepSeek' });
    expect(selected.querySelector('.text-text-secondary')).toHaveTextContent('High');
    expect(screen.queryByText('DeepSeek V4 Pro')).toBeNull();
    expect(screen.queryByRole('slider')).toBeNull();
    expect(screen.getByTestId('thinking-depth-step-high')).toHaveAttribute('aria-pressed', 'true');
    fireEvent.click(screen.getByTestId('thinking-depth-step-off'));
    await waitFor(() => expect(mocks.change).toHaveBeenCalled());
  } finally {
    localStorage.removeItem('particraft.hiddenModels.my-deepseek');
  }
});
