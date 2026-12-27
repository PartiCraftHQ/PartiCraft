import fs from 'node:fs';
import path from 'node:path';
import { app, BrowserWindow, dialog, globalShortcut, powerSaveBlocker } from 'electron';
import { createQuitCoordinator, quitFailureDetail } from '../quitCoordinator';
import { dataRoot, runtimeRoot, setupDataRoot, setupPreview } from '../tianix/bootstrap';
import { stopSolverService } from '../tianix/solverProcess';
import { clearRuntimeState } from './startupRecovery';
import { formatErrorForLogging } from '../utils/conversionUtils';
import log from '../utils/logger';
import { agentServeLeases } from './agentProcess';
import { stopCudaSetup } from './environmentCheck';
import { nativeGeometryHost } from './geometry';
import { installGpuCrashWatchdog, markGpuBootHealthy } from './gpuConfig';
import { jobHost } from './jobs';
import { flushPendingArchives } from './portableProjects';
import { windowPowerSaveBlockers } from './windows';

// Global error handler
const handleFatalError = (error: Error) => {
  const windows = BrowserWindow.getAllWindows();
  windows.forEach((win) => {
    win.webContents.send('fatal-error', error.message || 'An unexpected error occurred');
  });
};

export function registerErrorHandlers() {
  process.on('uncaughtException', (error) => {
    console.error('Uncaught Exception:', formatErrorForLogging(error));
    handleFatalError(error);
  });

  process.on('unhandledRejection', (error) => {
    console.error('Unhandled Rejection:', formatErrorForLogging(error));
    handleFatalError(error instanceof Error ? error : new Error(String(error)));
  });
}

export let quitCoordinator: ReturnType<typeof createQuitCoordinator>;
let nextNativeQuitChoice: 'save' | 'discard' | undefined;

export function registerLifecycle() {
  installGpuCrashWatchdog();
  quitCoordinator = createQuitCoordinator({
    chooseNative: async () => {
      if (nextNativeQuitChoice) {
        const choice = nextNativeQuitChoice;
        nextNativeQuitChoice = undefined;
        return choice;
      }
      // Closing uses the normal awaited save/ack path without another model
      // decision. Recovery choices are offered only if that save cannot finish.
      return 'save';
    },
    allowQuit: (intent) => jobHost.allowQuit(intent === 'update'),
    stopNative: async (save) => {
      await nativeGeometryHost.prepareQuit({ save });
      if (save) await flushPendingArchives();
    },
    stopAgents: () => agentServeLeases.cleanupAll(),
    stopServices: async () => {
      await Promise.all([stopSolverService(), stopCudaSetup()]);
    },
    aborted: () => jobHost.resumeAfterAbortedQuit(),
    failed: async (error, intent) => {
      log.error('退出清理尚未确认，保留软件窗口供重试。', error);
      const choice = await dialog.showMessageBox({
        type: 'warning',
        title: 'PartiCraft',
        message: '退出尚未完成',
        detail: quitFailureDetail(error),
        buttons: ['继续等待保存并退出', '不保存并退出', '返回软件'],
        defaultId: 2,
        cancelId: 2,
      });
      if (choice.response === 0 || choice.response === 1) {
        nextNativeQuitChoice = choice.response === 0 ? 'save' : 'discard';
        globalThis.setImmediate(() => {
          void quitCoordinator.request(intent);
        });
      }
    },
    finish: (intent) => {
      if (intent === 'restart') app.relaunch();
      app.quit();
    },
  });
  app.on('before-quit', (event) => {
    if (quitCoordinator.isApproved()) return;
    event.preventDefault();
    void quitCoordinator.request();
  });

  app.on('will-quit', async () => {
    markGpuBootHealthy();
    clearRuntimeState(dataRoot, process.pid, runtimeRoot);
    const agentServeLeaseCount = agentServeLeases.activeLeaseCount();
    if (agentServeLeaseCount > 0) {
      log.info(`App quitting, cleaning up ${agentServeLeaseCount} backend lease(s)`);
      await agentServeLeases.cleanupAll();
    }

    for (const [windowId, blockerId] of windowPowerSaveBlockers.entries()) {
      try {
        powerSaveBlocker.stop(blockerId);
        console.log(
          `[Main] Stopped power save blocker ${blockerId} for window ${windowId} during app quit`
        );
      } catch (error) {
        console.error(
          `[Main] Failed to stop power save blocker ${blockerId} for window ${windowId}:`,
          error
        );
      }
    }
    windowPowerSaveBlockers.clear();

    globalShortcut.unregisterAll();

    if (
      setupPreview &&
      setupDataRoot &&
      path.basename(setupDataRoot).startsWith('PartiCraft-Setup-')
    ) {
      try {
        fs.rmSync(setupDataRoot, { recursive: true, force: true, maxRetries: 2, retryDelay: 50 });
      } catch {
        // Best-effort cleanup of preview temp profile; ignore remaining OS file locks.
      }
    }
  });

  // The development supervisor requests a normal quit so ACP children and locks
  // are released before a main/preload source update restarts the native window.
  if (!app.isPackaged && process.send) {
    process.on('message', (message: unknown) => {
      if ((message as { type?: string })?.type === 'mpm-dev-quit') {
        jobHost.forceStop();
        app.quit();
      }
    });
  }

  app.on('window-all-closed', () => {
    app.quit();
  });
}
