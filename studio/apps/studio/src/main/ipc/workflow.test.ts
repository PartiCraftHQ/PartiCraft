import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { EventEmitter } from 'node:events';
import { registerWorkflowAttachmentIpc, registerWorkflowIpc } from './workflow';
import { stagedGeometryAttachments, workflowStore } from '../workflow';

const handlers = vi.hoisted(() => new Map<string, (...args: unknown[]) => unknown>());
vi.mock('electron', () => ({
  ipcMain: { handle: (name: string, fn: (...args: unknown[]) => unknown) => handlers.set(name, fn) },
}));
vi.mock('../projects', () => ({
  projectRepository: () => ({ resolve: (directory: string) => ({ sessionId: directory.slice(-1) }) }),
}));

const sender = Object.assign(new EventEmitter(), { id: 4 });
const stage = (paths: unknown, directory?: string) =>
  handlers.get('mpm-workflow:attachments')!({ sender }, paths, directory);
const turn = (directory: string, id = 4) =>
  handlers.get('mpm-workflow:turn')!({ sender: { id } }, directory);

beforeEach(() => {
  vi.useFakeTimers();
  registerWorkflowAttachmentIpc();
  registerWorkflowIpc();
  vi.spyOn(workflowStore, 'beginTurn').mockImplementation(() => ({ allowedImports: [] }) as never);
  vi.spyOn(workflowStore, 'allowImports').mockImplementation((_dir, paths) =>
    ({ allowedImports: paths }) as never);
});
afterEach(() => {
  stagedGeometryAttachments.clear();
  vi.restoreAllMocks();
  vi.useRealTimers();
});

it('scopes interleaved grants by window and normalized workspace and consumes once', () => {
  stage({ paths: ['A.step'], directory: '/work/A/.', token: 'a' });
  stage(['B.yaml'], '/work/B');
  expect(turn('/work/A', 5)).toEqual({ allowedImports: [] });
  expect(turn('/work/B')).toEqual({ allowedImports: ['B.yaml'] });
  expect(turn('/work/A')).toEqual({ allowedImports: ['A.step'] });
  expect(turn('/work/A')).toEqual({ allowedImports: [] });
});

it('supports the old queue and binds a new home-screen grant by session', () => {
  stage(['A.step']);
  stage(['B.yaml']);
  expect(turn('/work/A')).toEqual({ allowedImports: ['A.step'] });
  expect(turn('/work/B')).toEqual({ allowedImports: ['B.yaml'] });
  stage({ paths: ['new.step'], sessionId: 'C', token: 't' });
  expect(turn('/work/A')).toEqual({ allowedImports: [] });
  expect(turn('/work/C')).toEqual({ allowedImports: ['new.step'] });
});

it('discards revoked, failed, expired and destroyed grants without revoking a replacement', () => {
  const grant = { directory: '/work/A', token: 't', paths: ['A.step'] };
  stage(grant);
  stage({ ...grant, paths: [], revoke: true });
  expect(turn('/work/A')).toEqual({ allowedImports: [] });
  stage(grant);
  stage({ ...grant, token: 'other', paths: [], revoke: true });
  vi.mocked(workflowStore.beginTurn).mockImplementationOnce(() => { throw new Error('failed'); });
  expect(() => turn('/work/A')).toThrow('failed');
  expect(workflowStore.allowImports).not.toHaveBeenCalled();
  expect(turn('/work/A')).toEqual({ allowedImports: [] });
  stage(grant);
  vi.advanceTimersByTime(60_001);
  expect(turn('/work/A')).toEqual({ allowedImports: [] });
  stage(grant);
  sender.emit('destroyed');
  expect(stagedGeometryAttachments.size).toBe(0);
  expect(() => stage(Array(31).fill('file'))).toThrow();
});
