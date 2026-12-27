import { isUserTurnBoundary } from '../../sessionHistory';
import type {
  ContentBlock as AcpContentBlock,
  ToolCall,
  ToolCallUpdate,
} from '@agentclientprotocol/sdk';
import type { Message } from '../../types/message';
import type { ContentBlock as PartiCraftContentBlock } from '../../types/message';
import { findMessageForChunk } from './messages';
import { toolNotificationChange } from './toolNotifications';
import {
  type AcpChatStateChange,
  type AdapterState,
  DEFAULT_VISIBLE_MESSAGE_METADATA,
  type PartiCraftMessageMeta,
  getPartiCraftMessageMeta,
  isRecord,
  messagesChange,
  rawInputToArguments,
  toolIdentity,
  type ToolIdentity,
  type ToolCallState,
} from './shared';

export function applyToolCall(state: AdapterState, update: ToolCall): AcpChatStateChange[] {
  const timing = updateToolCallState(state, update);

  const particraftMeta = getPartiCraftMessageMeta(update);
  const message = getOrCreateAssistantMessageForUpdate(state, particraftMeta);

  if (
    message.content.some(
      (content) => content.type === 'toolRequest' && content.id === update.toolCallId
    )
  ) {
    return messagesChange(state);
  }

  markTurnPreToolCommentary(state.messages, message);

  const identity = toolIdentity(update);
  const metadata = { ...toolRequestMetadata(update, identity), startedAtMs: timing.startedAtMs };

  message.content.push({
    type: 'toolRequest',
    id: update.toolCallId,
    toolCall: {
      status: 'success',
      value: {
        name: identity.toolName ?? update.title,
        arguments: rawInputToArguments(update.rawInput),
      },
    },
    ...(metadata ? { metadata } : {}),
    ...(update._meta ? { _meta: update._meta } : {}),
  });

  return messagesChange(state);
}

export function applyToolCallUpdate(
  state: AdapterState,
  update: ToolCallUpdate
): AcpChatStateChange[] {
  const toolCallState = updateToolCallState(state, update);
  const isFinished = toolCallState.status === 'completed' || toolCallState.status === 'failed';
  let requestChanged = false;
  for (const message of state.messages) {
    const request = message.content.find(
      (content) => content.type === 'toolRequest' && content.id === update.toolCallId
    );
    if (request?.type !== 'toolRequest') continue;
    request.metadata = {
      ...request.metadata,
      ...baseToolMetadata(update, toolIdentity(update)),
      startedAtMs: toolCallState.startedAtMs,
    };
    if (update.rawInput !== undefined && request.toolCall.status === 'success') {
      const value = request.toolCall.value;
      if (isRecord(value))
        request.toolCall = {
          ...request.toolCall,
          value: { ...value, arguments: rawInputToArguments(update.rawInput) },
        };
    }
    requestChanged = true;
  }

  if (!isFinished) {
    const notificationChange = toolNotificationChange(update);
    return [
      ...(requestChanged ? messagesChange(state) : []),
      ...(notificationChange ? [notificationChange] : []),
    ];
  }

  if (hasToolResponse(state, update.toolCallId)) {
    state.toolCallStatesById.delete(update.toolCallId);
    return messagesChange(state);
  }

  const particraftMeta = getPartiCraftMessageMeta(update);
  const message = getOrCreateToolResponseMessageForUpdate(state, particraftMeta);
  const identity = toolIdentity(update);
  const metadata = {
    ...toolResponseMetadata(toolCallState, identity),
    startedAtMs: toolCallState.startedAtMs,
    completedAtMs: toolCallState.completedAtMs,
  };

  message.content.push({
    type: 'toolResponse',
    id: update.toolCallId,
    toolResult: {
      status: 'success',
      value: toolResultValue(
        toolCallState,
        mcpAppMetadata(update),
        toolCallState.status === 'failed'
      ),
    },
    ...(metadata ? { metadata } : {}),
  });

  state.toolCallStatesById.delete(update.toolCallId);
  return messagesChange(state);
}

