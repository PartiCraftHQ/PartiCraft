import { useEffect, useId, useRef, useState } from 'react';
import { motion, useReducedMotion } from 'framer-motion';
import { Check, ChevronRight, LoaderCircle, Plus, Pyramid, RefreshCw } from 'lucide-react';
import ProviderLogo from '../../providers/modal/subcomponents/ProviderLogo';
import { subscriptionName, supportedProviderName } from '../../providers/providerNames';
import { prismVisible } from '../../../../types/prismVisibility';
import * as Popover from '@radix-ui/react-popover';
import { defineMessages, useIntl } from '../../../../i18n';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '../../../ui/dialog';
import { Button } from '../../../ui/button';
import {
  acpListProviderDetails,
  acpReadModelThinkingEffort,
  acpSetSessionThinkingEffort,
  acpSetSessionServiceTier,
  acpSaveServiceTier,
  type ServiceTier,
  acpSaveThinkingEffort,
  acpRefreshProviderDetails,
  acpSetSessionProviderModel,
  assertProviderUsable,
  acpGetCustomProvider,
} from '../../../../acp/providers';
import { useModelAndProvider } from '../../../ModelAndProviderContext';
import type { View } from '../../../../utils/navigationUtils';
import type { default as Model, ProviderModelsResult } from '../modelInterface';
import { fetchModelsForProviders } from '../modelInterface';
import { ModelLabel } from '../ModelLabel';
import { hiddenModels } from '../modelVisibility';
import { formatModelName, getPredefinedModelsFromEnv } from '../predefinedModelsUtils';
import type { ThinkingEffort } from '../../../../types/providers';
import { getNewChatModel, setNewChatModel } from '../../../../acp/newChatModel';
import { acpSetRoutingPolicy } from '../../../../acp/smartRouting';
import { useAcpChatSessionSnapshot } from '../../../../acp/chatSessionStore';
import {
  setWindowRoutingPolicy,
  useWindowRoutingPolicy,
} from '../../../../acp/windowRoutingPolicy';
import { isDeepSeekRoutingProvider, type SmartRoutingState } from '../../../../types/smartRouting';
import { routingMessages } from '../routingPresentation';
import { trackModelChanged } from '../../../../utils/analytics';
import { addToRecentModels } from '../../../../utils/recentModels';
import {
  isProviderUsable,
  useProviderConfigurationRevision,
} from '../../../../acp/providerAvailability';
import type { ProviderDetails } from '../../../../types/providers';

const inventoryRefreshAttempts = new Map<string, number>();
const inventoryRetryIntervalMs = 60_000;

function shouldRefreshInventory(provider: ProviderDetails) {
  return (
    provider.supports_refresh &&
    (provider.is_refreshing ||
      ((!provider.inventory_updated_at ||
        provider.inventory_stale ||
        provider.last_refresh_error) &&
        Date.now() - (inventoryRefreshAttempts.get(provider.name) ?? 0) >=
          inventoryRetryIntervalMs))
  );
}

async function readPickerModels(provider: ProviderDetails): Promise<ProviderModelsResult> {
  if (
    provider.supports_refresh &&
    !provider.inventory_updated_at &&
    !provider.metadata.known_models?.length
  ) {
    return {
      provider,
      models: [],
      error: provider.last_refresh_error ?? 'Inventory not loaded',
      warning: null,
    };
  }
  if (provider.name === 'local' || !provider.metadata.known_models) {
    return (await fetchModelsForProviders([provider]))[0];
  }
  const models: Model[] = provider.metadata.known_models.map((model) => ({
    name: model.name,
    alias: model.display_name,
    provider: provider.name,
    context_limit: model.context_limit ?? undefined,
    reasoning: model.reasoning,
  }));
  if (!models.length && provider.name !== 'chatgpt_codex' && provider.metadata.default_model) {
    models.push({ name: provider.metadata.default_model, provider: provider.name });
  }
  return {
    provider,
    models,
    error: models.length ? null : (provider.last_refresh_error ?? null),
    warning: null,
  };
}

