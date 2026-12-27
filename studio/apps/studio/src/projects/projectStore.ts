import { getInitialWorkingDir } from '../utils/workingDir';
import type { ConversationWorkspace, ProjectRecord, ProjectRegistry } from './types';
export type { ProjectRecord, ConversationWorkspace } from './types';

let registry: ProjectRegistry = { projects: [] };

export async function refreshProjectRegistry(): Promise<ProjectRegistry> {
  if (window.electron?.projects) registry = await window.electron.projects.list();
  return registry;
}

export function listProjects(): ProjectRecord[] {
  return registry.projects.filter((project) => !project.temporary);
}
export function listTemporaryProjects(): ProjectRecord[] {
  return registry.projects.filter((project) => project.temporary);
}

export function readActiveProject(): ProjectRecord | null {
  return registry.projects.find((item) => item.id === registry.activeProjectId) ?? null;
}

export async function ensureProject(rootPath: string, name?: string): Promise<ProjectRecord> {
  const project = await window.electron.projects.open(rootPath || getInitialWorkingDir(), name);
  await refreshProjectRegistry();
  return project;
}

export async function openProjectFolder(): Promise<import('./types').OpenedProject | null> {
  if (window.electron.projects.openArchive) {
    const project = await window.electron.projects.openArchive();
    if (project) await refreshProjectRegistry();
    return project;
  }
  const result = await window.electron.directoryChooser();
  return result.canceled || !result.filePaths.length ? null : ensureProject(result.filePaths[0]);
}

export async function saveProjectArchive(rootPath: string, copy = false, includeResults = true): Promise<string | null> {
  const save = window.electron.projects.saveArchive;
  if (!save) throw new Error('此运行版本缺少原生工程保存入口。');
  const archive = await save(rootPath, copy, includeResults);
  if (archive && !copy) await refreshProjectRegistry();
  return archive;
}

export async function createConversationWorkspace(
  rootPath: string,
  options?: { temporary?: boolean }
): Promise<ConversationWorkspace> {
  const workspace = await window.electron.projects.prepare(rootPath, options);
  await refreshProjectRegistry();
  return workspace;
}

export async function writeConversationManifest(
  workspace: ConversationWorkspace,
  sessionId: string
): Promise<void> {
  await window.electron.projects.bind(workspace.path, sessionId);
}
