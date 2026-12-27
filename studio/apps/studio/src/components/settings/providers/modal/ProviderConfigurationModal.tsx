import { useState, useRef, Fragment } from 'react';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '../../../ui/dialog';
import DefaultProviderSetupForm, {
  ConfigInput,
} from './subcomponents/forms/DefaultProviderSetupForm';
import ProviderSetupActions from './subcomponents/ProviderSetupActions';
import ProviderLogo from './subcomponents/ProviderLogo';
import { providerConfigSubmitHandler } from './subcomponents/handlers/DefaultSubmitHandler';
import {
  acpAuthenticateProvider,
  acpDeleteCustomProvider,
  acpDeleteProviderConfig,
  acpSaveProviderConfig,
} from '../../../../acp/providers';
import { formatAcpError } from '../../../../acp/errors';
import { useModelAndProvider } from '../../../ModelAndProviderContext';
import { AlertTriangle, LogIn } from 'lucide-react';
import type { ProviderDetails } from '../../../../types/providers';
import { Button } from '../../../../components/ui/button';
import { useProviderDeviceCode } from '../../../../hooks/useProviderDeviceCode';
import ChatGptSubscriptionSignIn from '../ChatGptSubscriptionSignIn';
import AcpReadinessPanel from '../AcpReadinessPanel';
import { defineMessages, useIntl } from '../../../../i18n';
import HuggingFaceSignInPrompt from '../../auth/HuggingFaceSignInPrompt';

const i18n = defineMessages({
  deleteConfigHeader: {
    id: 'providerConfigurationModal.deleteConfigHeader',
    defaultMessage: 'Delete configuration for {providerName}',
  },
  configureHeader: {
    id: 'providerConfigurationModal.configureHeader',
    defaultMessage: 'Configure {providerName}',
  },
  cannotDeleteActive: {
    id: 'providerConfigurationModal.cannotDeleteActive',
    defaultMessage:
      "You cannot delete this provider while it's currently in use. Please switch to a different model first.",
  },
  deleteConfirmation: {
    id: 'providerConfigurationModal.deleteConfirmation',
    defaultMessage: 'This will permanently delete the current provider configuration.',
  },
  oauthLoginFailed: {
    id: 'providerConfigurationModal.oauthLoginFailed',
    defaultMessage: 'OAuth login failed: {error}',
  },
  requiredField: {
    id: 'providerConfigForm.requiredField',
    defaultMessage: 'This field is required.',
  },
  errorTitle: {
    id: 'providerConfigurationModal.errorTitle',
    defaultMessage: 'Error',
  },
  errorCheckingConfig: {
    id: 'providerConfigurationModal.errorCheckingConfig',
    defaultMessage: 'There was an error checking this provider configuration.',
  },
  checkConfigAgain: {
    id: 'providerConfigurationModal.checkConfigAgain',
    defaultMessage: 'Check your configuration again to use this provider.',
  },
  goBack: {
    id: 'providerConfigurationModal.goBack',
    defaultMessage: 'Go Back',
  },
  signingIn: {
    id: 'providerConfigurationModal.signingIn',
    defaultMessage: 'Signing in...',
  },
  setupUnavailable: {
    id: 'providerConfigForm.setupUnavailable',
    defaultMessage: 'Setup is unavailable for this provider in this installation.',
  },
  signInWith: {
    id: 'providerConfigurationModal.signInWith',
    defaultMessage: 'Sign in with {providerName}',
  },
  waitingForBrowserHint: {
    id: 'providerConfigurationModal.waitingForBrowserHint',
    defaultMessage:
      'Waiting for browser sign-in to complete. If the window did not open or was closed, reopen it below.',
  },
  retrySignIn: {
    id: 'providerConfigurationModal.retrySignIn',
    defaultMessage: 'Reopen / retry sign-in',
  },
  deviceCodeFlowHint: {
    id: 'providerConfigurationModal.deviceCodeFlowHint',
    defaultMessage:
      'A browser window will open. The verification code will appear here so you can enter it to complete sign-in.',
  },
  externalSetupIntro: {
    id: 'providerConfigurationModal.externalSetupIntro',
    defaultMessage: 'This provider is configured outside of PartiCraft. Follow these steps:',
  },
  chooseModel: {
    id: 'providerConfigurationModal.chooseModel',
    defaultMessage: 'Choose model',
  },
  seeDocumentation: {
    id: 'providerConfigurationModal.seeDocumentation',
    defaultMessage: 'See the <link>documentation</link> for more details.',
  },
  cancel: {
    id: 'providerConfigurationModal.cancel',
    defaultMessage: 'Cancel',
  },
  removeConfiguration: {
    id: 'providerConfigurationModal.removeConfiguration',
    defaultMessage: 'Remove Configuration',
  },
  close: {
    id: 'providerConfigurationModal.close',
    defaultMessage: 'Close',
  },
  huggingFaceOAuthDescription: {
    id: 'providerConfigurationModal.huggingFaceOAuthDescription',
    defaultMessage:
      'Sign in to use Hugging Face Inference Providers without manually entering an API token.',
  },
  deviceCodeVisit: {
    id: 'providerConfigurationModal.deviceCodeVisit',
    defaultMessage: 'Visit',
  },
  deviceCodeAndEnter: {
    id: 'providerConfigurationModal.deviceCodeAndEnter',
    defaultMessage: 'and enter:',
  },
  deviceCodeCopy: {
    id: 'providerConfigurationModal.deviceCodeCopy',
    defaultMessage: 'Copy',
  },
});

