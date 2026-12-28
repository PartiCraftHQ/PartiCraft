import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router';
import { useConfig } from '../ConfigContext';
import { useModelAndProvider } from '../ModelAndProviderContext';
import {
  acpFetchSupportedProviderModels,
  acpGetProviderDetails,
  acpListProviderDetails,
  acpReadDefaults,
  acpRefreshProviderDetails,
  acpSaveDefaults,
} from '../../acp/providers';
import { isProviderUsable } from '../../acp/providerAvailability';
import type { ProviderDetails } from '../../types/providers';
import { Button } from '../ui/button';
import { PartiCraftLogo } from '../PartiCraftLogo';
import ProviderSelector from './ProviderSelector';
import OnboardingSuccess from './OnboardingSuccess';
import './onboarding.css';
import {
  trackOnboardingStarted,
  trackOnboardingCompleted,
  trackOnboardingProviderSelected,
  trackTelemetryPreference,
  setTelemetryEnabled as setAnalyticsTelemetryEnabled,
} from '../../utils/analytics';
import { getRendererAppVersionTag } from '../../utils/appVersion';
import { errorMessage } from '../../utils/conversionUtils';
import { defineMessages, useIntl } from '../../i18n';

const i18n = defineMessages({
  welcomeTitle: {
    id: 'onboardingGuard.welcomeTitle',
    defaultMessage: 'Welcome to PartiCraft',
  },
  welcomeDescription: {
    id: 'onboardingGuard.welcomeDescription',
    defaultMessage: 'Connect an AI model to continue to the computing environment check.',
  },
  checkProviderErrorTitle: {
    id: 'onboardingGuard.checkProviderErrorTitle',
    defaultMessage: 'Unable to connect to PartiCraft server',
  },
  checkProviderErrorDescription: {
    id: 'onboardingGuard.checkProviderErrorDescription',
    defaultMessage: 'The server may be starting up or temporarily unavailable.',
  },
  retry: {
    id: 'onboardingGuard.retry',
    defaultMessage: 'Retry',
  },
  checkingProvider: {
    id: 'onboardingGuard.checkingProvider',
    defaultMessage: 'Checking AI setup…',
  },
  skipForNow: {
    id: 'onboardingGuard.skipForNow',
    defaultMessage: 'Skip for now',
  },
  providerVerificationFailed: {
    id: 'onboardingGuard.providerVerificationFailed',
    defaultMessage:
      'Could not verify this AI configuration. Check the credentials and connection, then try again.',
  },
});

const TELEMETRY_CONFIG_KEY = 'telemetry_enabled';
const COMPLETED_PREFERENCE = 'particraft.onboarding.completed';
const STARTUP_CHECK_TIMEOUT_MS = 65_000;

type SetupState =
  | { stage: 'checking' }
  | { stage: 'error' }
  | { stage: 'complete' }
  | { stage: 'provider'; invalidSavedSetup?: boolean }
  | { stage: 'environment'; provider: ProviderDetails | null; model: string; skippedAi?: boolean };

async function verifyProvider(
  provider: ProviderDetails,
  model: string | null | undefined,
  signal: AbortSignal
) {
  const resolvedModel =
    model?.trim() || provider.saved_model?.trim() || provider.metadata.default_model?.trim();
  if (!resolvedModel || !isProviderUsable(provider)) return null;

  const isOAuth =
    provider.name === 'chatgpt_codex' ||
    provider.metadata.config_keys.some((key) => key.oauth_flow);

  if (provider.uses_acp && !isOAuth) {
    const {
      provider: refreshed,
      connectionChecked,
      readinessError,
    } = await acpRefreshProviderDetails(provider.name, signal);
    if (readinessError) throw new Error(readinessError);
    if (!isProviderUsable(refreshed) || !connectionChecked) return null;
  } else if (provider.name !== 'local') {
    await acpFetchSupportedProviderModels(provider.name, signal);
  }

  signal.throwIfAborted();
  await acpSaveDefaults(provider.name, resolvedModel);
  return { stage: 'environment' as const, provider, model: resolvedModel };
}

