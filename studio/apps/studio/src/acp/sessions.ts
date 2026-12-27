import { openEvidence, invalidateEvidence } from './evidence';
import {
  methods,
  type ForkSessionRequest,
  type ListSessionsRequest,
  type LoadSessionResponse,
  type NewSessionRequest,
  type SessionInfo,
} from '@agentclientprotocol/sdk';
import type { PartiCraftExtension, SessionExportFormat } from '@tianix/agent-client';
import { getAcpClient } from './acpConnection';
import { confirmSessionCreated } from './sessionDeletion';
import { captureSessionLifecycle, isCurrentSessionLifecycle } from './sessionLifecycle';
import type { ExtensionLoadResult } from '../types/extensions';
import type { Session } from '../types/session';
import type { Recipe } from '../recipe';
import { getNewChatModel } from './newChatModel';
import { getWindowRoutingPolicy } from './windowRoutingPolicy';
import { prismVisible } from '../types/prismVisibility';
import { acpSetRoutingPolicy } from './smartRouting';
import { parseSmartRouting } from '../types/smartRouting';
import { acpSetSessionProviderModel, assertProviderUsable } from './providers';
import { agentHistoryPage, historyRequest } from './agentHistory';
import type { HistoryPage } from '../sessionHistory';
import { beginHistoryActivation } from './historyReplay';
import type { PartiCraftAcpClient } from './agentAcpClient';
import { showExtensionLoadResults } from '../utils/extensionErrorUtils';
import { AppEvents } from '../constants/events';

interface PartiCraftSessionInfoMeta {
  smartRouting?: unknown;
  messageCount?: number;
  createdAt?: string;
  lastMessageAt?: string;
  archivedAt?: string;
  projectId?: string;
  providerId?: string;
  modelId?: string;
  thinkingEffort?: string;
  sessionType?: Session['session_type'];
  userSetName?: boolean;
  hasRecipe?: boolean;
  lastMessageSnippet?: string;
}

export interface SessionListItem {
  id: string;
  name: string;
  workingDir: string;
  updatedAt: string;
  messageCount: number;
  lastMessageAt?: string;
  createdAt: string;
  archivedAt?: string;
  projectId?: string;
  providerId?: string;
  modelId?: string;
  userSetName?: boolean;
  hasRecipe?: boolean;
  sessionType?: Session['session_type'];
}

export interface SessionListPage {
  sessions: SessionListItem[];
  nextCursor: string | null;
}

export interface LoadSessionMeta {
  recipe?: Recipe | null;
  userRecipeValues?: Record<string, string> | null;
  extensionResults?: ExtensionLoadResult[] | null;
  workingDir?: string;
}

export interface AcpLoadSessionResult {
  sessionInfo: SessionInfo;
  response: LoadSessionResponse;
  meta: LoadSessionMeta;
  historyPage?: HistoryPage;
}

const displaySessions = new WeakMap<
  PartiCraftAcpClient,
  Map<string, { generation: number; pending?: Promise<void> }>
>();

/** Run the unchanged full Agent restoration only when the conversation is used. */
export async function ensureAcpSessionActivated(sessionId: string): Promise<void> {
  const client = await getAcpClient();
  const sessions = displaySessions.get(client);
  const entry = sessions?.get(sessionId);
  if (!entry) return;
  requireCurrentSession(sessionId, entry.generation);
  if (!entry.pending)
    entry.pending = (async () => {
      const stop = beginHistoryActivation(sessionId);
      try {
        const info = await client.particraft.sessionInfo_unstable({ sessionId });
        const response = await openEvidence(client, sessionId, info.session.cwd, (extra) =>
          client.connection.agent.request(methods.agent.session.load, {
            sessionId,
            cwd: info.session.cwd,
            mcpServers: [],
            _meta: { replayTail: 1, ...extra },
          })
        );
        requireCurrentSession(sessionId, entry.generation);
        showExtensionLoadResults(parseLoadMeta(response).extensionResults);
        window.dispatchEvent(
          new CustomEvent(AppEvents.SESSION_EXTENSIONS_LOADED, { detail: { sessionId } })
        );
        sessions!.delete(sessionId);
      } finally {
        stop();
      }
    })().catch((error) => {
      entry.pending = undefined;
      throw error;
    });
  await entry.pending;
}

const inFlightSessionLoads = new Map<
  string,
  { generation: number; promise: Promise<AcpLoadSessionResult> }
>();

function parseSessionResponseMeta(rawMeta: unknown): LoadSessionMeta {
  const meta = (rawMeta ?? {}) as LoadSessionMeta;
  return {
    recipe: meta.recipe,
    userRecipeValues: meta.userRecipeValues,
    extensionResults: meta.extensionResults,
    workingDir: typeof meta.workingDir === 'string' ? meta.workingDir : undefined,
  };
}

