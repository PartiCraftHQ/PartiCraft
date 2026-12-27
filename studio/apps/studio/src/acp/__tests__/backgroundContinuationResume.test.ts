import { expect, it, vi } from 'vitest';
import { createUserMessage } from '../../types/message';
import { getAcpClient } from '../acpConnection';
import type { PartiCraftAcpClient } from '../agentAcpClient';
import * as evidence from '../evidence';
import { acpPromptSession } from '../prompt';

vi.mock('../acpConnection', () => ({ getAcpClient: vi.fn() }));
vi.mock('../studioContext', () => ({ applyStudioContext: vi.fn() }));

type Params = { sessionId: string; cwd?: string; _meta?: Record<string, boolean>; lease?: string };

it.each(['A', 'jobs', 'B'])('sends one job follow-up to A while viewing %s', async (view) => {
  const open = new Set<string>();
  const prompts: string[] = [];
  let resumes = 0;
  let lease = 0;
  const request = async (method: string, params: Params) => {
    const { sessionId, cwd, _meta } = params;
    if (method === 'session/close') open.delete(sessionId);
    if (method === 'session/resume') {
      expect(cwd).toBe(`/${sessionId}`);
      open.add(sessionId);
      if (sessionId === 'A') resumes++;
      lease++;
      if (_meta?.evidenceLease) return { _meta: { evidenceLease: String(lease) } };
    }
    if (method === 'session/prompt') {
      if (!open.has(sessionId)) throw new Error('-32002 Unknown session');
      prompts.push(sessionId);
      return { stopReason: 'end_turn' };
    }
    if (method === '_particraft/session/read-evidence' && params.lease === String(lease))
      return { kind: 'task_log', text: 'ok', next: null };
    return {};
  };
  const sessionInfo_unstable = async ({ sessionId }: { sessionId: string }) => ({
    session: { sessionId, cwd: `/${sessionId}` },
  });
  const client = {
    connection: { agent: { request } },
    particraft: { sessionInfo_unstable },
  } as unknown as PartiCraftAcpClient;
  vi.mocked(getAcpClient).mockResolvedValue(client);
  evidence.evidenceConnection(client);
  let leave = evidence.selectEvidence('A', () => true);
  try {
    await evidence.resumeEvidence('A', '/A');
    if (view !== 'A') {
      leave();
      await vi.waitFor(() => expect(open.has('A')).toBe(false));
      if (view === 'B') {
        leave = evidence.selectEvidence('B');
        await evidence.resumeEvidence('B', '/B');
      }
    }
    resumes = 0;
    const check = vi.fn(async () => true);
    const authorizeDispatch = vi.fn(async () => true);
    await acpPromptSession('A', createUserMessage('后处理'), true, check, { authorizeDispatch });
    expect(check).toHaveBeenCalledTimes(2);
    expect(authorizeDispatch).toHaveBeenCalledOnce();
    expect(prompts).toEqual(['A']);
    expect(resumes).toBe(view === 'A' ? 0 : 1);
    expect(evidence.available('A')).toBe(view === 'A');
    if (view === 'B') {
      await vi.waitFor(() => expect(evidence.available('B')).toBe(true));
      const page = await evidence.readEvidence('B', 'log', 'task_log', 0, () => true);
      expect(page?.text).toBe('ok');
    }
  } finally {
    leave();
    evidence.evidenceConnection();
  }
});
