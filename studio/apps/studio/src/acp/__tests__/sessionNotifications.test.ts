import { zPartiCraftSessionNotification_unstable, type PartiCraftSessionNotification_unstable } from '@tianix/agent-client';
import { describe, expect, it } from 'vitest';
import type { Message, MessageUsage } from '../../types/message';
import { applyPartiCraftSessionNotification } from '../adapter/sessionNotifications';
import type { AcpChatStateChange, AdapterState } from '../adapter/shared';

const SESSION_ID = 'session-1';

function particraftUpdate(
  update: PartiCraftSessionNotification_unstable['update']
): PartiCraftSessionNotification_unstable {
  return {
    sessionId: SESSION_ID,
    update,
  };
}

function message(id: string, role: Message['role']): Message {
  return {
    id,
    role,
    created: 1700000000,
    content: [{ type: 'text', text: `${role} ${id}` }],
    metadata: { userVisible: true, agentVisible: true },
  };
}

function makeState(): AdapterState {
  return {
    messages: [message('u1', 'user'), message('a1', 'assistant'), message('a2', 'assistant')],
    localSteerTextByMessageId: new Map(),
    toolCallStatesById: new Map(),
  };
}

const FULL_USAGE = {
  inputTokens: 1200,
  outputTokens: 340,
  totalTokens: 1540,
  cacheReadTokens: 800,
  cacheWriteTokens: 100,
  cost: 0.0123,
  costSource: 'estimated',
  elapsedMs: 4200,
  timeToFirstTokenMs: 840,
  isCompaction: false,
} satisfies MessageUsage;

function messageUsageNotification(
  messageId: string | undefined,
  usage: MessageUsage = FULL_USAGE
): PartiCraftSessionNotification_unstable {
  return particraftUpdate({
    sessionUpdate: 'message_usage',
    ...(messageId !== undefined ? { messageId } : {}),
    usage,
  });
}

function expectOnlyMessagesChange(chatStateChanges: AcpChatStateChange[]): Message[] {
  expect(chatStateChanges).toHaveLength(1);

  const [chatStateChange] = chatStateChanges;
  expect(chatStateChange.type).toBe('messages');

  if (chatStateChange.type !== 'messages') {
    throw new Error('expected messages state change');
  }

  return chatStateChange.messages;
}