const i18n = defineMessages({
  title: { id: 'switchModelModal.title', defaultMessage: 'Switch models' },
  description: {
    id: 'switchModelModal.availableDescription',
    defaultMessage: 'Choose an available model.',
  },
  loading: { id: 'switchModelModal.loadingModels', defaultMessage: 'Loading models…' },
  empty: {
    id: 'switchModelModal.noAvailableModels',
    defaultMessage:
      'No available models. Configure a provider or download a local model in Settings.',
  },
  loadFailed: {
    id: 'switchModelModal.loadFailed',
    defaultMessage: 'Could not refresh the model list.',
  },
  retry: { id: 'switchModelModal.retry', defaultMessage: 'Retry' },
  refresh: { id: 'switchModelModal.refreshModels', defaultMessage: 'Refresh models' },
  current: { id: 'switchModelModal.currentModel', defaultMessage: 'Current model' },
  addModels: { id: 'switchModelModal.addModels', defaultMessage: 'Add more models' },
  thinking: { id: 'switchModelModal.thinkingEffort', defaultMessage: 'Thinking depth' },
  off: { id: 'switchModelModal.depthOff', defaultMessage: 'Off' },
  max: { id: 'switchModelModal.depthMax', defaultMessage: 'Max' },
  selectionFailed: {
    id: 'smartRouting.selectionFailed',
    defaultMessage: 'The selection was not applied. Try again or check the provider settings.',
  },
  diagnostic: { id: 'assistantError.details', defaultMessage: 'View diagnostic' },
});

function SelectionAxis<T extends string>({ id, label, options, value, disabled, onSelect }: {
  id: 'thinking-depth' | 'service-tier';
  label: string;
  options: Array<{ value: T; label: string }>;
  value: T;
  disabled: boolean;
  onSelect: (next: T) => void;
}) {
  const layoutId = useId();
  const reducedMotion = useReducedMotion();
  return (
    <div
      role="group"
      aria-label={label}
      data-testid={`${id}-axis`}
      className="grid grid-flow-col auto-cols-fr rounded-full bg-background-secondary p-0.5 ring-1 ring-border-primary"
    >
      {options.map((option) => (
        <button
          key={option.value}
          type="button"
          data-testid={`${id}-step-${option.value}`}
          aria-pressed={value === option.value}
          disabled={disabled}
          onClick={() => onSelect(option.value)}
          className="relative min-w-0 rounded-full px-1 py-1 text-xs text-text-primary hover:bg-background-tertiary aria-pressed:font-medium disabled:cursor-wait"
        >
          {value === option.value && (
            <motion.span
              aria-hidden="true"
              layoutId={reducedMotion ? undefined : layoutId}
              initial={false}
              transition={{ type: 'spring', stiffness: 580, damping: 42 }}
              className="absolute inset-0 rounded-full bg-surface-raised shadow-sm ring-1 ring-border-secondary"
            />
          )}
          <span className="relative z-10 block truncate">{option.label}</span>
        </button>
      ))}
    </div>
  );
}

function visibleDepth({ value }: { value: string }) {
  return !/^(ultra|persistent)$/i.test(value);
}

type SwitchModelModalProps = {
  sessionId: string | null;
  onClose: () => void;
  setView: (view: View) => void;
  onModelSelected?: (model: string, provider: string) => void;
  onRoutingSelected?: () => void;
  initialProvider?: string | null;
  titleOverride?: string;
  sessionModel?: string | null;
  sessionProvider?: string | null;
  forNewChat?: boolean;
  routingState?: SmartRoutingState;
  presentation?: 'dialog' | 'popover';
  popoverSize?: { width: number; maxHeight: number };
};

