import { beforeEach, afterEach, describe, expect, it, vi } from 'vitest';
import type { SessionNotification } from '@agentclientprotocol/sdk';
import {
  isDeepSeekRoutingProvider,
  parseSmartRouting,
  routingNotice,
  smartRoutingFromUpdate,
  type SmartRoutingState,
} from '../../types/smartRouting';
import type { Session } from '../../types/session';
import { acpChatSessionActions, acpChatSessionStore } from '../chatSessionStore';
import { acpSetRoutingPolicy, invalidateRoutingSelection } from '../smartRouting';
import { getAcpClient } from '../acpConnection';
import { getNewChatModel, setNewChatModel } from '../newChatModel';
import { getWindowRoutingPolicy, setWindowRoutingPolicy } from '../windowRoutingPolicy';

vi.mock('../acpConnection', () => ({ getAcpClient: vi.fn() }));
const id = 'smart-routing-test';
const route = (overrides: Partial<SmartRoutingState> = {}): SmartRoutingState => ({
  policy: 'smart',
  available: true,
  profile: 'quick',
  modelId: 'deepseek-flash',
  thinkingEffort: 'off',
  reason: 'task_started',
  logicalTaskId: 'user-1',
  routeRevision: 1,
  promotionCount: 0,
  ...overrides,
});
const notification = (state: SmartRoutingState, run = 'run-1'): SessionNotification => ({
  sessionId: id,
  update: {
    sessionUpdate: 'session_info_update',
    _meta: { particraft: { activeRunId: run, smartRouting: state } },
  },
});
beforeEach(() => {
  vi.clearAllMocks();
  setWindowRoutingPolicy({ policy: 'manual' });
  setNewChatModel(null);
  acpChatSessionActions.finishSessionLoad(id, {
    id,
    name: 'Test',
    model_config: {
      model_name: 'deepseek-flash',
      toolshim: false,
    },
    smart_routing: route(),
  } as Session);
});
afterEach(() => {
  acpChatSessionActions.deleteSnapshot(id);
  setNewChatModel(null);
  setWindowRoutingPolicy({ policy: 'manual' });
});

