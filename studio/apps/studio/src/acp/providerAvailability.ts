import { useSyncExternalStore } from 'react';
import { createIntl } from 'react-intl';
import { currentLocale, currentMessageLocale, defineMessages, loadMessages } from '../i18n';
import type { ProviderDetails } from '../types/providers';

let revision = 0;
const listeners = new Set<() => void>();

// Publish only invalidation, never configuration values or credentials.
export function notifyProviderConfigurationChanged() {
  revision += 1;
  listeners.forEach((listener) => listener());
}

export function subscribeProviderConfiguration(listener: () => void) {
  listeners.add(listener);
  window.addEventListener('focus', notifyProviderConfigurationChanged);
  return () => {
    listeners.delete(listener);
    if (listeners.size === 0)
      window.removeEventListener('focus', notifyProviderConfigurationChanged);
  };
}

export function useProviderConfigurationRevision() {
  return useSyncExternalStore(subscribeProviderConfiguration, () => revision);
}

export function isProviderUsable(
  provider: Pick<ProviderDetails, 'is_configured' | 'is_available'>
) {
  return provider.is_configured && provider.is_available;
}

export const providerAvailabilityMessages = defineMessages({
  unavailable: {
    id: 'providerAvailability.unavailable',
    defaultMessage:
      'This provider is no longer configured or available. Choose a configured provider in Settings.',
  },
});

export async function providerUnavailableError(): Promise<Error> {
  const intl = createIntl({
    locale: currentLocale,
    messages: await loadMessages(currentMessageLocale),
  });
  return new Error(intl.formatMessage(providerAvailabilityMessages.unavailable));
}
