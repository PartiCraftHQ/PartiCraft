import type { ToolCall, ToolCallUpdate } from '@agentclientprotocol/sdk';
import type { TokenState } from '../../types/chat';
import type {
  InferenceMetadata,
  Message,
  MessageUsage,
  NotificationEvent,
} from '../../types/message';
import type { SmartRoutingState } from '../../types/smartRouting';

export type AcpChatStateChange =
  | { type: 'messages'; messages: Message[] }
  | { type: 'tokenState'; tokenState: Partial<TokenState> }
  | { type: 'progressMessage'; message: string | undefined }
  | {
      type: 'sessionInfo';
      name?: string;
      activeRunId?: string | null;
      particraftMode?: string;
      smartRouting?: SmartRoutingState;
    }
  | { type: 'localSteerConfirmed'; messageId: string }
  | { type: 'localSteerStatus'; messageId: string; runId: string; status: 'accepted' | 'applied' }
  | { type: 'notification'; notification: NotificationEvent };

export interface AdapterState {
  pendingUsage?: Map<string, MessageUsage>;
  pendingTurns?: Map<string, Record<string, unknown>>;
  messages: Message[];
  localSteerTextByMessageId: Map<string, string>;
  toolCallStatesById: Map<string, ToolCallState>;
}

export type ToolCallState = Omit<ToolCallUpdate, '_meta'> & {
  startedAtMs?: number;
  completedAtMs?: number;
};

export interface PartiCraftMessageMeta {
  messageId?: string;
  created?: number;
  outputTokenLimitReached?: boolean;
  fallbackContent?: boolean;
  steer?: boolean;
  steerRunId?: string;
  messageChannel?: 'commentary' | 'final';
  messageError?: boolean;
  usage?: MessageUsage;
  inference?: InferenceMetadata;
}

export interface ToolIdentity {
  toolName?: string;
  extensionName?: string;
}

export const DEFAULT_VISIBLE_MESSAGE_METADATA: Message['metadata'] = {
  userVisible: true,
  agentVisible: true,
};

export function messagesChange(state: AdapterState): AcpChatStateChange[] {
  // Pass the live array by reference: the store is the only consumer and it
  // clones on write (applyChatStateChanges). Cloning here as well made every
  // streamed chunk O(messages) twice, which turns session-load replay into
  // O(n^2) on large sessions.
  return [{ type: 'messages', messages: state.messages }];
}

export function cloneMessage(message: Message): Message {
  const publicOperation = message.metadata.operations?.['particraft.publicMessage'];
  const channel =
    message.metadata.messageChannel ??
    (isRecord(publicOperation) &&
    (publicOperation.channel === 'commentary' || publicOperation.channel === 'final')
      ? publicOperation.channel
      : undefined);
  const jobEvent =
    message.role === 'user' &&
    message.content.some(
      (content) =>
        content.type === 'text' &&
        content.text.startsWith('<turn-context>\n{"type":"authorized_job_follow_up",')
    );
  return {
    ...message,
    // Provider reasoning may exist in an old session snapshot. It is never a
    // public work report and must not re-enter the renderer or client storage.
    content: message.content
      .filter((content) => content.type !== 'thinking' && content.type !== 'redactedThinking')
      .map((content) => ({ ...content })),
    metadata: {
      ...message.metadata,
      ...(channel ? { messageChannel: channel } : {}),
      ...(message.metadata.messageError === true ||
      (isRecord(publicOperation) && publicOperation.isError === true)
        ? { messageError: true }
        : {}),
      ...(jobEvent ? { userVisible: false } : {}),
    },
  };
}

export function parseNonNegativeNumber(value: unknown): number | undefined {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0 ? value : undefined;
}

export function parseMessageUsage(raw: unknown): MessageUsage | undefined {
  if (!isRecord(raw)) {
    return undefined;
  }
  const inputTokens = parseNonNegativeNumber(raw.inputTokens);
  const outputTokens = parseNonNegativeNumber(raw.outputTokens);
  const totalTokens = parseNonNegativeNumber(raw.totalTokens);
  const cacheReadTokens = parseNonNegativeNumber(raw.cacheReadTokens);
  const cacheWriteTokens = parseNonNegativeNumber(raw.cacheWriteTokens);
  const cost = parseNonNegativeNumber(raw.cost);
  const elapsedMs = parseNonNegativeNumber(raw.elapsedMs);
  const timeToFirstTokenMs = parseNonNegativeNumber(raw.timeToFirstTokenMs);

  if (
    inputTokens === undefined &&
    outputTokens === undefined &&
    totalTokens === undefined &&
    cacheReadTokens === undefined &&
    cacheWriteTokens === undefined &&
    cost === undefined &&
    elapsedMs === undefined &&
    timeToFirstTokenMs === undefined
  ) {
    return undefined;
  }

  return {
    ...(inputTokens !== undefined ? { inputTokens } : {}),
    ...(outputTokens !== undefined ? { outputTokens } : {}),
    ...(totalTokens !== undefined ? { totalTokens } : {}),
    ...(cacheReadTokens !== undefined ? { cacheReadTokens } : {}),
    ...(cacheWriteTokens !== undefined ? { cacheWriteTokens } : {}),
    ...(cost !== undefined ? { cost } : {}),
    ...(elapsedMs !== undefined ? { elapsedMs } : {}),
    ...(timeToFirstTokenMs !== undefined ? { timeToFirstTokenMs } : {}),
  };
}

