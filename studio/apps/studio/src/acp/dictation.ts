import type { DictationProviderStatusEntry } from '@tianix/agent-client';
import { getAcpClient } from './acpConnection';
import { ONLINE_DICTATION_PROVIDERS } from '../constants/dictation';
import type { DictationProvider } from '../types/dictation';
import { defineMessages } from '../i18n';
import { providerUnavailableError } from './providerAvailability';

export const dictationMessages = defineMessages({
  disabled: {
    id: 'dictation.disabled',
    defaultMessage: 'Enable dictation in Settings to record audio.',
  },
  setup: {
    id: 'dictation.setup',
    defaultMessage: 'Configure an online voice provider in voice settings.',
  },
  unavailable: {
    id: 'dictation.unavailable',
    defaultMessage: 'The selected voice provider is unavailable. Check your API key or model settings.',
  },
  permission: {
    id: 'dictation.permission',
    defaultMessage:
      'Microphone access was denied. Allow microphone access in Windows privacy settings and try again.',
  },
  device: {
    id: 'dictation.device',
    defaultMessage:
      'The selected microphone is unavailable. Choose an available device in voice settings.',
  },
  busy: {
    id: 'dictation.busy',
    defaultMessage:
      'The microphone could not be opened. Check whether another application is using it.',
  },
  error: { id: 'dictation.error', defaultMessage: 'Voice input failed: {detail}' },
  noSpeech: {
    id: 'dictation.noSpeech',
    defaultMessage: 'No speech was recognized. Check the microphone and try again.',
  },
});

const VALID_ONLINE_PROVIDERS = new Set<string>(ONLINE_DICTATION_PROVIDERS);

export function isLegacyLocalDictationPreference(value: unknown): boolean {
  return typeof value === 'string' && value.trim().toLowerCase() === 'local';
}

/**
 * Resolve persisted `voice_dictation_provider` to a supported online provider.
 * Legacy `'local'` Whisper values and empty/unset values resolve cleanly to `null`.
 */
export function resolveDictationProvider(value: unknown): DictationProvider | null {
  if (typeof value !== 'string') return null;
  const trimmed = value.trim();
  return VALID_ONLINE_PROVIDERS.has(trimmed) ? (trimmed as DictationProvider) : null;
}

/**
 * Resolve persisted preference against currently configured online providers.
 * If a legacy `'local'` preference is encountered, smoothly migrate to the first
 * configured online provider if available, or `null` (unconfigured) without error.
 */
export function resolveEffectiveDictationProvider(
  value: unknown,
  providers: DictationProviders
): DictationProvider | null {
  const direct = resolveDictationProvider(value);
  if (direct) return direct;
  if (isLegacyLocalDictationPreference(value)) {
    const fallback = ONLINE_DICTATION_PROVIDERS.find((candidate) => providers[candidate]?.configured);
    return fallback ?? null;
  }
  return null;
}

export function microphoneErrorMessage(error: unknown) {
  const name = error && typeof error === 'object' && 'name' in error ? error.name : '';
  if (name === 'NotAllowedError' || name === 'SecurityError') return dictationMessages.permission;
  if (name === 'NotFoundError' || name === 'OverconstrainedError') return dictationMessages.device;
  if (name === 'NotReadableError' || name === 'AbortError') return dictationMessages.busy;
  return dictationMessages.error;
}

export type { DictationProviderStatusEntry };

export type DictationProviders = Record<string, DictationProviderStatusEntry>;

export async function getDictationConfig(): Promise<DictationProviders> {
  const client = await getAcpClient();
  const response = await client.particraft.dictationConfig_unstable({});
  const raw = response.providers ?? {};
  const onlineOnly: DictationProviders = {};
  for (const [key, entry] of Object.entries(raw)) {
    if (VALID_ONLINE_PROVIDERS.has(key)) {
      onlineOnly[key] = entry;
    }
  }
  return onlineOnly;
}

export async function transcribeDictation(
  audio: string,
  mimeType: string,
  provider: string
): Promise<string> {
  if (!VALID_ONLINE_PROVIDERS.has(provider)) {
    throw await providerUnavailableError();
  }
  if (!(await getDictationConfig())[provider]?.configured) throw await providerUnavailableError();
  const client = await getAcpClient();
  const response = await client.particraft.dictationTranscribe_unstable({ audio, mimeType, provider });
  return response.text;
}
