import type {
  ContentBlock as AcpContentBlock,
  SessionNotification,
} from '@agentclientprotocol/sdk';
import { uniqueUsageTarget } from './sessionNotifications';
import type { ContentBlock, Message } from '../../types/message';
import {
  type AcpChatStateChange,
  type AdapterState,
  DEFAULT_VISIBLE_MESSAGE_METADATA,
  getPartiCraftMessageMeta,
  messagesChange,
} from './shared';

type StreamedContentBlock = Extract<ContentBlock, { type: 'text' | 'image' }>;

// Adapters append in place and replace the array on replay, truncation or
// filtering. Index only the new suffix and let the old array own its cache.
const messageIndices = new WeakMap<Message[], { length: number; byId: Map<string, number> }>();

export function chunkMessageIndex(messages: Message[], role: Message['role'], id: string): number {
  let index = messageIndices.get(messages);
  if (!index || messages.length < index.length) {
    index = { length: 0, byId: new Map() };
    messageIndices.set(messages, index);
  }
  while (index.length < messages.length) {
    const i = index.length++;
    const message = messages[i];
    if (message.id) index.byId.set(`${message.role}:${message.id}`, i);
  }
  return index.byId.get(`${role}:${id}`) ?? -1;
}

export function applyContentChunk(
  state: AdapterState,
  role: Message['role'],
  update: Extract<
    SessionNotification['update'],
    { sessionUpdate: 'user_message_chunk' | 'agent_message_chunk' }
  >
): AcpChatStateChange[] {
  const content = messageContentFromAcpContentBlock(update.content);
  if (!content) {
    return [];
  }

  const particraftMeta = getPartiCraftMessageMeta(update);
  const messageId = update.messageId ?? particraftMeta.messageId;
  const empty = content.type === 'text' && content.text === '';
  const existing = empty && role === 'assistant' && particraftMeta.usage
    ? messageId
      ? state.messages[chunkMessageIndex(state.messages, role, messageId)]
      : uniqueUsageTarget(state.messages)
    : findMessageForChunk(state, role, messageId, particraftMeta.created);
  if (role === 'assistant' && messageId) {
    if (empty && !existing && particraftMeta.usage) {
      (state.pendingUsage ??= new Map()).set(messageId, particraftMeta.usage);
      return [];
    }
    if (!empty) {
      particraftMeta.usage ??= state.pendingUsage?.get(messageId);
      state.pendingUsage?.delete(messageId);
    }
  }

  // An empty text chunk can classify already streamed public text after a
  // tool call or normal completion. Preserve the text and its identity, and
  // never create an empty message solely for this metadata update.
  if (content.type === 'text' && content.text === '') {
    if (
      existing &&
      (particraftMeta.messageChannel ||
        particraftMeta.messageError ||
        particraftMeta.usage ||
        particraftMeta.inference)
    ) {
      if (particraftMeta.messageChannel) existing.metadata.messageChannel = particraftMeta.messageChannel;
      if (particraftMeta.messageError) existing.metadata.messageError = true;
      if (particraftMeta.usage) existing.metadata.usage = particraftMeta.usage;
      if (particraftMeta.inference) existing.metadata.inference = particraftMeta.inference;
      return messagesChange(state);
    }
    return [];
  }

  if (existing) {
    if (particraftMeta.messageChannel) existing.metadata.messageChannel = particraftMeta.messageChannel;
    if (particraftMeta.messageError) existing.metadata.messageError = true;
    if (particraftMeta.usage) existing.metadata.usage = particraftMeta.usage;
    if (particraftMeta.inference) existing.metadata.inference = particraftMeta.inference;
    const isOutputLimitFallbackChunk =
      particraftMeta.outputTokenLimitReached === true && particraftMeta.fallbackContent === true;
    const existingMessageHasContent = existing.content.length > 0;
    const shouldSkipFallbackChunk = isOutputLimitFallbackChunk && existingMessageHasContent;

    existing.metadata.outputTokenLimitReached = particraftMeta.outputTokenLimitReached;
    existing.metadata.fallbackContent = shouldSkipFallbackChunk
      ? undefined
      : particraftMeta.fallbackContent;

    if (shouldSkipFallbackChunk) {
      return messagesChangeWithLocalSteerConfirmation(state, existing, particraftMeta.steer);
    }

    const lastContent = existing.content[existing.content.length - 1];
    if (reconcileLocalSteerTextChunk(state, existing, content, particraftMeta.steer)) {
      return messagesChangeWithLocalSteerConfirmation(state, existing, particraftMeta.steer);
    }

    if (lastContent?.type === 'text' && content.type === 'text') {
      lastContent.text += content.text;
    } else if (content.type === 'image' && hasImageContent(existing, content)) {
      return messagesChangeWithLocalSteerConfirmation(state, existing, particraftMeta.steer);
    } else {
      existing.content.push(content);
    }

    return messagesChangeWithLocalSteerConfirmation(state, existing, particraftMeta.steer);
  } else {
    if (role === 'user' && particraftMeta.steer && messageId && content.type === 'text') {
      // The first echo may beat the steer RPC response/optimistic insertion.
      state.localSteerTextByMessageId.set(messageId, content.text);
    }
    state.messages.push({
      ...(messageId ? { id: messageId } : {}),
      role,
      created: particraftMeta.created ?? Math.floor(Date.now() / 1000),
      content: [content],
      metadata: {
        ...DEFAULT_VISIBLE_MESSAGE_METADATA,
        ...(particraftMeta.steer ? { steer: true, steerStatus: 'applied' } : {}),
        ...(particraftMeta.messageChannel ? { messageChannel: particraftMeta.messageChannel } : {}),
        ...(particraftMeta.messageError ? { messageError: true } : {}),
        ...(particraftMeta.usage ? { usage: particraftMeta.usage } : {}),
        ...(particraftMeta.inference ? { inference: particraftMeta.inference } : {}),
        outputTokenLimitReached: particraftMeta.outputTokenLimitReached,
        fallbackContent: particraftMeta.fallbackContent,
      },
    });
  }

  return messagesChange(state);
}

