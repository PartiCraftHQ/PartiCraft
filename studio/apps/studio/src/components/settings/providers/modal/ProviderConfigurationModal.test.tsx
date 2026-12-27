import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import {
  acpEnableProvider,
  acpRefreshProviderDetails,
  acpSaveProviderConfig,
} from '../../../../acp/providers';
import { IntlTestWrapper } from '../../../../i18n/test-utils';
import type { ProviderDetails } from '../../../../types/providers';
import ProviderConfigurationModal from './ProviderConfigurationModal';

vi.mock('../../../ModelAndProviderContext', () => ({
  useModelAndProvider: () => ({
    getCurrentModelAndProvider: vi.fn().mockResolvedValue({
      provider: 'another-provider',
      model: 'model',
    }),
  }),
}));

vi.mock('../../../../acp/providers', () => ({
  acpAuthenticateProvider: vi.fn(),
  acpDeleteCustomProvider: vi.fn(),
  acpDeleteProviderConfig: vi.fn(),
  acpEnableProvider: vi.fn(),
  acpRefreshProviderDetails: vi.fn(),
  acpSaveProviderConfig: vi.fn(),
  acpReadProviderConfig: vi.fn().mockResolvedValue([]),
}));

const oauthProvider: ProviderDetails = {
  name: 'github_copilot',
  is_configured: true,
  is_available: true,
  visible_in_setup: true,
  deprecated: false,
  provider_type: 'Builtin',
  uses_acp: false,
  metadata: {
    name: 'github_copilot',
    display_name: 'GitHub Copilot',
    description: 'GitHub Copilot models',
    default_model: 'current',
    known_models: [],
    model_doc_link: '',
    config_keys: [
      {
        name: 'GITHUB_COPILOT_OAUTH',
        required: true,
        secret: true,
        oauth_flow: true,
      },
    ],
  },
};

