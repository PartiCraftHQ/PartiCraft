import type {
  CanonicalModelInfoDto,
  CustomProviderCreateRequest_unstable,
  CustomProviderReadResponse_unstable,
  ProviderSecretDto,
  ProviderInventoryEntryDto,
  RefreshProviderInventoryResponse_unstable,
  ProviderTemplateCatalogEntryDto,
  ProviderTemplateDto,
} from '@tianix/agent-client';
import { zCanonicalModelInfoResponse_unstable } from '@tianix/agent-client';
import { methods } from '@agentclientprotocol/sdk';
import type {
  ProviderDetails,
  ThinkingEffort,
  UpdateCustomProviderRequest,
} from '../types/providers';
import { getAcpClient } from './acpConnection';
import { acpChatSessionActions, acpChatSessionStore } from './chatSessionStore';
import {
  isProviderUsable,
  notifyProviderConfigurationChanged,
  providerUnavailableError,
} from './providerAvailability';
import { listLocalModels } from './local-inference';

export type { CanonicalModelInfoDto, ProviderSecretDto };

const INVENTORY_REFRESH_POLL_INTERVAL_MS = 100;
const INVENTORY_REFRESH_TIMEOUT_MS = 30_000;

function throwIfAborted(signal?: globalThis.AbortSignal) {
  if (signal?.aborted) throw new DOMException('The operation was aborted', 'AbortError');
}

function waitForInventoryPoll(signal?: globalThis.AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    const timeout = window.setTimeout(() => {
      signal?.removeEventListener('abort', abort);
      resolve();
    }, INVENTORY_REFRESH_POLL_INTERVAL_MS);
    const abort = () => {
      window.clearTimeout(timeout);
      reject(new DOMException('The operation was aborted', 'AbortError'));
    };
    signal?.addEventListener('abort', abort, { once: true });
  });
}

function providerEntryToDetails(entry: ProviderInventoryEntryDto): ProviderDetails {
  return {
    name: entry.providerId,
    is_configured: entry.configured,
    is_available: entry.available,
    is_refreshing: entry.refreshing,
    last_refresh_error: entry.lastRefreshError ?? null,
    inventory_updated_at: entry.lastUpdatedAt ?? null,
    inventory_stale: entry.stale,
    supports_refresh: entry.supportsRefresh,
    visible_in_setup: entry.visibleInSetup,
    deprecated: entry.deprecated,
    replacement: entry.replacement ?? null,
    provider_type: entry.providerType as ProviderDetails['provider_type'],
    uses_acp: entry.acp ?? false,
    metadata: {
      name: entry.providerId,
      display_name: entry.providerName,
      description: entry.description,
      default_model: entry.defaultModel,
      model_doc_link: '',
      config_keys: entry.configKeys.map((key) => ({
        name: key.name,
        required: key.required,
        secret: key.secret,
        default: key.default ?? null,
        oauth_flow: key.oauthFlow ?? false,
        device_code_flow: key.deviceCodeFlow ?? false,
        primary: key.primary ?? false,
      })),
      known_models: entry.models.map((model) => ({
        name: model.id,
        ...(model.name !== model.id ? { display_name: model.name } : {}),
        context_limit: model.contextLimit ?? undefined,
        reasoning: model.reasoning ?? undefined,
      })),
      setup_steps: entry.setupSteps,
    },
  };
}

function updateRequestToCreate(
  request: UpdateCustomProviderRequest
): CustomProviderCreateRequest_unstable {
  return {
    engine: request.engine,
    displayName: request.display_name,
    apiUrl: request.api_url,
    apiKey: request.api_key || null,
    models: request.models,
    supportsStreaming: request.supports_streaming ?? null,
    headers: request.headers ?? undefined,
    requiresAuth: request.requires_auth ?? true,
    catalogProviderId: request.catalog_provider_id ?? null,
    basePath: request.base_path ?? null,
    toolshim: request.toolshim,
    preservesThinking: request.preserves_thinking ?? null,
  };
}

