// Domain modules are inert until registered below; identity must be applied
// before userData paths and environment-backed configuration are initialized.
import './main/identity';
import 'dotenv/config';
import { app } from 'electron';
import started from 'electron-squirrel-startup';
import { scheduleApplicationStartup } from './main/application';
import { registerCertificateHandlers } from './main/certificateTrust';
import { initializeGeometry } from './main/geometry';
import { registerComputeIpc } from './main/ipc/compute';
import { registerDirectoryIpc, registerFileIpc, registerResourceIpc } from './main/ipc/files';
import { registerProjectIpc } from './main/ipc/projects';
import { registerRendererReadyIpc, registerSessionIpc } from './main/ipc/renderer';
import { registerDesktopSettingsIpc, registerSettingsIpc } from './main/ipc/settings';
import { registerWorkflowAttachmentIpc, registerWorkflowIpc } from './main/ipc/workflow';
import { initializeJobs } from './main/jobs';
import { registerErrorHandlers, registerLifecycle } from './main/lifecycle';
import { registerProtocolHandlers } from './main/protocol';
import { applyStartupGpuSwitches } from './main/gpuConfig';
import {
  cleanupOrphanedProcessesForSquirrel,
  isSquirrelCleanupArg,
  recoverStaleStartupState,
} from './main/startupRecovery';
import { ensureLoopbackNoProxy } from './proxy';
import { dataRoot, pythonPath, runtimeRoot } from './tianix/bootstrap';
import { registerMediaProtocolScheme } from './chatImagesMain';
import './utils/gitBranchIpc';
import './utils/recipeHash';

export function bootstrapMainProcess(): void {
  ensureLoopbackNoProxy(process.env);
  if (started) {
    if (isSquirrelCleanupArg(process.argv)) {
      cleanupOrphanedProcessesForSquirrel();
    }
    app.quit();
    return;
  }

  registerMediaProtocolScheme();
  registerResourceIpc();
  app.commandLine.appendSwitch('proxy-bypass-list', '<local>;127.0.0.1;localhost;[::1]');
  applyStartupGpuSwitches();
  registerCertificateHandlers();
  if (!registerProtocolHandlers()) {
    return;
  }

  recoverStaleStartupState({
    dataRoot,
    userDataDir: app.getPath('userData'),
    particraftPathRoot: process.env.PARTICRAFT_PATH_ROOT,
    currentExePath: process.execPath,
    currentRuntimeRoot: runtimeRoot,
    currentPythonPath: pythonPath,
    currentAppVersion: app.getVersion(),
  });

  registerErrorHandlers();
  registerRendererReadyIpc();
  initializeJobs();
  registerComputeIpc();
  registerWorkflowAttachmentIpc();
  initializeGeometry();
  registerWorkflowIpc();
  registerProjectIpc();
  registerDirectoryIpc();
  registerSettingsIpc();
  registerSessionIpc();
  registerDesktopSettingsIpc();
  registerFileIpc();
  scheduleApplicationStartup();
  registerLifecycle();
}

bootstrapMainProcess();
