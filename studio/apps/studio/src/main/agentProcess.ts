import { execFile } from 'child_process';
import path from 'node:path';
import { startAgentServe as startNativeAgentServe } from '../agentServe';
import { AgentServeLeaseRegistry } from '../agentServeLeaseRegistry';
import { pythonPath, runtimeRoot } from '../tianix/bootstrap';
import { startSolverService } from '../tianix/solverProcess';
import log from '../utils/logger';
import { configureStudioExtensions, startWorkflowBridge } from '../workflow/workflowBridge';
import { checkEnvironment, getCudaSetup, pauseCudaSetup, startCudaSetup } from './environmentCheck';
import {
  broadcastViewSettingsUpdate,
  configureGpuRendering,
  getGpuRenderState,
} from './gpuConfig';
import { captureSimulationView } from './geometry';
import { quitCoordinator } from './lifecycle';
import { projectRepository } from './projects';
import { getConfiguredPartiCraftLocale } from './settings';
import { fetchWebPage, performWebSearch } from './webResearch';
import { workflowStore } from './workflow';

export const agentServeLeases = new AgentServeLeaseRegistry(log);

let workflowBridge: ReturnType<typeof startWorkflowBridge> | undefined;
let profilePrepared: Promise<void> | undefined;

export async function ensureWorkflowBridge() {
  workflowBridge ??= startWorkflowBridge(workflowStore, projectRepository, captureSimulationView, {
    checkEnvironment,
    getCudaSetup,
    startCudaSetup,
    pauseCudaSetup,
    configureGpuRendering,
    getGpuRenderState,
    broadcastViewSettingsUpdate,
    webSearch: performWebSearch,
    webFetch: fetchWebPage,
    requestRestart: () => {
      void quitCoordinator.request('restart');
    },
  });
  const bridge = await workflowBridge;
  Object.assign(process.env, bridge.env);
  return bridge;
}

export async function startAgentServe(options: Parameters<typeof startNativeAgentServe>[0]) {
  const pathRoot = process.env.PARTICRAFT_PATH_ROOT;
      if (pathRoot) {
    await ensureWorkflowBridge();
    await startSolverService();
    configureStudioExtensions(pathRoot);
    profilePrepared ??= new Promise<void>((resolve, reject) => {
      execFile(
        pythonPath,
        ['-I', path.join(runtimeRoot, 'studio/profile.py'), pathRoot],
        { windowsHide: true, timeout: 15000 },
        (error) => (error ? reject(error) : resolve())
      );
    });
    await profilePrepared;
  }
  return startNativeAgentServe({
    ...options,
    env: { ...options.env, PARTICRAFT_LOCALE: getConfiguredPartiCraftLocale() },
  });
}
