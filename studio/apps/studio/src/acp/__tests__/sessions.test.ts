import { methods, type SessionInfo } from '@agentclientprotocol/sdk';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { getAcpClient } from '../acpConnection';
import { setNewChatModel } from '../newChatModel';
import {
  acpGetSessionListItem,
  acpForkSession,
  acpListSessions,
  acpLoadSession,
  acpNewSession,
  sessionInfoToSession,
} from '../sessions';

vi.mock('../acpConnection', () => ({
  getAcpClient: vi.fn(),
}));

function sessionInfo(overrides: Partial<SessionInfo> = {}): SessionInfo {
  return {
    sessionId: 'session-1',
    cwd: '/tmp',
    title: 'Scheduled session',
    updatedAt: '2026-01-01T00:00:00Z',
    _meta: {
      createdAt: '2026-01-01T00:00:00Z',
      messageCount: 0,
      sessionType: 'scheduled',
    },
    ...overrides,
  } as unknown as SessionInfo;
}

function newSessionClient() {
  const client = {
    connection: {
      agent: {
        request: vi.fn().mockResolvedValue({ sessionId: 'session-1' }),
      },
    },
    particraft: {
      sessionInfo_unstable: vi.fn().mockResolvedValue({ session: sessionInfo() }),
    },
  };
  vi.mocked(getAcpClient).mockResolvedValue(
    client as unknown as Awaited<ReturnType<typeof getAcpClient>>
  );
  return client;
}

