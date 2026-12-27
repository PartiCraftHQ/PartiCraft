import { it, expect, vi } from 'vitest';
import { mkdtemp, mkdir, writeFile, rm } from 'node:fs/promises';
import { existsSync } from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { acpPromptSession } from '../acp/prompt';
import { createUserMessage } from '../types/message';
import { PythonContinuations } from './pythonContinuations';
const submit = vi.hoisted(() => vi.fn());
vi.mock('../acp/acpConnection', () => ({
  getAcpClient: async () => ({
    particraft: { sessionInfo_unstable: async () => ({ session: {} }) },
    connection: { agent: { request: submit } },
  }),
}));
vi.mock('../acp/studioContext', () => ({ applyStudioContext: async () => {} }));
vi.mock('../acp/sessions', () => ({ ensureAcpSessionActivated: async () => {} }));
vi.mock('../acp/providers', () => ({ assertProviderUsable: async () => {} }));
vi.mock('../utils/uiPreferences', () => ({ getGlobalCustomInstructions: () => '' }));
vi.mock('electron', () => ({ app: { isPackaged: false, getAppPath: () => process.cwd() } }));
vi.mock('../tianix/bootstrap', () => ({
  pythonPath: process.env.STUDIO_PYTHON || '../../.local/runtime/python/python.exe',
}));
it.skipIf(!process.env.STUDIO_PYTHON && !existsSync('../../.local/runtime/python/python.exe'))(
  'arbitrates two windows through real Python and fails closed across restart',
  async () => {
    const root = await mkdtemp(path.join(os.tmpdir(), 'J1-'));
    const task = 'python-' + 'a'.repeat(32);
    const dir = path.join(root, '.particraft', 'python', 'tasks', task);
    const put = (name: string, obj: unknown) =>
      writeFile(path.join(dir, name), JSON.stringify(obj));
    try {
      await mkdir(dir, { recursive: true });
      await writeFile(path.join(root, 'conversation.json'), JSON.stringify({ sessionId: 'one' }));
      const intent = {
        op_id: task,
        kind: 'project_python',
        session_id: 'one',
        intent_revision: 1,
        state: 'waiting',
        instruction: 'inspect',
      };
      await put('follow_up.json', intent);
      const receipt = {
        task_id: task,
        _session_id: 'one',
        seq: 2,
        status: 'completed',
        log_path: path.join(dir, 'stdout.log'),
      };
      await put('task.json', { ...receipt, status: 'running' });
      const lease = (id: number) => ({ root, sessionId: id === 3 ? 'other' : 'one', pid: id });
      const service = new PythonContinuations(lease);
      expect(await service.request(1, { action: 'scan' })).toBeUndefined();
      await put('task.json', receipt);
      const event = (await service.request(1, { action: 'scan' }))!;
      expect(event.seq).toBe(2);
      expect(await service.request(3, { action: 'claim', event })).toBeUndefined();
      expect(
        await service.request(1, { action: 'claim', event: { ...event, revision: 2 } })
      ).toBeUndefined();
      const results = await Promise.all(
        [1, 2].map((id) => service.request(id, { action: 'claim', event }))
      );
      expect(results.filter(Boolean)).toHaveLength(1);
      const winner = results[0] ? 1 : 2;
      expect(await service.request(winner, { action: 'check', event })).toBeTruthy();
      expect(
        await new PythonContinuations(lease).request(winner, { action: 'claim', event })
      ).toBeUndefined();
      await service.request(winner, { action: 'cancel', session: 'one' });
      expect(await service.request(winner, { action: 'check', event })).toBeUndefined();
      expect(await service.request(winner, { action: 'dispatch', event })).toBeUndefined();
      const reserve = async (revision: number) => {
        await put('follow_up.json', { ...intent, intent_revision: revision });
        const next = { ...event, revision };
        expect(await service.request(1, { action: 'claim', event: next })).toBeTruthy();
        return next;
      };
      const next = await reserve(2);
      expect(await service.request(1, { action: 'dispatch', event })).toBeUndefined();
      const dispatch = { action: 'dispatch', event: next } as const;
      expect(await new PythonContinuations(lease).request(1, dispatch)).toBeUndefined();
      expect(await service.request(2, dispatch)).toBeUndefined();
      for (let i = 0; i < 2; i++)
        expect(await service.request(1, { action: 'check', event: next })).toBeTruthy();
      const grants = await Promise.all([service.request(1, dispatch), service.request(1, dispatch)]);
      expect(grants.filter(Boolean)).toHaveLength(1);
      await expect(service.request(1, { action: 'cancel', session: 'one' })).rejects.toThrow();
      expect(await service.request(1, dispatch)).toBeUndefined();
      const race = await reserve(3);
      const [revoked, granted] = await Promise.all([
        service.request(2, { action: 'cancel', session: 'one' }).then(() => true, () => false),
        service.request(1, { action: 'dispatch', event: race }),
      ]);
      expect(revoked).toBe(!granted);
      for (const revision of [5, 6]) {
        const reserved = await reserve(revision);
        const check = vi.fn(async () => !!await service.request(1, { action: 'check', event: reserved }));
        const authorizeDispatch = vi.fn(async () =>
          !!await service.request(1, { action: 'dispatch', event: reserved }));
        submit.mockReset();
        if (revision === 6) submit.mockRejectedValueOnce(new Error('offline'));
        else submit.mockResolvedValueOnce({ stopReason: 'end_turn' });
        const pending = acpPromptSession('one', createUserMessage('inspect'), true, check, { authorizeDispatch });
        if (revision === 6) await expect(pending).rejects.toThrow('offline');
        else await expect(pending).resolves.toMatchObject({ stopReason: 'end_turn' });
        expect(check).toHaveBeenCalledTimes(2);
        expect(authorizeDispatch).toHaveBeenCalledTimes(1);
        expect(submit).toHaveBeenCalledTimes(1);
        expect(await new PythonContinuations(lease).request(1, { action: 'scan' })).toBeUndefined();
        expect(await service.request(1, { action: 'dispatch', event: reserved })).toBeUndefined();
      }
      let token = 'first';
      const rotating = new PythonContinuations(id => ({ ...lease(id), token }));
      await put('follow_up.json', { ...intent, intent_revision: 4 });
      const fourth = { ...event, revision: 4 };
      expect(await rotating.request(1, { action: 'claim', event: fourth })).toBeTruthy();
      token = 'replacement';
      expect(await rotating.request(1, { action: 'dispatch', event: fourth })).toBeUndefined();
      // Interrupted permit is surfaced for manual UI banner via scan_interrupted (never auto-scan), and cleared on dismiss.
      const interrupted = await rotating.request(1, { action: 'scan_interrupted' });
      expect(interrupted).toMatchObject({ task, revision: 4, seq: 2, status: 'completed', interrupted: true });
      expect(await rotating.request(1, { action: 'scan' })).toBeUndefined();
      await rotating.request(1, { action: 'dismiss', event: fourth });
      expect(await rotating.request(1, { action: 'scan_interrupted' })).toBeUndefined();
      await expect(rotating.request(3, { action: 'cancel', session: 'one' })).rejects.toThrow();
    } finally {
      await rm(root, { recursive: true, force: true });
    }
  }, 20000
);
