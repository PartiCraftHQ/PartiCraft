import type { PartiCraftSessionNotification_unstable } from '@tianix/agent-client';
import type { SessionNotification } from '@agentclientprotocol/sdk';
import type { Message } from '../types/message';
import { isTurnInput } from '../utils/workTiming';
import { turnNotice } from './turnNotice';
import { smartRoutingFromUpdate } from '../types/smartRouting';
import {
  applyElicitationRequest as applyElicitationRequestToState,
  applyElicitationStatus as applyElicitationStatusToState,
  type ElicitationStatus,
} from './adapter/elicitations';
import { applyPartiCraftSessionNotification } from './adapter/sessionNotifications';
import { applyContentChunk, applyThoughtChunk } from './adapter/messages';
import {
  applyPermissionRequest as applyPermissionRequestToState,
  cancelPermissionRequest as cancelPermissionRequestInState,
} from './adapter/permissions';
import {
  type AcpChatStateChange,
  type AdapterState,
  cloneMessage,
  getPartiCraftActiveRunId,
  getPartiCraftSteerReceipt,
  messagesChange,
  isRecord,
  parseMessageUsage,
  parseNonNegativeNumber,
} from './adapter/shared';
import { displayTool } from './adapter/displayTool';
import { applyToolCall, applyToolCallUpdate } from './adapter/tools';
import type { AcpElicitationRequest } from './elicitationRequests';
import type { AcpPermissionRequest } from './permissionRequestTypes';

export type { AcpChatStateChange } from './adapter/shared';

export interface AcpSessionNotificationAdapter {
  apply(notification: SessionNotification): AcpChatStateChange[];
  applyPartiCraft(notification: PartiCraftSessionNotification_unstable): AcpChatStateChange[];
  applyPermissionRequest(request: AcpPermissionRequest): AcpChatStateChange[];
  cancelPermissionRequest(toolCallId: string, generation: string): AcpChatStateChange[];
  applyElicitationRequest(request: AcpElicitationRequest): AcpChatStateChange[];
  applyElicitationStatus(elicitationId: string, status: ElicitationStatus): AcpChatStateChange[];
  pending: Pick<AdapterState, 'pendingUsage' | 'pendingTurns'>;
  getMessages(): Message[];
  getStreamedSteerText(): Map<string, string>;
}

export function createAcpSessionNotificationAdapter(
  initialMessages: Message[] = [],
  localSteerTextByMessageId: Map<string, string> = new Map(),
  pending?: AcpSessionNotificationAdapter['pending']
): AcpSessionNotificationAdapter {
  const state: AdapterState = {
    pendingUsage: pending?.pendingUsage ?? new Map(),
    pendingTurns: pending?.pendingTurns ?? new Map(),
    messages: initialMessages.map(cloneMessage),
    localSteerTextByMessageId: new Map(localSteerTextByMessageId),
    toolCallStatesById: new Map(),
  };

  return {
    pending: { pendingUsage: state.pendingUsage, pendingTurns: state.pendingTurns },
    apply(notification) {
      return applyAcpSessionNotification(state, notification);
    },
    applyPartiCraft(notification) {
      return applyPartiCraftSessionNotification(state, notification);
    },
    applyPermissionRequest(request) {
      return applyPermissionRequestToState(state, request);
    },
    cancelPermissionRequest(toolCallId, generation) {
      return cancelPermissionRequestInState(state, toolCallId, generation);
    },
    applyElicitationRequest(request) {
      return applyElicitationRequestToState(state, request);
    },
    applyElicitationStatus(elicitationId, status) {
      return applyElicitationStatusToState(state, elicitationId, status);
    },
    getMessages() {
      return state.messages.map(cloneMessage);
    },
    getStreamedSteerText() {
      return new Map(state.localSteerTextByMessageId);
    },
  };
}

