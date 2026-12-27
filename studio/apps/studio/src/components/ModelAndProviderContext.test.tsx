import { useState } from 'react';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { methods } from '@agentclientprotocol/sdk';
import { ModelAndProviderProvider, useModelAndProvider } from './ModelAndProviderContext';
import { IntlTestWrapper } from '../i18n/test-utils';
import { SwitchModelModal } from './settings/models/subcomponents/SwitchModelModal';
import { getAcpClient } from '../acp/acpConnection';
import { getNewChatModel, setNewChatModel } from '../acp/newChatModel';
import { acpChatSessionController } from '../acp/chatSessionController';
import { acpChatSessionStore } from '../acp/chatSessionStore';
import { createUserMessage } from '../types/message';
import { notifyProviderConfigurationChanged } from '../acp/providerAvailability';

vi.mock('../acp/acpConnection', () => ({ getAcpClient: vi.fn() }));
vi.mock('../acp/studioContext', () => ({ applyStudioContext: vi.fn() }));
vi.mock('../utils/extensionErrorUtils', () => ({ showExtensionLoadResults: vi.fn() }));
vi.mock('../toasts', () => ({ toastSuccess: vi.fn(), toastError: vi.fn() }));
vi.mock('../utils/analytics', () => ({ trackModelChanged: vi.fn() }));

function Harness() {
  const context = useModelAndProvider();
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [open, setOpen] = useState(true);
  const [sentModel, setSentModel] = useState('');
  return (
    <>
      <span data-testid="draft-model">{context.newChatModel?.name ?? context.currentModel}</span>
      {open && (
        <SwitchModelModal
          sessionId={sessionId}
          forNewChat={!sessionId}
          onClose={() => setOpen(false)}
          setView={vi.fn()}
        />
      )}
      <button onClick={() => void context.refreshCurrentModelAndProvider()}>
        Refresh defaults
      </button>
      <button
        onClick={async () => {
          const session = await acpChatSessionController.createSession('/qa-tests', []);
          setSessionId(session.id);
          await acpChatSessionController.submitMessage(session.id, createUserMessage('你好', []), {
            getCurrentSnapshot: () => acpChatSessionStore.getSnapshot(session.id),
            onFinish: vi.fn(),
          });
          setSentModel(
            acpChatSessionStore.getSnapshot(session.id)?.session?.model_config?.model_name ?? ''
          );
        }}
      >
        Send first message
      </button>
      <span data-testid="sent-model">{sentModel}</span>
    </>
  );
}

