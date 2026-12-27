import { useState, useEffect, useCallback } from 'react';
import { ChevronDown } from 'lucide-react';
import {
  dictationMessages,
  getDictationConfig,
  resolveEffectiveDictationProvider,
  DictationProviderStatusEntry,
} from '../../../acp/dictation';
import { useConfig } from '../../ConfigContext';
import { Input } from '../../ui/input';
import { Button } from '../../ui/button';
import { AppSelect } from '../../ui/AppSelect';
import { trackSettingToggled } from '../../../utils/analytics';
import { MicrophoneSelector } from './MicrophoneSelector';
import { ApiKeyHelp } from '../providers/modal/subcomponents/ApiKeyHelp';
import {
  DICTATION_ALLOWED_PROVIDERS,
  ONLINE_DICTATION_PROVIDERS,
} from '../../../constants/dictation';
import type { DictationProvider } from '../../../types/dictation';
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuTrigger,
} from '../../ui/dropdown-menu';
import { defineMessages, useIntl } from '../../../i18n';
import {
  providerUnavailableError,
  useProviderConfigurationRevision,
} from '../../../acp/providerAvailability';

const i18n = defineMessages({
  configureProviders: {
    id: 'dictationSettings.configureProviders',
    defaultMessage: 'Configure voice providers',
  },
  chooseProviderToConfigure: {
    id: 'dictationSettings.chooseProviderToConfigure',
    defaultMessage: 'Choose a provider to configure',
  },
  nativeAudio: {
    id: 'dictationSettings.nativeAudio',
    defaultMessage: 'Chat model (requires audio support)',
  },
  voiceDictationProvider: {
    id: 'dictationSettings.voiceDictationProvider',
    defaultMessage: 'Voice Dictation Provider',
  },
  chooseVoiceConversion: {
    id: 'dictationSettings.chooseVoiceConversion',
    defaultMessage: 'Choose an online speech-to-text provider or audio-capable chat model',
  },
  disabled: {
    id: 'dictationSettings.disabled',
    defaultMessage: 'Disabled',
  },
  notConfigured: {
    id: 'dictationSettings.notConfigured',
    defaultMessage: '(not configured)',
  },
  configureApiKey: {
    id: 'dictationSettings.configureApiKey',
    defaultMessage: 'Configure the API key in <b>{settingsPath}</b>',
  },
  configuredIn: {
    id: 'dictationSettings.configuredIn',
    defaultMessage: 'Configured in {settingsPath}',
  },
  apiKey: {
    id: 'dictationSettings.apiKey',
    defaultMessage: 'API Key',
  },
  requiredForTranscription: {
    id: 'dictationSettings.requiredForTranscription',
    defaultMessage: 'Required for transcription',
  },
  configured: {
    id: 'dictationSettings.configured',
    defaultMessage: '(Configured)',
  },
  updateApiKey: {
    id: 'dictationSettings.updateApiKey',
    defaultMessage: 'Update API Key',
  },
  addApiKey: {
    id: 'dictationSettings.addApiKey',
    defaultMessage: 'Add API Key',
  },
  removeApiKey: {
    id: 'dictationSettings.removeApiKey',
    defaultMessage: 'Remove API Key',
  },
  enterApiKey: {
    id: 'dictationSettings.enterApiKey',
    defaultMessage: 'Enter your API key',
  },
  save: {
    id: 'dictationSettings.save',
    defaultMessage: 'Save',
  },
  cancel: {
    id: 'dictationSettings.cancel',
    defaultMessage: 'Cancel',
  },
});

const PROVIDER_DISPLAY_NAMES: Record<Exclude<DictationProvider, 'model'>, string> = {
  openai: 'OpenAI',
  groq: 'Groq',
  elevenlabs: 'ElevenLabs',
};