describe('ACP sessions', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    setNewChatModel(null);
  });

  afterEach(() => {
    setNewChatModel(null);
  });

  it('forks through a stable assistant message identity without a timestamp cutoff', async () => {
    const client = newSessionClient();
    const previous = window.electron.projects;
    window.electron.projects = undefined as unknown as typeof previous;
    try {
      await acpForkSession('source-session', undefined, 'reply-with-same-second-neighbors');
      expect(client.connection.agent.request).toHaveBeenCalledWith(methods.agent.session.fork, {
        sessionId: 'source-session', cwd: '/tmp',
        _meta: { conversationThroughMessageId: 'reply-with-same-second-neighbors' },
      });
    } finally { window.electron.projects = previous; }
  });

  it('preserves session type from ACP session info metadata', () => {
    const session = sessionInfoToSession(sessionInfo());

    expect(session.session_type).toBe('scheduled');
  });

  it('does not synthesize a title when ACP omits one', () => {
    const session = sessionInfoToSession(sessionInfo({ title: undefined }));

    expect(session.name).toBe('');
  });

  it('only requests acp session types when explicitly included', async () => {
    const client = {
      connection: {
        agent: {
          request: vi.fn().mockResolvedValue({ sessions: [] }),
        },
      },
    };
    vi.mocked(getAcpClient).mockResolvedValue(
      client as unknown as Awaited<ReturnType<typeof getAcpClient>>
    );

    await acpListSessions();
    expect(client.connection.agent.request).toHaveBeenLastCalledWith(methods.agent.session.list, {
      _meta: { types: ['user', 'scheduled'] },
    });

    await acpListSessions(undefined, { includeAcp: true });
    expect(client.connection.agent.request).toHaveBeenLastCalledWith(methods.agent.session.list, {
      _meta: { types: ['user', 'scheduled', 'acp'] },
    });
  });

  it('returns session info refreshed after loading the ACP session', async () => {
    const loadedSessionInfo = sessionInfo({
      _meta: {
        createdAt: '2026-01-01T00:00:00Z',
        messageCount: 0,
        providerId: 'anthropic',
        modelId: 'claude-sonnet-4-5',
      },
    });
    const client = {
      connection: {
        agent: {
          request: vi.fn().mockResolvedValue({}),
        },
      },
      particraft: {
        sessionInfo_unstable: vi
          .fn()
          .mockResolvedValueOnce({ session: sessionInfo() })
          .mockResolvedValueOnce({ session: loadedSessionInfo }),
      },
    };
    vi.mocked(getAcpClient).mockResolvedValue(
      client as unknown as Awaited<ReturnType<typeof getAcpClient>>
    );

    const result = await acpLoadSession('session-1');

    expect(client.connection.agent.request).toHaveBeenCalledWith(methods.agent.session.load, {
      sessionId: 'session-1',
      cwd: '/tmp',
      mcpServers: [],
    });
    expect(client.particraft.sessionInfo_unstable).toHaveBeenCalledTimes(2);
    expect(result.sessionInfo).toBe(loadedSessionInfo);
    expect(sessionInfoToSession(result.sessionInfo).provider_name).toBe('anthropic');
    expect(sessionInfoToSession(result.sessionInfo).model_config?.model_name).toBe(
      'claude-sonnet-4-5'
    );
  });

  it('sends an explicitly empty extension set as an empty list', async () => {
    const client = newSessionClient();

    await acpNewSession('/tmp', []);

    expect(client.connection.agent.request).toHaveBeenCalledWith(methods.agent.session.new, {
      cwd: '/tmp',
      mcpServers: [],
      _meta: {
        client: 'particraft-desktop',
        enabledExtensions: [],
      },
    });
  });

  it.each([
    { selection: [{ type: 'platform', name: 'developer' }] },
    { selection: [] },
    { selection: undefined },
  ])('preserves the requested extension selection in Studio (%j)', async ({ selection }) => {
    const client = newSessionClient();
    const original = window.electron.workflow;
    Object.assign(window.electron, {
      workflow: {
        extension: async () => ({
          command: 'C:/Tianix/runtime/python.exe',
          args: ['-I', '-m', 'tianix_solver_mcp.studio_mcp'],
        }),
      },
    });
    try {
      await acpNewSession('/project/current', selection as Parameters<typeof acpNewSession>[1]);
      const request = client.connection.agent.request.mock.calls[0][1];
      if (selection === undefined) expect(request._meta).not.toHaveProperty('enabledExtensions');
      else expect(request._meta.enabledExtensions).toEqual(selection);
    } finally {
      if (original) Object.assign(window.electron, { workflow: original });
      else Reflect.deleteProperty(window.electron, 'workflow');
    }
  });

  it('omits the extension key when the caller names no set', async () => {
    const client = newSessionClient();

    await acpNewSession('/tmp', undefined);

    expect(client.connection.agent.request).toHaveBeenCalledWith(methods.agent.session.new, {
      cwd: '/tmp',
      mcpServers: [],
      _meta: { client: 'particraft-desktop' },
    });
  });

  it('carries the recipe parameter scope id in new-session metadata', async () => {
    const createdSessionInfo = sessionInfo();
    const client = {
      connection: {
        agent: {
          request: vi.fn().mockResolvedValue({ sessionId: 'session-1' }),
        },
      },
      particraft: {
        sessionInfo_unstable: vi.fn().mockResolvedValue({ session: createdSessionInfo }),
      },
    };
    vi.mocked(getAcpClient).mockResolvedValue(
      client as unknown as Awaited<ReturnType<typeof getAcpClient>>
    );

    await acpNewSession('/tmp', undefined, {
      recipeDeeplink: 'particraft://recipe?url=example',
      recipeParameterScopeId: 'scope-1',
    });

    expect(client.connection.agent.request).toHaveBeenCalledWith(methods.agent.session.new, {
      cwd: '/tmp',
      mcpServers: [],
      _meta: {
        client: 'particraft-desktop',
        recipeDeeplink: 'particraft://recipe?url=example',
        recipeParameterScopeId: 'scope-1',
      },
    });
  });

  it('passes selected provider, model, and thinkingEffort in session/new _meta while keeping follow-up config options', async () => {
    setNewChatModel({
      provider: 'chatgpt_codex',
      name: 'gpt-5.4',
      request_params: { thinking_effort: 'high' },
    });
    const client = {
      connection: {
        agent: {
          request: vi.fn().mockImplementation(async (method: string) => {
            if (method === methods.agent.session.new) return { sessionId: 'session-1' };
            return { configOptions: [] };
          }),
        },
      },
      particraft: {
        providersList_unstable: vi.fn().mockResolvedValue({
          entries: [
            {
              providerId: 'chatgpt_codex',
              providerName: 'ChatGPT Codex',
              configured: true,
              available: true,
              providerType: 'Builtin',
              configKeys: [],
              models: [{ id: 'gpt-5.4', name: 'gpt-5.4' }],
            },
          ],
        }),
        sessionInfo_unstable: vi.fn().mockResolvedValue({
          session: sessionInfo({
            _meta: {
              createdAt: '2026-01-01T00:00:00Z',
              messageCount: 0,
              providerId: 'chatgpt_codex',
              modelId: 'gpt-5.4',
              thinkingEffort: 'high',
            },
          }),
        }),
      },
    };
    vi.mocked(getAcpClient).mockResolvedValue(
      client as unknown as Awaited<ReturnType<typeof getAcpClient>>
    );

    await acpNewSession('/tmp', []);

    expect(client.connection.agent.request).toHaveBeenCalledWith(methods.agent.session.new, {
      cwd: '/tmp',
      mcpServers: [],
      _meta: {
        client: 'particraft-desktop',
        enabledExtensions: [],
        providerId: 'chatgpt_codex',
        modelId: 'gpt-5.4',
        thinkingEffort: 'high',
      },
    });
    expect(client.connection.agent.request).toHaveBeenCalledWith(
      methods.agent.session.setConfigOption,
      { sessionId: 'session-1', configId: 'provider', value: 'chatgpt_codex' }
    );
    expect(client.connection.agent.request).toHaveBeenCalledWith(
      methods.agent.session.setConfigOption,
      { sessionId: 'session-1', configId: 'model', value: 'gpt-5.4' }
    );
    expect(client.connection.agent.request).toHaveBeenCalledWith(
      methods.agent.session.setConfigOption,
      { sessionId: 'session-1', configId: 'thinking_effort', value: 'high' }
    );
  });

  it('returns a list item from ACP session info', async () => {
    const client = {
      particraft: {
        sessionInfo_unstable: vi.fn().mockResolvedValue({
          session: sessionInfo({
            title: 'Subagent session',
            _meta: {
              createdAt: '2026-01-01T00:00:00Z',
              lastMessageAt: '2026-01-01T00:01:00Z',
              messageCount: 3,
              sessionType: 'sub_agent',
              providerId: 'anthropic',
              modelId: 'claude-sonnet-4-5',
            },
          }),
        }),
      },
    };
    vi.mocked(getAcpClient).mockResolvedValue(
      client as unknown as Awaited<ReturnType<typeof getAcpClient>>
    );

    const item = await acpGetSessionListItem('session-1');

    expect(client.particraft.sessionInfo_unstable).toHaveBeenCalledWith({ sessionId: 'session-1' });
    expect(item).toMatchObject({
      id: 'session-1',
      name: 'Subagent session',
      workingDir: '/tmp',
      messageCount: 3,
      lastMessageAt: '2026-01-01T00:01:00Z',
      providerId: 'anthropic',
      modelId: 'claude-sonnet-4-5',
    });
  });
});