export function parseLoadMeta(response: LoadSessionResponse): LoadSessionMeta {
  return parseSessionResponseMeta(response._meta);
}

function sessionInfoMeta(s: SessionInfo): PartiCraftSessionInfoMeta {
  return (s._meta ?? {}) as PartiCraftSessionInfoMeta;
}

export function sessionInfoToSession(s: SessionInfo, loadMeta: LoadSessionMeta = {}): Session {
  const meta = sessionInfoMeta(s);
  const createdAt = meta.createdAt ?? s.updatedAt ?? '';
  const updatedAt = s.updatedAt ?? createdAt;
  const modelConfig: Session['model_config'] = meta.modelId
    ? {
        model_name: meta.modelId,
        toolshim: false,
        ...(meta.thinkingEffort
          ? { request_params: { thinking_effort: meta.thinkingEffort } }
          : {}),
      }
    : null;

  return {
    id: String(s.sessionId),
    name: s.title ?? '',
    working_dir: loadMeta.workingDir ?? s.cwd,
    created_at: createdAt,
    updated_at: updatedAt,
    last_message_at: meta.lastMessageAt,
    message_count: meta.messageCount ?? 0,
    extension_data: {},
    ...(parseSmartRouting(meta.smartRouting)
      ? { smart_routing: parseSmartRouting(meta.smartRouting) }
      : {}),
    archived_at: meta.archivedAt,
    project_id: meta.projectId,
    provider_name: meta.providerId,
    model_config: modelConfig,
    session_type: meta.sessionType,
    recipe: loadMeta.recipe as Session['recipe'],
    user_recipe_values: loadMeta.userRecipeValues,
    user_set_name: meta.userSetName,
    last_message_snippet: meta.lastMessageSnippet,
  };
}

function sessionInfoToListItem(s: SessionInfo): SessionListItem {
  const meta = sessionInfoMeta(s);
  return {
    id: String(s.sessionId),
    name: s.title ?? '',
    workingDir: s.cwd,
    updatedAt: s.updatedAt ?? '',
    messageCount: meta.messageCount ?? 0,
    lastMessageAt: meta.lastMessageAt,
    createdAt: meta.createdAt ?? s.updatedAt ?? '',
    archivedAt: meta.archivedAt,
    projectId: meta.projectId,
    providerId: meta.providerId,
    modelId: meta.modelId,
    userSetName: meta.userSetName,
    hasRecipe: meta.hasRecipe,
    sessionType: meta.sessionType,
  };
}

export interface SessionListFilter {
  keyword?: string;
  includeAcp: boolean;
}

const SESSION_LIST_TYPES = ['user', 'scheduled'] as const;
const SESSION_LIST_TYPES_WITH_ACP = [...SESSION_LIST_TYPES, 'acp'] as const;

export async function acpListSessions(
  cursor?: string | null,
  filter: SessionListFilter = { includeAcp: false }
): Promise<SessionListPage> {
  const client = await getAcpClient();
  const request: ListSessionsRequest = {};
  if (cursor) {
    request.cursor = cursor;
  }
  const meta: Record<string, unknown> = {
    types: filter.includeAcp ? SESSION_LIST_TYPES_WITH_ACP : SESSION_LIST_TYPES,
  };
  const keyword = filter.keyword?.trim();
  if (keyword) {
    meta.query = keyword;
  }
  request._meta = meta;
  const response = await client.connection.agent.request(methods.agent.session.list, request);
  return {
    sessions: response.sessions.map(sessionInfoToListItem),
    nextCursor: response.nextCursor ?? null,
  };
}

export async function acpListRecentSessions(maxSessions: number): Promise<SessionListItem[]> {
  if (maxSessions <= 0) {
    return [];
  }

  const client = await getAcpClient();
  const sessions: SessionListItem[] = [];
  let cursor: string | undefined;
  const seen = new Set<string>();
  do {
    const response = await client.connection.agent.request(methods.agent.session.list, {
      ...(cursor ? { cursor } : {}),
      _meta: { types: SESSION_LIST_TYPES },
    });
    sessions.push(...response.sessions.map(sessionInfoToListItem));
    cursor = response.nextCursor ?? undefined;
    if (cursor && seen.has(cursor)) break;
    if (cursor) seen.add(cursor);
  } while (cursor && sessions.length < maxSessions);
  return sessions.slice(0, maxSessions);
}

export async function acpGetSessionListItem(sessionId: string): Promise<SessionListItem> {
  const client = await getAcpClient();
  const response = await client.particraft.sessionInfo_unstable({ sessionId });
  return sessionInfoToListItem(response.session);
}

