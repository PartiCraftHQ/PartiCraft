import type { PartiCraftAcpClient } from './agentAcpClient';

type Grant = { client: PartiCraftAcpClient; id: string; cwd: string; lease: string };
type Page = { kind: string; text: string; next: number | null; error?: string };
let connection: PartiCraftAcpClient | undefined;
let grant: Grant | undefined;
let view: string | undefined;
let generation = 0;
let visibleDirectory: string | undefined;
let queue = Promise.resolve();
const listeners = new Set<() => void>();
export const subscribeEvidence = (fn: () => void) => {
  listeners.add(fn);
  return () => {
    listeners.delete(fn);
  };
};
export const evidenceVersion = () => generation;
export const available = (id: string) => view === id && grant?.id === id;

export function invalidateEvidence(id?: string) {
  if (id && id !== view && id !== grant?.id) return;
  grant = undefined;
  generation++;
  listeners.forEach((fn) => fn());
}

export function evidenceConnection(
  client?: PartiCraftAcpClient,
  options?: { preserveVisible?: boolean }
) {
  if (!options?.preserveVisible) {
    visibleDirectory = undefined;
  }
  connection = client;
  queue = Promise.resolve();
  invalidateEvidence();
  if (client && options?.preserveVisible && view && visibleDirectory) {
    void resumeEvidence(view, visibleDirectory);
  }
}

export function selectEvidence(id: string, idle?: () => boolean) {
  if (view !== id) {
    view = id;
    visibleDirectory = grant?.id === id ? grant.cwd : undefined;
    if (grant?.id !== id) invalidateEvidence();
    else {
      generation++;
      listeners.forEach((fn) => fn());
    }
  }
  return () => {
    if (view === id) {
      const old = grant?.id === id ? grant.client : undefined;
      view = undefined;
      visibleDirectory = undefined;
      // Closing an active session would cancel its model turn. Ignore StrictMode remounts.
      if (old && idle)
        queueMicrotask(() => {
          if (connection !== old || view === id || !idle()) return;
          queue = queue.then(() => {
            if (connection === old && view !== id && idle())
              return old.connection.agent.request('session/close', { sessionId: id }).then(
                () => {},
                () => {}
              );
            return undefined;
          });
        });
      invalidateEvidence();
    }
  };
}

// Strip the capability before session metadata reaches any consumer.
export function openEvidence<
  T extends { _meta?: Record<string, unknown> | null; sessionId?: string },
>(
  client: PartiCraftAcpClient,
  id: string | undefined,
  cwd: string,
  send: (meta: Record<string, boolean>) => Promise<T>,
  resumeOnly = false
): Promise<T> {
  if (client !== connection) return send({});
  if (id && id === view) visibleDirectory = cwd;
  invalidateEvidence();
  const ticket = generation;
  const pending = queue.then(async () => {
    if (client !== connection) throw new Error('Session changed');
    // Hidden conversations also restore after a reconnect. Preserve their normal
    // recovery, but never let them install a capability in the active view.
    if (resumeOnly && (id !== view || ticket !== generation)) throw new Error('Session changed');
    const background = id && id !== view;
    try {
      const result = await send(
        !background && ticket === generation ? { evidenceLease: true } : {}
      );
      const lease = result._meta?.evidenceLease;
      if (result._meta) delete result._meta.evidenceLease;
      const sid = result.sessionId ?? id;
      if (client !== connection) throw new Error('Session changed');
      if (
        ticket === generation &&
        sid &&
        (!id || sid === view) &&
        typeof lease === 'string' &&
        lease
      ) {
        grant = { client, id: sid, cwd, lease };
        generation++;
        listeners.forEach((fn) => fn());
      }
      return result;
    } finally {
      if (background && ticket === generation && view && visibleDirectory)
        void resumeEvidence(view, visibleDirectory);
    }
  });
  queue = pending.then(
    () => {},
    () => {}
  );
  return pending;
}

function resumeSession(client: PartiCraftAcpClient, id: string, cwd: string, visibleOnly: boolean) {
  return openEvidence(
    client,
    id,
    cwd,
    (_meta) =>
      client.connection.agent.request<{ _meta?: Record<string, unknown> }>('session/resume', {
        sessionId: id,
        cwd,
        mcpServers: [],
        _meta,
      }),
    visibleOnly
  );
}

export async function resumeContinuationSession(client: PartiCraftAcpClient, sessionId: string) {
  if (client !== connection || available(sessionId)) return;
  const { session } = await client.particraft.sessionInfo_unstable({ sessionId });
  if (client !== connection) throw new Error('Session changed');
  await resumeSession(client, sessionId, session.cwd, false);
}

export function resumeEvidence(id: string, cwd: string) {
  if (view === id && cwd) visibleDirectory = cwd;
  const client = connection;
  if (!client || view !== id || available(id)) return undefined;
  return resumeSession(client, id, cwd, true).then(
    () => {},
    () => {}
  );
}

function normalizePathForCompare(value: string): string {
  return value.replace(/\\/g, '/').replace(/\/+$/, '').toLowerCase();
}

export async function readEvidence(
  id: string,
  handle: string,
  kind: string,
  start: number,
  current: () => boolean
) {
  const isValid = (candidate: Grant | undefined): candidate is Grant =>
    Boolean(candidate && grant === candidate && candidate.client === connection && available(id) && current());

  async function bound(activeOwner: Grant): Promise<boolean> {
    if (!isValid(activeOwner)) return false;
    const resolveProject = window.electron?.projects?.resolve;
    const project = resolveProject
      ? await resolveProject(activeOwner.cwd).catch(() => undefined)
      : undefined;
    if (!isValid(activeOwner)) return false;
    if (project?.sessionId) {
      if (project.sessionId === id) return true;
      invalidateEvidence();
      return false;
    }
    // Ordinary directories and legacy sessions without conversation.json are allowed
    // when the session is legitimately registered on the current desktop ACP instance.
    const sessionInfoFn = activeOwner.client.particraft?.sessionInfo_unstable;
    if (typeof sessionInfoFn === 'function') {
      const info = await sessionInfoFn({ sessionId: id }).catch(() => undefined);
      if (!isValid(activeOwner)) return false;
      const registeredId = info?.session?.sessionId;
      const registeredCwd = info?.session?.cwd;
      if (
        registeredId !== undefined &&
        String(registeredId) === id &&
        (!registeredCwd ||
          normalizePathForCompare(registeredCwd) === normalizePathForCompare(activeOwner.cwd))
      ) {
        return true;
      }
    }
    invalidateEvidence();
    return false;
  }

  const owner = grant;
  if (!isValid(owner)) return;

  try {
    if (!(await bound(owner)) || !isValid(owner)) return;
    const page = await owner.client.connection.agent.request<Page>(
      '_particraft/session/read-evidence',
      { lease: owner.lease, handle, start, limit: kind === 'image' ? 8192 : 4096 }
    );
    if (!(await bound(owner)) || !isValid(owner)) return;
    if (page.error === 'lease_expired') {
      invalidateEvidence(id);
      return undefined;
    }
    if (
      page.error ||
      page.kind !== kind ||
      typeof page.text !== 'string' ||
      page.text.length > (kind === 'image' ? 16384 : 8192) ||
      (kind === 'image' && Array.from(page.text).length > 8192) ||
      (page.next !== null && (!Number.isSafeInteger(page.next) || page.next <= start))
    )
      throw new Error();
    return page;
  } catch {
    if (isValid(owner)) throw new Error('Evidence unavailable');
    return undefined;
  }
}
