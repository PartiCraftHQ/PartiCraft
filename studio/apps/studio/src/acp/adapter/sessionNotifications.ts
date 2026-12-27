import type { PartiCraftSessionNotification_unstable } from '@tianix/agent-client';
import type { Message, MessageUsage } from '../../types/message';
import { isTurnInput } from '../../utils/workTiming';
import { type AcpChatStateChange, type AdapterState, messagesChange } from './shared';

export function applyPartiCraftSessionNotification(
  state: AdapterState,
  notification: PartiCraftSessionNotification_unstable
): AcpChatStateChange[] {
  const update = notification.update;

  switch (update.sessionUpdate) {
    case 'usage_update':
      return [
        {
          type: 'tokenState',
          tokenState: {
            totalTokens: update.used,
            contextLimit: update.contextLimit,
            accumulatedInputTokens: update.accumulatedInputTokens,
            accumulatedOutputTokens: update.accumulatedOutputTokens,
            accumulatedTotalTokens: update.accumulatedInputTokens + update.accumulatedOutputTokens,
            ...(update.accumulatedCost !== undefined
              ? { accumulatedCost: update.accumulatedCost }
              : {}),
          },
        },
      ];
    case 'status_message':
      return applyStatusMessage(state, notification.sessionId, update);
    case 'message_usage':
      return applyMessageUsage(state, update);
    default:
      return [];
  }
}

function applyStatusMessage(
  state: AdapterState,
  sessionId: string,
  update: Extract<
    PartiCraftSessionNotification_unstable['update'],
    { sessionUpdate: 'status_message' }
  >
): AcpChatStateChange[] {
  const kind = 'kind' in update.status ? update.status.kind : undefined;
  const phase =
    'phase' in update.status && update.status.phase === 'completed' ? 'completed' : 'started';
  if (kind === 'context_compaction') {
    const lastInput = state.messages.map(isTurnInput).lastIndexOf(true);
    const previous = state.messages
      .slice(Math.max(0, lastInput))
      .flatMap((message) => message.content)
      .filter(
        (content) =>
          content.type === 'systemNotification' &&
          content.data &&
          typeof content.data === 'object' &&
          'operation' in content.data &&
          content.data.operation === kind
      )
      .at(-1);
    if (
      previous?.type === 'systemNotification' &&
      previous.data &&
      typeof previous.data === 'object' &&
      'phase' in previous.data &&
      previous.data.phase === phase
    )
      return [];
  }
  if (update.status.type === 'progress' && kind !== 'context_compaction') {
    return [{ type: 'progressMessage', message: update.status.message }];
  }

  state.messages.push({
    id: `acp_status_${sessionId}_${Date.now()}_${Math.random().toString(36).slice(2, 10)}`,
    role: 'assistant',
    created: Math.floor(Date.now() / 1000),
    content: [
      {
        type: 'systemNotification',
        notificationType: 'inlineMessage',
        msg: update.status.message,
        ...(kind === 'context_compaction'
          ? { data: { operation: kind, phase } }
          : kind === 'stop_hook_block_cap'
            ? { data: { operation: kind } }
            : {}),
      },
    ],
    metadata: {
      userVisible: true,
      agentVisible: false,
    },
  });

  return messagesChange(state);
}

export function uniqueUsageTarget(messages: Message[]) {
  // An unkeyed delayed receipt cannot distinguish two different turns.
  if (messages.filter(isTurnInput).length !== 1) return;
  const candidates = messages
    .slice(messages.findIndex(isTurnInput) + 1)
    .filter(
      (m) =>
        m.role === 'assistant' &&
        (m.id?.startsWith('turn-notice-') ||
          m.content.some((c) => c.type !== 'actionRequired' && c.type !== 'systemNotification'))
    );
  return candidates.length === 1 ? candidates[0] : undefined;
}

function applyMessageUsage(
  state: AdapterState,
  update: Extract<
    PartiCraftSessionNotification_unstable['update'],
    { sessionUpdate: 'message_usage' }
  >
): AcpChatStateChange[] {
  const target = update.messageId
    ? state.messages.find((m) => m.role === 'assistant' && m.id === update.messageId)
    : uniqueUsageTarget(state.messages);

  const usage: MessageUsage = {
    inputTokens: update.usage.inputTokens,
    outputTokens: update.usage.outputTokens,
    totalTokens: update.usage.totalTokens,
    cacheReadTokens: update.usage.cacheReadTokens,
    cacheWriteTokens: update.usage.cacheWriteTokens,
    cost: update.usage.cost,
    costSource: update.usage.costSource,
    elapsedMs: update.usage.elapsedMs,
    timeToFirstTokenMs: update.usage.timeToFirstTokenMs,
    isCompaction: update.usage.isCompaction,
  };

  if (!target) {
    if (update.messageId) (state.pendingUsage ??= new Map()).set(update.messageId, usage);
    return [];
  }
  target.metadata = { ...target.metadata, usage };
  return messagesChange(state);
}
