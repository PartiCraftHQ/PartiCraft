import type {
  PartiCraftSessionNotification_unstable,
  ProviderDeviceCodeNotification_unstable,
} from '@tianix/agent-client';
import type { SessionNotification } from '@agentclientprotocol/sdk';
import { createElement } from 'react';
import { FormattedMessage } from 'react-intl';
import { toast } from 'react-toastify';
import { routingMessages } from '../components/settings/models/routingPresentation';
import { AppEvents } from '../constants/events';
import { smartRoutingFromUpdate } from '../types/smartRouting';
import { maybeHandlePlatformEvent } from '../utils/platform_events';
import { getPartiCraftActiveRunId } from './adapter/shared';
import { toolNotificationEvent } from './adapter/toolNotifications';
import { acpChatSessionActions, acpChatSessionStore } from './chatSessionStore';
import { isHistoryActivation } from './historyReplay';

export function handleAcpSessionNotification(notification: SessionNotification): Promise<void> {
  const historyActivation = isHistoryActivation(notification.sessionId);
  if (
    historyActivation &&
    [
      'user_message_chunk',
      'agent_message_chunk',
      'agent_thought_chunk',
      'tool_call',
      'tool_call_update',
    ].includes(notification.update.sessionUpdate)
  )
    return Promise.resolve();
  const updatedName =
    notification.update.sessionUpdate === 'session_info_update'
      ? notification.update.title
      : undefined;
  const routeUpdate =
    !historyActivation && notification.update.sessionUpdate === 'session_info_update'
      ? smartRoutingFromUpdate(notification.update)
      : undefined;
  // Only a rename or route change needs the previous state. Reading a full transcript here for
  // every private token defeats the store's coalesced activity notifications.
  const previous =
    updatedName || routeUpdate
      ? acpChatSessionStore.getSnapshot(notification.sessionId)?.session
      : undefined;
  const snapshot = acpChatSessionActions.applyAcpSessionNotification(notification);
  maybeHandleLivePlatformEvent(notification);
  if (notification.update.sessionUpdate === 'tool_call') {
    const rawUpdate = notification.update as {
      toolCallId?: string;
      title?: string;
      name?: string;
      rawInput?: unknown;
    };
    window.dispatchEvent(
      new CustomEvent(AppEvents.SESSION_TOOL_STARTED, {
        detail: {
          sessionId: notification.sessionId,
          toolCallId: rawUpdate.toolCallId ?? '',
          toolName: rawUpdate.name ?? rawUpdate.title ?? '',
          title: rawUpdate.title ?? rawUpdate.name ?? '',
          rawInput: rawUpdate.rawInput,
        },
      })
    );
  }
  if (
    notification.update.sessionUpdate === 'tool_call_update' &&
    notification.update.status === 'completed'
  ) {
    window.dispatchEvent(
      new CustomEvent(AppEvents.SESSION_TOOL_COMPLETED, {
        detail: { sessionId: notification.sessionId },
      })
    );
  }

  if (updatedName && updatedName !== previous?.name) {
    window.dispatchEvent(
      new CustomEvent(AppEvents.SESSION_RENAMED, {
        detail: { sessionId: notification.sessionId, newName: updatedName },
      })
    );
  }

  if (routeUpdate?.policy === 'smart' && routeUpdate.profile) {
    const before = previous?.smart_routing;
    const accepted = snapshot.session?.smart_routing;
    const runId = getPartiCraftActiveRunId(notification.update);
    if (
      runId &&
      runId === snapshot.activeRunId &&
      before?.policy === 'smart' &&
      before.profile &&
      before.profile !== routeUpdate.profile &&
      routeUpdate.routeRevision > before.routeRevision &&
      accepted?.routeRevision === routeUpdate.routeRevision &&
      accepted.profile === routeUpdate.profile
    ) {
      toast.info(createElement(FormattedMessage, routingMessages.applied), {
        toastId: `thinking-depth:${notification.sessionId}:${routeUpdate.routeRevision}`,
        autoClose: 1800,
        closeButton: false,
        hideProgressBar: true,
        pauseOnHover: false,
        pauseOnFocusLoss: false,
        icon: false,
        role: 'status',
        style: { width: 'fit-content', minHeight: 0, marginLeft: 'auto' },
      });
    }
  }

  return Promise.resolve();
}

function maybeHandleLivePlatformEvent(notification: SessionNotification): void {
  const update = notification.update;
  if (
    update.sessionUpdate !== 'tool_call_update' ||
    update.status === 'completed' ||
    update.status === 'failed'
  ) {
    return;
  }

  const event = toolNotificationEvent(update);
  if (event?.message.method === 'platform_event') {
    maybeHandlePlatformEvent(event.message, notification.sessionId);
  }
}

export function handleAcpPartiCraftSessionNotification(
  notification: PartiCraftSessionNotification_unstable
): Promise<void> {
  if (
    isHistoryActivation(notification.sessionId) &&
    notification.update.sessionUpdate === 'message_usage'
  )
    return Promise.resolve();
  acpChatSessionActions.applyAcpPartiCraftSessionNotification(notification);
  return Promise.resolve();
}

export function handleAcpProviderDeviceCodeNotification(
  notification: ProviderDeviceCodeNotification_unstable
): Promise<void> {
  window.dispatchEvent(new CustomEvent('particraft:device-code', { detail: notification }));
  return Promise.resolve();
}