export async function acpListProviderDetails(): Promise<ProviderDetails[]> {
  const client = await getAcpClient();
  const { entries } = await client.particraft.providersList_unstable({});
  return entries.map(providerEntryToDetails);
}

export async function acpListSetupProviderDetails(): Promise<ProviderDetails[]> {
  const providers = await acpListProviderDetails();
  return providers.filter((provider) => provider.visible_in_setup);
}

export async function acpListSettingsProviderDetails(): Promise<ProviderDetails[]> {
  const providers = await acpListProviderDetails();
  return providers.filter((provider) => provider.visible_in_setup || provider.is_configured);
}

export async function acpGetProviderDetails(providerId: string): Promise<ProviderDetails> {
  const client = await getAcpClient();
  const { entries } = await client.particraft.providersList_unstable({ providerIds: [providerId] });
  const entry = entries.find((candidate) => candidate.providerId === providerId);
  if (!entry) throw new Error(`Unknown provider: ${providerId}`);
  return providerEntryToDetails(entry);
}

/** Recheck at the action boundary: a previously rendered option may have been revoked. */
export async function assertProviderUsable(providerId: string, modelId?: string | null) {
  const provider = await acpGetProviderDetails(providerId);
  if (!isProviderUsable(provider)) throw await providerUnavailableError();
  if (
    providerId === 'chatgpt_codex' &&
    modelId &&
    !provider.metadata.known_models.some((model) => model.name === modelId)
  ) {
    throw await providerUnavailableError();
  }
  if (providerId === 'local' && modelId) {
    const models = await listLocalModels();
    if (!models.some((model) => model.id === modelId && model.status.state === 'Downloaded'))
      throw await providerUnavailableError();
  }
  return provider;
}

async function waitForProviderInventoryRefresh(
  client: Awaited<ReturnType<typeof getAcpClient>>,
  providerId: string,
  refresh: RefreshProviderInventoryResponse_unstable,
  signal?: globalThis.AbortSignal
): Promise<ProviderDetails> {
  const shouldWait =
    refresh.started.includes(providerId) ||
    refresh.skipped?.some(
      (skip) => skip.providerId === providerId && skip.reason === 'already_refreshing'
    );

  let entry: ProviderInventoryEntryDto | undefined;
  const attempts = shouldWait
    ? INVENTORY_REFRESH_TIMEOUT_MS / INVENTORY_REFRESH_POLL_INTERVAL_MS
    : 1;
  for (let attempt = 0; attempt < attempts; attempt += 1) {
    throwIfAborted(signal);
    const response = await client.particraft.providersList_unstable({ providerIds: [providerId] });
    throwIfAborted(signal);
    entry = response.entries.find((candidate) => candidate.providerId === providerId);
    if (!entry) throw new Error(`Unknown provider: ${providerId}`);
    if (!entry.refreshing) return providerEntryToDetails(entry);
    await waitForInventoryPoll(signal);
  }

  if (!entry) throw new Error(`Unknown provider: ${providerId}`);
  throw new Error(`Timed out while checking ${entry.providerName}`);
}

export async function acpRefreshProviderDetails(
  providerId: string,
  signal?: globalThis.AbortSignal
): Promise<{
  provider: ProviderDetails;
  connectionChecked: boolean;
  readinessError: string | null;
}> {
  const client = await getAcpClient();
  throwIfAborted(signal);
  const { entries } = await client.particraft.providersList_unstable({ providerIds: [providerId] });
  throwIfAborted(signal);
  const entry = entries.find((candidate) => candidate.providerId === providerId);
  if (!entry) throw new Error(`Unknown provider: ${providerId}`);

  if (!entry.available || !entry.configured) {
    return {
      provider: providerEntryToDetails(entry),
      connectionChecked: false,
      readinessError: null,
    };
  }

  if (entry.acp) {
    const readiness = await client.particraft.providersReadinessCheck_unstable({ providerId });
    throwIfAborted(signal);
    if (!readiness.ready) {
      return {
        provider: providerEntryToDetails(entry),
        connectionChecked: true,
        readinessError: readiness.error ?? 'Provider is not ready',
      };
    }
  }

  if (entry.supportsRefresh) {
    const refresh = await client.particraft.providersInventoryRefresh_unstable({
      providerIds: [providerId],
    });
    const provider = await waitForProviderInventoryRefresh(client, providerId, refresh, signal);
    return { provider, connectionChecked: true, readinessError: null };
  }

  return {
    provider: providerEntryToDetails(entry),
    connectionChecked: entry.acp === true,
    readinessError: null,
  };
}

