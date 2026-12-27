import { useState, useEffect, useMemo } from 'react';
import { acpListSetupProviderDetails } from '../../acp/providers';
import type { ProviderDetails } from '../../types/providers';
import { Select } from '../ui/Select';
import ProviderConfigForm from './ProviderConfigForm';
import ProviderLogo from '../settings/providers/modal/subcomponents/ProviderLogo';
import { defineMessages, useIntl } from '../../i18n';
import { subscriptionName, supportedProviderName } from '../settings/providers/providerNames';

const i18n = defineMessages({
  connectProvider: {
    id: 'providerSelector.connectProvider',
    defaultMessage: 'Connect an Online Model',
  },
  connectProviderDescription: {
    id: 'providerSelector.connectProviderDescription',
    defaultMessage: 'Connect DeepSeek or another model service.',
  },
  selectProvider: {
    id: 'providerSelector.selectProvider',
    defaultMessage: 'Select a provider',
  },
  noProviders: {
    id: 'providerSelector.noProviders',
    defaultMessage: 'No matching providers',
  },
  providerCount: {
    id: 'providerSelector.providerCount',
    defaultMessage: '{count, plural, one {# provider} other {# providers}}',
  },
  providerNavigation: {
    id: 'providerSelector.providerNavigation',
    defaultMessage: 'Use the arrow keys to navigate, Enter to select and Escape to close.',
  },
});

interface ProviderOption {
  value: string;
  label: string;
  provider: ProviderDetails;
}

interface ProviderSelectorProps {
  onConfigured: (providerName: string, modelId?: string) => void | Promise<void>;
  onFirstSelection?: () => void;
}

export default function ProviderSelector({
  onConfigured,
  onFirstSelection,
}: ProviderSelectorProps) {
  const intl = useIntl();
  const [providerList, setProviderList] = useState<ProviderDetails[]>([]);
  const [selectedOption, setSelectedOption] = useState<ProviderOption | null>(null);
  const [showOnline, setShowOnline] = useState(false);

  useEffect(() => {
    const load = async () => {
      try {
        setProviderList(await acpListSetupProviderDetails());
      } catch (err) {
        console.error('Failed to fetch providers:', err);
      }
    };
    load();
  }, []);

  const options: ProviderOption[] = useMemo(() => {
    return providerList
      .map((provider) => {
        const name =
          supportedProviderName(provider.name) ?? provider.metadata.display_name ?? provider.name;
        const label =
          provider.name === 'chatgpt_codex' ? intl.formatMessage(subscriptionName) : name;
        return {
          value: provider.name,
          label,
          provider: {
            ...provider,
            metadata: { ...provider.metadata, display_name: label },
          },
        };
      })
      .sort((a, b) => a.label.localeCompare(b.label, 'en'));
  }, [intl, providerList]);

  const fuzzyFilterOption = (option: { label: string; value: string }, inputValue: string) => {
    const normalize = (s: string) => s.toLowerCase().replace(/[\s_-]/g, '');
    return (
      normalize(option.label).includes(normalize(inputValue)) ||
      normalize(option.value).includes(normalize(inputValue))
    );
  };

  const handleOwnProviderClick = () => {
    setShowOnline(true);
    onFirstSelection?.();
  };

  const handleProviderSelect = (option: ProviderOption | null) => {
    setSelectedOption(option);
    if (option) onFirstSelection?.();
  };

  const selectedProvider = selectedOption?.provider ?? null;

  return (
    <div>
      <div className="pc-onboarding-choices">
        <button
          type="button"
          className="pc-onboarding-choice col-span-full"
          aria-pressed={showOnline}
          onClick={handleOwnProviderClick}
        >
          <svg
            className="pc-onboarding-mode-icon"
            viewBox="0 0 32 32"
            fill="none"
            stroke="currentColor"
            strokeWidth="1.45"
            strokeLinecap="round"
            strokeLinejoin="round"
            aria-hidden="true"
          >
            <path d="M8 24a5.5 5.5 0 1 1 .3-11 8 8 0 0 1 15.1-1.2A6.1 6.1 0 0 1 24 24H8z" />
            <path d="m15 15-3 3 3 3m3-6 3 3-3 3" />
          </svg>
          <span className="pc-onboarding-choice-title">
            {intl.formatMessage(i18n.connectProvider)}
          </span>
          <span className="pc-onboarding-choice-description">
            {intl.formatMessage(i18n.connectProviderDescription)}
          </span>
        </button>
      </div>

      {showOnline && (
        <div className="mt-6">
          <div className="mb-4">
            <Select
              classNamePrefix="pc-provider-select"
              options={options}
              value={selectedOption}
              onChange={(option) => handleProviderSelect(option as ProviderOption | null)}
              placeholder={intl.formatMessage(i18n.selectProvider)}
              aria-label={intl.formatMessage(i18n.selectProvider)}
              noOptionsMessage={() => intl.formatMessage(i18n.noProviders)}
              screenReaderStatus={({ count }) => intl.formatMessage(i18n.providerCount, { count })}
              ariaLiveMessages={{
                guidance: ({ context }) =>
                  context === 'menu' ? intl.formatMessage(i18n.providerNavigation) : '',
                onFocus: ({ label }) => label,
                onChange: ({ label }) => label,
                onFilter: ({ resultsMessage }) => resultsMessage,
              }}
              isClearable
              isSearchable
              autoFocus
              filterOption={fuzzyFilterOption}
              formatOptionLabel={(value) => {
                const option = value as ProviderOption;
                return (
                  <span className="flex items-center gap-2">
                    <ProviderLogo providerName={option.value} compact />
                    {option.label}
                  </span>
                );
              }}
            />
          </div>

          {selectedProvider && (
            <ProviderConfigForm
              key={selectedProvider.name}
              provider={selectedProvider}
              onConfigured={onConfigured}
            />
          )}
        </div>
      )}
    </div>
  );
}
