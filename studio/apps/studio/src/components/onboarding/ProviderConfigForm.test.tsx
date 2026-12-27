import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, expect, it, vi } from 'vitest';
import {
  acpConnectChatGptSubscription,
  acpReadProviderConfig,
  acpSaveProviderConfig,
} from '../../acp/providers';
import { IntlTestWrapper } from '../../i18n/test-utils';
import type { ProviderDetails } from '../../types/providers';
import ProviderConfigForm from './ProviderConfigForm';

vi.mock('../../acp/providers', () => ({
  acpConnectChatGptSubscription: vi.fn(),
  acpReadProviderConfig: vi.fn(),
  acpSaveProviderConfig: vi.fn(),
}));
vi.mock('../../hooks/useProviderDeviceCode', () => ({
  useProviderDeviceCode: () => ({ deviceCode: null, clearDeviceCode: vi.fn() }),
}));

beforeEach(() => {
  vi.clearAllMocks();
});

function mockAuthorizedAccount(provider: ProviderDetails, ...models: string[]) {
  vi.mocked(acpConnectChatGptSubscription).mockReturnValue({
    result: Promise.resolve({
      ...provider,
      is_configured: true,
      metadata: { ...provider.metadata, known_models: models.map((name) => ({ name })) },
    }),
    cancel: vi.fn(),
  });
}


it('continues setup with the first model returned by the authorized account', async () => {
  const onConfigured = vi.fn();
  const provider: ProviderDetails = {
    name: 'chatgpt_codex',
    provider_type: 'Builtin',
    is_configured: false,
    is_available: false,
    visible_in_setup: true,
    deprecated: false,
    uses_acp: false,
    metadata: {
      name: 'chatgpt_codex',
      display_name: 'GPT-Codex',
      default_model: '',
      description: '',
      model_doc_link: '',
      setup_steps: ['Run codex login'],
      config_keys: [
        { name: 'CHATGPT_CODEX_TOKEN', oauth_flow: true, required: true, secret: true },
        { name: 'CODEX_TRANSPORT', oauth_flow: false, required: false, secret: false, default: 'cli' },
        { name: 'CODEX_BIN_PATH', oauth_flow: false, required: false, secret: false },
      ],
      known_models: [],
    },
  };
  mockAuthorizedAccount(provider, 'account-first', 'account-other');
  render(<ProviderConfigForm provider={provider} onConfigured={onConfigured} />, {
    wrapper: IntlTestWrapper,
  });

  fireEvent.click(screen.getByRole('button', { name: 'Continue with ChatGPT' }));
  await waitFor(() => expect(onConfigured).toHaveBeenCalledWith('chatgpt_codex', 'account-first'));
  expect(acpConnectChatGptSubscription).toHaveBeenCalledExactlyOnceWith(false);
  expect(acpReadProviderConfig).not.toHaveBeenCalled();
  expect(acpSaveProviderConfig).not.toHaveBeenCalled();
  expect(screen.queryByRole('combobox')).not.toBeInTheDocument();
  expect(screen.queryByRole('textbox')).not.toBeInTheDocument();
  expect(screen.queryByText('Run codex login')).not.toBeInTheDocument();
});

it('lets users enter backend-declared endpoint and model overrides during first setup', async () => {
  vi.mocked(acpReadProviderConfig).mockResolvedValue([]);
  vi.mocked(acpSaveProviderConfig).mockResolvedValue(undefined);
  const onConfigured = vi.fn();
  const provider: ProviderDetails = {
    name: 'xai', provider_type: 'Builtin', is_configured: false, is_available: false,
    visible_in_setup: true, deprecated: false, uses_acp: false,
    metadata: {
      name: 'xai', display_name: 'Grok', description: '', default_model: '', model_doc_link: '',
      config_keys: [
        { name: 'XAI_API_KEY', required: true, primary: true, secret: true, oauth_flow: false },
        { name: 'BASE_URL', required: false, secret: false, oauth_flow: false },
        { name: 'MODEL', required: false, secret: false, oauth_flow: false },
      ], known_models: [],
    },
  };
  render(<ProviderConfigForm provider={provider} onConfigured={onConfigured} />, { wrapper: IntlTestWrapper });
  fireEvent.change(await screen.findByLabelText(/API Key/), { target: { value: 'fixture-token' } });
  fireEvent.click(screen.getByRole('button', { name: /Show 2 options/ }));
  fireEvent.change(screen.getByLabelText('API Host'), { target: { value: 'http://127.0.0.1:12345/v1' } });
  fireEvent.change(screen.getByLabelText('Model ID'), { target: { value: 'fixture-grok' } });
  fireEvent.click(screen.getByRole('button', { name: 'Continue' }));
  await waitFor(() => expect(acpSaveProviderConfig).toHaveBeenCalledWith('xai', [
    { key: 'XAI_API_KEY', value: 'fixture-token' },
    { key: 'BASE_URL', value: 'http://127.0.0.1:12345/v1' },
    { key: 'MODEL', value: 'fixture-grok' },
  ]));
  expect(onConfigured).toHaveBeenCalledWith('xai');
});

it('prioritizes OAuth sign-in over ACP readiness panel when chatgpt_codex also declares uses_acp', async () => {
  const onConfigured = vi.fn();
  const provider: ProviderDetails = {
    name: 'chatgpt_codex',
    provider_type: 'Builtin',
    is_configured: false,
    is_available: false,
    visible_in_setup: true,
    deprecated: false,
    uses_acp: true,
    metadata: {
      name: 'chatgpt_codex',
      display_name: 'GPT-Codex',
      default_model: '',
      description: '',
      model_doc_link: '',
      config_keys: [{ name: 'CHATGPT_CODEX_TOKEN', oauth_flow: true, required: true, secret: true }],
      known_models: [],
    },
  };
  mockAuthorizedAccount(provider, 'gpt-5-codex');
  render(<ProviderConfigForm provider={provider} onConfigured={onConfigured} />, {
    wrapper: IntlTestWrapper,
  });

  fireEvent.click(screen.getByRole('button', { name: 'Continue with ChatGPT' }));
  await waitFor(() => expect(onConfigured).toHaveBeenCalledWith('chatgpt_codex', 'gpt-5-codex'));
});
