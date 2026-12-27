import { ipcMain } from 'electron';
import * as compute from '../../compute/client';
import {
  buildComputeRouteWithParams,
  isAllowedComputeResultRoute,
} from '../../compute/types';
import { startSolverService } from '../../tianix/solverProcess';
import { projectRepository } from '../projects';
import { draftSolvers, workflowStore } from '../workflow';
import { checkEnvironment, getCudaSetup, pauseCudaSetup, startCudaSetup } from '../environmentCheck';
import { configureGpuRendering, getGpuRenderState } from '../gpuConfig';
import { quitCoordinator } from '../lifecycle';
import { requireRegularRendererWindow } from '../windows';

const inFlightComputeRequests = new Map<string, AbortController>();

export function registerComputeIpc() {
  ipcMain.handle('compute:check-environment', (event) => {
    requireRegularRendererWindow(event);
    return checkEnvironment();
  });
  ipcMain.handle('compute:get-gpu-render-state', (event) => {
    requireRegularRendererWindow(event);
    return getGpuRenderState();
  });
  ipcMain.handle(
    'compute:configure-gpu-rendering',
    (event, patch: Partial<import('../../compute/types').GpuRenderPreferences>) => {
      requireRegularRendererWindow(event);
      return configureGpuRendering(patch);
    }
  );
  ipcMain.handle('compute:relaunch-app', (event) => {
    requireRegularRendererWindow(event);
    globalThis.setImmediate(() => {
      void quitCoordinator.request('restart');
    });
  });
  ipcMain.handle('compute:get-cuda-setup', (event) => {
    requireRegularRendererWindow(event);
    return getCudaSetup();
  });
  ipcMain.handle('compute:start-cuda-setup', (event) => {
    requireRegularRendererWindow(event);
    return startCudaSetup();
  });
  ipcMain.handle('compute:pause-cuda-setup', (event) => {
    requireRegularRendererWindow(event);
    return pauseCudaSetup();
  });
  ipcMain.handle('compute:installations', async () => {
    await startSolverService();
    return compute.installations();
  });
  ipcMain.handle('compute:discover', async (_event, paths: string[] = []) => {
    await startSolverService();
    return compute.discover(paths);
  });
  ipcMain.handle(
    'compute:configure-launch',
    async (
      _event,
      id: string,
      configuration: import('../../compute/types').SolverLaunchConfiguration
    ) => {
      await startSolverService();
      return compute.configureLaunch(id, configuration);
    }
  );
  ipcMain.handle('compute:discovery', async () => {
    await startSolverService();
    return compute.discovery();
  });
  ipcMain.handle('compute:cancel-discovery', async () => {
    await startSolverService();
    return compute.computeRequest('/discovery/cancel', {});
  });
  ipcMain.handle('compute:select', async (event, directory: string | null, id: string) => {
    await startSolverService();
    const solver = (await compute.installations()).find(
      (s) =>
        s.id === id && (s.status === 'ready' || (s.adapter === 'mpm' && s.status === 'configured'))
    );
    if (!solver) throw new Error('请选择已经验证可用的求解器');
    const workspace = directory ? projectRepository().resolve(directory) : null;
    if (workspace) workflowStore.setSolver(workspace.path, solver);
    else draftSolvers.set(event.sender.id, solver);
  });
  ipcMain.handle('compute:state', async (_event, directory: string, knownRevision?: string) => {
    await startSolverService();
    const workspace = projectRepository().resolve(directory);
    if (!workspace) return {};
    return compute.computeRequest(
      '/state' + (knownRevision ? '?known_revision=' + encodeURIComponent(knownRevision) : ''),
      undefined,
      await compute.workspaceId(workspace.path)
    );
  });
  ipcMain.on?.('compute:abort', (_event, requestId: unknown) => {
    if (typeof requestId === 'string') {
      inFlightComputeRequests.get(requestId)?.abort();
      inFlightComputeRequests.delete(requestId);
    }
  });
  ipcMain.handle(
    'compute:request',
    async (
      _event,
      directory: string,
      route: string,
      ipcOptions?: {
        requestId?: string;
        phase?: string;
        field?: string;
        phase_fields?: Record<string, string>;
        prefetch?: boolean;
      }
    ) => {
      const reqId = typeof ipcOptions?.requestId === 'string' ? ipcOptions.requestId : undefined;
      const controller = reqId ? new AbortController() : undefined;
      if (reqId && controller) {
        inFlightComputeRequests.set(reqId, controller);
      }
      try {
        await startSolverService();
        controller?.signal.throwIfAborted();
        const workspace = projectRepository().resolve(directory);
        const effectiveRoute = buildComputeRouteWithParams(route, ipcOptions);
        if (!workspace || !isAllowedComputeResultRoute(effectiveRoute)) {
          throw new Error('结果请求无效');
        }
        return await compute.computeRequest(
          effectiveRoute,
          undefined,
          await compute.workspaceId(workspace.path),
          controller?.signal
        );
      } finally {
        if (reqId) {
          inFlightComputeRequests.delete(reqId);
        }
      }
    }
  );
}