/** Render a setup step string, turning `backtick` spans into <code> and newlines into <br/>. */
function renderSetupStep(text: string) {
  // Split on backtick-wrapped segments
  const parts = text.split(/(`[^`]+`)/g);
  return parts.map((part, i) => {
    if (part.startsWith('`') && part.endsWith('`')) {
      return (
        <code
          key={i}
          className="px-1 py-0.5 rounded bg-background-secondary text-xs font-mono break-all"
        >
          {part.slice(1, -1)}
        </code>
      );
    }
    // Handle newlines within text
    const lines = part.split('\n');
    return (
      <Fragment key={i}>
        {lines.map((line, j) => (
          <Fragment key={j}>
            {j > 0 && <br />}
            {line}
          </Fragment>
        ))}
      </Fragment>
    );
  });
}

interface ProviderConfigurationModalProps {
  provider: ProviderDetails;
  onClose: () => void;
  onConfigured?: (provider: ProviderDetails) => void;
}

export default function ProviderConfigurationModal({
  provider,
  onClose,
  onConfigured,
}: ProviderConfigurationModalProps) {
  const intl = useIntl();
  const [validationErrors, setValidationErrors] = useState<Record<string, string>>({});
  const { getCurrentModelAndProvider, refreshCurrentModelAndProvider } = useModelAndProvider();
  const [configValues, setConfigValues] = useState<Record<string, ConfigInput>>({});
  const [showDeleteConfirmation, setShowDeleteConfirmation] = useState(false);
  const [isActiveProvider, setIsActiveProvider] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [isOAuthLoading, setIsOAuthLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const authAttemptRef = useRef(0);
  const { deviceCode, clearDeviceCode } = useProviderDeviceCode(provider.name);

  const isCodexProvider = provider.name === 'chatgpt_codex';

  let primaryParameters = provider.metadata.config_keys.filter((param) => param.primary);
  if (primaryParameters.length === 0) {
    primaryParameters = provider.metadata.config_keys;
  }

  const configKeys = isCodexProvider
    ? []
    : provider.metadata.config_keys.filter((key) => !key.oauth_flow);
  const hasOAuth =
    isCodexProvider || provider.metadata.config_keys.some((key) => key.oauth_flow);
  const hasConfig = configKeys.length > 0;
  const hasDeviceCodeFlow = provider.metadata.config_keys.some((key) => key.device_code_flow);
  const isHuggingFaceProvider = provider.name === 'huggingface';

  const isConfigured = provider.is_configured;
  const headerText = showDeleteConfirmation
    ? intl.formatMessage(i18n.deleteConfigHeader, { providerName: provider.metadata.display_name })
    : intl.formatMessage(i18n.configureHeader, { providerName: provider.metadata.display_name });

  const isExternalSetup = !hasConfig && !hasOAuth;
  const usesAcpSetup = isExternalSetup && provider.uses_acp;

  const descriptionText = showDeleteConfirmation
    ? intl.formatMessage(isActiveProvider ? i18n.cannotDeleteActive : i18n.deleteConfirmation)
    : isExternalSetup
      ? provider.metadata.description
      : undefined;

  const isAuthActionBusy = isOAuthLoading || saving;
  const [subscriptionSigningIn, setSubscriptionSigningIn] = useState(false);

  const handleOAuthLogin = async () => {
    const attemptId = ++authAttemptRef.current;
    setIsOAuthLoading(true);
    clearDeviceCode();
    setError(null);
    try {
      const fields = configKeys.flatMap(({ name }) => {
        const entry = configValues[name];
        const value =
          entry?.value ?? (typeof entry?.serverValue === 'string' ? entry.serverValue : null);
        return value ? [{ key: name, value }] : [];
      });
      if (fields.length > 0 && typeof acpSaveProviderConfig === 'function') {
        await acpSaveProviderConfig(provider.name, fields);
      }
      await acpAuthenticateProvider(provider.name);
      if (authAttemptRef.current !== attemptId) return;
      if (onConfigured) {
        onConfigured(provider);
      } else {
        onClose();
      }
    } catch (err) {
      if (authAttemptRef.current !== attemptId) return;
      setError(intl.formatMessage(i18n.oauthLoginFailed, { error: formatAcpError(err) }));
    } finally {
      if (authAttemptRef.current === attemptId) {
        setIsOAuthLoading(false);
      }
    }
  };

  const handleSubmitForm = async (e: React.FormEvent) => {
    e.preventDefault();
    if (saving) return;

    setValidationErrors({});
    setError(null);

    const parameters = provider.metadata.config_keys || [];
    const errors: Record<string, string> = {};

    parameters.forEach((parameter) => {
      if (
        parameter.required &&
        !configValues[parameter.name]?.value &&
        !configValues[parameter.name]?.serverValue
      ) {
        errors[parameter.name] = intl.formatMessage(i18n.requiredField);
      }
    });

    if (Object.keys(errors).length > 0) {
      setValidationErrors(errors);
      return;
    }

    const toSubmit = Object.fromEntries(
      Object.entries(configValues)
        .filter(
          ([_k, entry]) =>
            !!entry.value || (entry.serverValue != null && typeof entry.serverValue === 'string')
        )
        .map(([k, entry]) => [
          k,
          entry.value ?? (typeof entry.serverValue === 'string' ? entry.serverValue : ''),
        ])
    );

    setSaving(true);
    try {
      await providerConfigSubmitHandler(provider, toSubmit);
      if (onConfigured) {
        onConfigured(provider);
      } else {
        onClose();
      }
    } catch (error) {
      setError(formatAcpError(error));
    } finally {
      setSaving(false);
    }
  };

  const handleCancel = () => {
    onClose();
  };

  const handleDelete = async () => {
    try {
      const providerModel = await getCurrentModelAndProvider();
      if (provider.name === providerModel.provider) {
        setIsActiveProvider(true);
        setShowDeleteConfirmation(true);
        return;
      }
    } catch (error) {
      console.error('Failed to check current provider:', error);
    }

    setIsActiveProvider(false);
    setShowDeleteConfirmation(true);
  };

  const handleConfirmDelete = async () => {
    if (isActiveProvider || saving) {
      return;
    }

    setSaving(true);
    setError(null);
    try {
      if (provider.provider_type === 'Custom' && !hasConfig) {
        await acpDeleteCustomProvider(provider.name);
      } else {
        await acpDeleteProviderConfig(provider.name);
      }
      onClose();
    } catch (error) {
      setError(formatAcpError(error));
    } finally {
      setSaving(false);
    }
  };

  const getModalIcon = () => {
    if (showDeleteConfirmation) {
      return (
        <AlertTriangle
          className={isActiveProvider ? 'text-yellow-500' : 'text-red-500'}
          size={24}
        />
      );
    }
    return <ProviderLogo providerName={provider.name} />;
  };

  return (
    <>
      <Dialog open={!!error} onOpenChange={(open) => !open && setError(null)}>
        <DialogContent className="sm:max-w-[600px] max-h-[90vh] overflow-y-auto">
          <DialogTitle className="flex items-center gap-2">
            {intl.formatMessage(i18n.errorTitle)}
          </DialogTitle>
          <DialogDescription className="text-inherit text-base">
            {intl.formatMessage(i18n.errorCheckingConfig)}
          </DialogDescription>
          <pre
            data-testid="provider-config-error"
            className="max-h-60 overflow-y-auto border border-border-primary bg-background-secondary p-3 font-mono text-xs leading-relaxed text-text-primary whitespace-pre-wrap break-words"
          >
            {error}
          </pre>
          <div>{intl.formatMessage(i18n.checkConfigAgain)}</div>
          <DialogFooter className="gap-2">
            {hasOAuth && !isCodexProvider && (
              <Button variant="secondary" onClick={() => void handleOAuthLogin()}>
                {intl.formatMessage(i18n.retrySignIn)}
              </Button>
            )}
            <Button variant="outline" onClick={() => setError(null)}>
              {intl.formatMessage(i18n.goBack)}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
      <Dialog open={!error} onOpenChange={(open) => !open && onClose()}>
        <DialogContent
          className="sm:max-w-[600px] max-h-[90vh] overflow-y-auto"
          {...(descriptionText ? {} : { 'aria-describedby': undefined })}
        >
          <DialogHeader className="items-center gap-2 px-7 text-center sm:text-center">
            <div className="flex justify-center">{getModalIcon()}</div>
            <DialogTitle className="text-center">{headerText}</DialogTitle>
            {descriptionText && (
              <DialogDescription className="text-center">{descriptionText}</DialogDescription>
            )}
          </DialogHeader>

          <div className="py-4">
            {/* Contains information used to set up each provider */}
            {/* Only show the form when NOT in delete confirmation mode */}
            {!showDeleteConfirmation && (
              <>
                {isCodexProvider && (
                  <ChatGptSubscriptionSignIn
                    configured={isConfigured}
                    onPendingChange={setSubscriptionSigningIn}
                    onSignedIn={(account) => {
                      void refreshCurrentModelAndProvider?.();
                      if (onConfigured) onConfigured(account);
                      else onClose();
                    }}
                  />
                )}
                {hasOAuth && !isCodexProvider && (
                  <div className="flex flex-col items-center gap-4 py-6">
                    <Button
                      onClick={() => void handleOAuthLogin()}
                      disabled={isAuthActionBusy}
                      className="flex items-center gap-2 px-6 py-3"
                      size="lg"
                    >
                      <LogIn size={20} />
                      {isOAuthLoading
                        ? intl.formatMessage(i18n.signingIn)
                        : intl.formatMessage(i18n.signInWith, {
                            providerName: provider.metadata.display_name,
                          })}
                    </Button>
                    {hasDeviceCodeFlow && isOAuthLoading && deviceCode ? (
                      <div className="flex flex-col items-center gap-2">
                        <p className="text-sm text-text-secondary text-center">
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
                          <code className="text-xl font-mono tracking-widest bg-background-muted px-4 py-2 rounded">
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
                    ) : isOAuthLoading ? (
                      <div className="flex flex-col items-center gap-2 text-center" role="status">
                        <p className="text-sm text-text-secondary">
                          {intl.formatMessage(i18n.waitingForBrowserHint)}
                        </p>
                        <Button
                          type="button"
                          variant="outline"
                          size="sm"
                          onClick={() => void handleOAuthLogin()}
                        >
                          {intl.formatMessage(i18n.retrySignIn)}
                        </Button>
                      </div>
                    ) : hasDeviceCodeFlow ? (
                      <p className="text-sm text-text-secondary text-center">
                        {intl.formatMessage(i18n.deviceCodeFlowHint)}
                      </p>
                    ) : null}
                  </div>
                )}

                {hasOAuth && hasConfig && (
                  <DefaultProviderSetupForm
                    configValues={configValues}
                    setConfigValues={setConfigValues}
                    provider={{
                      ...provider,
                      metadata: {
                        ...provider.metadata,
                        config_keys: configKeys,
                      },
                    }}
                    validationErrors={validationErrors}
                  />
                )}

                {isHuggingFaceProvider && !hasOAuth && (
                  <HuggingFaceSignInPrompt
                    className="mb-4"
                    description={intl.formatMessage(i18n.huggingFaceOAuthDescription)}
                    onSignedIn={() => {
                      if (onConfigured) {
                        onConfigured(provider);
                      } else {
                        onClose();
                      }
                    }}
                  />
                )}

                {isExternalSetup && (
                  <div className="space-y-3">
                    {usesAcpSetup ? (
                      <AcpReadinessPanel
                        provider={provider}
                        actionLabel={intl.formatMessage(i18n.chooseModel)}
                        removeLabel={intl.formatMessage(i18n.removeConfiguration)}
                        onConfigured={(configured) => onConfigured?.(configured)}
                        onRemove={handleDelete}
                        onError={setError}
                      />
                    ) : provider.metadata.setup_steps?.length ? (
                      <>
                        <p className="text-sm text-text-secondary">
                          {intl.formatMessage(i18n.externalSetupIntro)}
                        </p>
                        <ol className="ml-5 list-decimal text-sm text-text-primary space-y-2">
                          {provider.metadata.setup_steps?.map((step, i) => (
                            <li key={i}>{renderSetupStep(step)}</li>
                          ))}
                        </ol>
                      </>
                    ) : (
                      <p role="status" className="text-sm text-text-secondary">
                        {intl.formatMessage(i18n.setupUnavailable)}
                      </p>
                    )}
                    {provider.metadata.model_doc_link && (
                      <p className="text-sm text-text-secondary mt-4">
                        {intl.formatMessage(i18n.seeDocumentation, {
                          link: (chunks: React.ReactNode) => (
                            <a
                              href="#"
                              onClick={(e) => {
                                e.preventDefault();
                                window.electron.openExternal(provider.metadata.model_doc_link);
                              }}
                              className="underline hover:text-text-primary"
                            >
                              {chunks}
                            </a>
                          ),
                        })}
                      </p>
                    )}
                  </div>
                )}

                {!hasOAuth && !isExternalSetup && (
                  <>
                    <DefaultProviderSetupForm
                      configValues={configValues}
                      setConfigValues={setConfigValues}
                      provider={provider}
                      validationErrors={validationErrors}
                    />
                  </>
                )}
              </>
            )}
          </div>

          <DialogFooter>
            {hasOAuth && !showDeleteConfirmation ? (
              <div className="flex gap-2 justify-end">
                <Button variant="outline" onClick={handleCancel} disabled={saving}>
                  {intl.formatMessage(i18n.cancel)}
                </Button>
                {isConfigured && (
                  <Button variant="destructive" onClick={handleDelete} disabled={isAuthActionBusy || subscriptionSigningIn}>
                    {intl.formatMessage(i18n.removeConfiguration)}
                  </Button>
                )}
              </div>
            ) : usesAcpSetup && !showDeleteConfirmation ? null : isExternalSetup &&
              !showDeleteConfirmation ? (
              <Button type="button" variant="outline" onClick={handleCancel}>
                {intl.formatMessage(i18n.close)}
              </Button>
            ) : (
              <ProviderSetupActions
                primaryParameters={primaryParameters}
                onCancel={handleCancel}
                onSubmit={handleSubmitForm}
                onDelete={handleDelete}
                showDeleteConfirmation={showDeleteConfirmation}
                onConfirmDelete={handleConfirmDelete}
                onCancelDelete={() => {
                  setIsActiveProvider(false);
                  setShowDeleteConfirmation(false);
                }}
                canDelete={isConfigured && !isActiveProvider}
                providerName={provider.metadata.display_name}
                isActiveProvider={isActiveProvider}
                busy={saving}
              />
            )}
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}
