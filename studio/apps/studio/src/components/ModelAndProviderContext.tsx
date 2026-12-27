import React, {
  createContext,
  useContext,
  useState,
  useEffect,
  useMemo,
  useCallback,
  useSyncExternalStore,
  useRef,
} from 'react';
import { getNewChatModel, setNewChatModel, subscribeNewChatModel } from '../acp/newChatModel';
import { toastError, toastSuccess } from '../toasts';
import Model, { getProviderMetadata } from './settings/models/modelInterface';
import type { ProviderMetadata } from '../types/providers';
import { acpChatSessionActions, acpChatSessionStore } from '../acp/chatSessionStore';
import {
  acpReadDefaults,
  acpSaveDefaults,
  acpSetSessionProviderModel,
  assertProviderUsable,
  type AppliedSessionProviderModel,
} from '../acp/providers';
import { useProviderConfigurationRevision } from '../acp/providerAvailability';
import { errorMessage } from '../utils/conversionUtils';
import {
  getModelDisplayName,
  getProviderDisplayName,
} from './settings/models/predefinedModelsUtils';
import { defineMessages, useIntl } from '../i18n';
import { acpSetRoutingPolicy, invalidateRoutingSelection } from '../acp/smartRouting';
import { setWindowRoutingPolicy } from '../acp/windowRoutingPolicy';

const i18n = defineMessages({
  unknownProviderTitle: {
    id: 'modelAndProviderContext.unknownProviderTitle',
    defaultMessage: 'Provider name lookup',
  },
  unknownProviderMsg: {
    id: 'modelAndProviderContext.unknownProviderMsg',
    defaultMessage: 'Unknown provider in config -- please inspect your config.yaml',
  },
  modelChangedTitle: {
    id: 'modelAndProviderContext.modelChangedTitle',
    defaultMessage: 'Model changed',
  },
  switchModelSuccess: {
    id: 'modelAndProviderContext.switchModelSuccess',
    defaultMessage: 'Successfully switched models -- using {model} from {provider}',
  },
  modelChangeFailed: {
    id: 'modelAndProviderContext.modelChangeFailed',
    defaultMessage: '{provider}/{model} failed',
  },
  selectModel: {
    id: 'modelAndProviderContext.selectModel',
    defaultMessage: 'Select Model',
  },
});

interface ModelAndProviderContextType {
  currentModel: string | null;
  currentProvider: string | null;
  newChatModel: Model | null;
  changeModel: (
    sessionId: string | null,
    model: Model,
    forNewChat?: boolean,
    isCurrentSelection?: () => boolean
  ) => Promise<boolean>;
  getCurrentModelAndProvider: () => Promise<{ model: string; provider: string }>;
  getFallbackModelAndProvider: () => Promise<{ model: string; provider: string }>;
  getCurrentModelAndProviderForDisplay: () => Promise<{ model: string; provider: string }>;
  getCurrentModelDisplayName: () => Promise<string>;
  getCurrentProviderDisplayName: () => Promise<string>; // Gets provider display name from subtext
  refreshCurrentModelAndProvider: () => Promise<void>;
}

interface ModelAndProviderProviderProps {
  children: React.ReactNode;
}

const ModelAndProviderContext = createContext<ModelAndProviderContextType | undefined>(undefined);

export { i18n as modelAndProviderMessages };

function patchAcpSessionProviderModel(
  sessionId: string,
  { providerId, modelId, thinkingEffort }: AppliedSessionProviderModel
) {
  if (!providerId && !modelId && !thinkingEffort) return;

  const currentSession = acpChatSessionStore.getSnapshot(sessionId)?.session;
  if (!currentSession) return;

  const nextModelName = modelId ?? currentSession.model_config?.model_name;
  const nextRequestParams =
    thinkingEffort !== undefined
      ? {
          ...(currentSession.model_config?.request_params ?? {}),
          thinking_effort: thinkingEffort,
        }
      : currentSession.model_config?.request_params;

  acpChatSessionActions.setSessionMetadata(sessionId, {
    ...currentSession,
    provider_name: providerId ?? currentSession.provider_name,
    model_config: nextModelName
      ? {
          ...(currentSession.model_config ?? { toolshim: false }),
          model_name: nextModelName,
          ...(nextRequestParams ? { request_params: nextRequestParams } : {}),
        }
      : currentSession.model_config,
  });
}