function updateToolCallState(
  state: AdapterState,
  update: ToolCall | ToolCallUpdate
): ToolCallState {
  const toolCallState = mergeToolCallState(state.toolCallStatesById.get(update.toolCallId), update);
  state.toolCallStatesById.set(update.toolCallId, toolCallState);
  return toolCallState;
}

function mergeToolCallState(
  previous: ToolCallState | undefined,
  update: ToolCall | ToolCallUpdate
): ToolCallState {
  const { _meta: _ignoredMeta, ...toolCallStateUpdate } = update;
  const created = getPartiCraftMessageMeta(update).created;
  const receivedAt = created !== undefined ? created * 1000 : Date.now();
  return {
    ...previous,
    ...toolCallStateUpdate,
    startedAtMs: previous?.startedAtMs ?? receivedAt,
    ...(update.status === 'completed' || update.status === 'failed'
      ? { completedAtMs: receivedAt }
      : {}),
  };
}

function getOrCreateAssistantMessageForUpdate(
  state: AdapterState,
  particraftMeta: PartiCraftMessageMeta
): Message {
  const existing = findMessageForChunk(state, 'assistant', particraftMeta.messageId, particraftMeta.created);
  if (existing) {
    if (particraftMeta.inference && !existing.metadata.inference) {
      existing.metadata.inference = particraftMeta.inference;
    }
    return existing;
  }

  const message: Message = {
    ...(particraftMeta.messageId ? { id: particraftMeta.messageId } : {}),
    role: 'assistant',
    created: particraftMeta.created ?? Math.floor(Date.now() / 1000),
    content: [],
    metadata: {
      ...DEFAULT_VISIBLE_MESSAGE_METADATA,
      ...(particraftMeta.inference ? { inference: particraftMeta.inference } : {}),
    },
  };
  state.messages.push(message);
  return message;
}

function getOrCreateToolResponseMessageForUpdate(
  state: AdapterState,
  particraftMeta: PartiCraftMessageMeta
): Message {
  if (particraftMeta.messageId) {
    const existing = state.messages.find(
      (message) => message.id === particraftMeta.messageId && message.role === 'user'
    );
    if (existing) {
      return existing;
    }
  }

  const message: Message = {
    ...(particraftMeta.messageId ? { id: particraftMeta.messageId } : {}),
    role: 'user',
    created: particraftMeta.created ?? Math.floor(Date.now() / 1000),
    content: [],
    metadata: { ...DEFAULT_VISIBLE_MESSAGE_METADATA },
  };
  state.messages.push(message);
  return message;
}

function hasToolResponse(state: AdapterState, toolCallId: string): boolean {
  return state.messages.some((message) =>
    message.content.some((content) => content.type === 'toolResponse' && content.id === toolCallId)
  );
}

function toolRequestMetadata(
  update: ToolCall,
  identity: ToolIdentity
): Record<string, unknown> | undefined {
  return baseToolMetadata(update, identity);
}

function toolResponseMetadata(
  update: ToolCallUpdate,
  identity: ToolIdentity
): Record<string, unknown> | undefined {
  const metadata = baseToolMetadata(update, identity) ?? {};
  if (update.rawOutput !== undefined) {
    metadata.rawOutput = update.rawOutput;
  }
  if (update.content) {
    metadata.content = update.content;
  }

  return Object.keys(metadata).length > 0 ? metadata : undefined;
}

function baseToolMetadata(
  update: ToolCall | ToolCallUpdate,
  identity: ToolIdentity
): Record<string, unknown> | undefined {
  const metadata: Record<string, unknown> = {};

  if (update.title) {
    metadata.title = update.title;
  }
  if (update.status) {
    metadata.status = update.status;
  }
  if (identity.extensionName) {
    metadata.extensionName = identity.extensionName;
  }
  if (update.kind) {
    metadata.kind = update.kind;
  }
  if (update.locations) {
    metadata.locations = update.locations;
  }

  return Object.keys(metadata).length > 0 ? metadata : undefined;
}

