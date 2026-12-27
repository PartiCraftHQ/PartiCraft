import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { IntlTestWrapper } from '../../../i18n/test-utils';
import { DictationSettings } from './DictationSettings';

const mocks = vi.hoisted(() => ({ read: vi.fn(), upsert: vi.fn(), config: vi.fn() }));
vi.mock('../../ConfigContext', () => ({
  useConfig: () => ({ read: mocks.read, upsert: mocks.upsert, remove: vi.fn() }),
}));
vi.mock('../../../acp/dictation', async (original) => ({
  ...(await original<typeof import('../../../acp/dictation')>()),
  getDictationConfig: mocks.config,
}));
vi.mock('./MicrophoneSelector', () => ({ MicrophoneSelector: () => <p>Microphone selector</p> }));

beforeEach(() => {
  mocks.read.mockReset().mockResolvedValue(null);
  mocks.upsert.mockReset();
  mocks.config.mockReset().mockResolvedValue({
    openai: { configured: false, usesProviderConfig: true },
    groq: { configured: false, usesProviderConfig: false, configKey: 'GROQ_API_KEY' },
    elevenlabs: { configured: false, usesProviderConfig: false, configKey: 'ELEVENLABS_API_KEY' },
    model: { configured: false, usesProviderConfig: true },
  });
});

describe('dictation preferences (online-only)', () => {
  it('never renders local Whisper and defaults to Disabled when no online provider is configured', async () => {
    render(<DictationSettings />, { wrapper: IntlTestWrapper });
    expect(await screen.findByRole('button', { name: 'Disabled' })).toBeInTheDocument();
    expect(screen.queryByText(/Local Whisper/i)).not.toBeInTheDocument();
    expect(mocks.upsert).not.toHaveBeenCalled();
  });

  it('smoothly migrates legacy local preference without throwing when no online provider is configured', async () => {
    mocks.read.mockImplementation((key) =>
      Promise.resolve(key === 'voice_dictation_provider' ? 'local' : null)
    );
    render(<DictationSettings />, { wrapper: IntlTestWrapper });
    expect(await screen.findByRole('button', { name: 'Disabled' })).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(mocks.upsert).not.toHaveBeenCalled();
  });

  it('smoothly migrates legacy local preference to an available configured online provider', async () => {
    mocks.config.mockResolvedValue({
      openai: { configured: false, usesProviderConfig: true },
      groq: { configured: true, usesProviderConfig: false, configKey: 'GROQ_API_KEY' },
      elevenlabs: { configured: false, usesProviderConfig: false, configKey: 'ELEVENLABS_API_KEY' },
      model: { configured: false, usesProviderConfig: true },
    });
    mocks.read.mockImplementation((key) =>
      Promise.resolve(key === 'voice_dictation_provider' ? 'local' : null)
    );
    render(<DictationSettings />, { wrapper: IntlTestWrapper });
    expect(await screen.findByRole('button', { name: 'Groq' })).toBeInTheDocument();
    expect(screen.getByText('Microphone selector')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('retains explicit disabled preference', async () => {
    mocks.read.mockResolvedValue('');
    render(<DictationSettings />, { wrapper: IntlTestWrapper });
    await screen.findByRole('button', { name: 'Disabled' });
    expect(screen.queryByText('Microphone selector')).not.toBeInTheDocument();
  });

  it('offers only configured online voice providers while retaining a separate online setup catalog', async () => {
    mocks.config.mockResolvedValue({
      openai: { configured: false, usesProviderConfig: true },
      groq: { configured: true, usesProviderConfig: false, configKey: 'GROQ_API_KEY' },
      elevenlabs: { configured: false, usesProviderConfig: false, configKey: 'ELEVENLABS_API_KEY' },
      model: { configured: false, usesProviderConfig: true },
    });
    mocks.read.mockImplementation((key) =>
      Promise.resolve(key === 'voice_dictation_provider' ? 'groq' : null)
    );
    render(<DictationSettings />, { wrapper: IntlTestWrapper });
    const trigger = await screen.findByRole('button', { name: 'Groq' });
    await userEvent.click(trigger);
    await waitFor(() => expect(screen.getAllByRole('menuitemradio')).toHaveLength(2));
    expect(screen.queryByRole('menuitemradio', { name: /Local/i })).not.toBeInTheDocument();
    expect(screen.queryByRole('menuitemradio', { name: /OpenAI/ })).not.toBeInTheDocument();
    expect(screen.queryByRole('menuitemradio', { name: /Chat model/ })).not.toBeInTheDocument();
    expect(screen.getByRole('menuitemradio', { name: 'Groq' })).toBeInTheDocument();
    fireEvent.keyDown(document.activeElement!, { key: 'Escape' });

    fireEvent.click(screen.getByText('Configure voice providers'));
    const configureSelect = screen.getByRole('combobox', {
      name: 'Choose a provider to configure',
    });
    fireEvent.keyDown(configureSelect, { key: 'ArrowDown' });
    expect(screen.queryByRole('option', { name: /Local/i })).not.toBeInTheDocument();
    const openaiOption = screen.getByRole('option', { name: /OpenAI.*not configured/ });
    expect(openaiOption).toBeInTheDocument();
    fireEvent.click(openaiOption);
    expect(await screen.findByText(/Configure the API key in/)).toBeInTheDocument();
    expect(mocks.upsert).not.toHaveBeenCalled();
  });

  it('refuses a voice option revoked after the menu was opened', async () => {
    mocks.config.mockResolvedValue({
      openai: { configured: true, usesProviderConfig: true },
      groq: { configured: true, usesProviderConfig: false, configKey: 'GROQ_API_KEY' },
    });
    mocks.read.mockImplementation((key) =>
      Promise.resolve(key === 'voice_dictation_provider' ? 'openai' : null)
    );
    render(<DictationSettings />, { wrapper: IntlTestWrapper });
    await userEvent.click(await screen.findByRole('button', { name: 'OpenAI' }));
    const option = await screen.findByRole('menuitemradio', { name: 'Groq' });
    mocks.config.mockResolvedValue({
      openai: { configured: true, usesProviderConfig: true },
      groq: { configured: false },
    });
    await userEvent.click(option);
    expect(await screen.findByRole('alert')).toHaveTextContent('no longer configured');
    expect(mocks.upsert).not.toHaveBeenCalled();
  });
});
