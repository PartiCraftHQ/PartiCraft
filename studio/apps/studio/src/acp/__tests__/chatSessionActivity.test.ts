import type { SessionNotification } from '@agentclientprotocol/sdk';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  acpChatSessionActions as actions, acpChatSessionStore as store,
  acpPermissionUserInputRequestId, acpElicitationUserInputRequestId,
} from '../chatSessionStore';
import { beginHistoryActivation } from '../historyReplay';
import { ChatState } from '../../types/chatState';
import { act, renderHook } from '@testing-library/react';
import { useAcpChatSessionSnapshot } from '../chatSessionStore';
import { handleAcpSessionNotification } from '../chatNotifications';

const sessions = ['activity-first', 'activity-second'];
const privateChunk = (sessionId = sessions[0], text = 'PRIVATE_REASONING', runId: string | null = 'active-model-run'): SessionNotification => ({
  sessionId,
  update: {
    sessionUpdate: 'agent_thought_chunk', content: { type: 'text', text },
    ...(runId ? { _meta: { particraft: { activeRunId: runId } } } : {}),
  },
});
function start(sessionId: string, attempt: string, runId = 'active-model-run') {
  actions.startPromptAttempt(sessionId, attempt);
  return actions.applyAcpSessionNotification({
    sessionId,
    update: { sessionUpdate: 'session_info_update', _meta: { particraft: { activeRunId: runId } } },
  });
}
function permission(id: string) {
  return actions.applyPermissionRequest({
    generation: `generation-${id}`,
    request: {
      sessionId: sessions[0], options: [],
      toolCall: { toolCallId: id, title: 'Read file', status: 'pending' },
    },
  });
}
function elicitation(id: string) {
  return actions.applyElicitationRequest({
    id, sessionId: sessions[0],
    request: { sessionId: sessions[0], mode: 'form', message: 'Choose', requestedSchema: { type: 'object', properties: {} } },
  });
}
const textChunk = (error = false): SessionNotification => ({
  sessionId: sessions[0],
  update: {
    sessionUpdate: 'agent_message_chunk', content: { type: 'text', text: error ? 'Public error' : 'Public answer' },
    _meta: { particraft: { messageError: error } },
  },
});

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date('2026-11-06T12:00:00Z'));
});
afterEach(() => {
  sessions.forEach((session) => actions.deleteSnapshot(session));
  vi.restoreAllMocks();
  vi.useRealTimers();
});