function fixture() {
  const sessions = new Map<string, { provider: string; model: string }>();
  const prompts: { provider: string; model: string }[] = [];
  let failSwitch = false;
  let savedDefaults = { providerId: 'a', modelId: 'default' };
  const entry = (providerId: string, available = true) => ({
    providerId,
    providerName: providerId === 'a' ? 'Provider A' : 'Provider B',
    configured: available,
    available,
    providerType: 'Builtin',
    configKeys: [],
    models: [
      { id: 'default', name: 'default' },
      { id: 'chosen', name: 'chosen' },
    ],
  });
  const config = (sessionId: string) => ({
    configOptions: Object.entries({
      provider: sessions.get(sessionId)?.provider,
      model: sessions.get(sessionId)?.model,
    }).map(([id, currentValue]) => ({ id, type: 'select', currentValue, options: [] })),
  });
  const client = {
    connection: {
      agent: {
        request: vi.fn(async (method: string, params: Record<string, unknown>) => {
          if (method === methods.agent.session.new) {
            const sessionId = `qa-${sessions.size}`;
            const meta = (params._meta ?? {}) as { providerId?: string; modelId?: string };
            sessions.set(sessionId, {
              provider: meta.providerId ?? savedDefaults.providerId,
              model: meta.modelId ?? savedDefaults.modelId,
            });
            return { sessionId };
          }
          if (method === methods.agent.session.setConfigOption) {
            if (failSwitch) throw new Error('Provider unavailable');
            const sessionId = String(params.sessionId);
            const current = sessions.get(sessionId)!;
            if (params.configId === 'provider') {
              current.provider = String(params.value);
              current.model = 'default';
            }
            if (params.configId === 'model') current.model = String(params.value);
            return config(sessionId);
          }
          if (method === methods.agent.session.prompt) {
            prompts.push({ ...sessions.get(String(params.sessionId))! });
            return { stopReason: 'end_turn' };
          }
          return {};
        }),
      },
    },
    particraft: {
      defaultsRead_unstable: vi.fn(async () => ({ ...savedDefaults })),
      defaultsSave_unstable: vi.fn(
        async ({ providerId, modelId }: { providerId: string; modelId?: string | null }) => {
          savedDefaults = {
            providerId,
            modelId: modelId ?? savedDefaults.modelId,
          };
          return {};
        }
      ),
      providersList_unstable: vi.fn(async () => ({
        entries: [entry('a'), entry('b'), entry('unavailable', false)],
      })),
      providersInventoryRefresh_unstable: vi.fn(),
      preferencesRead_unstable: vi.fn(async () => ({ values: [] })),
      preferencesSave_unstable: vi.fn(async () => ({})),
      providersCanonicalModelInfo_unstable: vi.fn(async () => ({
        modelInfo: null,
        thinkingEffort: { currentValue: 'off', options: [{ value: 'off', label: 'off' }] },
      })),
      localInferenceModelsList_unstable: vi.fn(async () => ({
        models: [
          { id: 'downloaded-local', status: { state: 'Downloaded' } },
          { id: 'not-downloaded-local', status: { state: 'NotDownloaded' } },
        ],
      })),
      providersReadinessCheck_unstable: vi.fn(async () => ({
        ready: false,
        error: 'No connection',
      })),
      sessionInfo_unstable: vi.fn(async ({ sessionId }: { sessionId: string }) => ({
        session: {
          sessionId,
          cwd: '/qa-tests',
          _meta: {
            providerId: sessions.get(sessionId)?.provider,
            modelId: sessions.get(sessionId)?.model,
          },
        },
      })),
    },
  };
  vi.mocked(getAcpClient).mockResolvedValue(
    client as unknown as Awaited<ReturnType<typeof getAcpClient>>
  );
  return {
    client,
    sessions,
    prompts,
    fail: () => {
      failSwitch = true;
    },
  };
}

