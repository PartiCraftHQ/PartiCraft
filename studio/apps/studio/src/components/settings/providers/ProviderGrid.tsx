import { useState } from 'react';
import { useProviderAccounts } from '../../../acp/providerAccounts';
import { CodexAccountLabel } from './ChatGptSubscriptionSignIn';
import { formatModelName } from '../models/predefinedModelsUtils';
import { hiddenModels, setModelVisible } from '../models/modelVisibility';
import { Switch } from '../../ui/switch';
import { ChevronRight } from 'lucide-react';
import {
  acpGetCustomProvider,
  acpUpdateCustomProviderFromRequest,
  acpDeleteCustomProvider,
} from '../../../acp/providers';
import type { ProviderDetails, UpdateCustomProviderRequest } from '../../../types/providers';
import { Dialog, DialogContent, DialogHeader, DialogTitle } from '../../ui/dialog';
import { useModelAndProvider } from '../../ModelAndProviderContext';
import { defineMessages, useIntl } from '../../../i18n';
import { errorMessage } from '../../../utils/conversionUtils';
import ProviderConfigurationModal from './modal/ProviderConfigurationModal';
import CustomProviderForm from './modal/subcomponents/forms/CustomProviderForm';
import ProviderLogo from './modal/subcomponents/ProviderLogo';
import { subscriptionName, supportedProviderName } from './providerNames';

const messages = defineMessages({
  models: { id: 'providerGrid.models', defaultMessage: 'Models' },
  configure: { id: 'providerGrid.configure', defaultMessage: 'Configure {name}' },
  configured: { id: 'providerGrid.configured', defaultMessage: 'Configured' },
  apiKey: { id: 'defaultProviderSetupForm.apiKeyLabel', defaultMessage: 'API Key' },
  chatgpt: { id: 'providerGrid.chatgpt', defaultMessage: 'Sign in with ChatGPT' },
  unavailable: { id: 'providerGrid.unavailable', defaultMessage: 'Unavailable' },
  setup: { id: 'providerGrid.setup', defaultMessage: 'Setup' },
});

