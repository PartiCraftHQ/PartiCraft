/**
 * @vitest-environment jsdom
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { IntlTestWrapper } from '../../../../i18n/test-utils';
import type { ProviderDetails } from '../../../../types/providers';
import ProviderConfigurationModal from './ProviderConfigurationModal';
import {
  acpConnectChatGptSubscription,
  acpGetProviderDetails,
  acpFetchSupportedProviderModels,
  acpListProviderDetails,
  acpReadDefaults,
  acpReadProviderConfig,
  acpSaveProviderConfig,
} from '../../../../acp/providers';

vi.mock('../../../../acp/providers', () => ({
  acpAuthenticateProvider: vi.fn(),
  acpConnectChatGptSubscription: vi.fn(),
  acpDeleteCustomProvider: vi.fn(),
  acpDeleteProviderConfig: vi.fn(),
  acpReadProviderConfig: vi.fn().mockResolvedValue([]),
  acpSaveProviderConfig: vi.fn(),
  acpGetProviderDetails: vi.fn(),
  acpFetchSupportedProviderModels: vi.fn(),
  acpListProviderDetails: vi.fn(),
  acpListSetupProviderDetails: vi.fn(),
  acpReadDefaults: vi.fn(),
  acpRefreshProviderDetails: vi.fn(),
  acpSaveDefaults: vi.fn(),
}));

const { refreshCurrentModelAndProvider } = vi.hoisted(() => ({
  refreshCurrentModelAndProvider: vi.fn().mockResolvedValue(undefined),
}));

vi.mock('../../../ModelAndProviderContext', () => ({
  useModelAndProvider: () => ({
    getCurrentModelAndProvider: vi.fn().mockResolvedValue({ provider: null, model: null }),
    refreshCurrentModelAndProvider,
  }),
}));

vi.mock('../../../ConfigContext', () => ({
  useConfig: () => ({
    upsert: vi.fn().mockResolvedValue(undefined),
  }),
}));

vi.mock('../../../../hooks/useProviderDeviceCode', () => ({
  useProviderDeviceCode: () => ({
    deviceCode: null,
    clearDeviceCode: vi.fn(),
  }),
}));

const codexProvider: ProviderDetails = {
  name: 'chatgpt_codex',
  is_configured: false,
  is_available: true,
  visible_in_setup: true,
  deprecated: false,
  uses_acp: false,
  provider_type: 'Builtin',
  metadata: {
    name: 'chatgpt_codex',
    display_name: 'ChatGPT Codex',
    description: 'Sign in with ChatGPT subscription',
    default_model: 'gpt-5-codex',
    known_models: [],
    model_doc_link: '',
    config_keys: [],
  },
};

const signedInProvider = {
  ...codexProvider,
  is_configured: true,
  metadata: {
    ...codexProvider.metadata,
    known_models: [{ name: 'new-account-model' }],
  },
};

const legacyProvider = {
  ...signedInProvider,
  metadata: {
    ...signedInProvider.metadata,
    config_keys: [
      { name: 'CODEX_TRANSPORT', required: false, secret: false, oauth_flow: false, default: 'cli' },
      { name: 'CODEX_BIN_PATH', required: false, secret: false, oauth_flow: false },
    ],
    setup_steps: ['Run codex login'],
  },
};

describe('ProviderConfigurationModal ChatGPT browser OAuth', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('shows an actionable workspace rejection and lets the current account be reauthorized', async () => {
    vi.mocked(acpConnectChatGptSubscription)
      .mockImplementationOnce(() => ({
        result: Promise.reject({
          code: -32000,
          message: 'Forbidden',
          data: {
            errorCode: '3p_login_workspace_scope_denied',
            requestId: 'synthetic-request-id',
            providerId: 'chatgpt_codex',
          },
        }),
        cancel: vi.fn(),
      }))
      .mockReturnValueOnce({ result: Promise.resolve(signedInProvider), cancel: vi.fn() });

    const onConfigured = vi.fn();
    const onClose = vi.fn();
    render(
      <ProviderConfigurationModal
        provider={legacyProvider}
        onClose={onClose}
        onConfigured={onConfigured}
      />,
      { wrapper: IntlTestWrapper }
    );

    fireEvent.click(screen.getByRole('button', { name: 'Switch account' }));
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('3p_login_workspace_scope_denied');
    expect(alert).toHaveTextContent('synthetic-request-id');
    expect(alert).toHaveTextContent('workspace administrator or app owner');
    expect(alert).toHaveClass('whitespace-pre-wrap', 'break-words');
    expect(onClose).not.toHaveBeenCalled();
    expect(onConfigured).not.toHaveBeenCalled();
    expect(refreshCurrentModelAndProvider).not.toHaveBeenCalled();
    expect(screen.queryByRole('combobox')).not.toBeInTheDocument();
    expect(screen.queryByRole('textbox')).not.toBeInTheDocument();
    expect(screen.queryByText(/codex login|CLI/i)).not.toBeInTheDocument();
    expect(acpReadProviderConfig).not.toHaveBeenCalled();
    expect(acpSaveProviderConfig).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: 'Reauthorize current account' }));
    await waitFor(() => expect(onConfigured).toHaveBeenCalledExactlyOnceWith(signedInProvider));
    expect(refreshCurrentModelAndProvider).toHaveBeenCalledTimes(1);
    expect(acpConnectChatGptSubscription).toHaveBeenNthCalledWith(1, true);
    expect(acpConnectChatGptSubscription).toHaveBeenNthCalledWith(2, false);
  });

  it('waits for host cancellation before retry and ignores a late result from the cancelled attempt', async () => {
    let resolveFirst!: (provider: ProviderDetails) => void;
    let acknowledgeCancel!: (cancelled: boolean) => void;
    const firstResult = new Promise<ProviderDetails>((resolve) => { resolveFirst = resolve; });
    const cancel = vi.fn(() => new Promise<boolean>((resolve) => { acknowledgeCancel = resolve; }));
    vi.mocked(acpConnectChatGptSubscription)
      .mockReturnValueOnce({ result: firstResult, cancel })
      .mockReturnValueOnce({ result: Promise.resolve(signedInProvider), cancel: vi.fn() });
    const onConfigured = vi.fn();
    render(
      <ProviderConfigurationModal provider={legacyProvider} onClose={vi.fn()} onConfigured={onConfigured} />,
      { wrapper: IntlTestWrapper }
    );

    expect(screen.getByRole('dialog')).not.toHaveAttribute('aria-describedby');
    expect(screen.queryByText(/A browser window will open/)).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Switch account' }));
    expect(screen.getByRole('status').textContent).toBe('Complete sign-in in your browser…');
    fireEvent.click(screen.getByRole('button', { name: 'Cancel sign-in' }));
    expect(cancel).toHaveBeenCalledTimes(1);
    expect(screen.getByRole('button', { name: 'Cancelling sign-in...' })).toBeDisabled();
    expect(screen.queryByRole('button', { name: 'Switch account' })).not.toBeInTheDocument();
    acknowledgeCancel(true);

    fireEvent.click(await screen.findByRole('button', { name: 'Switch account' }));
    resolveFirst(legacyProvider);
    await waitFor(() => expect(onConfigured).toHaveBeenCalledExactlyOnceWith(signedInProvider));
    expect(acpConnectChatGptSubscription).toHaveBeenNthCalledWith(2, true);
  });

  it('refreshes an already committed login when cancellation arrives too late', async () => {
    let completeLogin!: (provider: ProviderDetails) => void;
    const result = new Promise<ProviderDetails>((resolve) => { completeLogin = resolve; });
    const cancel = vi.fn().mockResolvedValue(false);
    vi.mocked(acpConnectChatGptSubscription).mockReturnValueOnce({ result, cancel });
    const onConfigured = vi.fn();
    render(
      <ProviderConfigurationModal provider={legacyProvider} onClose={vi.fn()} onConfigured={onConfigured} />,
      { wrapper: IntlTestWrapper }
    );

    fireEvent.click(screen.getByRole('button', { name: 'Switch account' }));
    fireEvent.click(screen.getByRole('button', { name: 'Cancel sign-in' }));
    completeLogin(signedInProvider);
    await waitFor(() => expect(onConfigured).toHaveBeenCalledExactlyOnceWith(signedInProvider));
  });

  it('cancels the host attempt when the dialog closes during sign-in', () => {
    const cancel = vi.fn().mockResolvedValue(true);
    vi.mocked(acpConnectChatGptSubscription).mockReturnValueOnce({
      result: new Promise(() => {}),
      cancel,
    });
    const { unmount } = render(
      <ProviderConfigurationModal provider={codexProvider} onClose={vi.fn()} />,
      { wrapper: IntlTestWrapper }
    );
    fireEvent.click(screen.getByRole('button', { name: 'Continue with ChatGPT' }));
    unmount();
    expect(cancel).toHaveBeenCalledTimes(1);
  });
});

describe('OnboardingGuard provider verification error propagation', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
  });

  it('retains real backend verification error details instead of swallowing them silently', async () => {
    const { MemoryRouter } = await import('react-router');
    const OnboardingGuard = (await import('../../../onboarding/OnboardingGuard')).default;
    const { acpListSetupProviderDetails } = await import('../../../../acp/providers');

    vi.mocked(acpReadDefaults).mockResolvedValue({ providerId: null, modelId: null } as never);
    vi.mocked(acpListProviderDetails).mockResolvedValue([]);
    vi.mocked(acpListSetupProviderDetails).mockResolvedValue([codexProvider]);
    vi.mocked(acpConnectChatGptSubscription).mockReturnValue({
      result: Promise.resolve(signedInProvider),
      cancel: vi.fn(),
    });
    vi.mocked(acpGetProviderDetails).mockResolvedValue({
      ...codexProvider,
      is_configured: true,
    });
    vi.mocked(acpFetchSupportedProviderModels).mockRejectedValueOnce(
      new Error('HTTP 403: chatgpt.tokens.use.direct scope missing for free tier')
    );

    render(
      <MemoryRouter>
        <IntlTestWrapper>
          <OnboardingGuard>
            <div>Workspace</div>
          </OnboardingGuard>
        </IntlTestWrapper>
      </MemoryRouter>
    );

    const onlineButton = await screen.findByRole('button', { name: /Connect an Online Model/i });
    fireEvent.click(onlineButton);

    const selectInput = await screen.findByRole('combobox');
    fireEvent.mouseDown(selectInput);
    fireEvent.change(selectInput, { target: { value: 'ChatGPT' } });
    fireEvent.keyDown(selectInput, { key: 'Enter', code: 'Enter' });

    const signInButton = await screen.findByRole('button', { name: /Continue with ChatGPT/i });
    fireEvent.click(signInButton);

    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('HTTP 403: chatgpt.tokens.use.direct scope missing for free tier');
    expect(alert.className).toContain('whitespace-pre-wrap');
    expect(alert.className).toContain('break-words');
  });
});