describe('model selection across conversation creation and submission', () => {
  it('applies thinking independently and mirrors only the current model capability options', async () => {
    const { client } = fixture();
    const session = await acpChatSessionController.createSession('/qa-thinking', []);
    client.particraft.providersCanonicalModelInfo_unstable.mockResolvedValue({
      modelInfo: null,
      thinkingEffort: {
        currentValue: 'high',
        options: ['off', 'low', 'high', 'max'].map((value) => ({ value, label: value })),
      },
    });
    const onClose = vi.fn();
    render(
      <IntlTestWrapper>
        <ModelAndProviderProvider>
          <SwitchModelModal
            sessionId={session.id}
            sessionModel="default"
            sessionProvider="a"
            onClose={onClose}
            setView={vi.fn()}
          />
        </ModelAndProviderProvider>
      </IntlTestWrapper>
    );
    const depth = await screen.findByRole('group', { name: 'Thinking depth' });
    const low = screen.getByRole('button', { name: 'Low' });
    expect(depth.querySelectorAll('button')).toHaveLength(4);
    expect(screen.getByRole('button', { name: 'High' })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.queryByText('Medium')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Apply' })).not.toBeInTheDocument();
    client.connection.agent.request.mockClear();
    let finishSave!: () => void;
    client.particraft.preferencesSave_unstable.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          finishSave = () => resolve({});
        })
    );
    fireEvent.click(low);
    expect(low).toHaveAttribute('aria-pressed', 'true');
    await waitFor(() => expect(client.particraft.preferencesSave_unstable).toHaveBeenCalledTimes(1));
    expect(low).toBeDisabled();
    expect(depth.closest('[aria-busy]')).toHaveAttribute('aria-busy', 'true');
    expect(screen.getByRole('dialog').querySelector('.animate-spin')).toBeNull();
    await act(async () => finishSave());
    expect(low).toBeEnabled();
    expect(low).toHaveAttribute('aria-pressed', 'true');
    expect(client.connection.agent.request).toHaveBeenCalledExactlyOnceWith(
      methods.agent.session.setConfigOption,
      { sessionId: session.id, configId: 'thinking_effort', value: 'low' }
    );
    expect(getNewChatModel()?.request_params?.thinking_effort).toBe('low');
    expect(onClose).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: 'Max' }));
    await waitFor(() => expect(getNewChatModel()?.request_params?.thinking_effort).toBe('max'));
    expect(client.connection.agent.request).toHaveBeenLastCalledWith(
      methods.agent.session.setConfigOption,
      { sessionId: session.id, configId: 'thinking_effort', value: 'max' }
    );
  });

  it('does not show a thinking selector merely because another catalog model can reason', async () => {
    const { client } = fixture();
    const { entries } = await client.particraft.providersList_unstable();
    entries[1].models[0] = {
      ...entries[1].models[0],
      reasoning: true,
    } as (typeof entries)[1]['models'][number];
    client.particraft.providersList_unstable.mockResolvedValue({ entries });
    render(
      <IntlTestWrapper>
        <ModelAndProviderProvider>
          <SwitchModelModal
            sessionId={null}
            sessionModel="default"
            sessionProvider="a"
            forNewChat
            onClose={vi.fn()}
            setView={vi.fn()}
          />
        </ModelAndProviderProvider>
      </IntlTestWrapper>
    );
    await screen.findAllByRole('radio');
    expect(screen.queryByRole('group', { name: 'Thinking depth' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Apply' })).not.toBeInTheDocument();
  });
  beforeEach(() => {
    vi.clearAllMocks();
    setNewChatModel(null);
  });

  it('selects from all available providers, keeps the choice through defaults refresh and the first send', async () => {
    const { client, prompts } = fixture();
    render(
      <IntlTestWrapper>
        <ModelAndProviderProvider>
          <Harness />
        </ModelAndProviderProvider>
      </IntlTestWrapper>
    );
    const rows = await screen.findAllByRole('radio');
    expect(rows).toHaveLength(4);
    expect(screen.queryByText('Unavailable')).not.toBeInTheDocument();
    expect(rows[0]).toHaveAttribute('aria-checked', 'true');
    expect(screen.queryByRole('textbox')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('radio', { name: 'Chosen Provider B' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(screen.getByTestId('draft-model')).toHaveTextContent('chosen');
    fireEvent.click(screen.getByText('Refresh defaults'));
    await waitFor(() => expect(client.particraft.defaultsRead_unstable).toHaveBeenCalledTimes(2));
    expect(screen.getByTestId('draft-model')).toHaveTextContent('chosen');
    fireEvent.click(screen.getByText('Send first message'));
    await waitFor(() => expect(screen.getByTestId('sent-model')).toHaveTextContent('chosen'));
    expect(prompts).toEqual([{ provider: 'b', model: 'chosen' }]);
    expect(client.particraft.defaultsSave_unstable).toHaveBeenCalledWith({
      providerId: 'b',
      modelId: 'chosen',
    });
    expect(getNewChatModel()?.name).toBe('chosen');
    const next = await acpChatSessionController.createSession('/qa-tests', []);
    expect(next.model_config?.model_name).toBe('chosen');
  });

  it('persists an existing conversation switch to defaults and restores it across app restarts', async () => {
    const { client, prompts } = fixture();
    const session = await acpChatSessionController.createSession('/qa-tests', []);
    const firstRender = render(
      <IntlTestWrapper>
        <ModelAndProviderProvider>
          <SwitchModelModal sessionId={session.id} onClose={vi.fn()} setView={vi.fn()} />
        </ModelAndProviderProvider>
      </IntlTestWrapper>
    );
    fireEvent.click(await screen.findByRole('radio', { name: 'Chosen Provider B' }));
    await waitFor(() =>
      expect(acpChatSessionStore.getSnapshot(session.id)?.session?.provider_name).toBe('b')
    );
    await act(async () =>
      acpChatSessionController.submitMessage(session.id, createUserMessage('继续', []), {
        getCurrentSnapshot: () => acpChatSessionStore.getSnapshot(session.id),
        onFinish: vi.fn(),
      })
    );
    expect(prompts).toEqual([{ provider: 'b', model: 'chosen' }]);
    expect(acpChatSessionStore.getSnapshot(session.id)?.session?.model_config?.model_name).toBe(
      'chosen'
    );
    expect(client.particraft.defaultsSave_unstable).toHaveBeenCalledWith({
      providerId: 'b',
      modelId: 'chosen',
    });
    const next = await acpChatSessionController.createSession('/qa-tests-next', []);
    expect(next.provider_name).toBe('b');
    expect(next.model_config?.model_name).toBe('chosen');

    // Simulate a cold restart with fresh renderer storage and a newly mounted provider.
    firstRender.unmount();
    setNewChatModel(null);
    function RestartedProbe() {
      const { currentProvider, currentModel } = useModelAndProvider();
      return (
        <span data-testid="restarted-default">
          {currentProvider}/{currentModel}
        </span>
      );
    }
    render(
      <IntlTestWrapper>
        <ModelAndProviderProvider>
          <RestartedProbe />
        </ModelAndProviderProvider>
      </IntlTestWrapper>
    );
    await waitFor(() =>
      expect(screen.getByTestId('restarted-default')).toHaveTextContent('b/chosen')
    );
    const restartedSession = await acpChatSessionController.createSession('/qa-restarted', []);
    expect(restartedSession.provider_name).toBe('b');
    expect(restartedSession.model_config?.model_name).toBe('chosen');
  });

  it('does not dispatch a prompt or discard the choice when applying it to a new session fails', async () => {
    const { prompts, fail } = fixture();
    setNewChatModel({ provider: 'b', name: 'chosen' });
    fail();
    await expect(acpChatSessionController.createSession('/qa-tests', [])).rejects.toThrow(
      'Provider unavailable'
    );
    expect(prompts).toEqual([]);
    expect(getNewChatModel()?.name).toBe('chosen');
  });

  it('lists downloaded local models and excludes failed refreshes in the compact picker', async () => {
    const { client } = fixture();
    const { entries } = await client.particraft.providersList_unstable();
    client.particraft.providersList_unstable.mockResolvedValue({
      entries: [
        { ...entries[0], providerId: 'local', providerName: 'Local', configured: true },
        { ...entries[1], models: [], supportsRefresh: true } as (typeof entries)[number],
      ],
    });
    client.particraft.providersInventoryRefresh_unstable.mockRejectedValue(new Error('No connection'));
    render(
      <IntlTestWrapper>
        <ModelAndProviderProvider>
          <SwitchModelModal sessionId={null} forNewChat onClose={vi.fn()} setView={vi.fn()} />
        </ModelAndProviderProvider>
      </IntlTestWrapper>
    );
    expect(
      await screen.findByRole('radio', { name: 'Downloaded Local Local' })
    ).toBeInTheDocument();
    expect(await screen.findByRole('alert')).toHaveTextContent('Could not refresh the model list.');
    expect(client.particraft.providersInventoryRefresh_unstable).toHaveBeenCalledWith({
      providerIds: ['b'],
    });
    expect(screen.getAllByRole('radio')).toHaveLength(1);
    expect(screen.queryByText('Not Downloaded Local')).not.toBeInTheDocument();
    expect(screen.queryByRole('textbox')).not.toBeInTheDocument();
  });

  it('leaves the picker open and preserves session metadata when a switch fails', async () => {
    const { fail } = fixture();
    const session = await acpChatSessionController.createSession('/qa-tests', []);
    const onClose = vi.fn();
    fail();
    render(
      <IntlTestWrapper>
        <ModelAndProviderProvider>
          <SwitchModelModal sessionId={session.id} onClose={onClose} setView={vi.fn()} />
        </ModelAndProviderProvider>
      </IntlTestWrapper>
    );
    const option = await screen.findByRole('radio', { name: 'Chosen Provider B' });
    fireEvent.click(option);
    await waitFor(() => expect(option).toBeEnabled());
    expect(onClose).not.toHaveBeenCalled();
    expect(acpChatSessionStore.getSnapshot(session.id)?.session?.model_config?.model_name).toBe(
      'default'
    );
  });

  it('includes an available provider with only an implicit default model', async () => {
    const { client } = fixture();
    const { entries } = await client.particraft.providersList_unstable();
    client.particraft.providersList_unstable.mockResolvedValue({
      entries: [
        { ...entries[0], models: [], defaultModel: 'implicit-model' } as (typeof entries)[number],
      ],
    });
    render(
      <IntlTestWrapper>
        <ModelAndProviderProvider>
          <SwitchModelModal sessionId={null} forNewChat onClose={vi.fn()} setView={vi.fn()} />
        </ModelAndProviderProvider>
      </IntlTestWrapper>
    );
    expect(
      await screen.findByRole('radio', { name: 'Implicit Model Provider A' })
    ).toBeInTheDocument();
  });

  it('excludes installed but unconfigured Agents and keeps configured custom providers regardless of display name', async () => {
    const { client } = fixture();
    const { entries } = await client.particraft.providersList_unstable();
    client.particraft.providersList_unstable.mockResolvedValue({
      entries: [
        {
          ...entries[0],
          providerId: 'installed-cli',
          acp: true,
          configured: false,
        } as (typeof entries)[number],
        {
          ...entries[1],
          providerId: 'custom_gateway',
          providerName: 'Any display name',
          providerType: 'Custom',
        },
      ],
    });
    render(
      <IntlTestWrapper>
        <ModelAndProviderProvider>
          <SwitchModelModal sessionId={null} forNewChat onClose={vi.fn()} setView={vi.fn()} />
        </ModelAndProviderProvider>
      </IntlTestWrapper>
    );
    expect(await screen.findAllByRole('radio')).toHaveLength(2);
    expect(screen.queryByText('Installed Cli')).not.toBeInTheDocument();
    expect(screen.getByRole('radio', { name: 'Chosen Any display name' })).toBeInTheDocument();
  });

  it('refuses a rendered choice revoked before clicking, and a draft revoked before session creation', async () => {
    const { client } = fixture();
    const { entries } = await client.particraft.providersList_unstable();
    const onClose = vi.fn();
    render(
      <IntlTestWrapper>
        <ModelAndProviderProvider>
          <SwitchModelModal sessionId={null} forNewChat onClose={onClose} setView={vi.fn()} />
        </ModelAndProviderProvider>
      </IntlTestWrapper>
    );
    const option = await screen.findByRole('radio', { name: 'Chosen Provider B' });
    client.particraft.providersList_unstable.mockResolvedValue({
      entries: entries.map((entry) =>
        entry.providerId === 'b' ? { ...entry, configured: false } : entry
      ),
    });
    fireEvent.click(option);
    await waitFor(() => expect(option).toBeEnabled());
    expect(onClose).not.toHaveBeenCalled();
    expect(getNewChatModel()).toBeNull();
    setNewChatModel({ provider: 'b', name: 'chosen' });
    await expect(acpChatSessionController.createSession('/qa-tests', [])).rejects.toThrow(
      'no longer configured'
    );
    expect(client.connection.agent.request).not.toHaveBeenCalledWith(
      methods.agent.session.new,
      expect.anything()
    );
  });

  it('refreshes an open picker after configuration changes without altering the setup catalog', async () => {
    const { client } = fixture();
    const { entries } = await client.particraft.providersList_unstable();
    render(
      <IntlTestWrapper>
        <ModelAndProviderProvider>
          <SwitchModelModal sessionId={null} forNewChat onClose={vi.fn()} setView={vi.fn()} />
        </ModelAndProviderProvider>
      </IntlTestWrapper>
    );
    expect(await screen.findAllByRole('radio')).toHaveLength(4);
    client.particraft.providersList_unstable.mockResolvedValue({
      entries: entries.map((entry) =>
        entry.providerId === 'b' ? { ...entry, configured: false } : entry
      ),
    });
    act(() => notifyProviderConfigurationChanged());
    await waitFor(() => expect(screen.getAllByRole('radio')).toHaveLength(2));
    expect(screen.queryByRole('radio', { name: 'Chosen Provider B' })).not.toBeInTheDocument();
  });
});
