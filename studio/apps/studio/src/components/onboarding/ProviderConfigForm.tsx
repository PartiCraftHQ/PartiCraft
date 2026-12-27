import { useState } from 'react';
import { acpAuthenticateProvider } from '../../acp/providers';
import { formatAcpError } from '../../acp/errors';
import { useProviderDeviceCode } from '../../hooks/useProviderDeviceCode';
import type { ProviderDetails } from '../../types/providers';
import DefaultProviderSetupForm, {
  ConfigInput,
} from '../settings/providers/modal/subcomponents/forms/DefaultProviderSetupForm';
import { providerConfigSubmitHandler } from '../settings/providers/modal/subcomponents/handlers/DefaultSubmitHandler';
import ProviderLogo from '../settings/providers/modal/subcomponents/ProviderLogo';
import ChatGptSubscriptionSignIn from '../settings/providers/ChatGptSubscriptionSignIn';
import AcpReadinessPanel from '../settings/providers/AcpReadinessPanel';
import { Button } from '../ui/button';
import { LogIn } from 'lucide-react';
import { defineMessages, useIntl } from '../../i18n';

type OnConfigured = (name: string, modelId?: string) => void | Promise<void>;

const i18n = defineMessages({
  codexDescription: {
    id: 'providerConfigForm.codexDescription',
    defaultMessage: 'Use the models available with your ChatGPT plan.',
  },
  noSubscriptionModels: {
    id: 'providerConfigForm.noSubscriptionModels',
    defaultMessage: 'OpenAI did not list any models for this ChatGPT account.',
  },
  apiDescription: {
    id: 'providerConfigForm.apiDescription',
    defaultMessage: 'Connect with an API key from {providerName}.',
  },
  unavailable: {
    id: 'providerConfigForm.setupUnavailable',
    defaultMessage: 'Setup is unavailable for this provider in this installation.',
  },
  setupFailed: {
    id: 'providerConfigForm.setupFailed',
    defaultMessage: 'Setup failed: {error}',
  },
  requiredField: {
    id: 'providerConfigForm.requiredField',
    defaultMessage: 'This field is required.',
  },
  browserWindowOpen: {
    id: 'providerConfigForm.browserWindowOpen',
    defaultMessage: 'A browser window will open for you to complete the login.',
  },
  deviceCodeFlowHint: {
    id: 'providerConfigForm.deviceCodeFlowHint',
    defaultMessage:
      'A browser window will open. The verification code will appear here so you can enter it to complete sign-in.',
  },
  signingIn: {
    id: 'providerConfigForm.signingIn',
    defaultMessage: 'Signing in...',
  },
  signInWith: {
    id: 'providerConfigForm.signInWith',
    defaultMessage: 'Sign in with {providerName}',
  },
  configuring: {
    id: 'providerConfigForm.configuring',
    defaultMessage: 'Configuring...',
  },
  continue: {
    id: 'providerConfigForm.continue',
    defaultMessage: 'Continue',
  },
  deviceCodeVisit: {
    id: 'providerConfigForm.deviceCodeVisit',
    defaultMessage: 'Visit',
  },
  deviceCodeAndEnter: {
    id: 'providerConfigForm.deviceCodeAndEnter',
    defaultMessage: 'and enter:',
  },
  deviceCodeCopy: {
    id: 'providerConfigForm.deviceCodeCopy',
    defaultMessage: 'Copy',
  },
});

function OAuthForm({
  provider,
  onConfigured,
  onError,
}: {
  provider: ProviderDetails;
  onConfigured: OnConfigured;
  onError: (msg: string) => void;
}) {
  const intl = useIntl();
  const [isLoading, setIsLoading] = useState(false);
  const { deviceCode, clearDeviceCode } = useProviderDeviceCode(provider.name);

  const handleLogin = async () => {
    setIsLoading(true);
    onError('');
    clearDeviceCode();
    try {
      await acpAuthenticateProvider(provider.name);
      await onConfigured(provider.name);
    } catch (err) {
      onError(intl.formatMessage(i18n.setupFailed, { error: formatAcpError(err) }));
    } finally {
      setIsLoading(false);
    }
  };

  const isDeviceCodeFlow = provider.metadata.config_keys.some((key) => key.device_code_flow);

  return (
    <div className="flex flex-col items-center gap-3 py-4">
      <Button
        onClick={handleLogin}
        disabled={isLoading}
        className="flex items-center gap-2 px-6 py-3"
        size="lg"
      >
        <LogIn size={20} />
        {isLoading
          ? intl.formatMessage(i18n.signingIn)
          : intl.formatMessage(i18n.signInWith, { providerName: provider.metadata.display_name })}
      </Button>
      {isDeviceCodeFlow && isLoading && deviceCode ? (
        <div className="flex flex-col items-center gap-2 w-full">
          <p className="text-xs text-text-muted text-center">
            {intl.formatMessage(i18n.deviceCodeVisit)}{' '}
            <a
              href="#"
              onClick={(e) => {
                e.preventDefault();
                window.electron.openExternal(deviceCode.verificationUri);
              }}
              className="underline"
            >
              {deviceCode.verificationUri}
            </a>{' '}
            {intl.formatMessage(i18n.deviceCodeAndEnter)}
          </p>
          <div className="flex items-center gap-2">
            <code className="text-lg font-mono tracking-widest bg-background-muted px-3 py-1 rounded">
              {deviceCode.userCode}
            </code>
            <button
              type="button"
              onClick={() => navigator.clipboard.writeText(deviceCode.userCode)}
              className="text-xs text-text-muted hover:text-text-default underline"
            >
              {intl.formatMessage(i18n.deviceCodeCopy)}
            </button>
          </div>
        </div>
      ) : (
        <p className="text-xs text-text-muted text-center">
          {intl.formatMessage(isDeviceCodeFlow ? i18n.deviceCodeFlowHint : i18n.browserWindowOpen)}
        </p>
      )}
    </div>
  );
}