describe('public smart routing facts', () => {
  it('recognizes an existing official DeepSeek endpoint without trusting a lookalike URL', () => {
    const provider = { engine: 'openai_compatible', apiUrl: 'https://api.deepseek.com' };
    expect(isDeepSeekRoutingProvider(provider)).toBe(true);
    for (const apiUrl of [
      'http://api.deepseek.com',
      'https://api.deepseek.com.evil.test',
      'https://api.deepseek.com@evil.test',
      'https://secret@api.deepseek.com',
    ])
      expect(isDeepSeekRoutingProvider({ ...provider, apiUrl })).toBe(false);
    expect(isDeepSeekRoutingProvider({ ...provider, engine: 'anthropic' })).toBe(false);
  });
  it('keeps only typed public fields and never renders an unknown raw reason', () => {
    expect(
      parseSmartRouting({ ...route(), reason: 'PRIVATE CHAIN', secret: 'DO_NOT_COPY' })
    ).toEqual(route({ reason: null }));
    expect(parseSmartRouting({ ...route(), routeRevision: -1 })).toBeUndefined();
    expect(parseSmartRouting({ ...route(), profile: 'made-up' })).toBeUndefined();
    expect(
      parseSmartRouting({ ...route(), policy: 'manual', thinkingEffort: 'max' })?.thinkingEffort
    ).toBe('max');
  });

  it('rejects stale, conflicting, foreign-run, cancelled and completed routing events', () => {
    acpChatSessionActions.startPromptAttempt(id, 'attempt-1');
    const promoted = route({
      profile: 'analyze',
      thinkingEffort: 'low',
      reason: 'analysis_needed',
      routeRevision: 2,
      promotionCount: 1,
    });
    acpChatSessionActions.applyAcpSessionNotification(notification(promoted));
    expect(acpChatSessionStore.getSnapshot(id)?.session?.smart_routing).toEqual(promoted);
    for (const update of [
      notification(route()),
      notification(route({ routeRevision: 2 })),
      notification(route({ routeRevision: 3 }), 'foreign-run'),
    ])
      acpChatSessionActions.applyAcpSessionNotification(update);
    expect(acpChatSessionStore.getSnapshot(id)?.session?.smart_routing).toEqual(promoted);
    acpChatSessionActions.startPromptCancellation(id, 'attempt-1');
    acpChatSessionActions.applyAcpSessionNotification(notification(route({ routeRevision: 4 })));
    expect(acpChatSessionStore.getSnapshot(id)?.session?.smart_routing).toEqual(promoted);
    acpChatSessionActions.clearPromptCancellation(id, 'attempt-1');
    acpChatSessionActions.applyAcpSessionNotification(notification(route({ routeRevision: 5 })));
    expect(acpChatSessionStore.getSnapshot(id)?.session?.smart_routing).toEqual(promoted);
  });

  it('applies confirmed policy without touching explicit manual model preferences', async () => {
    const manual = {
      provider: 'configured-deepseek',
      name: 'deepseek-v4-pro',
      request_params: { thinking_effort: 'high' },
    };
    setNewChatModel(manual);
    const state = route();
    const request = vi.fn().mockResolvedValue({ configOptions: [] });
    vi.mocked(getAcpClient).mockResolvedValue({
      connection: { agent: { request } },
      particraft: {
        sessionInfo_unstable: vi
          .fn()
          .mockResolvedValue({ session: { _meta: { smartRouting: state } } }),
      },
    } as unknown as Awaited<ReturnType<typeof getAcpClient>>);
    await acpSetRoutingPolicy(id, 'smart');
    expect(request).toHaveBeenCalledWith(expect.any(String), {
      sessionId: id,
      configId: 'routing_policy',
      value: 'smart',
    });
    expect(getNewChatModel()).toEqual(manual);
    expect(getWindowRoutingPolicy()).toEqual({ policy: 'manual' });
  });

  it('shows the actual model after a real user command switches routing to manual', () => {
    const preference = { provider: 'configured-deepseek', name: 'deepseek-flash' };
    setNewChatModel(preference);
    acpChatSessionActions.startPromptAttempt(id, 'manual-command-attempt');
    const manual = route({
      policy: 'manual',
      profile: null,
      modelId: 'deepseek-v4-pro',
      thinkingEffort: 'high',
      reason: 'manual_selection',
      routeRevision: 2,
    });
    acpChatSessionActions.applyAcpSessionNotification(notification(manual));
    expect(acpChatSessionStore.getSnapshot(id)?.session).toMatchObject({
      smart_routing: manual,
      model_config: { model_name: 'deepseek-v4-pro' },
    });
    expect(getNewChatModel()).toEqual(preference);
    expect(getWindowRoutingPolicy()).toEqual({ policy: 'manual' });
  });

  it('does not apply a delayed Smart response after a newer manual selection', async () => {
    let resolve!: (value: unknown) => void;
    const pending = new Promise((done) => {
      resolve = done;
    });
    const info = vi.fn();
    vi.mocked(getAcpClient).mockResolvedValue({
      connection: { agent: { request: vi.fn(() => pending) } },
      particraft: { sessionInfo_unstable: info },
    } as unknown as Awaited<ReturnType<typeof getAcpClient>>);
    const applied = acpSetRoutingPolicy(id, 'smart');
    await Promise.resolve();
    invalidateRoutingSelection(id);
    resolve({});
    await expect(applied).rejects.toThrow('Conversation changed');
    expect(info).not.toHaveBeenCalled();
  });

  it('accepts Refine public facts through updates and notices without inferring model or effort', () => {
    const refined = route({
      profile: 'refine',
      modelId: 'deepseek-flash',
      thinkingEffort: 'high',
      routeRevision: 2,
      promotionCount: 1,
    });
    expect(parseSmartRouting(refined)).toEqual(refined);
    expect(smartRoutingFromUpdate({ _meta: { particraft: { smartRouting: refined } } })).toEqual(
      refined
    );
    expect(routingNotice({ operation: 'smart_routing', routing: refined })).toEqual(refined);
    expect(parseSmartRouting({ ...refined, profile: 'future' })).toBeUndefined();
    expect(parseSmartRouting({ ...refined, policy: 'automatic' })).toBeUndefined();
  });

  it('keeps Refine session facts separate from manual defaults and rejects an older Refine after manual selection', () => {
    const preference = { provider: 'configured-deepseek', name: 'deepseek-v4-pro' };
    setNewChatModel(preference);
    acpChatSessionActions.startPromptAttempt(id, 'refine-attempt');
    const refined = route({
      profile: 'refine',
      thinkingEffort: 'high',
      reason: 'complex_constraints',
      routeRevision: 2,
      promotionCount: 1,
    });
    acpChatSessionActions.applyAcpSessionNotification(notification(refined));
    expect(acpChatSessionStore.getSnapshot(id)?.session).toMatchObject({
      smart_routing: refined,
      model_config: { model_name: 'deepseek-flash' },
    });
    const manual = route({
      policy: 'manual',
      profile: null,
      modelId: 'deepseek-v4-pro',
      thinkingEffort: 'high',
      reason: 'manual_selection',
      routeRevision: 3,
    });
    acpChatSessionActions.applyAcpSessionNotification(notification(manual));
    acpChatSessionActions.applyAcpSessionNotification(notification(refined));
    expect(acpChatSessionStore.getSnapshot(id)?.session?.smart_routing).toEqual(manual);
    expect(getNewChatModel()).toEqual(preference);
    expect(getWindowRoutingPolicy()).toEqual({ policy: 'manual' });
  });
});
