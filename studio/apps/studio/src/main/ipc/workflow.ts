import { ipcMain, type WebContents } from 'electron';
import path from 'node:path';
import { projectRepository } from '../projects';
import type { AutomationMode, GeometryReference } from '../../workflow/types';
import { type AttachmentStage, stagedGeometryAttachments, workflowStore } from '../workflow';

const watched = new WeakSet<WebContents>();

function directoryKey(directory: string) {
  const resolved = path.resolve(directory);
  return process.platform === 'win32' ? resolved.toLowerCase() : resolved;
}

function removeStage(sender: number, key: string, grant: AttachmentStage) {
  const scopes = stagedGeometryAttachments.get(sender);
  const queue = scopes?.get(key);
  if (!scopes || !queue) return;
  const index = queue.indexOf(grant);
  if (index < 0) return;
  queue.splice(index, 1);
  if (!queue.length) scopes.delete(key);
  if (!scopes.size) stagedGeometryAttachments.delete(sender);
}

export function registerWorkflowAttachmentIpc() {
  ipcMain.handle('mpm-workflow:attachments', ({ sender }, input: string[] | AttachmentStage, directory?: string) => {
    const legacy = Array.isArray(input);
    const grant = legacy ? { paths: input, directory, token: '' } : input;
    if (!grant || !Array.isArray(grant.paths) || grant.paths.length > 30 ||
        grant.paths.some(item => typeof item !== 'string' || !item.trim()) ||
        (grant.directory !== undefined && (typeof grant.directory !== 'string' || !grant.directory.trim())) ||
        (!legacy && (typeof grant.token !== 'string' || !grant.token ||
          (!grant.directory && (typeof grant.sessionId !== 'string' || !grant.sessionId))))) {
      throw new Error('几何附件列表无效');
    }
    const key = grant.directory ? directoryKey(grant.directory)
      : grant.sessionId ? `session:${grant.sessionId}` : '';
    const id = sender.id;
    const scopes = stagedGeometryAttachments.get(id) ?? new Map<string, AttachmentStage[]>();
    const queue = scopes.get(key) ?? [];
    if (grant.revoke || !grant.paths.length) {
      for (const pending of [...queue]) {
        if (!grant.revoke || pending.token === grant.token) removeStage(id, key, pending);
      }
      return;
    }
    if (!watched.has(sender)) {
      watched.add(sender);
      sender.once?.('destroyed', () => stagedGeometryAttachments.delete(id));
    }
    // Only the legacy API lacks a scope. Preserve its invocation order.
    scopes.set(key, key ? [grant] : [...queue, grant]);
    stagedGeometryAttachments.set(id, scopes);
    setTimeout(() => removeStage(id, key, grant), 60_000).unref?.();
  });
}

export function registerWorkflowIpc() {
  ipcMain.handle('mpm-workflow:invalidate-intent', (_e, directory: string) =>
    workflowStore.invalidateIntent(directory)
  );
  ipcMain.handle('mpm-workflow:read', (_e, directory: string) => workflowStore.read(directory));
  ipcMain.handle('mpm-workflow:extension', () => ({
    command: process.env.MPM_PYTHON!,
    args: ['-I', '-m', 'tianix_solver_mcp.studio_mcp'],
  }));
  ipcMain.handle('mpm-workflow:mode', (_e, directory: string, mode: AutomationMode) =>
    workflowStore.setMode(directory, mode)
  );
  ipcMain.handle(
    'mpm-workflow:answer',
    (
      _e,
      directory: string,
      id: string,
      option: number | null,
      custom: string,
      parameterOnly?: boolean
    ) => workflowStore.answer(directory, id, option, custom, parameterOnly)
  );
  ipcMain.handle('mpm-workflow:turn', (event, directory: string) => {
    const id = event.sender.id;
    const scopes = stagedGeometryAttachments.get(id);
    let key = directoryKey(directory);
    if (scopes && !scopes.has(key)) {
      const sessionId = projectRepository().resolve(directory)?.sessionId;
      key = sessionId && scopes.has(`session:${sessionId}`) ? `session:${sessionId}` : '';
    }
    const grant = scopes?.get(key)?.[0];
    if (grant) removeStage(id, key, grant);
    const state = workflowStore.beginTurn(directory);
    return grant ? workflowStore.allowImports(directory, grant.paths) : state;
  });
  ipcMain.handle(
    'mpm-workflow:reference',
    (_e, directory: string, reference: Omit<GeometryReference, 'id'>) =>
      workflowStore.reference(directory, reference)
  );
  ipcMain.handle('mpm-workflow:remove-reference', (_e, directory: string, id: string) =>
    workflowStore.removeReference(directory, id)
  );
  ipcMain.handle('mpm-workflow:displayed', (_e, directory: string, revision: number) =>
    workflowStore.displayed(directory, revision)
  );
  ipcMain.handle(
    'mpm-workflow:result-displayed',
    (_e, directory: string, revision: number, error?: string) =>
      workflowStore.resultDisplayed(directory, revision, error)
  );
  ipcMain.handle(
    'mpm-workflow:result-exported',
    (_e, directory: string, revision: number, outputPath?: string, error?: string) =>
      workflowStore.resultExported(directory, revision, outputPath, error)
  );
}