export async function acpListProviderModels(providerId: string) {
  const client = await getAcpClient();
  const { entries } = await client.particraft.providersList_unstable({ providerIds: [providerId] });
  return entries.find((e) => e.providerId === providerId)?.models ?? [];
}

/** Query the provider through the Agent instead of reading the cached inventory. */
export async function acpFetchSupportedProviderModels(providerId: string, signal: AbortSignal) {
  const client = await getAcpClient();
  throwIfAborted(signal);
  const { models } = await client.particraft.providersSupportedModelsList_unstable({ providerId });
  throwIfAborted(signal);
  return models;
}

export async function acpListProviderCatalogEntries(
  format?: string
): Promise<ProviderTemplateCatalogEntryDto[]> {
  const client = await getAcpClient();
  const { providers } = await client.particraft.providersCatalogList_unstable(format ? { format } : {});
  return providers;
}

export async function acpGetProviderTemplate(providerId: string): Promise<ProviderTemplateDto> {
  const client = await getAcpClient();
  const { template } = await client.particraft.providersCatalogTemplate_unstable({ providerId });
  return template;
}

export async function acpGetCustomProvider(
  providerId: string
): Promise<CustomProviderReadResponse_unstable> {
  const client = await getAcpClient();
  return client.particraft.providersCustomRead_unstable({ providerId });
}

export async function acpCreateCustomProviderFromRequest(
  request: UpdateCustomProviderRequest
): Promise<{ provider_name: string }> {
  const client = await getAcpClient();
  const response = await client.particraft.providersCustomCreate_unstable(
    updateRequestToCreate(request)
  );
  notifyProviderConfigurationChanged();
  return { provider_name: response.providerId };
}

export async function acpUpdateCustomProviderFromRequest(
  providerId: string,
  request: UpdateCustomProviderRequest
): Promise<void> {
  const client = await getAcpClient();
  await client.particraft.providersCustomUpdate_unstable({
    providerId,
    ...updateRequestToCreate(request),
  });
  notifyProviderConfigurationChanged();
}

export async function acpDeleteCustomProvider(providerId: string): Promise<void> {
  const client = await getAcpClient();
  await client.particraft.providersCustomDelete_unstable({ providerId });
  notifyProviderConfigurationChanged();
}

export async function acpReadProviderConfig(providerId: string) {
  const client = await getAcpClient();
  const { fields } = await client.particraft.providersConfigRead_unstable({ providerId });
  return fields;
}

export async function acpDeleteProviderConfig(providerId: string): Promise<void> {
  const client = await getAcpClient();
  await client.particraft.providersConfigDelete_unstable({ providerId });
  notifyProviderConfigurationChanged();
}

export type SaveProviderConfigResult =
  | Awaited<
      ReturnType<
        Awaited<ReturnType<typeof getAcpClient>>['particraft']['providersConfigSave_unstable']
      >
    >
  | {
      is_configured?: boolean;
      isConfigured?: boolean;
      status?: {
        providerId?: string;
        isConfigured?: boolean;
        is_configured?: boolean;
      };
    }
  | void;

export async function acpSaveProviderConfig(
  providerId: string,
  fields: { key: string; value: string }[]
): Promise<SaveProviderConfigResult> {
  const client = await getAcpClient();
  const response = await client.particraft.providersConfigSave_unstable({ providerId, fields });
  notifyProviderConfigurationChanged();
  return response;
}

