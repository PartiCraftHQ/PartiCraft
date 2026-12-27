import { methods } from '@agentclientprotocol/sdk';
import { getAcpClient } from './acpConnection';
import { acpChatSessionActions, acpChatSessionStore } from './chatSessionStore';
import { captureSessionLifecycle, isCurrentSessionLifecycle } from './sessionLifecycle';
import { parseSmartRouting, type RoutingPolicy } from '../types/smartRouting';

const requests = new Map<string, number>();
export function invalidateRoutingSelection(sessionId: string) {
  const next = (requests.get(sessionId) ?? 0) + 1;
  requests.set(sessionId, next);
  return next;
}

/** Apply only this conversation's policy; never write global/manual defaults. */
export async function acpSetRoutingPolicy(sessionId: string, policy: RoutingPolicy) {
  const generation = captureSessionLifecycle(sessionId);
  const request = invalidateRoutingSelection(sessionId);
  const currentRequest = () =>
    isCurrentSessionLifecycle(sessionId, generation) && requests.get(sessionId) === request;
  const client = await getAcpClient();
  if (!currentRequest())
    throw new Error('Conversation changed before the routing selection completed');
  const response = await client.connection.agent.request(methods.agent.session.setConfigOption, {
    sessionId,
    configId: 'routing_policy',
    value: policy,
  });
  if (!currentRequest())
    throw new Error('Conversation changed before the routing selection completed');
  const info = await client.particraft.sessionInfo_unstable({ sessionId });
  if (!currentRequest())
    throw new Error('Conversation changed before the routing selection completed');
  const state = parseSmartRouting(info.session._meta?.smartRouting);
  if (!state || state.policy !== policy)
    throw new Error('The agent did not confirm the requested routing policy');
  const current = acpChatSessionStore.getSnapshot(sessionId)?.session;
  if (current?.smart_routing && state.routeRevision < current.smart_routing.routeRevision) {
    if (current.smart_routing.policy !== policy)
      throw new Error('A newer routing selection has already been applied');
    return { response, state: current.smart_routing };
  }
  if (
    current &&
    (!current.smart_routing || state.routeRevision >= current.smart_routing.routeRevision)
  )
    acpChatSessionActions.setSessionMetadata(sessionId, {
      ...current,
      smart_routing: state,
      ...(typeof info.session._meta?.providerId === 'string'
        ? { provider_name: info.session._meta.providerId }
        : {}),
      ...(typeof info.session._meta?.modelId === 'string'
        ? {
            model_config: {
              ...(current.model_config ?? { toolshim: false }),
              model_name: info.session._meta.modelId,
            },
          }
        : {}),
    });
  return { response, state };
}