export function applyThoughtChunk(
  _state: AdapterState,
  _update: Extract<SessionNotification['update'], { sessionUpdate: 'agent_thought_chunk' }>
): AcpChatStateChange[] {
  // Do not store, summarize, or turn private reasoning into apparent progress.
  return [];
}

function messageContentFromAcpContentBlock(
  content: AcpContentBlock
): StreamedContentBlock | undefined {
  switch (content.type) {
    case 'text':
      return {
        type: 'text',
        text: content.text,
        ...(content._meta ? { _meta: content._meta } : {}),
        ...(content.annotations ? { annotations: content.annotations } : {}),
      };
    case 'image':
      // History chunks are display-only. The host owns the original attachment.
      if (content.data.length > 65536) {
        return { type: 'text', text: '[' + content.mimeType + ' / ' + content.data.length + ' base64 characters]' };
      }
      return {
        type: 'image',
        data: content.data,
        mimeType: content.mimeType,
        ...(content._meta ? { _meta: content._meta } : {}),
        ...(content.annotations ? { annotations: content.annotations } : {}),
      };
    default:
      return undefined;
  }
}

export function findMessageForChunk(
  state: AdapterState,
  role: Message['role'],
  messageId: string | undefined,
  created: number | undefined
): Message | undefined {
  if (!messageId) {
    return lastMergeableMessageWithRole(state, role);
  }

  const existing = state.messages[chunkMessageIndex(state.messages, role, messageId)];
  if (existing) {
    return existing;
  }

  const pending = lastMergeableMessageWithRole(state, role);
  if (pending && !pending.id) {
    pending.id = messageId;
    messageIndices.get(state.messages)?.byId.set(`${role}:${messageId}`, state.messages.length - 1);
    pending.created = created ?? pending.created;
    return pending;
  }

  return undefined;
}

function lastMergeableMessageWithRole(
  state: AdapterState,
  role: Message['role']
): Message | undefined {
  const lastMessage = state.messages[state.messages.length - 1];
  if (lastMessage?.role !== role || lastMessage.metadata.agentVisible === false) {
    return undefined;
  }
  return lastMessage;
}

function hasImageContent(
  message: Message,
  image: Extract<StreamedContentBlock, { type: 'image' }>
) {
  return message.content.some(
    (content) =>
      content.type === 'image' && content.data === image.data && content.mimeType === image.mimeType
  );
}

function messagesChangeWithLocalSteerConfirmation(
  state: AdapterState,
  message: Message,
  isSteerChunk: boolean | undefined
): AcpChatStateChange[] {
  if (isSteerChunk && message.metadata.steer && message.role === 'user' && message.id) {
    message.metadata.steerStatus = 'applied';
    return [...messagesChange(state), { type: 'localSteerConfirmed', messageId: message.id }];
  }
  return messagesChange(state);
}

function reconcileLocalSteerTextChunk(
  state: AdapterState,
  message: Message,
  content: StreamedContentBlock,
  isSteerChunk: boolean | undefined
): boolean {
  if (!isSteerChunk || !message.metadata.steer || message.role !== 'user') {
    return false;
  }

  if (
    content.type !== 'text' ||
    message.content.length === 0 ||
    message.content[0].type !== 'text'
  ) {
    return false;
  }

  const text = (message.id ? state.localSteerTextByMessageId.get(message.id) : undefined) ?? '';
  const nextText = text + content.text;
  if (message.id) {
    state.localSteerTextByMessageId.set(message.id, nextText);
  }

  message.content = [{ ...content, text: nextText }, ...message.content.slice(1)];
  message.metadata = { ...message.metadata, steer: true };
  return true;
}