export async function acpEnableProvider(
  providerId: string,
  signal?: globalThis.AbortSignal
): Promise<ProviderDetails> {
  const client = await getAcpClient();
  throwIfAborted(signal);
  const { refresh } = await client.particraft.providersConfigSave_unstable({
    providerId,
    fields: [],
  });
  throwIfAborted(signal);
  const provider = await waitForProviderInventoryRefresh(client, providerId, refresh, signal);
  notifyProviderConfigurationChanged();
  return provider;
}

export async function acpAuthenticateProvider(providerId: string): Promise<void> {
  const client = await getAcpClient();
  await client.particraft.providersConfigAuthenticate_unstable({ providerId });
  notifyProviderConfigurationChanged();
}

export function acpConnectChatGptSubscription(newAccount: boolean) {
  const providerId = 'chatgpt_codex';
  const attemptId = crypto.randomUUID();
  // Keep cancellation on the same connection as the pending authorization.
  const connection = getAcpClient();
  const result = connection.then(async (client) => {
    const params = { providerId, newAccount, attemptId };
    const { refresh } = await client.particraft.providersConfigAuthenticate_unstable(params);
    const provider = await waitForProviderInventoryRefresh(client, providerId, refresh);
    notifyProviderConfigurationChanged();
    if (provider.last_refresh_error) throw new Error(provider.last_refresh_error);
    return provider;
  });
  return {
    result,
    async cancel() {
      const client = await connection;
      const response = (await client.connection.agent.request(
        '_particraft/unstable/providers/config/authenticate/cancel',
        { providerId, attemptId }
      )) as { cancelled: boolean };
      return response.cancelled === true;
    },
  };
}

export async function acpListProviderSecrets(): Promise<ProviderSecretDto[]> {
  const client = await getAcpClient();
  const { secrets } = await client.particraft.providersSecretsList_unstable({});
  return secrets;
}

export async function acpDeleteProviderSecret(id: string): Promise<void> {
  const client = await getAcpClient();
  await client.particraft.providersSecretsDelete_unstable({ id });
  notifyProviderConfigurationChanged();
}

export async function acpGetCanonicalModelInfo(
  provider: string,
  model: string
): Promise<CanonicalModelInfoDto | null> {
  const client = await getAcpClient();
  const { modelInfo } = await client.particraft.providersCanonicalModelInfo_unstable({
    provider,
    model,
  });
  return modelInfo ?? null;
}

export async function acpReadDefaults(): Promise<{
  providerId: string | null;
  modelId: string | null;
}> {
  const client = await getAcpClient();
  const response = await client.particraft.defaultsRead_unstable({});
  return {
    providerId: response.providerId ?? null,
    modelId: response.modelId ?? null,
  };
}

export async function acpSaveDefaults(providerId: string, modelId?: string | null): Promise<void> {
  await assertProviderUsable(providerId, modelId);
  const client = await getAcpClient();
  await client.particraft.defaultsSave_unstable({ providerId, modelId: modelId ?? null });
}

export async function acpClearDefaults(): Promise<void> {
  const client = await getAcpClient();
  await client.particraft.defaultsClear_unstable({});
}

export async function acpReadThinkingEffort(): Promise<ThinkingEffort | null> {
  const client = await getAcpClient();
  const response = await client.particraft.preferencesRead_unstable({
    keys: ['particraftThinkingEffort'],
  });
  const value = response.values.find((v) => v.key === 'particraftThinkingEffort')?.value;
  return typeof value === 'string' ? (value as ThinkingEffort) : null;
}

export type ServiceTier = 'default' | 'priority';

function serviceTierValue(value: unknown): ServiceTier | undefined {
  return value === 'default' || value === 'priority' ? value : undefined;
}

export interface ModelThinkingEffort {
  serviceTier?: { currentValue: ServiceTier; options: Array<{ value: string; label: string }> };
  currentValue: string;
  options: Array<{ value: string; label: string }>;
}