describe('ProviderConfigurationModal', () => {
  it('configures Z.AI Coding Plan through the standard Desktop API key form', async () => {
    const user = userEvent.setup();
    const onConfigured = vi.fn();
    const provider: ProviderDetails = {
      ...oauthProvider,
      name: 'zai_coding_plan',
      provider_type: 'Declarative',
      is_configured: false,
      supports_refresh: true,
      metadata: {
        ...oauthProvider.metadata,
        name: 'zai_coding_plan',
        display_name: 'Z.AI Coding Plan',
        default_model: 'glm-5.3',
        config_keys: [
          { name: 'ZAI_CODING_PLAN_API_KEY', required: true, secret: true, oauth_flow: false },
        ],
      },
    };
    vi.mocked(acpSaveProviderConfig).mockResolvedValue(undefined);
    render(
      <ProviderConfigurationModal
        provider={provider}
        onClose={vi.fn()}
        onConfigured={onConfigured}
      />,
      {
        wrapper: IntlTestWrapper,
      }
    );

    expect(screen.getByRole('heading', { name: /Configure Z.AI Coding Plan/ })).toBeInTheDocument();
    expect(screen.getByRole('dialog')).not.toHaveAttribute('aria-describedby');
    const apiKey = await screen.findByPlaceholderText('Your API key');
    expect(apiKey).toHaveClass('h-10', 'px-3', 'text-sm');
    await user.type(apiKey, 'test-coding-plan-key');
    await user.click(screen.getByRole('button', { name: 'Submit' }));

    await waitFor(() =>
      expect(acpSaveProviderConfig).toHaveBeenCalledWith('zai_coding_plan', [
        { key: 'ZAI_CODING_PLAN_API_KEY', value: 'test-coding-plan-key' },
      ])
    );
    expect(onConfigured).toHaveBeenCalledWith(provider);
  });

  it('shows the OAuth description only when confirming removal', async () => {
    const user = userEvent.setup();
    render(<ProviderConfigurationModal provider={oauthProvider} onClose={vi.fn()} />, {
      wrapper: IntlTestWrapper,
    });

    expect(screen.getByRole('dialog')).not.toHaveAttribute('aria-describedby');
    expect(screen.queryByText(/A browser window will open/)).toBeNull();
    await user.click(screen.getByRole('button', { name: 'Remove Configuration' }));
    expect(screen.getByRole('dialog')).toHaveAccessibleDescription(
      'This will permanently delete the current provider configuration.'
    );
  });

  it('keeps the verification-code instructions for device-code providers', () => {
    const provider = {
      ...oauthProvider,
      metadata: {
        ...oauthProvider.metadata,
        config_keys: [{ ...oauthProvider.metadata.config_keys[0], device_code_flow: true }],
      },
    };
    render(<ProviderConfigurationModal provider={provider} onClose={vi.fn()} />, {
      wrapper: IntlTestWrapper,
    });
    expect(screen.getByText(/The verification code will appear here/)).toBeVisible();
  });

  it('invalidates ACP readiness while checking again', async () => {
    const user = userEvent.setup();
    const acpProvider: ProviderDetails = {
      ...oauthProvider,
      name: 'claude-acp',
      uses_acp: true,
      metadata: {
        ...oauthProvider.metadata,
        name: 'claude-acp',
        config_keys: [],
        setup_steps: ['Install and authenticate Claude Code'],
      },
    };
    let finishSecondCheck:
      | ((value: Awaited<ReturnType<typeof acpRefreshProviderDetails>>) => void)
      | undefined;
    vi.mocked(acpRefreshProviderDetails)
      .mockResolvedValueOnce({
        provider: acpProvider,
        connectionChecked: true,
        readinessError: null,
      })
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            finishSecondCheck = resolve;
          })
      );

    render(
      <ProviderConfigurationModal
        provider={acpProvider}
        onClose={vi.fn()}
        onConfigured={vi.fn()}
      />,
      { wrapper: IntlTestWrapper }
    );

    expect(await screen.findByRole('button', { name: 'Choose model' })).toBeInTheDocument();
    expect(screen.getByRole('dialog')).toHaveAccessibleDescription(acpProvider.metadata.description);
    expect(acpRefreshProviderDetails).toHaveBeenCalledTimes(1);

    await user.click(screen.getByRole('button', { name: 'Check again' }));
    expect(screen.queryByRole('button', { name: 'Choose model' })).not.toBeInTheDocument();

    finishSecondCheck?.({
      provider: acpProvider,
      connectionChecked: true,
      readinessError: 'Authentication expired',
    });
    await waitFor(() =>
      expect(screen.getByRole('button', { name: 'Check again' })).not.toBeDisabled()
    );
  });

  it('enables and removes an available ACP provider without changing the adapter', async () => {
    const user = userEvent.setup();
    const onConfigured = vi.fn();
    const acpProvider: ProviderDetails = {
      ...oauthProvider,
      name: 'codex-acp',
      is_configured: false,
      uses_acp: true,
      metadata: {
        ...oauthProvider.metadata,
        name: 'codex-acp',
        config_keys: [],
        setup_steps: ['Install Codex ACP'],
      },
    };
    vi.mocked(acpRefreshProviderDetails).mockResolvedValue({
      provider: acpProvider,
      connectionChecked: true,
      readinessError: null,
    });
    const configuredProvider = {
      ...acpProvider,
      is_configured: true,
      metadata: {
        ...acpProvider.metadata,
        known_models: [{ name: 'gpt-5', context_limit: 0 }],
      },
    };
    let finishEnable: ((provider: ProviderDetails) => void) | undefined;
    vi.mocked(acpEnableProvider).mockImplementation(
      () =>
        new Promise((resolve) => {
          finishEnable = resolve;
        })
    );

    const view = render(
      <ProviderConfigurationModal
        provider={acpProvider}
        onClose={vi.fn()}
        onConfigured={onConfigured}
      />,
      { wrapper: IntlTestWrapper }
    );

    await user.click(await screen.findByRole('button', { name: 'Choose model' }));
    expect(acpEnableProvider).toHaveBeenCalledWith('codex-acp', expect.any(globalThis.AbortSignal));
    expect(onConfigured).not.toHaveBeenCalled();

    finishEnable?.(configuredProvider);
    await waitFor(() =>
      expect(onConfigured).toHaveBeenCalledWith(
        expect.objectContaining({
          name: 'codex-acp',
          is_configured: true,
          metadata: expect.objectContaining({
            known_models: [{ name: 'gpt-5', context_limit: 0 }],
          }),
        })
      )
    );

    view.unmount();
    vi.mocked(acpRefreshProviderDetails).mockResolvedValue({
      provider: { ...acpProvider, is_configured: true },
      connectionChecked: true,
      readinessError: null,
    });
    render(
      <ProviderConfigurationModal
        provider={{ ...acpProvider, is_configured: true }}
        onClose={vi.fn()}
        onConfigured={onConfigured}
      />,
      { wrapper: IntlTestWrapper }
    );
    expect(await screen.findByRole('button', { name: 'Remove Configuration' })).toBeInTheDocument();
  });
});
