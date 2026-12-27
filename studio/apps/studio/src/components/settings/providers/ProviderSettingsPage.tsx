import { useEffect, useState, useCallback } from 'react';
import { ScrollArea } from '../../ui/scroll-area';
import BackButton from '../../ui/BackButton';
import ProviderGrid from './ProviderGrid';
import {
  acpListSettingsProviderDetails,
  acpListSetupProviderDetails,
} from '../../../acp/providers';
import type { ProviderDetails } from '../../../types/providers';
import { defineMessages, useIntl } from '../../../i18n';

const i18n = defineMessages({
  otherProviders: {
    id: 'providerSettings.otherProviders',
    defaultMessage: 'Other providers',
  },
  configurationSettings: {
    id: 'providerSettings.configurationSettings',
    defaultMessage: 'Provider Configuration Settings',
  },
  loadingProviders: {
    id: 'providerSettings.loadingProviders',
    defaultMessage: 'Loading providers...',
  },
  loadFailed: { id: 'providerSettings.loadFailed', defaultMessage: 'Could not load providers.' },
});

interface ProviderSettingsProps {
  onClose: () => void;
  isOnboarding: boolean;
}

export default function ProviderSettings({ onClose, isOnboarding }: ProviderSettingsProps) {
  const intl = useIntl();
  return (
    <div className="h-screen w-full flex flex-col bg-background-primary text-text-primary">
      <ScrollArea className="flex-1 w-full">
        <div className="mx-auto w-full max-w-3xl px-5 pt-7">
          {/* Consistent header pattern with back button */}
          <div className="flex flex-col border-b border-border-primary pb-5">
            <div className="flex items-center pt-2 mb-1 no-drag">
              <BackButton onClick={onClose} />
            </div>
            <h1 className="pt-4 text-2xl font-medium" data-testid="provider-selection-heading">
              {isOnboarding
                ? intl.formatMessage(i18n.otherProviders)
                : intl.formatMessage(i18n.configurationSettings)}
            </h1>
          </div>
        </div>

        <div className="mx-auto w-full max-w-3xl px-5 py-6">
          <ProviderList isOnboarding={isOnboarding} />
        </div>
      </ScrollArea>
    </div>
  );
}

export function ProviderList({ isOnboarding = false }: { isOnboarding?: boolean }) {
  const intl = useIntl();
  const [loading, setLoading] = useState(true);
  const [providers, setProviders] = useState<ProviderDetails[]>([]);
  const [loadFailed, setLoadFailed] = useState(false);
  const refreshProviders = useCallback(async () => {
    setProviders(
      await (isOnboarding ? acpListSetupProviderDetails() : acpListSettingsProviderDetails())
    );
  }, [isOnboarding]);

  useEffect(() => {
    void refreshProviders()
      .catch(() => setLoadFailed(true))
      .finally(() => setLoading(false));
  }, [refreshProviders]);

  if (loading) return <div>{intl.formatMessage(i18n.loadingProviders)}</div>;
  if (loadFailed) return <p role="alert">{intl.formatMessage(i18n.loadFailed)}</p>;
  return <ProviderGrid providers={providers} refreshProviders={refreshProviders} />;
}