export async function acpReadModelThinkingEffort(
  provider: string,
  model: string,
  sessionId?: string | null
): Promise<ModelThinkingEffort> {
  const client = await getAcpClient();
  const request = { provider, model, ...(sessionId ? { sessionId } : {}) };
  if (provider !== 'chatgpt_codex' && provider !== 'openai') {
    const response = await client.particraft.providersCanonicalModelInfo_unstable(request);
    return response.thinkingEffort ?? { currentValue: '', options: [] };
  }

  // Older clients strip serviceTier during parsing. Validate both axes from one ACP response.
  const raw = await client.connection.agent.request(
    '_particraft/unstable/providers/canonical-model-info', request
  );
  const schema = zCanonicalModelInfoResponse_unstable;
  const { thinkingEffort, serviceTier } = schema.extend({
    serviceTier: schema.shape.thinkingEffort.nullish(),
  }).parse(raw);
  const currentValue = serviceTierValue(serviceTier?.currentValue);
  if (currentValue && serviceTier && ['default', 'priority'].every((tier) =>
    serviceTier.options.some(({ value }) => value === tier))) {
    return { ...thinkingEffort, serviceTier: { currentValue, options: serviceTier.options } };
  }
  return thinkingEffort;
}

export async function acpSetSessionThinkingEffort(
  sessionId: string,
  effort: string
): Promise<void> {
  const client = await getAcpClient();
  const response = await client.connection.agent.request(methods.agent.session.setConfigOption, {
    sessionId,
    configId: 'thinking_effort',
    value: effort,
  });
  const applied = extractAppliedSessionProviderModel(response.configOptions);
  syncSessionProviderModelInStore(sessionId, { ...applied, thinkingEffort: applied.thinkingEffort ?? effort });
}

export async function acpSetSessionServiceTier(sessionId: string, tier: ServiceTier) {
  const client = await getAcpClient();
  const response = await client.connection.agent.request(methods.agent.session.setConfigOption, {
    sessionId,
    configId: 'service_tier',
    value: tier,
  });
  const applied = extractAppliedSessionProviderModel(response.configOptions);
  const serviceTier = applied.serviceTier ?? tier;
  syncSessionProviderModelInStore(sessionId, { ...applied, serviceTier });
  return serviceTier;
}

export async function acpSaveServiceTier(tier: ServiceTier) {
  const client = await getAcpClient();
  await client.connection.agent.request('_particraft/unstable/preferences/save', {
    values: [{ key: 'particraftServiceTier', value: tier }],
  });
}

export async function acpSaveThinkingEffort(effort: ThinkingEffort): Promise<void> {
  // The global fallback uses PartiCraft's normalized enum; provider-native choices
  // remain attached to the selected model/session rather than being renamed.
  if (!['off', 'low', 'medium', 'high', 'max'].includes(effort)) return;
  const client = await getAcpClient();
  type SaveKey = NonNullable<
    Parameters<typeof client.particraft.preferencesSave_unstable>[0]['values']
  >[number]['key'];
  await client.particraft.preferencesSave_unstable({
    values: [
      {
        key: 'particraftThinkingEffort' as unknown as SaveKey,
        value: effort,
      },
    ],
  });
}

export type AppliedSessionProviderModel = {
  providerId?: string;
  modelId?: string;
  thinkingEffort?: string;
  serviceTier?: ServiceTier;
};

function extractAppliedSessionProviderModel(configOptions: unknown): AppliedSessionProviderModel {
  if (!Array.isArray(configOptions)) {
    return {};
  }

  const applied: AppliedSessionProviderModel = {};

  for (const option of configOptions) {
    if (!option || typeof option !== 'object') {
      continue;
    }

    const id = 'id' in option ? option.id : undefined;
    if (id !== 'provider' && id !== 'model' && id !== 'thinking_effort' && id !== 'service_tier') {
      continue;
    }

    const currentValue = selectCurrentValue(option);
    if (typeof currentValue !== 'string') {
      continue;
    }

    if (id === 'provider') {
      applied.providerId = currentValue;
    } else if (id === 'model') {
      applied.modelId = currentValue;
    } else if (id === 'service_tier') {
      applied.serviceTier = serviceTierValue(currentValue);
    } else {
      applied.thinkingEffort = currentValue;
    }
  }

  return applied;
}