function toolResultValue(
  update: ToolCallUpdate,
  mcpAppMeta: DesktopMcpAppMeta | undefined,
  isError: boolean
): ToolResultValue {
  const content = toolResultContent(update);
  if (isError && content.length === 0) {
    const errorText =
      typeof update.rawOutput === 'string' && update.rawOutput.trim()
        ? update.rawOutput
        : (update.title ?? 'Tool call failed');
    content.push({ type: 'text', text: errorText });
  }

  const toolResult: ToolResultValue = {
    content,
    isError,
    ...(mcpAppMeta ? { _meta: mcpAppMeta } : {}),
  };

  if (update.rawOutput !== undefined) {
    toolResult.structuredContent = update.rawOutput;
  }

  return toolResult;
}

function toolResultContent(update: ToolCallUpdate): PartiCraftContentBlock[] {
  const content: PartiCraftContentBlock[] = [];

  for (const item of update.content ?? []) {
    if (item.type !== 'content') {
      continue;
    }

    const block = apiContentBlockFromAcpContentBlock(item.content);
    if (block) {
      content.push(block);
    }
  }

  if (content.length > 0) {
    return content;
  }

  if (typeof update.rawOutput === 'string') {
    return [{ type: 'text', text: update.rawOutput }];
  }

  return [];
}

function apiContentBlockFromAcpContentBlock(
  content: AcpContentBlock
): PartiCraftContentBlock | undefined {
  const presentation = {
    ...(content.annotations !== undefined ? { annotations: content.annotations } : {}),
    ...(content._meta ? { _meta: content._meta } : {}),
  };
  switch (content.type) {
    case 'text':
      return {
        type: 'text',
        text: content.text,
        ...presentation,
      };
    case 'image':
      return {
        type: 'image',
        data: content.data,
        mimeType: content.mimeType,
        ...presentation,
      };
    case 'audio':
      return {
        type: 'audio',
        data: content.data,
        mimeType: content.mimeType,
        ...presentation,
      };
    case 'resource_link':
      return {
        type: 'resource_link',
        uri: content.uri,
        name: content.name,
        ...(content.description ? { description: content.description } : {}),
        ...(content.mimeType ? { mimeType: content.mimeType } : {}),
        ...(content.size !== undefined && content.size !== null ? { size: content.size } : {}),
        ...(content.title ? { title: content.title } : {}),
        ...presentation,
      };
    case 'resource':
      return {
        type: 'resource',
        resource: apiResourceContentsFromAcpResource(content.resource),
        ...presentation,
      };
    default:
      return undefined;
  }
}

function apiResourceContentsFromAcpResource(
  resource: Extract<AcpContentBlock, { type: 'resource' }>['resource']
): Extract<PartiCraftContentBlock, { type: 'resource' }>['resource'] {
  if ('text' in resource) {
    return {
      uri: resource.uri,
      text: resource.text,
      ...(resource.mimeType ? { mimeType: resource.mimeType } : {}),
      ...(resource._meta ? { _meta: resource._meta } : {}),
    };
  }

  return {
    uri: resource.uri,
    blob: resource.blob,
    ...(resource.mimeType ? { mimeType: resource.mimeType } : {}),
    ...(resource._meta ? { _meta: resource._meta } : {}),
  };
}

interface DesktopMcpAppMeta extends Record<string, unknown> {
  ui: {
    resourceUri: string;
  };
  extensionName?: string;
  toolName?: string;
  toolNameIsActual?: boolean;
}

type ToolResultValue = {
  content: PartiCraftContentBlock[];
  structuredContent?: unknown;
  isError: boolean;
  _meta?: DesktopMcpAppMeta;
};