export const DictationSettings = () => {
  const intl = useIntl();
  const [provider, setProvider] = useState<DictationProvider | null>(null);
  const [configurationProvider, setConfigurationProvider] = useState<DictationProvider | null>(null);
  const configurationRevision = useProviderConfigurationRevision();
  const [error, setError] = useState('');
  const [providerStatuses, setProviderStatuses] = useState<
    Record<string, DictationProviderStatusEntry>
  >({});
  const [preferredMic, setPreferredMic] = useState<string | null>(null);
  const [apiKey, setApiKey] = useState('');
  const [isEditingKey, setIsEditingKey] = useState(false);
  const { read, upsert, remove } = useConfig();

  const applyAllowedFilter = useCallback((value: DictationProvider | null): DictationProvider | null => {
    if (
      DICTATION_ALLOWED_PROVIDERS &&
      value &&
      !DICTATION_ALLOWED_PROVIDERS.includes(value)
    ) {
      return null;
    }
    return value;
  }, []);

  const refreshStatuses = useCallback(async () => {
    const [audioConfig, savedValue] = await Promise.all([
      getDictationConfig(),
      read('voice_dictation_provider', false),
    ]);
    setProviderStatuses(audioConfig);
    const resolved = applyAllowedFilter(resolveEffectiveDictationProvider(savedValue, audioConfig));
    setProvider(resolved);
    return { audioConfig, resolved };
  }, [applyAllowedFilter, read]);

  useEffect(() => {
    let active = true;
    const loadSettings = async () => {
      const [{ resolved }, micValue] = await Promise.all([
        refreshStatuses(),
        read('voice_dictation_preferred_mic', false),
      ]);
      if (!active) return;
      setConfigurationProvider((current) => current ?? resolved);
      setPreferredMic((micValue as string) || null);
    };

    void loadSettings().catch((e) => {
      if (active) setError(intl.formatMessage(dictationMessages.error, { detail: String(e) }));
    });
    return () => {
      active = false;
    };
  }, [read, intl, refreshStatuses]);

  useEffect(() => {
    let current = true;
    void getDictationConfig()
      .then((statuses) => {
        if (current) setProviderStatuses(statuses);
      })
      .catch((e) => {
        if (current)
          setError(intl.formatMessage(dictationMessages.error, { detail: String(e) }));
      });
    return () => {
      current = false;
    };
  }, [configurationRevision, intl]);

  const handleProviderChange = async (value: string) => {
    const newProvider = value === 'disabled' ? null : (value as DictationProvider);
    try {
      const statuses = await getDictationConfig();
      setProviderStatuses(statuses);
      if (newProvider && !statuses[newProvider]?.configured) throw await providerUnavailableError();
      await upsert('voice_dictation_provider', newProvider || '', false);
      setProvider(newProvider);
      setConfigurationProvider(newProvider);
      setError('');
      trackSettingToggled('voice_dictation', newProvider !== null);
    } catch (e) {
      setError(intl.formatMessage(dictationMessages.error, { detail: String(e) }));
    }
  };

  const handleMicChange = (deviceId: string | null) => {
    setPreferredMic(deviceId);
    void upsert('voice_dictation_preferred_mic', deviceId || '', false);
  };

  const handleSaveKey = async () => {
    if (!configurationProvider) return;
    const providerConfig = providerStatuses[configurationProvider];
    if (!providerConfig || providerConfig.usesProviderConfig) return;

    const trimmedKey = apiKey.trim();
    if (!trimmedKey) return;

    const keyName = providerConfig.configKey!;
    await upsert(keyName, trimmedKey, true);
    setApiKey('');
    setIsEditingKey(false);
    await refreshStatuses();
  };

  const handleRemoveKey = async () => {
    if (!configurationProvider) return;
    const providerConfig = providerStatuses[configurationProvider];
    if (!providerConfig || providerConfig.usesProviderConfig) return;

    const keyName = providerConfig.configKey!;
    await remove(keyName, true);
    setApiKey('');
    setIsEditingKey(false);
    await refreshStatuses();
  };

  const handleCancelEdit = () => {
    setApiKey('');
    setIsEditingKey(false);
  };

  const getProviderLabel = (p: DictationProvider | null): string => {
    if (!p) return intl.formatMessage(i18n.disabled);
    if (p === 'model') return intl.formatMessage(i18n.nativeAudio);
    return PROVIDER_DISPLAY_NAMES[p];
  };

  const configurableProviders = ONLINE_DICTATION_PROVIDERS.filter(
    (p) =>
      (!DICTATION_ALLOWED_PROVIDERS || DICTATION_ALLOWED_PROVIDERS.includes(p)) &&
      (Object.keys(providerStatuses).length === 0 || p in providerStatuses)
  );
  const visibleProviders = configurableProviders.filter((p) => providerStatuses[p]?.configured);
  const selectedProvider = provider && providerStatuses[provider]?.configured ? provider : null;

  return (
    <div className="space-y-3 pb-3">
      {error && (
        <p role="alert" className="text-sm text-text-danger">
          {error}
        </p>
      )}
      <div className="flex items-center justify-between gap-4 py-2 px-2 hover:bg-background-secondary/70 rounded-lg transition-colors">
        <div>
          <h3 className="text-sm font-medium text-text-primary">
            {intl.formatMessage(i18n.voiceDictationProvider)}
          </h3>
          <p className="text-xs text-text-secondary max-w-md mt-0.5 leading-relaxed">
            {intl.formatMessage(i18n.chooseVoiceConversion)}
          </p>
        </div>
        <DropdownMenu
          onOpenChange={(open) => {
            if (open)
              void refreshStatuses().catch((e) =>
                setError(intl.formatMessage(dictationMessages.error, { detail: String(e) }))
              );
          }}
        >
          <DropdownMenuTrigger className="flex items-center gap-2 px-3 py-1.5 text-sm border border-border-primary rounded-lg hover:border-border-tertiary transition-colors text-text-primary bg-surface-raised">
            {getProviderLabel(selectedProvider)}
            <ChevronDown className="w-4 h-4 text-text-secondary" />
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end" className="w-max min-w-[250px] max-w-[350px]">
            <DropdownMenuRadioGroup
              value={selectedProvider ?? 'disabled'}
              onValueChange={(value) => void handleProviderChange(value)}
            >
              <DropdownMenuRadioItem value="disabled">
                {intl.formatMessage(i18n.disabled)}
              </DropdownMenuRadioItem>
              {visibleProviders.map((p) => (
                <DropdownMenuRadioItem key={p} value={p}>
                  {getProviderLabel(p)}
                  {!providerStatuses[p]?.configured && (
                    <span className="text-xs ml-1 text-text-secondary">
                      {intl.formatMessage(i18n.notConfigured)}
                    </span>
                  )}
                </DropdownMenuRadioItem>
              ))}
            </DropdownMenuRadioGroup>
          </DropdownMenuContent>
        </DropdownMenu>
      </div>

      <details className="px-2">
        <summary className="text-sm cursor-pointer text-text-secondary hover:text-text-primary transition-colors">
          {intl.formatMessage(i18n.configureProviders)}
        </summary>
        <AppSelect
          size="md"
          className="mt-2 w-auto min-w-[240px]"
          aria-label={intl.formatMessage(i18n.chooseProviderToConfigure)}
          value={configurationProvider ?? ''}
          onValueChange={(value) => {
            setConfigurationProvider((value || null) as DictationProvider | null);
            setApiKey('');
            setIsEditingKey(false);
          }}
          options={[
            { value: '', label: intl.formatMessage(i18n.chooseProviderToConfigure) },
            ...configurableProviders.map((p) => ({
              value: p,
              label: `${getProviderLabel(p)}${!providerStatuses[p]?.configured ? ` ${intl.formatMessage(i18n.notConfigured)}` : ''}`,
            })),
          ]}
        />
      </details>

      {configurationProvider && providerStatuses[configurationProvider] && (
        <>
          {providerStatuses[configurationProvider].usesProviderConfig ? (
            <div className="py-2 px-2 bg-background-secondary rounded-lg">
              {!providerStatuses[configurationProvider].configured ? (
                <p className="text-xs text-text-secondary">
                  {intl.formatMessage(i18n.configureApiKey, {
                    settingsPath:
                      providerStatuses[configurationProvider].settingsPath ??
                      getProviderLabel(configurationProvider),
                    b: (chunks: React.ReactNode) => <b>{chunks}</b>,
                  })}
                </p>
              ) : (
                <p className="text-xs text-text-success">
                  {intl.formatMessage(i18n.configuredIn, {
                    settingsPath:
                      providerStatuses[configurationProvider].settingsPath ??
                      getProviderLabel(configurationProvider),
                  })}
                </p>
              )}
            </div>
          ) : (
            <div className="py-2 px-2 bg-background-secondary rounded-lg">
              <div className="mb-2">
                <h4 className="text-text-primary text-sm">{intl.formatMessage(i18n.apiKey)}</h4>
                <p className="text-xs text-text-secondary mt-[2px]">
                  {intl.formatMessage(i18n.requiredForTranscription)}
                  {providerStatuses[configurationProvider]?.configured && (
                    <span className="text-text-success ml-2">
                      {intl.formatMessage(i18n.configured)}
                    </span>
                  )}
                </p>
              </div>

              {!isEditingKey ? (
                <div className="flex gap-2 flex-wrap">
                  <Button variant="outline" size="sm" onClick={() => setIsEditingKey(true)}>
                    {providerStatuses[configurationProvider]?.configured
                      ? intl.formatMessage(i18n.updateApiKey)
                      : intl.formatMessage(i18n.addApiKey)}
                  </Button>
                  {providerStatuses[configurationProvider]?.configured && (
                    <Button variant="destructive" size="sm" onClick={handleRemoveKey}>
                      {intl.formatMessage(i18n.removeApiKey)}
                    </Button>
                  )}
                </div>
              ) : (
                <div className="space-y-2">
                  <Input
                    type="password"
                    aria-label={intl.formatMessage(i18n.apiKey)}
                    value={apiKey}
                    onChange={(e) => setApiKey(e.target.value)}
                    placeholder={intl.formatMessage(i18n.enterApiKey)}
                    className="max-w-md"
                    autoFocus
                  />
                  <ApiKeyHelp providerId={configurationProvider} />
                  <div className="flex gap-2">
                    <Button size="sm" onClick={handleSaveKey}>
                      {intl.formatMessage(i18n.save)}
                    </Button>
                    <Button variant="outline" size="sm" onClick={handleCancelEdit}>
                      {intl.formatMessage(i18n.cancel)}
                    </Button>
                  </div>
                </div>
              )}
            </div>
          )}

          <MicrophoneSelector selectedDeviceId={preferredMic} onDeviceChange={handleMicChange} />
        </>
      )}
    </div>
  );
};