function selectCurrentValue(kind: unknown): unknown {
  if (!kind || typeof kind !== 'object') {
    return undefined;
  }

  if ('type' in kind && kind.type === 'select' && 'currentValue' in kind) {
    return kind.currentValue;
  }

  return undefined;
}

function syncSessionProviderModelInStore(
  sessionId: string,
  { providerId, modelId, thinkingEffort, serviceTier }: AppliedSessionProviderModel
): void {
  if (!providerId && !modelId && !thinkingEffort && !serviceTier) return;
  const currentSession = acpChatSessionStore.getSnapshot(sessionId)?.session;
  if (!currentSession) return;
  const nextModelName = modelId ?? currentSession.model_config?.model_name;
  const nextRequestParams = { ...currentSession.model_config?.request_params };
  if (thinkingEffort !== undefined) nextRequestParams.thinking_effort = thinkingEffort;
  if (serviceTier) nextRequestParams.service_tier = serviceTier;
  else if ((providerId && providerId !== currentSession.provider_name) ||
           nextModelName !== currentSession.model_config?.model_name) {
    delete nextRequestParams.service_tier;
  }
  acpChatSessionActions.setSessionMetadata(sessionId, {
    ...currentSession,
    provider_name: providerId ?? currentSession.provider_name,
    model_config: nextModelName
      ? {
          ...(currentSession.model_config ?? { toolshim: false }),
          model_name: nextModelName,
          request_params: nextRequestParams,
        }
      : currentSession.model_config,
  });
}

async function readPreviousSessionProviderModel(
  client: Awaited<ReturnType<typeof getAcpClient>>,
  sessionId: string
): Promise<AppliedSessionProviderModel> {
  const snapshotSession = acpChatSessionStore.getSnapshot(sessionId)?.session;
  const prevEffort = snapshotSession?.model_config?.request_params?.thinking_effort;
  const fromStore: AppliedSessionProviderModel = {
    providerId: snapshotSession?.provider_name ?? undefined,
    modelId: snapshotSession?.model_config?.model_name ?? undefined,
    serviceTier: serviceTierValue(snapshotSession?.model_config?.request_params?.service_tier),
    thinkingEffort: typeof prevEffort === 'string' ? prevEffort : undefined,
  };
  if (fromStore.providerId || typeof client.particraft?.sessionInfo_unstable !== 'function') {
    return fromStore;
  }
  try {
    const info = await client.particraft.sessionInfo_unstable({ sessionId });
    const meta = (info?.session as { _meta?: Record<string, unknown> } | undefined)?._meta;
    return {
      providerId:
        typeof meta?.providerId === 'string' ? meta.providerId : fromStore.providerId,
      modelId: typeof meta?.modelId === 'string' ? meta.modelId : fromStore.modelId,
      thinkingEffort: fromStore.thinkingEffort,
      serviceTier: serviceTierValue(meta?.serviceTier) ?? fromStore.serviceTier,
    };
  } catch {
    return fromStore;
  }
}

/**
 * Switch the provider (and model) for an active session via ACP config options.
 *
 * Changing the provider on the server resets the session's model, so the model
 * is applied as a follow-up step when supplied. If step 2 (model) or step 3
 * (thinking_effort) fails, best-effort rolls back to the prior provider/model
 * or re-reads authoritative server state and syncs the local session store.
 */