export const SwitchModelModal = ({
  sessionId,
  onClose,
  setView,
  onModelSelected,
  onRoutingSelected,
  titleOverride,
  sessionModel,
  sessionProvider,
  forNewChat = false,
  routingState,
  presentation = 'dialog',
  popoverSize,
}: SwitchModelModalProps) => {
  const intl = useIntl();
  const {
    changeModel,
    currentModel: configModel,
    currentProvider: configProvider,
  } = useModelAndProvider();
  const currentModel = sessionModel ?? configModel;
  const currentProvider = sessionProvider ?? configProvider;
  const [models, setModels] = useState<Model[]>([]);
  const [smartProviderIds, setSmartProviderIds] = useState<string[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadFailed, setLoadFailed] = useState(false);
  const [refreshRequest, setRefreshRequest] = useState(0);
  const manualInventoryRefresh = useRef(false);
  const [submission, setSubmission] = useState<'model' | 'depth' | 'tier' | null>(null);
  const submitting = submission !== null;
  const [serviceTier, setServiceTier] = useState<ServiceTier>();
  const [thinkingEffort, setThinkingEffort] = useState<ThinkingEffort>('');
  const [appliedThinking, setAppliedThinking] = useState('');
  const [thinkingOptions, setThinkingOptions] = useState<Array<{ value: string; label: string }>>(
    []
  );
  const [applyError, setApplyError] = useState<string | null>(null);
  const configurationRevision = useProviderConfigurationRevision();
  const windowPolicy = useWindowRoutingPolicy();
  const snapshot = useAcpChatSessionSnapshot(sessionId ?? '');
  const activeRouting = routingState ?? snapshot?.session?.smart_routing;
  const smart =
    prismVisible &&
    (sessionId ? activeRouting?.policy === 'smart' : forNewChat && windowPolicy.policy === 'smart');
  const eligibleForSmart = (model: Model) =>
    model.name === 'deepseek-flash' &&
    (smartProviderIds.includes(model.provider) ||
      (activeRouting?.available && model.provider === sessionProvider));
  const smartModel =
    models.find(
      (model) =>
        eligibleForSmart(model) && model.provider === (sessionProvider ?? windowPolicy.providerId)
    ) ?? models.find(eligibleForSmart);
  const canSelectSmart = prismVisible && Boolean((sessionId || forNewChat) && smartModel);
  const titleId = useId();
  const owner = useRef({ sessionId, active: true });
  useEffect(() => {
    const scope = { sessionId, active: true };
    owner.current = scope;
    return () => {
      scope.active = false;
    };
  }, [sessionId]);

  useEffect(() => {
    let active = true;
    const forceRefresh = manualInventoryRefresh.current;
    manualInventoryRefresh.current = false;
    setLoading(true);
    setLoadFailed(false);
    const controller = new AbortController();
    void (async () => {
      try {
        const inventory = await acpListProviderDetails();
        const providers = inventory.filter(isProviderUsable);
        const results = await Promise.all(providers.map(readPickerModels));
        if (!active) return;
        const configuredButUnavailable =
          !providers.length && inventory.some((provider) => provider.is_configured);
        await publish(results, configuredButUnavailable);
        if (!active) return;
        const pending = providers.filter(
          (provider) =>
            (forceRefresh && provider.supports_refresh) || shouldRefreshInventory(provider)
        );
        if (!pending.length || (!forceRefresh && results.some((result) => result.models?.length)))
          setLoading(false);
        if (!pending.length) return;
        await Promise.all(
          pending.map(async (provider) => {
            inventoryRefreshAttempts.set(provider.name, Date.now());
            try {
              const refreshed = await acpRefreshProviderDetails(provider.name, controller.signal);
              if (!active) return;
              const resultIndex = providers.indexOf(provider);
              const error = refreshed.readinessError ?? refreshed.provider.last_refresh_error;
              if (!isProviderUsable(refreshed.provider)) {
                results[resultIndex] = {
                  provider: refreshed.provider,
                  models: [],
                  error: refreshed.provider.is_configured ? (error ?? 'Unavailable') : null,
                  warning: null,
                };
              } else {
                const latest = await readPickerModels(refreshed.provider);
                results[resultIndex] =
                  error && !latest.models?.length ? { ...results[resultIndex], error } : latest;
              }
            } catch (error) {
              if (!active) return;
              const resultIndex = providers.indexOf(provider);
              results[resultIndex] = { ...results[resultIndex], error: String(error) };
            }
          })
        );
        if (active) await publish(results);
      } catch (error) {
        console.error('Failed to load available models:', error);
        if (active) setLoadFailed(true);
      } finally {
        if (active) setLoading(false);
      }
    })();

    async function publish(results: ProviderModelsResult[], unavailable = false) {
      const predefined = getPredefinedModelsFromEnv();
      const available = new Map<string, Model>();
      for (const result of results) {
        const hidden = hiddenModels(result.provider.name);
        for (const model of result.models ?? []) {
          if (hidden.has(model.name)) continue;
          const display = predefined.find(
            (candidate) => candidate.provider === model.provider && candidate.name === model.name
          );
          available.set(JSON.stringify([model.provider, model.name]), {
            ...display,
            ...model,
            reasoning: model.reasoning ?? display?.reasoning,
            context_limit: model.context_limit ?? display?.context_limit,
            alias: model.alias ?? display?.alias,
            subtext: result.provider.metadata.display_name,
          });
        }
      }
      const candidates = [...available.values()];
      const smartProviders = prismVisible
        ? await Promise.all(
            [
              ...new Set(
                candidates
                  .filter((model) => model.name === 'deepseek-flash')
                  .map((model) => model.provider)
              ),
            ].map(async (provider) => {
              try {
                const config = await acpGetCustomProvider(provider);
                return isDeepSeekRoutingProvider(config.provider) ? provider : null;
              } catch {
                return null;
              }
            })
          )
        : [];
      if (!active) return;
      setSmartProviderIds(
        smartProviders.filter((provider): provider is string => provider !== null)
      );
      setModels(candidates);
      setLoadFailed(unavailable || results.some((result) => Boolean(result.error)));
    }
    return () => {
      active = false;
      controller.abort();
    };
  }, [configurationRevision, refreshRequest]);

  useEffect(() => {
    setThinkingOptions([]);
    setServiceTier(undefined);
  }, [currentProvider, currentModel]);

  useEffect(() => {
    let active = true;
    if (currentModel && currentProvider) {
      void acpReadModelThinkingEffort(currentProvider, currentModel, sessionId)
        .then((capability) => {
          if (!active) return;
          const options = capability.options.filter(visibleDepth);
          const effort = options.find(({ value }) => value === capability.currentValue)?.value ?? '';
          setThinkingOptions(options);
          setThinkingEffort(effort);
          setAppliedThinking(effort);
          setServiceTier(capability.serviceTier?.currentValue);
        })
        .catch(() => {
          // A refresh failure should leave the current model's controls in place.
        });
    }
    return () => {
      active = false;
    };
  }, [currentModel, currentProvider, sessionId, configurationRevision]);

  const selectModel = async (model: Model) => {
    if (submitting) return;
    setSubmission('model');
    const scope = owner.current;
    const current = () => scope.active && owner.current === scope;
    try {
      const capability = await acpReadModelThinkingEffort(
        model.provider,
        model.name,
        smart ? null : sessionId
      );
      if (!current()) return;
      const saved = getNewChatModel();
      const preferred = smart
        ? saved?.provider === model.provider && saved.name === model.name
          ? saved.request_params?.thinking_effort
          : undefined
        : thinkingEffort;
      const options = capability.options.filter(visibleDepth);
      const effort = options.find(({ value }) => value === preferred)?.value
        ?? options.find(({ value }) => value === capability.currentValue)?.value;
      const selected =
        options.length > 1 && effort
          ? { ...model, request_params: { ...model.request_params, thinking_effort: effort } }
          : model;
      if (!(await changeModel(sessionId, selected, forNewChat, current)) || !current()) return;
      if (options.length > 1 && effort) void acpSaveThinkingEffort(effort).catch(console.warn);
      trackModelChanged(model.provider, model.name);
      // A recent-history write must not undo an already successful switch.
      try {
        const recent = (await window.electron?.getSetting?.('recentModels')) ?? [];
        let nextRecent = Array.isArray(recent) ? recent : [];
        if (
          currentModel &&
          currentProvider &&
          (currentProvider !== model.provider || currentModel !== model.name)
        ) {
          nextRecent = addToRecentModels(nextRecent, currentProvider, currentModel);
        }
        nextRecent = addToRecentModels(nextRecent, model.provider, model.name);
        await window.electron?.setSetting?.('recentModels', nextRecent);
      } catch (error) {
        console.warn('Could not save recent models:', error);
      }
      if (!current()) return;
      onModelSelected?.(model.name, model.provider);
      onClose();
    } catch (error) {
      if (current()) setApplyError(error instanceof Error ? error.message : String(error));
    } finally {
      if (current()) setSubmission(null);
    }
  };

  const selectSmart = async () => {
    if (!smartModel || submitting) return;
    const scope = owner.current;
    const current = () => scope.active && owner.current === scope;
    setSubmission('model');
    setApplyError(null);
    try {
      await assertProviderUsable(smartModel.provider, smartModel.name);
      if (!current()) return;
      if (sessionId) {
        if (currentProvider !== smartModel.provider) {
          await acpSetSessionProviderModel(sessionId, smartModel.provider, smartModel.name);
          if (!current()) return;
        }
        await acpSetRoutingPolicy(sessionId, 'smart');
        if (!current()) return;
      }
      setWindowRoutingPolicy({ policy: 'smart', providerId: smartModel.provider });
      // Keep the last explicit model/effort separately; auto choices are not defaults.
      onRoutingSelected?.();
      onClose();
    } catch (error) {
      if (current()) setApplyError(error instanceof Error ? error.message : String(error));
    } finally {
      if (current()) setSubmission(null);
    }
  };

  const applyThinking = async (effort: ThinkingEffort) => {
    const model = models.find(
      (candidate) => candidate.name === currentModel && candidate.provider === currentProvider
    );
    if (
      !model ||
      submitting ||
      effort === appliedThinking ||
      !thinkingOptions.some((option) => option.value === effort)
    )
      return;
    setSubmission('depth');
    setApplyError(null);
    const scope = owner.current;
    const current = () => scope.active && owner.current === scope;
    let confirmed = appliedThinking;
    try {
      const selected = {
        ...model,
        request_params: { ...model.request_params, thinking_effort: effort },
      };
      if (sessionId) {
        await acpSetSessionThinkingEffort(sessionId, effort);
        if (!current()) return;
        setNewChatModel(selected);
        setWindowRoutingPolicy({ policy: 'manual' });
      } else if (!(await changeModel(null, selected, forNewChat, current))) {
        if (current()) setThinkingEffort(confirmed);
        return;
      }
      if (!current()) return;
      confirmed = effort;
      setAppliedThinking(effort);
      await acpSaveThinkingEffort(effort);
    } catch (error) {
      if (current()) {
        setThinkingEffort(confirmed);
        setApplyError(error instanceof Error ? error.message : String(error));
      }
    } finally {
      if (current()) setSubmission(null);
    }
  };

  const applyServiceTier = async (tier: ServiceTier) => {
    if (submitting || !serviceTier || tier === serviceTier) return;
    const scope = owner.current;
    const current = () => scope.active && owner.current === scope;
    let confirmed = serviceTier;
    setSubmission('tier');
    setServiceTier(tier);
    setApplyError(null);
    try {
      if (sessionId) {
        confirmed = await acpSetSessionServiceTier(sessionId, tier);
        if (!current()) return;
        setServiceTier(confirmed);
      }
      await acpSaveServiceTier(sessionId ? confirmed : tier);
    } catch (error) {
      if (current()) {
        setServiceTier(confirmed);
        setApplyError(error instanceof Error ? error.message : String(error));
      }
    } finally {
      if (current()) setSubmission(null);
    }
  };

  const depthLabels: Partial<Record<ThinkingEffort, typeof i18n.off>> = {
    off: i18n.off,
    low: routingMessages.analyze,
    medium: routingMessages.refine,
    high: routingMessages.deep,
    max: i18n.max,
  };
  const effortOptions = thinkingOptions.map(({ value, label }) => ({
    value,
    label: depthLabels[value] ? intl.formatMessage(depthLabels[value]) : label,
  }));
  const [collapsedProviders, setCollapsedProviders] = useState<Set<string>>(() => new Set());
  const providerGroups = new Map<string, Model[]>();
  for (const model of models) {
    const group = providerGroups.get(model.provider);
    if (group) group.push(model);
    else providerGroups.set(model.provider, [model]);
  }
  const canAdjustModel = !smart &&
    models.some((model) => model.name === currentModel && model.provider === currentProvider);
  const canAdjustThinking = canAdjustModel && thinkingOptions.length > 1;

  const content = (
    <>
      {presentation === 'dialog' ? (
        <DialogHeader className="sr-only">
          <DialogTitle>{titleOverride || intl.formatMessage(i18n.title)}</DialogTitle>
          <DialogDescription>{intl.formatMessage(i18n.description)}</DialogDescription>
        </DialogHeader>
      ) : (
        <h2 id={titleId} className="sr-only">
          {intl.formatMessage(i18n.title)}
        </h2>
      )}
      {loading && !models.length ? (
        <p role="status" className="px-2 py-1.5 text-xs text-text-secondary">
          {intl.formatMessage(i18n.loading)}
        </p>
      ) : (
        <div className="max-h-72 space-y-1 overflow-y-auto">
          {canSelectSmart && (
            <button
              data-testid="smart-routing-option"
              type="button"
              role="radio"
              aria-checked={smart}
              disabled={submitting}
              onClick={() => void selectSmart()}
              className={`flex w-full items-center gap-3 rounded-lg px-3 py-2 text-left hover:bg-background-secondary disabled:opacity-60 ${smart ? 'bg-background-secondary' : ''}`}
            >
              <Pyramid
                size={14}
                aria-hidden="true"
                className="shrink-0 text-blue-600 dark:text-blue-200"
              />
              <span className="min-w-0 flex-1 text-sm font-medium text-blue-600 dark:text-blue-200">
                {intl.formatMessage(routingMessages.displayName)}
              </span>
              {smart && (
                <Check
                  size={16}
                  className="text-blue-600 dark:text-blue-200"
                  aria-label={intl.formatMessage(i18n.current)}
                />
              )}
            </button>
          )}
          {[...providerGroups].map(([provider, entries]) => {
            const label =
              provider === 'chatgpt_codex'
                ? intl.formatMessage(subscriptionName)
                : (supportedProviderName(provider) ?? entries[0].subtext ?? provider);
            const collapsed = collapsedProviders.has(provider);
            return (
              <section key={provider} className="border-b border-border-primary pb-1">
                <button
                  type="button"
                  aria-expanded={!collapsed}
                  className="flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-left text-xs font-medium text-text-secondary hover:bg-background-secondary"
                  onClick={() =>
                    setCollapsedProviders((previous) => {
                      const next = new Set(previous);
                      if (next.has(provider)) next.delete(provider);
                      else next.add(provider);
                      return next;
                    })
                  }
                >
                  <ProviderLogo providerName={provider} compact />
                  <span className="flex-1">{label}</span>
                  <ChevronRight
                    aria-hidden="true"
                    className={`size-3.5 ${collapsed ? '' : 'rotate-90'}`}
                  />
                </button>
                {!collapsed && (
                  <div role="radiogroup" aria-label={label} className="pl-4">
                    {entries.map((model) => {
                      const selected =
                        !smart && model.name === currentModel && model.provider === currentProvider;
                      return (
                        <button
                          key={JSON.stringify([model.provider, model.name])}
                          type="button"
                          role="radio"
                          aria-label={`${formatModelName(model.alias || model.name)} ${model.subtext || model.provider}`}
                          aria-checked={selected}
                          disabled={submission === 'model'}
                          onClick={() => void selectModel(model)}
                          className={`flex w-full items-center gap-3 rounded-lg px-3 py-2 text-left hover:bg-background-secondary disabled:opacity-60 ${selected ? 'bg-background-secondary' : ''}`}
                        >
                          <span className="flex-1 min-w-0">
                            <span className="block text-sm font-medium break-words">
                              <ModelLabel
                                name={formatModelName(model.alias || model.name)}
                                serviceTier={selected ? serviceTier : undefined}
                                effort={selected && canAdjustThinking ? thinkingEffort : undefined}
                              />
                            </span>
                          </span>
                          {selected && (
                            <Check size={16} aria-label={intl.formatMessage(i18n.current)} />
                          )}
                        </button>
                      );
                    })}
                  </div>
                )}
              </section>
            );
          })}
          {!loading && loadFailed && (
            <div className="flex items-center justify-between gap-2 px-2">
              <p role="alert" className="text-sm text-text-secondary">
                {intl.formatMessage(i18n.loadFailed)}
              </p>
              {!models.length && (
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={() => {
                    manualInventoryRefresh.current = true;
                    setRefreshRequest((request) => request + 1);
                  }}
                >
                  {intl.formatMessage(i18n.retry)}
                </Button>
              )}
            </div>
          )}
          {!models.length && !loadFailed && (
            <p className="text-sm text-text-secondary">{intl.formatMessage(i18n.empty)}</p>
          )}
          {models.length > 0 && (
            <Button
              variant="ghost"
              size="sm"
              className="w-full justify-start gap-2"
              disabled={loading || submitting}
              onClick={() => {
                manualInventoryRefresh.current = true;
                setRefreshRequest((request) => request + 1);
              }}
            >
              <RefreshCw aria-hidden="true" className="size-4" />
              {intl.formatMessage(i18n.refresh)}
            </Button>
          )}
          <Button
            variant="ghost"
            size="sm"
            className="w-full justify-start gap-2"
            disabled={submitting}
            onClick={() => {
              onClose();
              setView('ConfigureProviders');
            }}
          >
            <Plus aria-hidden="true" className="size-4" />
            {intl.formatMessage(i18n.addModels)}
          </Button>
        </div>
      )}
      {canAdjustModel && (canAdjustThinking || serviceTier) && (
        <div
          aria-busy={submission === 'depth' || submission === 'tier'}
          className="mx-1 space-y-2 border-t border-border-primary px-2 pb-1.5 pt-2.5"
        >
          {canAdjustThinking && (
            <SelectionAxis
              id="thinking-depth"
              label={intl.formatMessage(i18n.thinking)}
              options={effortOptions}
              value={thinkingEffort}
              disabled={submitting}
              onSelect={(next) => {
                setThinkingEffort(next);
                void applyThinking(next);
              }}
            />
          )}
          {serviceTier && (
            <SelectionAxis<ServiceTier>
              id="service-tier"
              label={intl.locale.startsWith('zh') ? '速度' : 'Speed'}
              options={[
                { value: 'default', label: intl.locale.startsWith('zh') ? '标准' : 'Standard' },
                { value: 'priority', label: 'Fast' },
              ]}
              value={serviceTier}
              disabled={submitting}
              onSelect={applyServiceTier}
            />
          )}
        </div>
      )}
      {applyError && (
        <div role="alert" className="text-xs text-text-secondary">
          <p>{intl.formatMessage(i18n.selectionFailed)}</p>
          <details className="mt-1">
            <summary>{intl.formatMessage(i18n.diagnostic)}</summary>
            <p className="mt-1 break-words">{applyError}</p>
          </details>
        </div>
      )}
      {submission === 'model' && <LoaderCircle className="ml-auto animate-spin" size={16} />}
    </>
  );
  if (presentation === 'popover')
    return (
      <Popover.Portal>
        <Popover.Content
          data-testid="composer-model-picker"
          side="top"
          align="start"
          sideOffset={6}
          avoidCollisions={false}
          aria-labelledby={titleId}
          style={{ width: popoverSize?.width ?? 320, maxHeight: popoverSize?.maxHeight ?? 560 }}
          className="composer-tray z-50 flex flex-col gap-2 overflow-y-auto rounded-[10px] border border-border-primary bg-background-primary p-1.5 text-text-primary shadow-lg"
          onEscapeKeyDown={(event) => {
            if (submitting) event.preventDefault();
          }}
          onInteractOutside={(event) => {
            if (submitting) event.preventDefault();
          }}
        >
          {content}
        </Popover.Content>
      </Popover.Portal>
    );
  return (
    <Dialog
      open
      onOpenChange={() => {
        if (!submitting) onClose();
      }}
    >
      <DialogContent className="gap-2 px-3 pb-3 pt-11 sm:max-w-[360px]">{content}</DialogContent>
    </Dialog>
  );
};
