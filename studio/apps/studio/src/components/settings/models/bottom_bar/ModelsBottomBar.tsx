import { LoaderCircle, Pyramid, Settings } from 'lucide-react';
import React, { useEffect, useRef, useState } from 'react';
import * as Popover from '@radix-ui/react-popover';
import { useModelAndProvider } from '../../../ModelAndProviderContext';
import { SwitchModelModal } from '../subcomponents/SwitchModelModal';
import type { View } from '../../../../utils/navigationUtils';
import { acpReadModelThinkingEffort, type ServiceTier } from '../../../../acp/providers';
import { ModelLabel } from '../ModelLabel';
import { getModelDisplayName } from '../predefinedModelsUtils';
import { ModelSettingsPanel } from '../../localInference/ModelSettingsPanel';
import { ScrollArea } from '../../../ui/scroll-area';
import { defineMessages, useIntl } from '../../../../i18n';
import type { Message } from '../../../../types/message';
import { Tooltip, TooltipTrigger, TooltipContent, HintTooltip } from '../../../ui/Tooltip';
import { useAcpChatSessionSnapshot } from '../../../../acp/chatSessionStore';
import { ChatState } from '../../../../types/chatState';
import { useWindowRoutingPolicy } from '../../../../acp/windowRoutingPolicy';
import { routingMessages, routingProfileMessage } from '../routingPresentation';
import { prismVisible } from '../../../../types/prismVisibility';
import ProviderLogo from '../../providers/modal/subcomponents/ProviderLogo';

const i18n = defineMessages({
  selectModel: { id: 'modelsBottomBar.selectModel', defaultMessage: 'Select Model' },
  loadingModel: { id: 'modelsBottomBar.loadingModel', defaultMessage: 'Loading model...' },
  changeModel: { id: 'modelsBottomBar.changeModel', defaultMessage: 'Change Model' },
  localModelSettings: {
    id: 'modelsBottomBar.localModelSettings',
    defaultMessage: 'Local Model Settings',
  },
  localModelSettingsTitle: {
    id: 'modelsBottomBar.localModelSettingsTitle',
    defaultMessage: 'Local Model Settings — {modelName}',
  },
  resolvedModel: { id: 'modelsBottomBar.resolvedModel', defaultMessage: 'Resolved model' },
});

interface ModelsBottomBarProps {
  sessionId: string | null;
  dropdownRef: React.RefObject<HTMLDivElement>;
  setView: (view: View) => void;
  sessionModel?: string | null;
  sessionProvider?: string | null;
  latestInference?: Message['metadata']['inference'] | null;
  onModelChanged: (override: { model: string; provider: string }) => void;
  onRoutingChanged?: () => void;
  sessionLoaded?: boolean;
}

