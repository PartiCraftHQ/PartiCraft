import { methods } from '@agentclientprotocol/sdk';
import { PartiCraftExtClient } from '@tianix/agent-client';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { getAcpClient } from '../acpConnection';
import { acpChatSessionActions, acpChatSessionStore } from '../chatSessionStore';
import type { Session } from '../../types/session';
import {
  acpConnectChatGptSubscription,
  acpEnableProvider,
  acpGetProviderDetails,
  acpListProviderDetails,
  acpListSettingsProviderDetails,
  acpListSetupProviderDetails,
  acpRefreshProviderDetails,
  acpSetSessionProviderModel,
  acpReadModelThinkingEffort,
  acpSetSessionThinkingEffort,
  acpSetSessionServiceTier,
  acpSaveServiceTier,
} from '../providers';

vi.mock('../acpConnection', () => ({
  getAcpClient: vi.fn(),
}));

function selectConfigOption(id: string, currentValue: string) {
  return {
    id,
    name: id,
    type: 'select',
    currentValue,
    options: [],
  };
}

describe('ACP providers', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('sends a top-level OAuth intent and cancels that attempt on the same connection', async () => {
    const entry = providerEntry({
      providerId: 'chatgpt_codex',
      models: [{ id: 'new-account-model', name: 'New account model', recommended: true }],
    });
    let authenticate!: (value: unknown) => void;
    const request = vi.fn()
      .mockImplementationOnce(() => new Promise((resolve) => { authenticate = resolve; }))
      .mockResolvedValueOnce({ cancelled: false })
      .mockResolvedValueOnce({ entries: [entry] });
    const agent = { request };
    const client = {
      connection: { agent },
      particraft: new PartiCraftExtClient(agent as unknown as ConstructorParameters<typeof PartiCraftExtClient>[0]),
    };
    vi.mocked(getAcpClient).mockResolvedValue(client as unknown as Awaited<ReturnType<typeof getAcpClient>>);

    const login = acpConnectChatGptSubscription(true);
    await expect(login.cancel()).resolves.toBe(false);
    const id = request.mock.calls[0][1].attemptId;
    expect(typeof id).toBe('string');
    expect(request).toHaveBeenNthCalledWith(1, '_particraft/unstable/providers/config/authenticate', {
      providerId: 'chatgpt_codex',
      newAccount: true,
      attemptId: id,
    });
    expect(request).toHaveBeenNthCalledWith(2, '_particraft/unstable/providers/config/authenticate/cancel', {
      providerId: 'chatgpt_codex',
      attemptId: id,
    });
    expect(getAcpClient).toHaveBeenCalledTimes(1);

    authenticate({
      status: { providerId: 'chatgpt_codex', isConfigured: true },
      refresh: { started: [], skipped: [] },
    });
    const refreshed = await login.result;
    expect(refreshed.metadata.known_models).toEqual([{ name: 'new-account-model', display_name: 'New account model' }]);
  });

  it('reads the selected model capability in its actual session and applies effort without resetting provider or model', async () => {
    const capability = {
      currentValue: 'deep',
      options: [
        { value: 'balanced', label: 'Balanced' },
        { value: 'deep', label: 'Deep' },
      ],
    };
    const client = {
      particraft: {
        providersCanonicalModelInfo_unstable: vi
          .fn()
          .mockResolvedValue({ thinkingEffort: capability }),
      },
      connection: { agent: { request: vi.fn().mockResolvedValue({}) } },
    };
    vi.mocked(getAcpClient).mockResolvedValue(
      client as unknown as Awaited<ReturnType<typeof getAcpClient>>
    );
    expect(await acpReadModelThinkingEffort('native-agent', 'actual-model', 'chat-a')).toEqual(
      capability
    );
    expect(client.particraft.providersCanonicalModelInfo_unstable).toHaveBeenCalledWith({
      provider: 'native-agent',
      model: 'actual-model',
      sessionId: 'chat-a',
    });
    await acpSetSessionThinkingEffort('chat-a', 'balanced');
    expect(client.connection.agent.request).toHaveBeenCalledExactlyOnceWith(
      methods.agent.session.setConfigOption,
      { sessionId: 'chat-a', configId: 'thinking_effort', value: 'balanced' }
    );
  });

  it('reads both model controls together and syncs the confirmed speed without resetting depth', async () => {
    const sid = 'session-fast';
    const serviceTier = {
      currentValue: 'default',
      options: [{ value: 'default', label: 'Standard' }, { value: 'priority', label: 'Fast' }],
    };
    const request = vi.fn()
      .mockResolvedValueOnce({ modelInfo: null, serviceTier })
      .mockResolvedValue({ configOptions: [selectConfigOption('service_tier', 'priority')] });
    vi.mocked(getAcpClient).mockResolvedValue({
      connection: { agent: { request } },
    } as unknown as Awaited<ReturnType<typeof getAcpClient>>);
    acpChatSessionActions.finishSessionLoad(sid, {
      id: sid, provider_name: 'chatgpt_codex', name: 'Test', working_dir: '/test',
      extension_data: {}, message_count: 0, created_at: '', updated_at: '',
      model_config: { model_name: 'gpt', toolshim: false, request_params: { thinking_effort: 'high' } },
    });
    try {
      expect((await acpReadModelThinkingEffort('chatgpt_codex', 'gpt', sid)).serviceTier).toEqual(serviceTier);
      expect(request).toHaveBeenCalledExactlyOnceWith(
        '_particraft/unstable/providers/canonical-model-info',
        { provider: 'chatgpt_codex', model: 'gpt', sessionId: sid }
      );
      request.mockClear();
      expect(await acpSetSessionServiceTier(sid, 'priority')).toBe('priority');
      expect(request).toHaveBeenCalledExactlyOnceWith(methods.agent.session.setConfigOption, {
        sessionId: sid, configId: 'service_tier', value: 'priority',
      });
      expect(acpChatSessionStore.getSnapshot(sid)?.session?.model_config?.request_params).toEqual({
        thinking_effort: 'high', service_tier: 'priority',
      });
      await acpSaveServiceTier('priority');
      expect(request).toHaveBeenLastCalledWith('_particraft/unstable/preferences/save', {
        values: [{ key: 'particraftServiceTier', value: 'priority' }],
      });
      request.mockResolvedValue({ modelInfo: null, serviceTier: {
        ...serviceTier, options: serviceTier.options.slice(0, 1),
      } });
      expect((await acpReadModelThinkingEffort('openai', 'gpt')).serviceTier).toBeUndefined();
    } finally {
      acpChatSessionActions.deleteSnapshot(sid);
    }
  });

  it('reports an effort-setting rejection instead of silently switching model or pretending success', async () => {
    const request = vi.fn().mockRejectedValue(new Error('effort unsupported by current model'));
    vi.mocked(getAcpClient).mockResolvedValue({
      connection: { agent: { request } },
    } as unknown as Awaited<ReturnType<typeof getAcpClient>>);
    await expect(acpSetSessionThinkingEffort('chat-a', 'future')).rejects.toThrow(
      'effort unsupported'
    );
    expect(request).toHaveBeenCalledTimes(1);
  });

  it('exposes Coding Plan in Desktop setup and refreshes newly discovered models', async () => {
    const entry = providerEntry({
      providerId: 'zai_coding_plan',
      providerName: 'Z.AI Coding Plan',
      providerType: 'Declarative',
      acp: false,
      configKeys: [{ name: 'ZAI_CODING_PLAN_API_KEY', required: true, secret: true }],
    });
    const discovered = {
      ...entry,
      models: [{ id: 'glm-future', name: 'glm-future', recommended: true }],
    };
    const client = {
      particraft: {
        providersList_unstable: vi
          .fn()
          .mockResolvedValueOnce({ entries: [entry] })
          .mockResolvedValueOnce({ entries: [entry] })
          .mockResolvedValueOnce({ entries: [discovered] }),
        providersReadinessCheck_unstable: vi.fn().mockRejectedValue(new Error('Not an ACP provider')),
        providersInventoryRefresh_unstable: vi
          .fn()
          .mockResolvedValue({ started: ['zai_coding_plan'], skipped: [] }),
      },
    };
    vi.mocked(getAcpClient).mockResolvedValue(
      client as unknown as Awaited<ReturnType<typeof getAcpClient>>
    );

    const setup = await acpListSetupProviderDetails();
    expect(setup[0].metadata.display_name).toBe('Z.AI Coding Plan');
    expect(setup[0].supports_refresh).toBe(true);
    expect(setup[0].metadata.config_keys[0].name).toBe('ZAI_CODING_PLAN_API_KEY');

    const refreshed = await acpRefreshProviderDetails('zai_coding_plan');
    expect(client.particraft.providersReadinessCheck_unstable).not.toHaveBeenCalled();
    expect(client.particraft.providersInventoryRefresh_unstable).toHaveBeenCalledWith({
      providerIds: ['zai_coding_plan'],
    });
    expect(refreshed.provider.metadata.known_models.map((model) => model.name)).toEqual([
      'glm-future',
    ]);
  });

  it('sets thinking effort after provider and model, then returns the final config response', async () => {
    const client = {
      particraft: {
        providersList_unstable: vi
          .fn()
          .mockResolvedValue({ entries: [providerEntry({ providerId: 'anthropic' })] }),
      },
      connection: {
        agent: {
          request: vi
            .fn()
            .mockResolvedValueOnce({
              configOptions: [
                selectConfigOption('provider', 'anthropic'),
                selectConfigOption('model', 'provider-default-model'),
              ],
            })
            .mockResolvedValueOnce({
              configOptions: [
                selectConfigOption('provider', 'anthropic'),
                selectConfigOption('model', 'claude-sonnet-4-5'),
              ],
            })
            .mockResolvedValueOnce({
              configOptions: [
                selectConfigOption('provider', 'anthropic'),
                selectConfigOption('model', 'claude-sonnet-4-5'),
                selectConfigOption('thinking_effort', 'high'),
              ],
            }),
        },
      },
    };
    vi.mocked(getAcpClient).mockResolvedValue(
      client as unknown as Awaited<ReturnType<typeof getAcpClient>>
    );

    const applied = await acpSetSessionProviderModel(
      'session-1',
      'anthropic',
      'claude-sonnet-4-5',
      'high'
    );

    expect(client.connection.agent.request).toHaveBeenCalledTimes(3);
    expect(client.connection.agent.request).toHaveBeenNthCalledWith(
      1,
      methods.agent.session.setConfigOption,
      {
        sessionId: 'session-1',
        configId: 'provider',
        value: 'anthropic',
      }
    );
    expect(client.connection.agent.request).toHaveBeenNthCalledWith(
      2,
      methods.agent.session.setConfigOption,
      {
        sessionId: 'session-1',
        configId: 'model',
        value: 'claude-sonnet-4-5',
      }
    );
    expect(client.connection.agent.request).toHaveBeenNthCalledWith(
      3,
      methods.agent.session.setConfigOption,
      {
        sessionId: 'session-1',
        configId: 'thinking_effort',
        value: 'high',
      }
    );
    expect(applied).toEqual({
      providerId: 'anthropic',
      modelId: 'claude-sonnet-4-5',
      thinkingEffort: 'high',
    });
  });

  it('rechecks an uninstalled ACP adapter without trying to start it', async () => {
    const entry = providerEntry({ configured: false, available: false });
    const client = {
      particraft: {
        providersList_unstable: vi.fn().mockResolvedValue({ entries: [entry] }),
        providersReadinessCheck_unstable: vi.fn(),
        providersInventoryRefresh_unstable: vi.fn(),
      },
    };
    vi.mocked(getAcpClient).mockResolvedValue(
      client as unknown as Awaited<ReturnType<typeof getAcpClient>>
    );

    const result = await acpRefreshProviderDetails('claude-acp');

    expect(result.provider.is_configured).toBe(false);
    expect(result.connectionChecked).toBe(false);
    expect(client.particraft.providersInventoryRefresh_unstable).not.toHaveBeenCalled();
    expect(client.particraft.providersReadinessCheck_unstable).not.toHaveBeenCalled();
  });

  it('keeps compatibility providers in inventory but omits them from setup lists', async () => {
    const replacement = providerEntry();
    const deprecated = providerEntry({
      providerId: 'claude-code',
      visibleInSetup: false,
      deprecated: true,
      replacement: 'claude-acp',
    });
    const hidden = providerEntry({
      providerId: 'internal-provider',
      visibleInSetup: false,
      configured: false,
    });
    const client = {
      particraft: {
        providersList_unstable: vi
          .fn()
          .mockImplementation(({ providerIds }: { providerIds?: string[] }) => ({
            entries: providerIds?.length ? [deprecated] : [replacement, deprecated, hidden],
          })),
      },
    };
    vi.mocked(getAcpClient).mockResolvedValue(
      client as unknown as Awaited<ReturnType<typeof getAcpClient>>
    );

    expect((await acpListProviderDetails()).map((provider) => provider.name)).toEqual([
      'claude-acp',
      'claude-code',
      'internal-provider',
    ]);
    expect((await acpListSetupProviderDetails()).map((provider) => provider.name)).toEqual([
      'claude-acp',
    ]);
    expect((await acpListSettingsProviderDetails()).map((provider) => provider.name)).toEqual([
      'claude-acp',
      'claude-code',
    ]);
    expect((await acpGetProviderDetails('claude-code')).replacement).toBe('claude-acp');
  });

  it('uses the explicit ACP capability instead of provider id', async () => {
    const custom = providerEntry({
      providerId: 'custom_example-acp',
      providerType: 'Custom',
      acp: false,
    });
    const agent = providerEntry({ providerId: 'cursor-agent', acp: false });
    const acp = providerEntry({ providerId: 'pi-acp', acp: true });
    const client = {
      particraft: {
        providersList_unstable: vi.fn().mockResolvedValue({ entries: [custom, agent, acp] }),
      },
    };
    vi.mocked(getAcpClient).mockResolvedValue(
      client as unknown as Awaited<ReturnType<typeof getAcpClient>>
    );

    const providers = await acpListProviderDetails();

    expect(providers.map((provider) => provider.uses_acp)).toEqual([false, false, true]);
  });

  it('probes an installed ACP adapter and returns its refreshed models', async () => {
    const installed = providerEntry({ configured: true, refreshing: false });
    const refreshed = providerEntry({
      configured: true,
      refreshing: false,
      models: [{ id: 'claude-sonnet', name: 'Claude Sonnet', recommended: true }],
    });
    const client = {
      particraft: {
        providersList_unstable: vi
          .fn()
          .mockResolvedValueOnce({ entries: [installed] })
          .mockResolvedValueOnce({ entries: [refreshed] }),
        providersReadinessCheck_unstable: vi.fn().mockResolvedValue({
          providerId: 'claude-acp',
          ready: true,
        }),
        providersInventoryRefresh_unstable: vi.fn().mockResolvedValue({
          started: ['claude-acp'],
          skipped: [],
        }),
      },
    };
    vi.mocked(getAcpClient).mockResolvedValue(
      client as unknown as Awaited<ReturnType<typeof getAcpClient>>
    );

    const result = await acpRefreshProviderDetails('claude-acp');

    expect(result.connectionChecked).toBe(true);
    expect(result.provider.metadata.known_models).toEqual([
        { name: 'claude-sonnet', display_name: 'Claude Sonnet', context_limit: undefined, reasoning: undefined },
    ]);
  });

  it('waits for first-time ACP model discovery after enabling the provider', async () => {
    const available = providerEntry({ configured: false });
    const refreshed = providerEntry({
      configured: true,
      models: [{ id: 'claude-sonnet', name: 'Claude Sonnet', recommended: true }],
    });
    const client = {
      particraft: {
        providersConfigSave_unstable: vi.fn().mockResolvedValue({
          status: {},
          refresh: { started: ['claude-acp'], skipped: [] },
        }),
        providersList_unstable: vi
          .fn()
          .mockResolvedValueOnce({ entries: [available] })
          .mockResolvedValueOnce({ entries: [refreshed] }),
        providersReadinessCheck_unstable: vi.fn().mockResolvedValue({
          providerId: 'claude-acp',
          ready: true,
        }),
        providersInventoryRefresh_unstable: vi.fn().mockResolvedValue({
          started: [],
          skipped: [{ providerId: 'claude-acp', reason: 'not_configured' }],
        }),
      },
    };
    vi.mocked(getAcpClient).mockResolvedValue(
      client as unknown as Awaited<ReturnType<typeof getAcpClient>>
    );

    const checked = await acpRefreshProviderDetails('claude-acp');
    const enabled = await acpEnableProvider('claude-acp');

    expect(checked.provider.is_configured).toBe(false);
    expect(checked.provider.metadata.known_models).toEqual([]);
    expect(client.particraft.providersConfigSave_unstable).toHaveBeenCalledWith({
      providerId: 'claude-acp',
      fields: [],
    });
    expect(client.particraft.providersList_unstable).toHaveBeenCalledWith({
      providerIds: ['claude-acp'],
    });
    expect(enabled.is_configured).toBe(true);
    expect(enabled.metadata.known_models).toEqual([
      { name: 'claude-sonnet', display_name: 'Claude Sonnet', context_limit: undefined, reasoning: undefined },
    ]);
  });

  it('surfaces an ACP authentication failure without using model refresh as readiness', async () => {
    const installed = providerEntry({ configured: true });
    const client = {
      particraft: {
        providersList_unstable: vi.fn().mockResolvedValue({ entries: [installed] }),
        providersReadinessCheck_unstable: vi.fn().mockResolvedValue({
          providerId: 'claude-acp',
          ready: false,
          error: 'OAuth session expired',
        }),
        providersInventoryRefresh_unstable: vi.fn(),
      },
    };
    vi.mocked(getAcpClient).mockResolvedValue(
      client as unknown as Awaited<ReturnType<typeof getAcpClient>>
    );

    const result = await acpRefreshProviderDetails('claude-acp');

    expect(result.connectionChecked).toBe(true);
    expect(result.readinessError).toBe('OAuth session expired');
    expect(client.particraft.providersInventoryRefresh_unstable).not.toHaveBeenCalled();
  });

  it('stops polling provider inventory when the setup screen closes', async () => {
    const installed = providerEntry({ configured: true });
    const refreshing = providerEntry({ configured: true, refreshing: true });
    const client = {
      particraft: {
        providersList_unstable: vi
          .fn()
          .mockResolvedValueOnce({ entries: [installed] })
          .mockResolvedValue({ entries: [refreshing] }),
        providersReadinessCheck_unstable: vi.fn().mockResolvedValue({
          providerId: 'claude-acp',
          ready: true,
        }),
        providersInventoryRefresh_unstable: vi.fn().mockResolvedValue({
          started: ['claude-acp'],
          skipped: [],
        }),
      },
    };
    vi.mocked(getAcpClient).mockResolvedValue(
      client as unknown as Awaited<ReturnType<typeof getAcpClient>>
    );
    const controller = new AbortController();

    const refresh = acpRefreshProviderDetails('claude-acp', controller.signal);
    await vi.waitFor(() => expect(client.particraft.providersList_unstable).toHaveBeenCalledTimes(2));
    controller.abort();

    await expect(refresh).rejects.toMatchObject({ name: 'AbortError' });
    expect(client.particraft.providersList_unstable).toHaveBeenCalledTimes(2);
  });

  it('rolls back prior provider/model and syncs session store when step 2 (model) fails in acpSetSessionProviderModel', async () => {
    const sid = 'session-rollback-step2';
    acpChatSessionActions.setSessionMetadata(sid, {
      id: sid,
      provider_name: 'openai',
      model_config: { model_name: 'gpt-prev', toolshim: false },
    } as unknown as Session);

    const request = vi
      .fn()
      // Step 1: provider switch to anthropic succeeds (resets server model to anthropic-default)
      .mockResolvedValueOnce({
        configOptions: [
          selectConfigOption('provider', 'anthropic'),
          selectConfigOption('model', 'anthropic-default'),
        ],
      })
      // Step 2: model switch fails!
      .mockRejectedValueOnce(new Error('Model quota unavailable'))
      // Rollback step 1: restore provider openai
      .mockResolvedValueOnce({
        configOptions: [
          selectConfigOption('provider', 'openai'),
          selectConfigOption('model', 'openai-default'),
        ],
      })
      // Rollback step 2: restore model gpt-prev
      .mockResolvedValueOnce({
        configOptions: [
          selectConfigOption('provider', 'openai'),
          selectConfigOption('model', 'gpt-prev'),
        ],
      });

    const client = {
      particraft: {
        providersList_unstable: vi.fn().mockResolvedValue({
          entries: [providerEntry({ providerId: 'anthropic' }), providerEntry({ providerId: 'openai' })],
        }),
      },
      connection: { agent: { request } },
    };
    vi.mocked(getAcpClient).mockResolvedValue(
      client as unknown as Awaited<ReturnType<typeof getAcpClient>>
    );

    try {
      await expect(
        acpSetSessionProviderModel(sid, 'anthropic', 'claude-bad-model', 'high')
      ).rejects.toThrow('Model quota unavailable');

      expect(request).toHaveBeenCalledTimes(4);
      expect(request).toHaveBeenNthCalledWith(3, methods.agent.session.setConfigOption, {
        sessionId: sid,
        configId: 'provider',
        value: 'openai',
      });
      expect(request).toHaveBeenNthCalledWith(4, methods.agent.session.setConfigOption, {
        sessionId: sid,
        configId: 'model',
        value: 'gpt-prev',
      });
      expect(acpChatSessionStore.getSnapshot(sid)?.session?.provider_name).toBe('openai');
      expect(acpChatSessionStore.getSnapshot(sid)?.session?.model_config?.model_name).toBe(
        'gpt-prev'
      );
    } finally {
      acpChatSessionActions.deleteSnapshot(sid);
    }
  });
});

function providerEntry(overrides: Record<string, unknown> = {}) {
  return {
    providerId: 'claude-acp',
    providerName: 'Claude Code',
    description: 'Use Claude Code through ACP',
    defaultModel: 'current',
    configured: true,
    available: true,
    providerType: 'Builtin',
    acp: true,
    visibleInSetup: true,
    deprecated: false,
    configKeys: [],
    setupSteps: [],
    supportsRefresh: true,
    refreshing: false,
    models: [],
    stale: false,
    ...overrides,
  };
}