export async function acpSetSessionProviderModel(
  sessionId: string,
  providerId: string,
  modelId?: string | null,
  thinkingEffort?: ThinkingEffort | null
): Promise<AppliedSessionProviderModel> {
  await assertProviderUsable(providerId, modelId);
  const client = await getAcpClient();
  const previous = await readPreviousSessionProviderModel(client, sessionId);

  let response = await client.connection.agent.request(methods.agent.session.setConfigOption, {
    sessionId,
    configId: 'provider',
    value: providerId,
  });
  let lastApplied: AppliedSessionProviderModel = {
    providerId,
    ...extractAppliedSessionProviderModel(response?.configOptions),
  };

  try {
    if (modelId) {
      response = await client.connection.agent.request(methods.agent.session.setConfigOption, {
        sessionId,
        configId: 'model',
        value: modelId,
      });
      delete lastApplied.serviceTier;
      lastApplied = {
        ...lastApplied,
        ...extractAppliedSessionProviderModel(response?.configOptions),
      };
    }
    if (thinkingEffort != null) {
      response = await client.connection.agent.request(methods.agent.session.setConfigOption, {
        sessionId,
        configId: 'thinking_effort',
        value: thinkingEffort,
      });
      lastApplied = {
        ...lastApplied,
        ...extractAppliedSessionProviderModel(response?.configOptions),
      };
    }
  } catch (stepError) {
    let rolledBack = false;
    if (previous.providerId) {
      try {
        const rbProvider = await client.connection.agent.request(
          methods.agent.session.setConfigOption,
          {
            sessionId,
            configId: 'provider',
            value: previous.providerId,
          }
        );
        lastApplied = {
          providerId: previous.providerId,
          ...extractAppliedSessionProviderModel(rbProvider?.configOptions),
        };
        if (previous.modelId) {
          const rbModel = await client.connection.agent.request(
            methods.agent.session.setConfigOption,
            {
              sessionId,
              configId: 'model',
              value: previous.modelId,
            }
          );
          lastApplied = {
            ...lastApplied,
            ...extractAppliedSessionProviderModel(rbModel?.configOptions),
          };
        }
        if (previous.thinkingEffort) {
          const rbEffort = await client.connection.agent.request(
            methods.agent.session.setConfigOption,
            {
              sessionId,
              configId: 'thinking_effort',
              value: previous.thinkingEffort,
            }
          );
          lastApplied = {
            ...lastApplied,
            ...extractAppliedSessionProviderModel(rbEffort?.configOptions),
          };
        }
        if (previous.serviceTier && previous.serviceTier !== lastApplied.serviceTier) {
          const restored = await client.connection.agent.request(methods.agent.session.setConfigOption, {
            sessionId, configId: 'service_tier', value: previous.serviceTier,
          });
          lastApplied = {
            ...lastApplied, serviceTier: previous.serviceTier,
            ...extractAppliedSessionProviderModel(restored.configOptions),
          };
        }
        rolledBack = true;
      } catch {
        // Rollback failed; fall back to authoritative server re-read or lastApplied.
      }
    }

    if (!rolledBack && typeof client.particraft?.sessionInfo_unstable === 'function') {
      try {
        const info = await client.particraft.sessionInfo_unstable({ sessionId });
        const meta = (info?.session as { _meta?: Record<string, unknown> } | undefined)?._meta;
        if (typeof meta?.providerId === 'string') {
          lastApplied.providerId = meta.providerId;
        }
        if (typeof meta?.modelId === 'string') {
          lastApplied.modelId = meta.modelId;
        }
        lastApplied.serviceTier = serviceTierValue(meta?.serviceTier) ?? lastApplied.serviceTier;
      } catch {
        // Keep lastApplied from the latest successful setConfigOption response.
      }
    }

    syncSessionProviderModelInStore(sessionId, lastApplied);
    if (stepError && typeof stepError === 'object') {
      (stepError as { appliedSessionModel?: AppliedSessionProviderModel }).appliedSessionModel =
        lastApplied;
    }
    throw stepError;
  }

  if (lastApplied.serviceTier || previous.serviceTier) syncSessionProviderModelInStore(sessionId, lastApplied);
  return lastApplied;
}