function mcpAppMetadata(update: ToolCallUpdate): DesktopMcpAppMeta | undefined {
  if (!isRecord(update._meta)) {
    return undefined;
  }

  const agentMeta = isRecord(update._meta.particraft) ? update._meta.particraft : undefined;
  if (!agentMeta || !isRecord(agentMeta.mcpApp)) {
    return undefined;
  }

  const resourceUri = agentMeta.mcpApp.resourceUri;
  if (typeof resourceUri !== 'string') {
    return undefined;
  }

  return {
    ui: {
      resourceUri,
    },
    extensionName:
      typeof agentMeta.mcpApp.extensionName === 'string'
        ? agentMeta.mcpApp.extensionName
        : undefined,
    toolName:
      typeof agentMeta.mcpApp.toolName === 'string' ? agentMeta.mcpApp.toolName : undefined,
    toolNameIsActual:
      typeof agentMeta.mcpApp.toolNameIsActual === 'boolean'
        ? agentMeta.mcpApp.toolNameIsActual
        : undefined,
  };
}

function hasVisibleAssistantBody(message: Message): boolean {
  return message.content.some(
    (item) =>
      (item.type === 'text' && typeof item.text === 'string' && item.text.trim().length > 0) ||
      item.type === 'image'
  );
}

function markTurnPreToolCommentary(messages: Message[], upToMessage: Message): void {
  let turnStart = 0;
  for (let i = messages.length - 1; i >= 0; i -= 1) {
    if (isUserTurnBoundary(messages[i])) {
      turnStart = i + 1;
      break;
    }
  }
  for (let i = turnStart; i < messages.length; i += 1) {
    const candidate = messages[i];
    if (
      candidate.role === 'assistant' &&
      !candidate.metadata.messageChannel &&
      hasVisibleAssistantBody(candidate)
    ) {
      candidate.metadata = { ...candidate.metadata, messageChannel: 'commentary' };
    }
    if (candidate === upToMessage) {
      break;
    }
  }
}

export function finalizeCompletedTurns(
  messages: Message[],
  hasActiveStreamingTurn = false
): void {
  const turns: Array<{ start: number; end: number }> = [];
  let currentStart = -1;
  for (let i = 0; i < messages.length; i += 1) {
    if (isUserTurnBoundary(messages[i])) {
      if (currentStart >= 0 && currentStart < i) {
        turns.push({ start: currentStart, end: i });
      }
      currentStart = i + 1;
    }
  }
  if (currentStart >= 0 && currentStart < messages.length && !hasActiveStreamingTurn) {
    turns.push({ start: currentStart, end: messages.length });
  }

  for (const { start, end } of turns) {
    let lastToolIdx = -1;
    let hasUnresolvedAction = false;
    for (let i = start; i < end; i += 1) {
      const msg = messages[i];
      if (msg.content.some((c) => c.type === 'toolRequest')) {
        lastToolIdx = i;
      }
      if (msg.content.some((c) => c.type === 'actionRequired')) {
        hasUnresolvedAction = true;
      }
    }
    if (lastToolIdx < 0) {
      continue;
    }
    for (let i = start; i <= lastToolIdx; i += 1) {
      const msg = messages[i];
      if (
        msg.role === 'assistant' &&
        !msg.metadata.messageChannel &&
        hasVisibleAssistantBody(msg)
      ) {
        msg.metadata = { ...msg.metadata, messageChannel: 'commentary' };
      }
    }
    if (hasUnresolvedAction) {
      continue;
    }
    for (let i = end - 1; i > lastToolIdx; i -= 1) {
      const msg = messages[i];
      if (
        msg.role === 'assistant' &&
        msg.metadata.userVisible !== false &&
        !msg.metadata.messageError &&
        !msg.content.some((c) => c.type === 'toolRequest') &&
        hasVisibleAssistantBody(msg)
      ) {
        if (!msg.metadata.messageChannel) {
          msg.metadata = { ...msg.metadata, messageChannel: 'final' };
        }
        break;
      }
    }
  }
}