function ApiKeyForm({
  provider,
  onConfigured,
  onError,
}: {
  provider: ProviderDetails;
  onConfigured: OnConfigured;
  onError: (msg: string) => void;
}) {
  const intl = useIntl();
  const [configValues, setConfigValues] = useState<Record<string, ConfigInput>>({});
  const [validationErrors, setValidationErrors] = useState<Record<string, string>>({});
  const [isSubmitting, setIsSubmitting] = useState(false);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setValidationErrors({});

    const parameters = provider.metadata.config_keys || [];
    const errors: Record<string, string> = {};
    parameters.forEach((param) => {
      if (
        param.required &&
        !configValues[param.name]?.value &&
        !configValues[param.name]?.serverValue
      ) {
        errors[param.name] = intl.formatMessage(i18n.requiredField);
      }
    });

    if (Object.keys(errors).length > 0) {
      setValidationErrors(errors);
      return;
    }

    const toSubmit = Object.fromEntries(
      Object.entries(configValues)
        .filter(
          ([, entry]) =>
            !!entry.value || (entry.serverValue != null && typeof entry.serverValue === 'string')
        )
        .map(([k, entry]) => [
          k,
          entry.value ?? (typeof entry.serverValue === 'string' ? entry.serverValue : ''),
        ])
    );

    setIsSubmitting(true);
    try {
      await providerConfigSubmitHandler(provider, toSubmit);
      await onConfigured(provider.name);
    } catch (err) {
      onError(formatAcpError(err));
    } finally {
      setIsSubmitting(false);
    }
  };

  return (
    <form onSubmit={handleSubmit}>
      <DefaultProviderSetupForm
        configValues={configValues}
        setConfigValues={setConfigValues}
        provider={provider}
        validationErrors={validationErrors}
      />
      <div className="mt-4">
        <Button type="submit" disabled={isSubmitting} className="w-full">
          {isSubmitting ? intl.formatMessage(i18n.configuring) : intl.formatMessage(i18n.continue)}
        </Button>
      </div>
    </form>
  );
}

interface ProviderConfigFormProps {
  provider: ProviderDetails;
  onConfigured: OnConfigured;
}

export default function ProviderConfigForm({ provider, onConfigured }: ProviderConfigFormProps) {
  const intl = useIntl();
  const [error, setError] = useState<string | null>(null);

  const isSubscription = provider.name === 'chatgpt_codex';
  const isOAuthProvider = provider.metadata.config_keys.some((key) => key.oauth_flow);


  const renderForm = () => {
    if (isSubscription) {
      return (
        <ChatGptSubscriptionSignIn
          configured={provider.is_configured}
          onSignedIn={async (account) => {
            const firstModel = account.metadata.known_models[0]?.name;
            if (!firstModel) throw new Error(intl.formatMessage(i18n.noSubscriptionModels));
            await onConfigured(account.name, firstModel);
          }}
        />
      );
    }
    if (isOAuthProvider) {
      return <OAuthForm provider={provider} onConfigured={onConfigured} onError={setError} />;
    }
    if (provider.uses_acp) {
      return (
        <AcpReadinessPanel
          provider={provider}
          actionLabel={intl.formatMessage(i18n.continue)}
          onConfigured={(configured) => onConfigured(configured.name)}
          onError={setError}
        />
      );
    }
    if (!provider.metadata.config_keys.length) {
      return (
        <p role="status" className="text-sm text-text-secondary">
          {intl.formatMessage(i18n.unavailable)}
        </p>
      );
    }
    return <ApiKeyForm provider={provider} onConfigured={onConfigured} onError={setError} />;
  };

  return (
    <div>
      <div className="p-4 border rounded-xl bg-background-muted">
        <div className="mb-5 flex flex-col items-center gap-1.5 text-center">
          <ProviderLogo providerName={provider.name} />
          <div>
            <h3 className="font-medium text-text-default">{provider.metadata.display_name}</h3>
            <p className="text-xs text-text-muted">
              {isSubscription
                ? intl.formatMessage(i18n.codexDescription)
                : provider.metadata.description ||
                  intl.formatMessage(i18n.apiDescription, {
                    providerName: provider.metadata.display_name,
                  })}
            </p>
          </div>
        </div>

        {!isSubscription && !!provider.metadata.setup_steps?.length && (!provider.uses_acp || isOAuthProvider) && (
          <ul className="mb-4 list-disc space-y-1 pl-5 text-sm text-text-secondary">
            {provider.metadata.setup_steps.map((step) => (
              <li key={step}>{step}</li>
            ))}
          </ul>
        )}
        {renderForm()}

        {error && (
          <div
            role="alert"
            className="mt-3 p-3 rounded-[2px] bg-red-50 text-red-800 border border-red-200 dark:bg-red-900/20 dark:text-red-200 dark:border-red-800 text-sm whitespace-pre-wrap break-words"
          >
            {error}
          </div>
        )}
      </div>
    </div>
  );
}