describe('applyPartiCraftSessionNotification', () => {
  it('retains compaction semantics through the actual client wire validator', () => {
    const state = makeState();
    const parsed = zPartiCraftSessionNotification_unstable.parse({
      sessionId: SESSION_ID,
      update: {
        sessionUpdate: 'status_message',
        status: { type: 'notice', kind: 'context_compaction', phase: 'completed', message: 'Compaction complete' },
      },
    });
    const messages = expectOnlyMessagesChange(applyPartiCraftSessionNotification(state, parsed));
    expect(messages.at(-1)?.content[0]).toMatchObject({
      type: 'systemNotification',
      data: { operation: 'context_compaction', phase: 'completed' },
    });
  });
  it('retains structured context status and deduplicates notice/progress pairs only within the same turn and phase', () => {
    const state = makeState();
    const status = {
      type: 'notice' as const,
      kind: 'context_compaction',
      phase: 'started',
      message: 'Original unchanged status',
    };
    const changes = applyPartiCraftSessionNotification(
      state,
      particraftUpdate({ sessionUpdate: 'status_message', status })
    );
    const messages = expectOnlyMessagesChange(changes);
    expect(messages.at(-1)?.content[0]).toMatchObject({
      type: 'systemNotification',
      data: { operation: 'context_compaction', phase: 'started' },
    });
    const count = state.messages.length;
    expect(
      applyPartiCraftSessionNotification(
        state,
        particraftUpdate({ sessionUpdate: 'status_message', status: { ...status, type: 'progress' } })
      )
    ).toEqual([]);
    expect(state.messages).toHaveLength(count);
    applyPartiCraftSessionNotification(
      state,
      particraftUpdate({ sessionUpdate: 'status_message', status: { ...status, phase: 'completed' } })
    );
    expect(state.messages).toHaveLength(count + 1);
    applyPartiCraftSessionNotification(state, particraftUpdate({ sessionUpdate: 'status_message', status }));
    expect(state.messages).toHaveLength(count + 2);
    state.messages.push(message('new-user', 'user'));
    applyPartiCraftSessionNotification(state, particraftUpdate({ sessionUpdate: 'status_message', status }));
    expect(state.messages).toHaveLength(count + 4);
  });
  it('preserves a critical stop-check kind and never infers one from arbitrary notice text', () => {
    const state = makeState();
    const status = {
      type: 'notice' as const,
      kind: 'stop_hook_block_cap',
      message: 'Full unmodified diagnostic',
    };
    applyPartiCraftSessionNotification(state, particraftUpdate({ sessionUpdate: 'status_message', status }));
    expect(state.messages.at(-1)?.content[0]).toMatchObject({
      msg: status.message,
      data: { operation: 'stop_hook_block_cap' },
    });
    applyPartiCraftSessionNotification(
      state,
      particraftUpdate({
        sessionUpdate: 'status_message',
        status: { type: 'notice', message: status.message },
      })
    );
    expect(state.messages.at(-1)?.content[0]).toEqual({
      type: 'systemNotification',
      notificationType: 'inlineMessage',
      msg: status.message,
    });
  });
  describe('message_usage', () => {
    it('replaces repeated usage without accumulating TTFT or token counts', () => {
      const state = makeState();
      const notification = messageUsageNotification('a1');
      applyPartiCraftSessionNotification(state, notification);
      applyPartiCraftSessionNotification(state, notification);
      expect(state.messages[1].metadata.usage).toEqual(FULL_USAGE);
      expect(state.messages[2].metadata.usage).toBeUndefined();
    });

    it('preserves missing timing as unknown on the correlated message', () => {
      const state = makeState();
      applyPartiCraftSessionNotification(state, messageUsageNotification('a1', { totalTokens: 12 }));
      expect(state.messages[1].metadata.usage?.elapsedMs).toBeUndefined();
      expect(state.messages[1].metadata.usage?.timeToFirstTokenMs).toBeUndefined();
    });

    it('attaches usage to the message matching messageId', () => {
      const state = makeState();

      const changes = applyPartiCraftSessionNotification(state, messageUsageNotification('a1'));

      const messages = expectOnlyMessagesChange(changes);
      expect(messages).toHaveLength(3);

      const [, first, second] = messages;
      expect(first.id).toBe('a1');
      expect(first.metadata.usage).toEqual(FULL_USAGE);
      expect(second.metadata.usage).toBeUndefined();

      expect(state.messages[1].metadata.usage).toEqual(FULL_USAGE);
    });

    it.each([
      ['absent', undefined],
      ['unknown', 'missing'],
    ])('does not guess a target for an %s messageId', (_name, messageId) => {
      const state = makeState();
      expect(applyPartiCraftSessionNotification(state, messageUsageNotification(messageId))).toEqual([]);
      expect(state.messages.every(m => !m.metadata.usage)).toBe(true);
    });

    it('accepts a single unambiguous target without an ID', () => {
      const state = makeState();
      state.messages.pop();
      applyPartiCraftSessionNotification(state, messageUsageNotification(undefined));
      expect(state.messages[1].metadata.usage).toEqual(FULL_USAGE);
    });

    it('returns no changes and mutates nothing when no assistant message exists', () => {
      const state: AdapterState = {
        messages: [message('u1', 'user')],
        localSteerTextByMessageId: new Map(),
        toolCallStatesById: new Map(),
      };

      const changes = applyPartiCraftSessionNotification(state, messageUsageNotification('missing'));

      expect(changes).toEqual([]);
      expect(state.messages[0].metadata.usage).toBeUndefined();
    });
  });

  describe('usage_update', () => {
    it('still maps usage updates into token state', () => {
      const changes = applyPartiCraftSessionNotification(
        makeState(),
        particraftUpdate({
          sessionUpdate: 'usage_update',
          used: 42,
          contextLimit: 200,
          accumulatedInputTokens: 10,
          accumulatedOutputTokens: 15,
          accumulatedCost: 0.12,
        })
      );

      expect(changes).toEqual([
        {
          type: 'tokenState',
          tokenState: {
            totalTokens: 42,
            contextLimit: 200,
            accumulatedInputTokens: 10,
            accumulatedOutputTokens: 15,
            accumulatedTotalTokens: 25,
            accumulatedCost: 0.12,
          },
        },
      ]);
    });
  });
});