function parseInferenceMetadata(raw: unknown): InferenceMetadata | undefined {
  if (!isRecord(raw)) {
    return undefined;
  }
  const provider = typeof raw.provider === 'string' ? raw.provider.trim() : '';
  const requestedModel = typeof raw.requestedModel === 'string' ? raw.requestedModel.trim() : '';
  const resolvedModel = typeof raw.resolvedModel === 'string' ? raw.resolvedModel.trim() : '';
  const providerSessionId =
    typeof raw.providerSessionId === 'string' ? raw.providerSessionId.trim() : '';
  const thinkingEffort = typeof raw.thinkingEffort === 'string' ? raw.thinkingEffort.trim() : '';

  if (!provider && !requestedModel && !resolvedModel) {
    return undefined;
  }

  return {
    provider,
    requestedModel: requestedModel || resolvedModel,
    ...(resolvedModel ? { resolvedModel } : {}),
    ...(providerSessionId ? { providerSessionId } : {}),
    ...(thinkingEffort ? { thinkingEffort } : {}),
  };
}

function readAgentMeta(update: { _meta?: unknown }): Record<string, unknown> | undefined {
  if (!isRecord(update._meta)) return undefined;
  if (isRecord(update._meta.particraft)) return update._meta.particraft;
  return undefined;
}

export function getPartiCraftMessageMeta(update: { _meta?: unknown }): PartiCraftMessageMeta {
  const meta = readAgentMeta(update);
  if (!meta) {
    return {};
  }

  const outputTokenLimitReached = meta.outputTokenLimitReached === true;

  return {
    created: typeof meta.created === 'number' ? meta.created : undefined,
    messageId: typeof meta.messageId === 'string' ? meta.messageId : undefined,
    outputTokenLimitReached: outputTokenLimitReached ? true : undefined,
    fallbackContent: meta.fallbackContent === true ? true : undefined,
    steer: meta.steer === true ? true : undefined,
    steerRunId: typeof meta.steerRunId === 'string' ? meta.steerRunId : undefined,
    messageChannel:
      meta.messageChannel === 'commentary' || meta.messageChannel === 'final'
        ? meta.messageChannel
        : undefined,
    messageError: meta.messageError === true ? true : undefined,
    usage: parseMessageUsage(meta.usage),
    inference: parseInferenceMetadata(meta.inference),
  };
}

export function getPartiCraftActiveRunId(update: { _meta?: unknown }): string | null | undefined {
  const meta = readAgentMeta(update);
  if (!meta || !('activeRunId' in meta)) {
    return undefined;
  }

  return typeof meta.activeRunId === 'string' || meta.activeRunId === null
    ? meta.activeRunId
    : undefined;
}

export function getPartiCraftThinkingSummary(
  update: { _meta?: unknown }
): import('../../types/chatActivity').ThinkingSummary | undefined {
  const meta = readAgentMeta(update);
  if (!meta || !isRecord(meta.thinkingSummary)) {
    return undefined;
  }

  const raw = meta.thinkingSummary;
  const current =
    typeof raw.current === 'string' && raw.current.trim().length > 0
      ? raw.current.trim()
      : undefined;
  const steps = Array.isArray(raw.steps)
    ? raw.steps
        .filter((item): item is string => typeof item === 'string' && item.trim().length > 0)
        .map((item) => item.trim())
        .slice(-4)
    : [];

  if (!current && steps.length === 0) {
    return undefined;
  }

  return {
    ...(current ? { current } : {}),
    steps,
  };
}

export function getPartiCraftSteerReceipt(
  update: { _meta?: unknown },
  event: 'queuedSteer' | 'appliedSteer'
): { messageId: string; runId: string } | undefined {
  const meta = readAgentMeta(update);
  if (!meta) return undefined;
  const receipt = meta[event];
  if (!isRecord(receipt)) return undefined;
  const { messageId, runId } = receipt;
  return typeof messageId === 'string' && typeof runId === 'string'
    ? { messageId, runId }
    : undefined;
}

export function rawInputToArguments(rawInput: unknown): Record<string, unknown> {
  return isRecord(rawInput) ? rawInput : {};
}

export function toolIdentity(update: ToolCall | ToolCallUpdate): ToolIdentity {
  const meta = readAgentMeta(update);
  if (!meta || !isRecord(meta.toolCall)) {
    return {};
  }

  return {
    toolName: typeof meta.toolCall.toolName === 'string' ? meta.toolCall.toolName : undefined,
    extensionName:
      typeof meta.toolCall.extensionName === 'string' ? meta.toolCall.extensionName : undefined,
  };
}

export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null;
}