function applyAcpSessionNotification(
  state: AdapterState,
  notification: SessionNotification
): AcpChatStateChange[] {
  const update = notification.update;

  switch (update.sessionUpdate) {
    case 'user_message_chunk': {
      const changes = applyContentChunk(state, 'user', update);
      for (const meta of state.pendingTurns?.values() ?? []) applyTerminal(state, meta);
      return changes;
    }
    case 'agent_message_chunk':
      return applyContentChunk(state, 'assistant', update);
    case 'agent_thought_chunk':
      return applyThoughtChunk(state, update);
    case 'tool_call':
      return applyToolCall(state, displayTool(update));
    case 'tool_call_update':
      return applyToolCallUpdate(state, displayTool(update));
    case 'session_info_update': {
      const activeRunId = getPartiCraftActiveRunId(update);
      const smartRouting = smartRoutingFromUpdate(update);
      const queuedSteer = getPartiCraftSteerReceipt(update, 'queuedSteer');
      const appliedSteer = getPartiCraftSteerReceipt(update, 'appliedSteer');
      const changes: AcpChatStateChange[] = [];

      if (update.title || activeRunId !== undefined || smartRouting) {
        changes.push({
          type: 'sessionInfo',
          ...(update.title ? { name: update.title } : {}),
          ...(activeRunId !== undefined ? { activeRunId } : {}),
          ...(smartRouting ? { smartRouting } : {}),
        });
      }

      const meta = update._meta?.particraft;
      if (isRecord(meta) && applyTerminal(state, meta)) changes.push(...messagesChange(state));
      if (queuedSteer)
        changes.push({ type: 'localSteerStatus', status: 'accepted', ...queuedSteer });
      if (appliedSteer)
        changes.push({ type: 'localSteerStatus', status: 'applied', ...appliedSteer });

      return changes;
    }
    case 'usage_update':
      return [];
    default:
      return [];
  }
}

// Each adapter belongs to one session. Keep the snapshot on its input so
// late body chunks cannot replace it and no synthetic answer is necessary.
function applyTerminal(state: AdapterState, meta: Record<string, unknown>) {
  const status = meta.turnStatus;
  if (!isRecord(status)) return false;
  const { userMessageId, runId } = status;
  if (
    typeof userMessageId !== 'string' ||
    !userMessageId ||
    typeof runId !== 'string' ||
    !runId ||
    !['completed', 'failed', 'missing_reply', 'cancelled'].includes(String(status.state))
  )
    return false;
  const rows = state.messages;
  const start = rows.findIndex((m) => m.id === userMessageId && isTurnInput(m));
  const key = JSON.stringify([userMessageId, runId]);
  if (start < 0) {
    const prior = state.pendingTurns?.get(key);
    state.pendingTurns?.set(key, {
      turnStatus: status,
      usage: meta.usage ?? prior?.usage,
      usageBreakdown: meta.usageBreakdown ?? prior?.usageBreakdown,
    });
    return false;
  }
  state.pendingTurns?.delete(key);
  const input = rows[start];
  const id = 'turn-notice-' + runId;
  let end = start + 1;
  while (end < rows.length && !isTurnInput(rows[end])) end++;
  const index = rows.findIndex((m) => m.id === id);
  if (index >= 0 && (index <= start || index >= end)) return false;
  if (rows.some((m) => m !== input && m.metadata.turnUsage?.some((t) => t.runId === runId)))
    return false;

  const previous = input.metadata.turnUsage ?? [];
  const prior = previous.find((t) => t.runId === runId);
  const breakdown = isRecord(meta.usageBreakdown) ? meta.usageBreakdown : {};
  const usage = parseMessageUsage(meta.usage) ?? prior?.usage;
  const estimatedInputTokens =
    parseNonNegativeNumber(breakdown.estimatedInputTokens) ?? prior?.estimatedInputTokens;
  input.metadata.turnUsage = [
    ...previous.filter((t) => t !== prior),
    { runId, usage, estimatedInputTokens },
  ];

  const notice = turnNotice(status);
  if (notice && index < 0) {
    const pending = state.pendingUsage?.get(id);
    if (pending) notice.message.metadata.usage = pending;
    state.pendingUsage?.delete(id);
    rows.splice(end, 0, notice.message);
  }
  return true;
}