export default function OnboardingGuard({ children }: { children: React.ReactNode }) {
  const intl = useIntl();
  const navigate = useNavigate();
  const { config, upsert } = useConfig();
  const { refreshCurrentModelAndProvider } = useModelAndProvider();
  const [state, setState] = useState<SetupState>(() => {
    try {
      if (localStorage.getItem(COMPLETED_PREFERENCE) === 'true') return { stage: 'complete' };
    } catch {
      // The current window can still complete setup if storage is unavailable.
    }
    return { stage: 'checking' };
  });
  const [hasSelection, setHasSelection] = useState(false);
  const checking = state.stage === 'checking';
  const localAvailable = window.appConfig?.get('PARTICRAFT_INDEPENDENT_AGENT') === true;

  useEffect(() => {
    const enabled = config.telemetry_enabled;
    if (state.stage !== 'complete' || typeof enabled !== 'boolean') return;
    let cancelled = false;
    window.electron.getTelemetryEnabled?.()
      .then((current) => {
        if (cancelled || current !== null) return;
        return window.electron.setTelemetryEnabled?.(enabled);
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [state.stage, config.telemetry_enabled]);

  useEffect(() => {
    if (!checking) return;
    const controller = new AbortController();
    const { signal } = controller;
    const deadline = window.setTimeout(() => {
      controller.abort();
      setState({ stage: 'error' });
    }, STARTUP_CHECK_TIMEOUT_MS);

    async function checkProvider() {
      try {
        const defaults = await acpReadDefaults();
        const startupProvider = String(
          window.appConfig?.get('PARTICRAFT_DEFAULT_PROVIDER') ?? ''
        ).trim();
        const startupModel = String(
          window.appConfig?.get('PARTICRAFT_DEFAULT_MODEL') ?? ''
        ).trim();
        const persistedProviderId = defaults.providerId?.trim() || '';
        const providerId = persistedProviderId || startupProvider;
        let existing: Awaited<ReturnType<typeof verifyProvider>> = null;
        let hadUsablePersistedSetup = false;
        if (providerId) {
          const providers = await acpListProviderDetails();
          const provider = providers.find((item) => item.name === providerId);
          if (provider && isProviderUsable(provider)) {
            hadUsablePersistedSetup = Boolean(persistedProviderId);
            const model = defaults.modelId || (startupProvider === providerId ? startupModel : '');
            existing = await verifyProvider(provider, model, signal).catch(() => null);
          }
        }
        if (signal.aborted) return;
        if (existing) {
          setState((prev) => (prev.stage === 'checking' ? existing : prev));
        } else {
          setState((prev) => {
            if (prev.stage !== 'checking') return prev;
            trackOnboardingStarted();
            return { stage: 'provider', invalidSavedSetup: hadUsablePersistedSetup };
          });
        }
      } catch {
        if (!signal.aborted) {
          setState((prev) => (prev.stage === 'checking' ? { stage: 'error' } : prev));
        }
      } finally {
        window.clearTimeout(deadline);
      }
    }

    void checkProvider();
    return () => {
      window.clearTimeout(deadline);
      controller.abort();
    };
  }, [checking]);

  const handleConfigured = async (providerName: string, modelId?: string) => {
    const signal = AbortSignal.timeout(STARTUP_CHECK_TIMEOUT_MS);
    let failureDetail = '';
    const verified = await acpGetProviderDetails(providerName)
      .then((provider) => verifyProvider(provider, modelId, signal))
      .catch((err) => {
        failureDetail = errorMessage(err).trim();
        return null;
      });
    if (!verified) {
      const baseMessage = intl.formatMessage(i18n.providerVerificationFailed);
      throw new Error(failureDetail ? `${baseMessage}\n${failureDetail}` : baseMessage);
    }
    trackOnboardingProviderSelected({ provider: providerName });
    void refreshCurrentModelAndProvider();
    setState(verified);
  };

  const enterWorkspace = () => {
    try {
      localStorage.setItem(COMPLETED_PREFERENCE, 'true');
    } catch {
      // Keep the current session usable when the preference cannot be saved.
    }
    navigate('/', { replace: true });
    setState({ stage: 'complete' });
  };

  const skipAiSetup = () => {
    setState({ stage: 'environment', provider: null, model: '', skippedAi: true });
  };

  const finishOnboarding = async (telemetryEnabled: boolean) => {
    if (state.stage !== 'environment') return;
    try {
      await Promise.all([
        upsert(TELEMETRY_CONFIG_KEY, telemetryEnabled, false),
        window.electron.setTelemetryEnabled?.(telemetryEnabled),
      ]);
    } catch (error) {
      console.error('Failed to save telemetry preference:', error);
    }
    if (!state.skippedAi) {
      trackTelemetryPreference(telemetryEnabled, 'onboarding');
      if (state.provider) {
        trackOnboardingCompleted(state.provider.name, state.model);
      }
    }
    if (!telemetryEnabled || state.skippedAi) setAnalyticsTelemetryEnabled(false);
    enterWorkspace();
  };

  if (state.stage === 'complete') return <>{children}</>;

  if (state.stage === 'checking' || state.stage === 'error') {
    return (
      <div className="flex h-full w-full items-center justify-center bg-background-primary px-6 text-text-primary">
        <div className="max-w-md text-center">
          <h1 className="mb-3 text-xl font-light">
            <span className={state.stage === 'checking' ? 'pc-text-shimmer' : undefined}>
              {intl.formatMessage(
                state.stage === 'checking' ? i18n.checkingProvider : i18n.checkProviderErrorTitle
              )}
            </span>
          </h1>
          {state.stage === 'error' && (
            <>
              <p className="mb-6 text-text-muted">
                {intl.formatMessage(i18n.checkProviderErrorDescription)}
              </p>
              <Button onClick={() => setState({ stage: 'checking' })}>
                {intl.formatMessage(i18n.retry)}
              </Button>
            </>
          )}
          {localAvailable && (
            <div className="mt-6 flex justify-center">
              <Button variant="outline" onClick={skipAiSetup}>
                {intl.formatMessage(i18n.skipForNow)}
              </Button>
            </div>
          )}
        </div>
      </div>
    );
  }

  if (state.stage === 'environment') {
    return (
      <OnboardingSuccess
        providerName={
          state.provider
            ? state.provider.metadata.display_name || state.provider.name
            : ''
        }
        subscription={state.provider?.name === 'chatgpt_codex'}
        skippedAi={Boolean(state.skippedAi)}
        onFinish={finishOnboarding}
      />
    );
  }

  const appVersionTag = getRendererAppVersionTag();

  return (
    <main className="pc-onboarding" data-configuring={hasSelection}>
      <div className="pc-onboarding-panel">
        {!hasSelection && (
          <header className="pc-onboarding-welcome">
            <div className="mb-4 flex items-center justify-center gap-2.5">
              <PartiCraftLogo className="h-7 w-auto object-contain" />
              <span
                data-testid="onboarding-welcome-version"
                className="select-none border-l border-border-primary pl-2.5 font-mono text-xs leading-[1.45] tabular-nums text-text-secondary"
              >
                {appVersionTag}
              </span>
            </div>
            <h1>{intl.formatMessage(i18n.welcomeTitle)}</h1>
            <p>{intl.formatMessage(i18n.welcomeDescription)}</p>
            {state.invalidSavedSetup && (
              <p className="mt-3" role="alert">
                {intl.formatMessage(i18n.providerVerificationFailed)}
              </p>
            )}
          </header>
        )}
        <ProviderSelector
          onConfigured={handleConfigured}
          onFirstSelection={() => setHasSelection(true)}
        />
        {localAvailable && (
          <div className="mt-6 flex justify-center">
            <Button variant="outline" onClick={skipAiSetup}>
              {intl.formatMessage(i18n.skipForNow)}
            </Button>
          </div>
        )}
      </div>
    </main>
  );
}
