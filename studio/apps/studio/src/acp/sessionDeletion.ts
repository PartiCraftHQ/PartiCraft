import { invalidateEvidence } from './evidence';
import { AppEvents } from '../constants/events';
import { acpChatSessionActions } from './chatSessionStore';
import { cancelAcpPermissionRequestsForSession } from './permissionRequests';
import { cancelAcpElicitationRequestsForSession } from './elicitationRequests';
import {
  confirmSessionLifecycleCreated,
  confirmSessionLifecycleDeleted,
  isSessionLifecycleDeleted,
} from './sessionLifecycle';

export function isConfirmedDeletedSession(sessionId: string): boolean {
  return isSessionLifecycleDeleted(sessionId);
}

/** Called by the actual new-session response, never by a local creation event. */
export function confirmSessionCreated(sessionId: string): void {
  confirmSessionLifecycleCreated(sessionId);
}

/** Complete renderer cleanup only after the backend has acknowledged deletion. */
export function finalizeSessionDeletion(sessionId: string): void {
  invalidateEvidence(sessionId);
  confirmSessionLifecycleDeleted(sessionId);
  cancelAcpPermissionRequestsForSession(sessionId);
  cancelAcpElicitationRequestsForSession(sessionId);
  acpChatSessionActions.deleteSnapshot(sessionId);
  window.dispatchEvent(new CustomEvent(AppEvents.SESSION_DELETED, { detail: { sessionId } }));
}
