import { ipcMain, shell } from 'electron';
import fsSync from 'node:fs';
import { ProjectStateBridge } from '../../projects/projectStateBridge';
import { setupPreview } from '../../tianix/bootstrap';
import { ownedSolverBackends, startSolverService } from '../../tianix/solverProcess';
import { takeLaunchArchive } from '../launchArchives';
import { jobHost } from '../jobs';
import { projectRepository } from '../projects';
import { disposeWorkspaceResources } from '../precisionCad';
import {
  autoSyncMountedArchive,
  createPortableProject,
  exportPortableConversation,
  flushPendingArchives,
  markArchiveDirty,
  openPortableProject,
  savePortableProject,
} from '../portableProjects';
import { draftSolvers, workflowStore } from '../workflow';
import { requireRegularRendererWindow } from '../windows';

let connection: { url: string; bridge: ProjectStateBridge } | undefined;
let retrySync: ReturnType<typeof setTimeout> | undefined;

async function solverIdle(): Promise<boolean> {
  const monitor = jobHost.monitor;
  const state = ownedSolverBackends().length ? await monitor.refresh() : monitor.state;
  if (!state.active_count && (state.connected || !ownedSolverBackends().length)) return true;
  // Coalesce turns while the solver is still writing. A disconnected service
  // with an owned process cannot be assumed idle.
  retrySync ??= setTimeout(() => {
    retrySync = undefined;
    void flushPendingArchives(solverIdle).catch(console.error);
  }, 5000);
  return false;
}

function projectStateBridge() {
  const url = process.env.SOLVER_API_URL ?? 'http://127.0.0.1:8787';
  if (connection?.url !== url) {
    connection = {
      url,
      bridge: new ProjectStateBridge(url, process.env.SOLVER_API_KEY ?? 'dev-local-solver-key'),
    };
  }
  return connection.bridge;
}

export function registerProjectIpc() {
  ipcMain.handle('particraft-project:export-conversation', (event, dir, id, title, results) =>
    exportPortableConversation(requireRegularRendererWindow(event), dir, id, title, results !== false)
  );
  ipcMain.handle('particraft-project:open', (event, temporary, fromLaunch) => {
    const owner = requireRegularRendererWindow(event);
    if (fromLaunch !== true) return openPortableProject(owner, temporary === true);
    const archive = takeLaunchArchive();
    return archive ? openPortableProject(owner, false, archive) : null;
  });
  ipcMain.handle('particraft-project:create', (event, name: unknown, target?: unknown) => {
    if (typeof name !== 'string') throw new Error('项目名称无效。');
    if (target !== undefined && typeof target !== 'string') throw new Error('工程路径无效。');
    return createPortableProject(requireRegularRendererWindow(event), name, target);
  });
  ipcMain.handle('particraft-project:auto-sync', (event, directory: string) => {
    requireRegularRendererWindow(event);
    return autoSyncMountedArchive(directory, solverIdle);
  });
  ipcMain.handle('particraft-project:save', (event, root: string, copy: unknown, results: unknown) =>
    savePortableProject(requireRegularRendererWindow(event), root, copy === true, results !== false)
  );
  ipcMain.handle('mpm-projects:list', () => projectRepository().list());
  ipcMain.handle('mpm-projects:open', (_event, rootPath: string, name?: string) =>
    projectRepository().open(rootPath, name)
  );
  ipcMain.handle(
    'mpm-projects:prepare',
    (event, rootPath: string, options?: { temporary?: boolean }) => {
      const workspace = projectRepository().prepare(rootPath, options);
      markArchiveDirty(workspace.project);
      const solver = draftSolvers.get(event.sender.id);
      if (solver) workflowStore.setSolver(workspace.path, solver);
      draftSolvers.delete(event.sender.id);
      return workspace;
    }
  );
  ipcMain.handle('mpm-projects:bind', (_event, directory: string, sessionId: string) =>
    projectRepository().bind(directory, sessionId)
  );
  ipcMain.handle('mpm-projects:resolve', (_event, directory: string) =>
    projectRepository().resolve(directory)
  );
  ipcMain.handle(
    'mpm-projects:reveal-file',
    async (_event, directory: string, sessionId: string, filePath: string) => {
      const target = projectRepository().resolveArtifact(directory, sessionId, filePath);
      if (fsSync.statSync(target).isDirectory()) {
        const error = await shell.openPath(target);
        if (error) throw new Error('无法打开文件夹');
      } else shell.showItemInFolder(target);
    }
  );
  ipcMain.handle('mpm-projects:reveal', async (_event, rootPath: string) => {
    const root = fsSync.realpathSync(rootPath);
    if (
      !projectRepository()
        .list()
        .projects.some((item) => item.rootPath.toLowerCase() === root.toLowerCase())
    )
      throw new Error('项目不存在');
    const error = await shell.openPath(root);
    if (error) throw new Error('无法打开项目文件夹');
  });
  ipcMain.handle('mpm-projects:reveal-conversation', async (_event, directory: string) => {
    const workspace = projectRepository().resolve(directory);
    if (!workspace) throw new Error('对话文件夹不存在');
    const error = await shell.openPath(workspace.path);
    if (error) throw new Error('无法打开对话文件夹');
  });
  ipcMain.handle('mpm-projects:rename', (_event, rootPath: string, name: string) => {
    const project = projectRepository().rename(rootPath, name);
    markArchiveDirty(project);
    return project;
  });
  ipcMain.handle('mpm-projects:remove', async (_event, rootPath: string, deleteFiles = false) => {
    disposeWorkspaceResources(rootPath);
    projectRepository().remove(rootPath, Boolean(deleteFiles));
  });
  ipcMain.handle('mpm-projects:export', (_event, rootPath: string, destination: string) =>
    projectRepository().export(rootPath, destination)
  );
  ipcMain.handle(
    'mpm-projects:state',
    async (_event, directory: string, knownRevision?: string) => {
      if (setupPreview || process.env.SOLVER_API_URL?.endsWith(':0')) {
        await startSolverService();
      } else if (!process.env.VITEST) {
        void startSolverService().catch(() => {});
      }
      return projectStateBridge().read(projectRepository(), directory, knownRevision);
    }
  );
}