export default function ProviderGrid({
  providers,
  refreshProviders,
}: {
  providers: ProviderDetails[];
  refreshProviders: () => Promise<void>;
}) {
  const intl = useIntl();
  const { currentProvider } = useModelAndProvider();
  const [configuring, setConfiguring] = useState<ProviderDetails | null>(null);
  const [custom, setCustom] = useState<Awaited<ReturnType<typeof acpGetCustomProvider>> | null>(
    null
  );
  const [opening, setOpening] = useState(false);
  const [error, setError] = useState('');
  const accounts = useProviderAccounts(providers.some((provider) => provider.is_configured));
  const rows = providers
    .map((provider) => {
      const name =
        supportedProviderName(provider.name) ?? provider.metadata.display_name ?? provider.name;
      return {
        ...provider,
        metadata: {
          ...provider.metadata,
          display_name:
            provider.name === 'chatgpt_codex' ? intl.formatMessage(subscriptionName) : name,
        },
      };
    })
    .sort((a, b) => a.metadata.display_name.localeCompare(b.metadata.display_name, 'en'));

  function close() {
    setConfiguring(null);
    setCustom(null);
  }

  function saved() {
    close();
    void refreshProviders().catch((failure) => setError(errorMessage(failure)));
  }

  async function open(provider: ProviderDetails) {
    setError('');
    if (provider.provider_type !== 'Custom') {
      setConfiguring(provider);
      return;
    }
    setOpening(true);
    try {
      const details = await acpGetCustomProvider(provider.name);
      if (details.editable) setCustom(details);
      setConfiguring(provider);
    } catch (failure) {
      if (provider.metadata.config_keys.length > 0) setConfiguring(provider);
      else setError(errorMessage(failure));
    } finally {
      setOpening(false);
    }
  }

  async function saveCustom(data: UpdateCustomProviderRequest) {
    if (!configuring) return;
    await acpUpdateCustomProviderFromRequest(configuring.name, data);
    saved();
  }

  async function removeCustom() {
    if (!configuring) return;
    await acpDeleteCustomProvider(configuring.name);
    saved();
  }

  return (
    <>
      <div className="divide-y divide-border-primary overflow-hidden rounded-xl border border-border-primary">
        {rows.map((provider) => {
          const account = accounts[provider.name];
          const details =
            provider.name === 'chatgpt_codex' && account
              ? <CodexAccountLabel account={account} />
              : account?.apiKeyConfigured
                ? [intl.formatMessage(messages.apiKey), '••••', account.host].filter(Boolean).join(' · ')
                : [account?.email || account?.name, account?.plan].filter(Boolean).join(' · ');
          return (
            <div key={provider.name} className="p-1">
              <button
                type="button"
                data-testid={`provider-card-${provider.name}`}
                disabled={opening}
                aria-label={intl.formatMessage(messages.configure, {
                  name: provider.metadata.display_name,
                })}
                onClick={() => void open(provider)}
                className="flex w-full min-h-14 items-center gap-3 rounded-lg text-text-primary px-3 py-2.5 text-left hover:bg-background-secondary focus-visible:outline-2 focus-visible:outline-accent-strong disabled:opacity-60"
              >
                <ProviderLogo providerName={provider.name} compact className="size-7" />
                <span className="min-w-0 flex-1">
                  <span className="block text-sm font-medium">
                    {provider.metadata.display_name}
                  </span>
                  <span className="block truncate text-xs text-text-secondary">
                    {(provider.is_configured && details) ||
                      intl.formatMessage(
                        provider.is_configured
                          ? provider.is_available
                            ? messages.configured
                            : messages.unavailable
                          : provider.name === 'chatgpt_codex'
                            ? messages.chatgpt
                            : provider.metadata.config_keys.some(
                                  (key) => key.secret && !key.oauth_flow
                                )
                              ? messages.apiKey
                              : messages.setup
                      )}
                  </span>
                </span>
                <ChevronRight aria-hidden="true" className="size-4 shrink-0 text-text-secondary" />
              </button>
              {provider.is_configured && provider.metadata.known_models.length > 0 && (
                <ModelVisibility provider={provider} />
              )}
            </div>
          );
        })}
      </div>
      {error && (
        <p role="alert" className="mt-3 text-sm text-text-secondary">
          {error}
        </p>
      )}
      {configuring && !custom && (
        <ProviderConfigurationModal provider={configuring} onClose={saved} onConfigured={saved} />
      )}
      {configuring && custom && (
        <Dialog
          open
          onOpenChange={(open) => {
            if (!open) close();
          }}
        >
          <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-[600px]">
            <DialogHeader>
              <ProviderLogo providerName={configuring.name} />
              <DialogTitle className="text-center">{configuring.metadata.display_name}</DialogTitle>
            </DialogHeader>
            <CustomProviderForm
              initialData={{
                engine: custom.provider.engine,
                display_name: custom.provider.displayName,
                api_url: custom.provider.apiUrl,
                base_path: custom.provider.basePath ?? undefined,
                api_key: '',
                models: custom.provider.models ?? [],
                supports_streaming: custom.provider.supportsStreaming ?? true,
                requires_auth: custom.provider.requiresAuth ?? true,
                headers: custom.provider.headers ?? undefined,
                catalog_provider_id: custom.provider.catalogProviderId ?? undefined,
                toolshim: custom.provider.toolshim,
              }}
              isEditable={custom.editable}
              isActiveProvider={currentProvider === configuring.name}
              onSubmit={saveCustom}
              onCancel={close}
              onDelete={custom.editable ? removeCustom : undefined}
            />
          </DialogContent>
        </Dialog>
      )}
    </>
  );
}

function ModelVisibility({ provider }: { provider: ProviderDetails }) {
  const intl = useIntl();
  const [hidden, setHidden] = useState(() => hiddenModels(provider.name));
  const models = provider.metadata.known_models;
  return (
    <details className="group/models pr-4 pt-2 pb-3 pl-[52px] text-sm">
      <summary className="inline-flex w-fit cursor-pointer list-none select-none items-center gap-1.5 text-xs font-medium text-text-secondary transition-colors hover:text-text-primary [&::-webkit-details-marker]:hidden">
        <ChevronRight
          aria-hidden="true"
          strokeWidth={1.75}
          className="size-3.5 shrink-0 text-text-tertiary transition-transform duration-150 group-open/models:rotate-90 group-hover/models:text-text-secondary"
        />
        {intl.formatMessage(messages.models)}
        <span className="font-mono text-xs tabular-nums text-text-tertiary">
          {models.filter(({ name }) => !hidden.has(name)).length} / {models.length}
        </span>
      </summary>
      <div className="mt-1.5 grid gap-x-8 sm:grid-cols-2">
        {models.map(({ name, display_name }) => {
          const label = formatModelName(display_name || name);
          return (
            <label
              key={name}
              className="flex min-w-0 items-center justify-between gap-2 py-1.5 text-text-primary"
            >
              <span className="truncate" title={label}>
                {label}
              </span>
              <Switch
                variant="mono"
                checked={!hidden.has(name)}
                aria-label={label}
                onCheckedChange={(visible) =>
                  setHidden(setModelVisible(provider.name, name, visible))
                }
              />
            </label>
          );
        })}
      </div>
    </details>
  );
}