describe('live prompt activity facts', () => {
  it.each(['PRIVATE_REASONING', ''])('starts waiting and records only a typed thought signal, payload %j', (payload) => {
    const waiting = start(sessions[0], 'attempt-1');
    expect(waiting.promptActivity).toEqual({
      sessionId: sessions[0], promptAttemptId: 'attempt-1', phase: 'waiting', lastEventAt: Date.now(),
    });
    vi.advanceTimersByTime(15_000);
    const thinking = actions.applyAcpSessionNotification(privateChunk(sessions[0], payload));
    expect(thinking.promptActivity).toMatchObject({ phase: 'thinking', lastEventAt: Date.now() });
    expect(thinking.messages).toEqual([]);
    expect(JSON.stringify(thinking)).not.toContain('PRIVATE_REASONING');
    expect(thinking.chatState).toBe(ChatState.Streaming);
  });

  it('uses actual public and tool events and waits again after a tool finishes', () => {
    start(sessions[0], 'attempt-1');
    expect(actions.applyAcpSessionNotification(textChunk()).promptActivity?.phase).toBe('responding');
    const tool: SessionNotification = {
      sessionId: sessions[0],
      update: { sessionUpdate: 'tool_call', toolCallId: 'read', title: 'Read file', status: 'in_progress' },
    };
    expect(actions.applyAcpSessionNotification(tool).promptActivity?.phase).toBe('tool');
    vi.advanceTimersByTime(4000);
    const result = actions.applyAcpSessionNotification({
      sessionId: sessions[0],
      update: { sessionUpdate: 'tool_call_update', toolCallId: 'read', status: 'completed' },
    });
    expect(result.promptActivity).toMatchObject({ phase: 'waiting', lastEventAt: Date.now() });
    expect(result.messages.some((m) => m.content.some((c) => c.type === 'toolResponse'))).toBe(true);
  });

  it('replaces the live compaction phase and returns to model activity on a new signal', () => {
    const compact = (phase: 'started' | 'completed') =>
      actions.applyAcpPartiCraftSessionNotification({
        sessionId: sessions[0],
        update: {
          sessionUpdate: 'status_message',
          status: { type: 'notice', message: 'Context operation', kind: 'context_compaction', phase },
        },
      });
    start(sessions[0], 'attempt-1');
    expect(actions.applyAcpSessionNotification(privateChunk()).promptActivity?.phase).toBe('thinking');
    expect(compact('started').promptActivity?.phase).toBe('compacting');
    expect(compact('completed').promptActivity?.phase).toBe('context-updated');
    expect(actions.applyAcpSessionNotification(privateChunk()).promptActivity?.phase).toBe('thinking');
    expect(compact('completed').promptActivity?.phase).toBe('thinking');
    actions.finishPromptAttemptIfCurrent(sessions[0], 'attempt-1');
    expect(compact('completed').promptActivity).toBeUndefined();
  });

  it('requires a matching explicit server run and rejects unknown, absent and late old-run signals', () => {
    const waiting = actions.startPromptAttempt(sessions[0], 'attempt-1').promptActivity;
    vi.advanceTimersByTime(3000);
    expect(actions.applyAcpSessionNotification(privateChunk()).promptActivity).toEqual(waiting);
    start(sessions[0], 'attempt-1', 'run-current');
    const bound = store.getSnapshot(sessions[0])?.promptActivity;
    expect(actions.applyAcpSessionNotification(privateChunk(sessions[0], '', null)).promptActivity).toEqual(bound);
    expect(actions.applyAcpSessionNotification(privateChunk(sessions[0], '', 'run-old')).promptActivity).toEqual(bound);
    expect(actions.applyAcpSessionNotification(privateChunk(sessions[0], '', 'run-current')).promptActivity?.phase).toBe('thinking');
    const next = start(sessions[0], 'attempt-2', 'run-new').promptActivity;
    vi.advanceTimersByTime(5000);
    expect(actions.applyAcpSessionNotification(privateChunk(sessions[0], '', 'run-current')).promptActivity).toEqual(next);
    expect(actions.applyAcpSessionNotification(privateChunk(sessions[0], '', 'run-new')).promptActivity).toMatchObject({
      phase: 'thinking', promptAttemptId: 'attempt-2', lastEventAt: Date.now(),
    });
  });

  it('does not inherit another session, mutate snapshots, or let an old finish clear a new attempt', () => {
    start(sessions[0], 'attempt-old');
    actions.applyAcpSessionNotification(privateChunk());
    const next = start(sessions[0], 'attempt-new');
    expect(next.promptActivity?.phase).toBe('waiting');
    next.promptActivity!.phase = 'thinking';
    expect(store.getSnapshot(sessions[0])?.promptActivity?.phase).toBe('waiting');
    expect(actions.finishPromptAttemptIfCurrent(sessions[0], 'attempt-old')).toBe(false);
    expect(store.getSnapshot(sessions[0])?.promptActivity?.promptAttemptId).toBe('attempt-new');
    expect(actions.applyAcpSessionNotification(privateChunk(sessions[1])).promptActivity).toBeUndefined();
    actions.deleteSnapshot(sessions[0]);
    expect(actions.applyAcpSessionNotification(privateChunk()).promptActivity).toBeUndefined();
  });

  it('clears on stop and ignores late chunks, restoring the same facts only if cancellation fails', () => {
    start(sessions[0], 'attempt-1');
    const previous = actions.applyAcpSessionNotification(privateChunk()).promptActivity;
    expect(actions.startPromptCancellation(sessions[0], 'attempt-1')?.promptActivity).toBeUndefined();
    vi.advanceTimersByTime(30_000);
    expect(actions.applyAcpSessionNotification(privateChunk()).promptActivity).toBeUndefined();
    expect(actions.restorePromptCancellation(sessions[0], 'attempt-1')?.promptActivity).toEqual(previous);
  });

  it.each(['finish', 'clear', 'idle'] as const)('clears facts on %s without later private replay reviving them', (end) => {
    start(sessions[0], 'attempt-1');
    actions.applyAcpSessionNotification(privateChunk());
    if (end === 'finish') actions.finishPromptAttemptIfCurrent(sessions[0], 'attempt-1');
    else if (end === 'clear') actions.clearActivePromptAttempt(sessions[0]);
    else actions.setChatState(sessions[0], ChatState.Idle);
    expect(actions.applyAcpSessionNotification(privateChunk()).promptActivity).toBeUndefined();
  });

  it('ignores history activation and loading replay instead of reporting fresh thought activity', () => {
    const initial = start(sessions[0], 'attempt-1').promptActivity;
    const endReplay = beginHistoryActivation(sessions[0]);
    try {
      vi.advanceTimersByTime(90_000);
      expect(actions.applyAcpSessionNotification(privateChunk()).promptActivity).toEqual(initial);
    } finally {
      endReplay();
    }
    actions.startSessionLoad(sessions[0]);
    expect(actions.applyAcpSessionNotification(privateChunk()).promptActivity).toBeUndefined();
  });

  it('clears on a public error and does not rearm until a new prompt starts', () => {
    start(sessions[0], 'attempt-1');
    expect(actions.applyAcpSessionNotification(textChunk(true)).promptActivity).toBeUndefined();
    expect(actions.applyAcpSessionNotification(privateChunk()).promptActivity).toBeUndefined();
    expect(start(sessions[0], 'attempt-2').promptActivity?.phase).toBe('waiting');
  });

  it('does not overwrite a request waiting for user confirmation', () => {
    start(sessions[0], 'attempt-1');
    actions.setChatState(sessions[0], ChatState.WaitingForUserInput);
    const snapshot = actions.applyAcpSessionNotification(privateChunk());
    expect(snapshot.chatState).toBe(ChatState.WaitingForUserInput);
    expect(snapshot.promptActivity?.phase).toBe('waiting');
  });

  it.each(['permission', 'elicitation'] as const)(
    'starts fresh model waiting only after the final %s resolves, excluding long human wait time', (last) => {
      start(sessions[0], 'attempt-1');
      const before = actions.applyAcpSessionNotification(privateChunk()).promptActivity;
      permission('allow');
      elicitation('choose');
      vi.advanceTimersByTime(90_000);
      const firstId = last === 'permission' ? acpElicitationUserInputRequestId('choose') : acpPermissionUserInputRequestId('allow');
      const partial = actions.resolveUserInputRequest(sessions[0], firstId);
      expect(partial?.chatState).toBe(ChatState.WaitingForUserInput);
      expect(partial?.promptActivity).toEqual(before);
      vi.advanceTimersByTime(30_000);
      const finalId = last === 'permission' ? acpPermissionUserInputRequestId('allow') : acpElicitationUserInputRequestId('choose');
      const resumed = actions.resolveUserInputRequest(sessions[0], finalId);
      expect(resumed?.chatState).toBe(ChatState.Streaming);
      expect(resumed?.activeRunId).toBe('active-model-run');
      expect(resumed?.promptActivity).toEqual({
        sessionId: sessions[0], promptAttemptId: 'attempt-1', phase: 'waiting', lastEventAt: Date.now(),
      });
      vi.advanceTimersByTime(1000);
      expect(actions.applyAcpSessionNotification(privateChunk()).promptActivity).toMatchObject({
        phase: 'thinking', lastEventAt: Date.now(),
      });
    }
  );

  it('does not revive an unknown old request or an already-cleared activity', () => {
    start(sessions[0], 'attempt-old');
    permission('old');
    start(sessions[0], 'attempt-new', 'run-new');
    permission('current');
    const current = store.getSnapshot(sessions[0])?.promptActivity;
    vi.advanceTimersByTime(90_000);
    const late = actions.resolveUserInputRequest(sessions[0], acpPermissionUserInputRequestId('old'));
    expect(late?.chatState).toBe(ChatState.WaitingForUserInput);
    expect(late?.promptActivity).toEqual(current);
    const real = actions.resolveUserInputRequest(sessions[0], acpPermissionUserInputRequestId('current'));
    expect(real?.promptActivity).toMatchObject({ promptAttemptId: 'attempt-new', phase: 'waiting', lastEventAt: Date.now() });
    actions.setChatState(sessions[0], ChatState.WaitingForUserInput);
    const unregistered = actions.resolveUserInputRequest(sessions[0], 'permission:unknown');
    expect(unregistered?.chatState).toBe(ChatState.WaitingForUserInput);
    actions.setChatState(sessions[0], ChatState.Streaming);
    actions.applyAcpSessionNotification(textChunk(true));
    permission('after-error');
    const error = actions.resolveUserInputRequest(sessions[0], acpPermissionUserInputRequestId('after-error'));
    expect(error?.promptActivity).toBeUndefined();
  });

  it('coalesces ten thousand real transport callbacks without transcript reads, with one trailing exact-time snapshot', () => {
    const history = Array.from({ length: 1000 }, (_, index) => ({
      id: `old-${index}`, role: 'assistant' as const, created: index,
      content: [{ type: 'text' as const, text: `Historical ${index}` }],
      metadata: { userVisible: true, agentVisible: true },
    }));
    actions.setMessages(sessions[0], history);
    start(sessions[0], 'storm');
    const hook = renderHook(() => useAcpChatSessionSnapshot(sessions[0]));
    const reads = vi.spyOn(store, 'getSnapshot');
    const applied = vi.spyOn(actions, 'applyAcpSessionNotification');
    const beginning = Date.now();
    act(() => {
      for (let index = 0; index < 10_000; index++) {
        vi.setSystemTime(beginning + Math.floor(index / 100));
        void handleAcpSessionNotification(privateChunk());
      }
    });
    expect(reads).not.toHaveBeenCalled();
    expect(applied).toHaveBeenCalledTimes(10_000);
    expect(new Set(applied.mock.results.map((result) => result.value)).size).toBe(1);
    expect(vi.getTimerCount()).toBe(1);
    expect(hook.result.current?.promptActivity).toMatchObject({ phase: 'thinking', lastEventAt: beginning });
    // Reads see the actual latest receipt even while notifications are batched.
    expect(store.getSnapshot(sessions[0])?.promptActivity?.lastEventAt).toBe(beginning + 99);
    act(() => vi.advanceTimersByTime(1000));
    expect(vi.getTimerCount()).toBe(0);
    expect(hook.result.current?.promptActivity?.lastEventAt).toBe(beginning + 99);
    expect(hook.result.current?.messages).toHaveLength(1000);
    expect(JSON.stringify(hook.result.current)).not.toContain('PRIVATE_REASONING');
    hook.unmount();
  });

  it.each(['stop', 'new attempt', 'tool', 'confirmation', 'delete'] as const)(
    'flushes real transitions immediately and removes the one trailing timer on %s', (next) => {
      start(sessions[0], 'old');
      actions.applyAcpSessionNotification(privateChunk());
      actions.applyAcpSessionNotification(privateChunk());
      expect(vi.getTimerCount()).toBe(1);
      if (next === 'stop') actions.startPromptCancellation(sessions[0], 'old');
      else if (next === 'new attempt') start(sessions[0], 'new');
      else if (next === 'tool') actions.applyAcpSessionNotification({
        sessionId: sessions[0], update: { sessionUpdate: 'tool_call', toolCallId: 'now', title: 'Read', status: 'in_progress' },
      });
      else if (next === 'confirmation') actions.setChatState(sessions[0], ChatState.WaitingForUserInput);
      else actions.deleteSnapshot(sessions[0]);
      expect(vi.getTimerCount()).toBe(0);
      vi.advanceTimersByTime(2000);
      if (next === 'stop' || next === 'delete') expect(store.getSnapshot(sessions[0])?.promptActivity).toBeUndefined();
      if (next === 'new attempt') expect(store.getSnapshot(sessions[0])?.promptActivity).toMatchObject({ phase: 'waiting', promptAttemptId: 'new' });
      if (next === 'tool') expect(store.getSnapshot(sessions[0])?.promptActivity?.phase).toBe('tool');
      if (next === 'confirmation') expect(store.getSnapshot(sessions[0])?.chatState).toBe(ChatState.WaitingForUserInput);
    }
  );

  it('propagates distilled thinkingSummary immediately, preserves across heartbeats, and clears on response/tool', () => {
    start(sessions[0], 'attempt-summary');
    const summaryChunk = (
      current: string,
      steps: string[],
      rawText = 'PRIVATE_RAW_MUST_NOT_APPEAR'
    ): SessionNotification => ({
      sessionId: sessions[0],
      update: {
        sessionUpdate: 'agent_thought_chunk',
        content: { type: 'text', text: rawText },
        _meta: {
          particraft: {
            activeRunId: 'active-model-run',
            thinkingSummary: { current, steps },
          },
        },
      },
    });

    const first = actions.applyAcpSessionNotification(
      summaryChunk('分析塑料水瓶结构需求', ['分析塑料水瓶结构需求'])
    );
    expect(first.promptActivity?.phase).toBe('thinking');
    expect(first.promptActivity?.thinkingSummary).toEqual({
      current: '分析塑料水瓶结构需求',
      steps: ['分析塑料水瓶结构需求'],
    });
    expect(first.messages).toEqual([]);
    expect(JSON.stringify(first)).not.toContain('PRIVATE_RAW_MUST_NOT_APPEAR');

    // Mutating returned snapshot must not affect store state.
    first.promptActivity!.thinkingSummary!.steps.push('mutated');
    expect(store.getSnapshot(sessions[0])?.promptActivity?.thinkingSummary?.steps).toEqual([
      '分析塑料水瓶结构需求',
    ]);

    // Bare heartbeat keeps the existing summary while refreshing lastEventAt.
    vi.advanceTimersByTime(4000);
    const beat = actions.applyAcpSessionNotification(privateChunk(sessions[0], ''));
    expect(beat.promptActivity?.thinkingSummary?.current).toBe('分析塑料水瓶结构需求');

    // A new summary step notifies immediately without waiting for the 1s coalesce window.
    vi.advanceTimersByTime(200);
    const second = actions.applyAcpSessionNotification(
      summaryChunk('规划瓶身防滑纹与内部水体', [
        '分析塑料水瓶结构需求',
        '规划瓶身防滑纹与内部水体',
      ])
    );
    expect(second.promptActivity?.thinkingSummary?.steps).toEqual([
      '分析塑料水瓶结构需求',
      '规划瓶身防滑纹与内部水体',
    ]);

    // Transitioning to responding clears the ephemeral thinkingSummary.
    const responding = actions.applyAcpSessionNotification(textChunk());
    expect(responding.promptActivity?.phase).toBe('responding');
    expect(responding.promptActivity?.thinkingSummary).toBeUndefined();
  });
});