export default function ModelsBottomBar({
  sessionId,
  dropdownRef,
  setView,
  sessionModel,
  sessionProvider,
  latestInference,
  onModelChanged,
  onRoutingChanged,
  sessionLoaded,
}: ModelsBottomBarProps) {
  const { currentModel: configModel, currentProvider: configProvider } = useModelAndProvider();
  const currentModel = sessionModel ?? configModel;
  const currentProvider = sessionProvider ?? configProvider;
  const intl = useIntl();
  const [isPickerOpen, setIsPickerOpen] = useState(false);
  const [isLocalModelSettingsOpen, setIsLocalModelSettingsOpen] = useState(false);
  const [serviceTier, setServiceTier] = useState<ServiceTier>();
  const [effort, setEffort] = useState('');
  useEffect(() => {
    setEffort('');
    setServiceTier(undefined);
  }, [currentModel, currentProvider, sessionId]);
  useEffect(() => {
    if (isPickerOpen) return;
    let active = true;
    if (currentProvider && currentModel) {
      void acpReadModelThinkingEffort(currentProvider, currentModel, sessionId)
        .then((capability) => {
          if (!active) return;
          setServiceTier(capability.serviceTier?.currentValue);
          const visible = capability.options.filter(({ value }) => !/^(ultra|persistent)$/i.test(value));
          setEffort(visible.length > 1 && visible.some(({ value }) => value === capability.currentValue)
            ? capability.currentValue : '');
        })
        .catch(() => {});
    }
    return () => {
      active = false;
    };
  }, [currentModel, currentProvider, sessionId, isPickerOpen]);
  const anchor = useRef<HTMLButtonElement>(null);
  const [popoverSize, setPopoverSize] = useState({ width: 320, maxHeight: 560 });
  const snapshot = useAcpChatSessionSnapshot(sessionId ?? '');
  const routing = snapshot?.session?.smart_routing;
  const windowPolicy = useWindowRoutingPolicy();
  const smart =
    prismVisible && (sessionId ? routing?.policy === 'smart' : windowPolicy.policy === 'smart');
  useEffect(() => {
    setIsPickerOpen(false);
  }, [sessionId]);
  useEffect(() => {
    const button = anchor.current;
    const composer = button?.closest('[data-drop-zone]');
    const measure = () => {
      if (!button) return;
      const rect = button.getBoundingClientRect();
      const edge = composer?.getBoundingClientRect().right ?? window.innerWidth;
      setPopoverSize({
        width: Math.max(200, Math.min(320, edge - rect.left - 8)),
        maxHeight: Math.max(160, Math.min(560, rect.top - 16)),
      });
    };
    measure();
    const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(measure);
    if (composer) observer?.observe(composer);
    window.addEventListener('resize', measure);
    return () => {
      observer?.disconnect();
      window.removeEventListener('resize', measure);
    };
  }, [isPickerOpen]);
  const isModelLoading = Boolean(sessionId && !sessionLoaded);
  const isSwitchDisabled =
    isModelLoading ||
    snapshot?.chatState === ChatState.LoadingConversation ||
    snapshot?.chatState === ChatState.RestartingAgent;
  useEffect(() => {
    if (isSwitchDisabled && isPickerOpen) {
      setIsPickerOpen(false);
    }
  }, [isSwitchDisabled, isPickerOpen]);
  const label = currentModel
    ? getModelDisplayName(currentModel)
    : intl.formatMessage(i18n.selectModel);
  const smartName = intl.formatMessage(routingMessages.displayName);
  const profileLabel = routing?.profile
    ? intl.formatMessage(routingProfileMessage(routing.profile))
    : null;
  const smartLabel = profileLabel ? `${smartName} · ${profileLabel}` : smartName;
  const actualModel = routing?.modelId ?? (sessionId ? currentModel : null);
  const smartTitle = [
    intl.formatMessage(routingMessages.modeDescription),
    actualModel &&
      intl.formatMessage(routingMessages.current, { model: getModelDisplayName(actualModel) }),
  ]
    .filter(Boolean)
    .join('\n');
  const resolvedModel =
    latestInference?.provider === currentProvider &&
    latestInference.requestedModel === currentModel &&
    latestInference.resolvedModel !== currentModel
      ? latestInference.resolvedModel
      : null;
  const modelTooltip = smart
    ? smartTitle
    : resolvedModel
      ? `${intl.formatMessage(i18n.resolvedModel)}: ${getModelDisplayName(resolvedModel)}`
      : label;

  return (
    <div className="relative flex items-center min-w-0" ref={dropdownRef}>
      <Popover.Root
        open={isPickerOpen && !isSwitchDisabled}
        onOpenChange={(next) => {
          if (next && isSwitchDisabled) return;
          setIsPickerOpen(next);
        }}
        modal={false}
      >
        <Tooltip>
          <TooltipTrigger asChild>
            <Popover.Trigger asChild>
              <button
                ref={anchor}
                data-testid="composer-model-selector"
                data-tooltip={modelTooltip || undefined}
                type="button"
                aria-label={
                  smart
                    ? `${intl.formatMessage(i18n.changeModel)}: ${smartLabel}`
                    : intl.formatMessage(i18n.changeModel)
                }
                disabled={isSwitchDisabled}
                aria-expanded={isPickerOpen && !isSwitchDisabled}
                aria-haspopup="dialog"
                aria-description={smart ? smartTitle : undefined}
                className={`flex items-center min-w-0 max-w-[380px] rounded-full px-2 py-1 transition-colors hover:bg-background-tertiary/70 disabled:cursor-not-allowed disabled:opacity-50 ${
                  smart
                    ? 'text-blue-600 hover:text-blue-700 dark:text-blue-200 dark:hover:text-blue-100'
                    : 'text-text-secondary hover:text-text-primary'
                }`}
              >
                {smart ? (
                  <Pyramid aria-hidden="true" className="mr-1 h-3.5 w-3.5 flex-shrink-0" />
                ) : !isModelLoading && currentModel && currentProvider ? (
                  <ProviderLogo
                    providerName={currentProvider}
                    compact
                    className="mr-1 size-4 translate-y-px"
                  />
                ) : null}
                {isModelLoading ? (
                  <span
                    data-testid="model-loading-state"
                    className="inline-flex items-center gap-1 truncate text-xs"
                  >
                    <LoaderCircle className="h-3 w-3 animate-spin" />
                    {intl.formatMessage(i18n.loadingModel)}
                  </span>
                ) : (
                  <span
                    className="truncate text-xs"
                    data-testid={smart ? 'smart-routing-profile' : undefined}
                  >
                    {smart ? (
                      <>
                        {smartName}
                        {profileLabel && (
                          <span className="text-text-secondary"> · {profileLabel}</span>
                        )}
                      </>
                    ) : (
                      <ModelLabel name={label} effort={effort} serviceTier={serviceTier} />
                    )}
                  </span>
                )}
              </button>
            </Popover.Trigger>
          </TooltipTrigger>
          {!isPickerOpen && modelTooltip && (
            <TooltipContent
              side="top"
              align="start"
              sideOffset={8}
              avoidCollisions={false}
              style={{ maxWidth: Math.min(280, popoverSize.width) }}
            >
              <span className="whitespace-pre-line">{modelTooltip}</span>
            </TooltipContent>
          )}
        </Tooltip>
        {isPickerOpen && !isSwitchDisabled && (
          <SwitchModelModal
            sessionId={sessionId}
            setView={setView}
            onClose={() => setIsPickerOpen(false)}
            forNewChat={!sessionId}
            sessionModel={currentModel}
            sessionProvider={currentProvider}
            routingState={routing}
            presentation="popover"
            popoverSize={popoverSize}
            onRoutingSelected={onRoutingChanged}
            onModelSelected={(model, provider) => onModelChanged({ model, provider })}
          />
        )}
      </Popover.Root>
      {currentProvider === 'local' && currentModel && (
        <HintTooltip content={intl.formatMessage(i18n.localModelSettings)} side="top">
          <button
            type="button"
            aria-label={intl.formatMessage(i18n.localModelSettings)}
            onClick={() => setIsLocalModelSettingsOpen(true)}
            className="ml-2"
          >
            <Settings className="h-4 w-4" />
          </button>
        </HintTooltip>
      )}
      {isLocalModelSettingsOpen && currentModel && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50">
          <div className="bg-background-primary border border-border-primary rounded-lg shadow-lg w-[480px] max-h-[80vh] flex flex-col">
            <div className="flex items-center justify-between px-4 py-3 border-b border-border-primary">
              <h3 className="text-sm font-medium text-text-primary">
                {intl.formatMessage(i18n.localModelSettingsTitle, {
                  modelName: getModelDisplayName(currentModel),
                })}
              </h3>
              <button onClick={() => setIsLocalModelSettingsOpen(false)} className="text-lg">
                ×
              </button>
            </div>
            <ScrollArea className="flex-1 px-4 py-3 overflow-y-auto max-h-[calc(80vh-52px)]">
              <ModelSettingsPanel modelId={currentModel} />
            </ScrollArea>
          </div>
        </div>
      )}
    </div>
  );
}