export const ModelAndProviderProvider: React.FC<ModelAndProviderProviderProps> = ({ children }) => {
  const [currentModel, setCurrentModel] = useState<string | null>(null);
  const [currentProvider, setCurrentProvider] = useState<string | null>(null);
  const intl = useIntl();
  const newChatModel = useSyncExternalStore(subscribeNewChatModel, getNewChatModel);
  const configurationRevision = useProviderConfigurationRevision();
  const selectionRevision = useRef(0);

  const changeModel = useCallback(
    async (
      sessionId: string | null,
      model: Model,
      _forNewChat = false,
      isCurrentSelection?: () => boolean
    ) => {
      const revision = ++selectionRevision.current;
      const current = () =>
        revision === selectionRevision.current && (isCurrentSelection?.() ?? true);
      const modelName = model.name;
      const providerName = model.provider;
      let phase = 'agent';

      try {
        if (sessionId) {
          invalidateRoutingSelection(sessionId);
          if (
            acpChatSessionStore.getSnapshot(sessionId)?.session?.smart_routing?.policy === 'smart'
          )
            await acpSetRoutingPolicy(sessionId, 'manual');
          if (!current()) return false;
          const applied = await acpSetSessionProviderModel(
            sessionId,
            providerName,
            modelName,
            model.request_params?.thinking_effort ?? null
          );
          if (!current()) return false;
          patchAcpSessionProviderModel(sessionId, applied);
        }
        if (!current()) return false;

        // Always persist explicit model choices (settings, new-chat composer, or
        // active-session bottom bar) to backend defaults so restarts keep the
        // latest selection instead of reverting to an earlier OAuth default.
        phase = 'config';
        if (sessionId) {
          try {
            await acpSaveDefaults(providerName, modelName);
          } catch (error) {
            console.warn('Could not persist default model after session switch:', error);
          }
        } else {
          await acpSaveDefaults(providerName, modelName);
        }
        if (!current()) return false;

        setNewChatModel(model);
        setWindowRoutingPolicy({ policy: 'manual' });
        setCurrentProvider(providerName);
        setCurrentModel(modelName);

        toastSuccess({
          title: intl.formatMessage(i18n.modelChangedTitle),
          msg: intl.formatMessage(i18n.switchModelSuccess, {
            model: model.alias ?? modelName,
            provider: model.subtext ?? providerName,
          }),
        });
        return true;
      } catch (error) {
        if (!current()) return false;
        if (sessionId) {
          const recovered = (
            error as { appliedSessionModel?: AppliedSessionProviderModel } | null | undefined
          )?.appliedSessionModel;
          if (recovered) {
            patchAcpSessionProviderModel(sessionId, recovered);
            if (recovered.providerId) setCurrentProvider(recovered.providerId);
            if (recovered.modelId) setCurrentModel(recovered.modelId);
          }
        }
        console.error(`Failed to change model at ${phase} step -- ${modelName} ${providerName}`);
        toastError({
          title: intl.formatMessage(i18n.modelChangeFailed, {
            provider: providerName,
            model: modelName,
          }),
          msg: `${error}`,
          traceback: errorMessage(error),
        });
        return false;
      }
    },
    [intl]
  );

  const getFallbackModelAndProvider = useCallback(async () => {
    const provider = window.appConfig.get('PARTICRAFT_DEFAULT_PROVIDER') as string;
    const model = window.appConfig.get('PARTICRAFT_DEFAULT_MODEL') as string;
    if (provider && model) {
      await acpSaveDefaults(provider, model);
    }
    return { model: model, provider: provider };
  }, []);

  const getCurrentModelAndProvider = useCallback(async () => {
    let model: string | null;
    let provider: string | null;

    try {
      const defaults = await acpReadDefaults();
      model = defaults.modelId;
      provider = defaults.providerId;
    } catch {
      console.error(`Failed to read default model or provider`);
      throw new Error('Failed to read default model or provider');
    }
    if (!model || !provider) {
      return getFallbackModelAndProvider();
    }
    await assertProviderUsable(provider, model);
    return { model: model, provider: provider };
  }, [getFallbackModelAndProvider]);

  const getCurrentModelAndProviderForDisplay = useCallback(async () => {
    const modelProvider = await getCurrentModelAndProvider();
    const currentModel = modelProvider.model;
    const currentProvider = modelProvider.provider;

    // lookup display name
    let metadata: ProviderMetadata;

    try {
      metadata = await getProviderMetadata(String(currentProvider));
    } catch {
      return { model: currentModel, provider: currentProvider };
    }
    const providerDisplayName = metadata.display_name;

    return { model: currentModel, provider: providerDisplayName };
  }, [getCurrentModelAndProvider]);

  const getCurrentModelDisplayName = useCallback(async () => {
    try {
      const { model } = await getCurrentModelAndProvider();
      return getModelDisplayName(model ?? '');
    } catch {
      return intl.formatMessage(i18n.selectModel);
    }
  }, [intl, getCurrentModelAndProvider]);

  const getCurrentProviderDisplayName = useCallback(async () => {
    try {
      const { model } = await getCurrentModelAndProvider();
      const providerDisplayName = getProviderDisplayName(model ?? '');
      if (providerDisplayName) {
        return providerDisplayName;
      }
      // Fall back to regular provider display name lookup
      const { provider } = await getCurrentModelAndProviderForDisplay();
      return provider;
    } catch {
      return '';
    }
  }, [getCurrentModelAndProviderForDisplay, getCurrentModelAndProvider]);

  const refreshCurrentModelAndProvider = useCallback(async () => {
    try {
      const { model, provider } = await getCurrentModelAndProvider();
      setCurrentModel(model);
      setCurrentProvider(provider);
    } catch (_error) {
      setCurrentModel(null);
      setCurrentProvider(null);
      console.error('Failed to refresh current model and provider:', _error);
    }
  }, [getCurrentModelAndProvider]);

  // Load initial model and provider on mount
  useEffect(() => {
    refreshCurrentModelAndProvider();
  }, [refreshCurrentModelAndProvider, configurationRevision]);

  const contextValue = useMemo(
    () => ({
      currentModel,
      currentProvider,
      newChatModel,
      changeModel,
      getCurrentModelAndProvider,
      getFallbackModelAndProvider,
      getCurrentModelAndProviderForDisplay,
      getCurrentModelDisplayName,
      getCurrentProviderDisplayName,
      refreshCurrentModelAndProvider,
    }),
    [
      currentModel,
      currentProvider,
      newChatModel,
      changeModel,
      getCurrentModelAndProvider,
      getFallbackModelAndProvider,
      getCurrentModelAndProviderForDisplay,
      getCurrentModelDisplayName,
      getCurrentProviderDisplayName,
      refreshCurrentModelAndProvider,
    ]
  );

  return (
    <ModelAndProviderContext.Provider value={contextValue}>
      {children}
    </ModelAndProviderContext.Provider>
  );
};

export const useModelAndProvider = () => {
  const context = useContext(ModelAndProviderContext);
  if (context === undefined) {
    throw new Error('useModelAndProvider must be used within a ModelAndProviderProvider');
  }
  return context;
};