export async function acpLoadSession(
  sessionId: string,
  replay = false
): Promise<AcpLoadSessionResult> {
  const generation = captureSessionLifecycle(sessionId);
  const pendingLoad = inFlightSessionLoads.get(sessionId);
  if (pendingLoad?.generation === generation && isCurrentSessionLifecycle(sessionId, generation)) {
    return pendingLoad.promise;
  }

  const loadPromise = loadAcpSession(sessionId, generation, replay);
  inFlightSessionLoads.set(sessionId, { generation, promise: loadPromise });
  try {
    return await loadPromise;
  } finally {
    if (inFlightSessionLoads.get(sessionId)?.promise === loadPromise) {
      inFlightSessionLoads.delete(sessionId);
    }
  }
}

export function isAcpSessionLoadInFlight(sessionId: string): boolean {
  const pending = inFlightSessionLoads.get(sessionId);
  return Boolean(pending && isCurrentSessionLifecycle(sessionId, pending.generation));
}

function requireCurrentSession(sessionId: string, generation: number): void {
  if (!isCurrentSessionLifecycle(sessionId, generation))
    throw new Error('对话生命周期已改变，忽略旧的请求');
}

async function loadAcpSession(
  sessionId: string,
  generation: number,
  replay = false
): Promise<AcpLoadSessionResult> {
  const client = await getAcpClient();
  requireCurrentSession(sessionId, generation);
  const localAgent = !replay && window.appConfig?.get('PARTICRAFT_INDEPENDENT_AGENT') === true;
  const initialSessionInfoResponse = await client.particraft.sessionInfo_unstable(
    localAgent ? historyRequest(sessionId) : { sessionId }
  );
  requireCurrentSession(sessionId, generation);
  const initialSessionInfo = initialSessionInfoResponse.session;
  // This IPC is available only for the window's local backend. Remote histories
  // retain the ACP path rather than reading a different local authority.
  const historyPage = localAgent
    ? agentHistoryPage(initialSessionInfo)
    : replay ? null : await window.electron?.sessionHistory?.page(sessionId);
  requireCurrentSession(sessionId, generation);
  if (historyPage) {
    const sessions = displaySessions.get(client) ?? new Map();
    sessions.set(sessionId, { generation });
    displaySessions.set(client, sessions);
    return {
      sessionInfo: initialSessionInfo,
      response: {},
      meta: {
        ...historyPage.meta,
        workingDir: initialSessionInfo.cwd,
      },
      historyPage,
    };
  }
  const response = await openEvidence(client, sessionId, initialSessionInfo.cwd, (extra) =>
    client.connection.agent.request(methods.agent.session.load, {
      sessionId,
      cwd: initialSessionInfo.cwd,
      mcpServers: [],
      ...(extra.evidenceLease ? { _meta: extra } : {}),
    })
  );
  requireCurrentSession(sessionId, generation);
  // Loading can populate missing provider/model metadata.
  const sessionInfoResponse = await client.particraft.sessionInfo_unstable({ sessionId });
  requireCurrentSession(sessionId, generation);

  return {
    sessionInfo: sessionInfoResponse.session,
    response,
    meta: parseLoadMeta(response),
  };
}

export interface AcpNewSessionResult {
  sessionId: string;
  sessionInfo: SessionInfo;
  meta: LoadSessionMeta;
}

export interface AcpRecipeOptions {
  recipeId?: string;
  recipeDeeplink?: string;
  recipeParameterScopeId?: string;
}

/**
 * `particraftExtensions` is three-valued: `undefined` leaves the key out so the backend
 * uses the configured set, while `[]` asks for a session with no extensions. The
 * backend already distinguishes the two, so the client has to as well.
 */
