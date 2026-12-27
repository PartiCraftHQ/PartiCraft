import { expect, it, vi } from 'vitest';
import type { PartiCraftAcpClient } from '../agentAcpClient';
import {
  available,
  evidenceConnection,
  openEvidence,
  selectEvidence,
  readEvidence,
} from '../evidence';

it('serializes opens and ignores an obsolete response, missing capability and disconnect', async () => {
  const client = {} as PartiCraftAcpClient;
  evidenceConnection(client);
  const leave = selectEvidence('A');
  let release!: () => void;
  const late = new Promise<void>((resolve) => {
    release = resolve;
  });
  const first = openEvidence(client, 'A', 'a', async () => {
    await late;
    return { _meta: { evidenceLease: 'obsolete' } };
  });
  await Promise.resolve();
  leave();
  selectEvidence('B');
  const send = vi.fn(async () => ({ _meta: {} }));
  const second = openEvidence(client, 'B', 'b', send);
  expect(send).not.toHaveBeenCalled();
  release();
  expect((await first)._meta).toEqual({});
  await second;
  expect(available('A')).toBe(false);
  expect(available('B')).toBe(false);
  const third = openEvidence(client, 'B', 'b', async () => ({ _meta: { evidenceLease: 'other' } }));
  await Promise.resolve();
  evidenceConnection();
  await expect(third).rejects.toThrow('Session changed');
  expect(available('B')).toBe(false);
});

it('rechecks the binding after a page and cancels a collapsed read before dispatch', async () => {
  const old = window.electron;
  let project = 'A';
  const request = vi.fn(async () => {
    project = 'B';
    return { kind: 'task_log', text: 'stale', next: null };
  });
  const client = { connection: { agent: { request } } } as unknown as PartiCraftAcpClient;
  try {
    window.electron = {
      ...old,
      projects: { resolve: async () => ({ sessionId: project }) } as unknown as typeof old.projects,
    };
    evidenceConnection(client);
    selectEvidence('A');
    await openEvidence(client, 'A', 'a', async () => ({ _meta: { evidenceLease: 'temporary' } }));
    let open = true;
    const read = () => readEvidence('A', 'handle', 'task_log', 0, () => open);
    const cancelled = read();
    open = false;
    expect(await cancelled).toBeUndefined();
    expect(request).not.toHaveBeenCalled();
    open = true;
    expect(await read()).toBeUndefined();
    expect(request).toHaveBeenCalledTimes(1);
    expect(available('A')).toBe(false);
  } finally {
    window.electron = old;
    evidenceConnection();
  }
});

it('allows evidence reads in ordinary folders without conversation.json when ACP recognizes the session, and blocks unregistered sessions', async () => {
  const old = window.electron;
  const request = vi.fn(async () => ({ kind: 'task_log', text: 'hello log', next: null }));
  const sessionInfo_unstable = vi.fn(async ({ sessionId }: { sessionId: string }) => {
    if (sessionId === 'plain-session') {
      return { session: { sessionId: 'plain-session', cwd: 'C:\\plain\\dir' } };
    }
    throw new Error('Unknown session');
  });
  const client = {
    connection: { agent: { request } },
    particraft: { sessionInfo_unstable },
  } as unknown as PartiCraftAcpClient;
  try {
    window.electron = {
      ...old,
      projects: { resolve: async () => null } as unknown as typeof old.projects,
    };
    evidenceConnection(client);
    selectEvidence('plain-session');
    await openEvidence(client, 'plain-session', 'C:/plain/dir', async () => ({
      _meta: { evidenceLease: 'plain-lease' },
    }));
    const page = await readEvidence('plain-session', 'handle', 'task_log', 0, () => true);
    expect(page).toEqual({ kind: 'task_log', text: 'hello log', next: null });
    expect(available('plain-session')).toBe(true);

    // Unregistered session ID must still be rejected.
    selectEvidence('rogue-session');
    await openEvidence(client, 'rogue-session', 'C:/plain/dir', async () => ({
      _meta: { evidenceLease: 'rogue-lease' },
    }));
    const denied = await readEvidence('rogue-session', 'handle', 'task_log', 0, () => true);
    expect(denied).toBeUndefined();
    expect(available('rogue-session')).toBe(false);
  } finally {
    window.electron = old;
    evidenceConnection();
  }
});

it('drops stale lease without reviving closed session on lease_expired, and rebinds after WebSocket reconnect', async () => {
  const old = window.electron;
  let readCalls = 0;
  let resumeCalls = 0;
  const request = vi.fn(async (method: string, params: Record<string, unknown>) => {
    if (method === 'session/resume') {
      resumeCalls += 1;
      return { _meta: { evidenceLease: `lease-${resumeCalls}` } };
    }
    if (method === '_particraft/session/read-evidence') {
      readCalls += 1;
      if (readCalls === 1) return { error: 'lease_expired' };
      return { kind: 'task_log', text: `ok-with-${String(params.lease)}`, next: null };
    }
    return {};
  });
  const client1 = { connection: { agent: { request } } } as unknown as PartiCraftAcpClient;
  const client2 = { connection: { agent: { request } } } as unknown as PartiCraftAcpClient;
  try {
    window.electron = {
      ...old,
      projects: { resolve: async () => ({ sessionId: 'S1' }) } as unknown as typeof old.projects,
    };
    evidenceConnection(client1);
    selectEvidence('S1');
    await openEvidence(client1, 'S1', 'C:/proj/s1', async () => ({
      _meta: { evidenceLease: 'initial-lease' },
    }));

    // Revoked/closed lease must drop the grant without silently sending session/resume.
    const stale = await readEvidence('S1', 'handle', 'task_log', 0, () => true);
    expect(stale).toBeUndefined();
    expect(available('S1')).toBe(false);
    expect(resumeCalls).toBe(0);

    // Simulate WebSocket disconnect & reconnect preserving active session directory.
    evidenceConnection(undefined, { preserveVisible: true });
    expect(available('S1')).toBe(false);
    evidenceConnection(client2, { preserveVisible: true });
    await vi.waitFor(() => expect(available('S1')).toBe(true));
    expect(resumeCalls).toBe(1);

    const page = await readEvidence('S1', 'handle', 'task_log', 0, () => true);
    expect(page).toEqual({ kind: 'task_log', text: 'ok-with-lease-1', next: null });
  } finally {
    window.electron = old;
    evidenceConnection();
  }
});