export async function acpNewSession(
  cwd: string,
  particraftExtensions: PartiCraftExtension[] | undefined,
  recipe?: AcpRecipeOptions
): Promise<AcpNewSessionResult> {
  const routing = prismVisible
    ? getWindowRoutingPolicy()
    : { policy: 'manual' as const, providerId: undefined };
  const selectedModel = routing.policy === 'manual' ? getNewChatModel() : null;
  if (selectedModel) await assertProviderUsable(selectedModel.provider, selectedModel.name);
  if (routing.policy === 'smart' && routing.providerId)
    await assertProviderUsable(routing.providerId, 'deepseek-flash');
  const client = await getAcpClient();
  const meta: Record<string, unknown> = { client: 'particraft-desktop' };
  if (particraftExtensions !== undefined) {
    meta.enabledExtensions = particraftExtensions;
  }
  if (recipe?.recipeId) {
    meta.recipeId = recipe.recipeId;
  } else if (recipe?.recipeDeeplink) {
    meta.recipeDeeplink = recipe.recipeDeeplink;
  }
  if (recipe?.recipeParameterScopeId) {
    meta.recipeParameterScopeId = recipe.recipeParameterScopeId;
  }
  if (selectedModel) {
    meta.providerId = selectedModel.provider;
    meta.modelId = selectedModel.name;
    if (selectedModel.request_params?.thinking_effort) {
      meta.thinkingEffort = selectedModel.request_params.thinking_effort;
    }
  }
  const request: NewSessionRequest = { cwd, mcpServers: [], _meta: meta };
  const response = await openEvidence(client, undefined, request.cwd, (extra) =>
    client.connection.agent.request(methods.agent.session.new, {
      ...request,
      _meta: { ...request._meta, ...extra },
    })
  );
  const sessionId = String(response.sessionId);
  confirmSessionCreated(sessionId);
  const generation = captureSessionLifecycle(sessionId);
  if (selectedModel) {
    await acpSetSessionProviderModel(
      sessionId,
      selectedModel.provider,
      selectedModel.name,
      selectedModel.request_params?.thinking_effort ?? null
    );
    requireCurrentSession(sessionId, generation);
  }
  if (routing.policy === 'smart' && routing.providerId) {
    await acpSetSessionProviderModel(sessionId, routing.providerId, 'deepseek-flash');
    requireCurrentSession(sessionId, generation);
    await acpSetRoutingPolicy(sessionId, 'smart');
    requireCurrentSession(sessionId, generation);
  }
  const sessionInfoResponse = await client.particraft.sessionInfo_unstable({ sessionId });
  requireCurrentSession(sessionId, generation);

  return {
    sessionId,
    sessionInfo: sessionInfoResponse.session,
    meta: parseSessionResponseMeta(response._meta),
  };
}

export async function acpDeleteSession(sessionId: string): Promise<void> {
  invalidateEvidence(sessionId);
  const client = await getAcpClient();
  await client.connection.agent.request(methods.agent.session.delete, { sessionId });
}

export async function acpCloseSession(sessionId: string): Promise<void> {
  invalidateEvidence(sessionId);
  const client = await getAcpClient();
  await client.connection.agent.request(methods.agent.session.close, { sessionId });
}

export async function acpRenameSession(sessionId: string, title: string): Promise<void> {
  const client = await getAcpClient();
  await client.particraft.sessionRename_unstable({ sessionId, title });
}

export async function acpUpdateWorkingDir(sessionId: string, workingDir: string): Promise<void> {
  const client = await getAcpClient();
  await client.particraft.sessionWorkingDirUpdate_unstable({ sessionId, workingDir });
}

export async function acpTruncateSessionConversation(
  sessionId: string,
  truncateFrom: number,
  beforeMessageId?: string
): Promise<void> {
  const client = await getAcpClient();
  const payload = {
    sessionId,
    truncateFrom,
    ...(beforeMessageId ? { beforeMessageId } : {}),
  } as Parameters<typeof client.particraft.sessionConversationTruncate_unstable>[0];
  await client.particraft.sessionConversationTruncate_unstable(payload);
}

export async function acpForkSession(
  sessionId: string,
  conversationBefore?: number,
  conversationThroughMessageId?: string,
  beforeMessageId?: string
): Promise<string> {
  const client = await getAcpClient();
  const sessionInfo = await client.particraft.sessionInfo_unstable({ sessionId });
  const { cwd } = sessionInfo.session;
  const workspace = window.electron?.projects ? await window.electron.projects.prepare(cwd) : null;
  const request: ForkSessionRequest = { sessionId, cwd: workspace?.path ?? cwd };
  if (conversationBefore !== undefined) {
    request._meta = { conversationBefore };
  }
  if (conversationThroughMessageId !== undefined) {
    request._meta = { ...request._meta, conversationThroughMessageId };
  }
  if (beforeMessageId !== undefined) {
    request._meta = { ...request._meta, beforeMessageId };
  }
  const response = await openEvidence(client, undefined, request.cwd, (extra) =>
    client.connection.agent.request(methods.agent.session.fork, {
      ...request,
      _meta: { ...request._meta, ...extra },
    })
  );
  if (workspace) await window.electron.projects.bind(workspace.path, String(response.sessionId));
  return String(response.sessionId);
}

export async function acpExportSession(
  sessionId: string,
  format: SessionExportFormat = 'json'
): Promise<string> {
  const client = await getAcpClient();
  const response = await client.particraft.sessionExport_unstable({ sessionId, format });
  return response.data;
}

export async function acpImportSession(input: string): Promise<void> {
  const client = await getAcpClient();
  await client.particraft.sessionImport_unstable({ input });
}
