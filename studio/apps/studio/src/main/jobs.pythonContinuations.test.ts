import { EventEmitter } from 'node:events';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { IpcMainInvokeEvent, BrowserWindow } from 'electron';
import { isAuthorizedFileAccessRequest } from '../desktopFileAccess';
import type { PythonCommand, PythonEvent } from '../jobs/types';
import { ProjectRepository } from '../projects/projectRepository';

const STUDIO_DIR = path.resolve(__dirname, '../..');
const DEFAULT_RUNTIME_PYTHON = path.resolve(STUDIO_DIR, '../../.local/runtime/python/python.exe');
const RESOLVED_PYTHON = process.env.STUDIO_PYTHON || DEFAULT_RUNTIME_PYTHON;

type RegisteredWindowMock = EventEmitter & {
  id: number;
  destroyed: boolean;
  isDestroyed: () => boolean;
  webContents: EventEmitter & {
    id: number;
    destroyed: boolean;
    isDestroyed: () => boolean;
    mainFrame: {
      url: string;
      routingId: number;
      processId: number;
      destroyed?: boolean;
      isDestroyed: () => boolean;
      send: ReturnType<typeof vi.fn>;
    };
    send: ReturnType<typeof vi.fn>;
  };
};

const harness = vi.hoisted(() => ({
  ipcHandlers: new Map<string, (event: IpcMainInvokeEvent, ...args: unknown[]) => unknown>(),
  windows: new Map<number, RegisteredWindowMock>(),
  dataRootDir: '',
  registryPath: '',
  pythonExe: '',
  appUrl: 'http://localhost:5173/index.html',
  startSolverService: vi.fn(async () => {}),
  ownedSolverBackends: vi.fn(() => [] as const),
}));

vi.mock('electron', () => ({
  app: {
    isPackaged: false,
    getAppPath: () => process.cwd(),
    getPath: (name: string) => path.join(harness.dataRootDir || os.tmpdir(), name),
    whenReady: () => new Promise<void>(() => {}),
    quit: vi.fn(),
  },
  BrowserWindow: {
    fromWebContents: (sender: { id?: number }) => {
      for (const win of harness.windows.values()) {
        if (win.webContents === sender) return win;
      }
      return null;
    },
  },
  dialog: {
    showMessageBox: vi.fn(),
  },
  ipcMain: {
    handle: vi.fn(
      (channel: string, listener: (event: IpcMainInvokeEvent, ...args: unknown[]) => unknown) => {
        harness.ipcHandlers.set(channel, listener);
      }
    ),
  },
  shell: {
    openPath: vi.fn(async () => ''),
    showItemInFolder: vi.fn(),
  },
}));

vi.mock('../tianix/bootstrap', () => ({
  get dataRoot() {
    return harness.dataRootDir;
  },
  get pythonPath() {
    return harness.pythonExe;
  },
  get runtimeRoot() {
    return path.resolve(harness.pythonExe, '../..');
  },
}));

vi.mock('../tianix/solverProcess', () => ({
  ownedSolverBackends: harness.ownedSolverBackends,
  startSolverService: harness.startSolverService,
}));

vi.mock('../utils/logger', () => ({
  default: {
    info: vi.fn(),
    warn: vi.fn(),
    error: vi.fn(),
  },
}));

vi.mock('./agentProcess', async () => {
  const { AgentServeLeaseRegistry } = await vi.importActual<
    typeof import('../agentServeLeaseRegistry')
  >('../agentServeLeaseRegistry');
  return {
    agentServeLeases: new AgentServeLeaseRegistry({
      info: vi.fn(),
      error: vi.fn(),
    }),
  };
});

vi.mock('./configuration', () => ({
  getAppUrl: () => new URL(harness.appUrl),
}));

vi.mock('./projects', () => ({
  projectRepository: () => new ProjectRepository(harness.registryPath),
}));

vi.mock('./windows', () => ({
  createChat: vi.fn(async () => undefined),
  getRegularWindows: () =>
    [...harness.windows.values()].filter((w) => !w.isDestroyed()) as unknown as BrowserWindow[],
  requireRegularRendererWindow: (event: IpcMainInvokeEvent) => {
    let senderWindow: RegisteredWindowMock | undefined;
    for (const candidate of harness.windows.values()) {
      if ((candidate.webContents as unknown) === (event.sender as unknown)) {
        senderWindow = candidate;
        break;
      }
    }
    const senderFrame = event.senderFrame as RegisteredWindowMock['webContents']['mainFrame'] | null;
    if (
      !senderWindow ||
      senderWindow.isDestroyed() ||
      !senderFrame ||
      senderFrame.isDestroyed?.() ||
      !isAuthorizedFileAccessRequest(
        {
          isRegisteredWindow: harness.windows.get(senderWindow.id) === senderWindow,
          isMainFrame: (senderFrame as unknown) === (senderWindow.webContents.mainFrame as unknown),
          rendererUrl: senderFrame.url,
        },
        new URL(harness.appUrl)
      )
    ) {
      throw new Error('This renderer is not authorized for local file access');
    }
    return senderWindow as unknown as BrowserWindow;
  },
}));

import { agentServeLeases } from './agentProcess';
import { initializeJobs, jobHost } from './jobs';

function createMockWindow(windowId: number, initialHash = '#/'): RegisteredWindowMock {
  let nextRoutingId = windowId * 100 + 1;
  const makeFrame = (url: string) => ({
    url,
    routingId: nextRoutingId++,
    processId: windowId * 10,
    destroyed: false,
    isDestroyed() {
      return Boolean(this.destroyed);
    },
    send: vi.fn(),
  });
  const webContents = Object.assign(new EventEmitter(), {
    id: windowId * 1000,
    destroyed: false,
    isDestroyed() {
      return this.destroyed;
    },
    mainFrame: makeFrame(`${harness.appUrl}${initialHash}`),
    send: vi.fn(),
  });
  const win = Object.assign(new EventEmitter(), {
    id: windowId,
    destroyed: false,
    isDestroyed() {
      return this.destroyed;
    },
    webContents,
  });
  harness.windows.set(windowId, win);
  return win;
}

function navigateHash(win: RegisteredWindowMock, hash: string): void {
  const normalizedHash = hash.startsWith('#') ? hash : `#${hash}`;
  const nextUrl = `${harness.appUrl}${normalizedHash}`;
  win.webContents.mainFrame.url = nextUrl;
  win.webContents.emit('did-navigate-in-page', {}, nextUrl, true);
}

function reloadWindow(win: RegisteredWindowMock, targetHash?: string): void {
  const currentHashIndex = win.webContents.mainFrame.url.indexOf('#');
  const effectiveHash =
    targetHash ?? (currentHashIndex >= 0 ? win.webContents.mainFrame.url.slice(currentHashIndex) : '#/');
  const nextUrl = `${harness.appUrl}${effectiveHash.startsWith('#') ? effectiveHash : `#${effectiveHash}`}`;
  win.webContents.emit('did-start-navigation', {}, nextUrl, false, true);
  win.webContents.mainFrame = {
    url: nextUrl,
    routingId: win.webContents.mainFrame.routingId + 1,
    processId: win.webContents.mainFrame.processId,
    destroyed: false,
    isDestroyed() {
      return Boolean(this.destroyed);
    },
    send: vi.fn(),
  };
  win.webContents.emit('did-navigate', {}, nextUrl, 200, 'OK');
}

async function closeWindow(win: RegisteredWindowMock): Promise<void> {
  win.destroyed = true;
  win.webContents.destroyed = true;
  win.webContents.mainFrame.destroyed = true;
  harness.windows.delete(win.id);
  win.emit('closed');
  await agentServeLeases.releaseWindow(win.id);
}

function attachLocalAgentLease(windowId: number, workingDir: string, pid = 20000 + windowId) {
  const fakeProcess = Object.assign(new EventEmitter(), { pid });
  const lease = agentServeLeases.create(
    {
      process: fakeProcess as unknown as import('node:child_process').ChildProcess,
      acpUrl: `ws://127.0.0.1:${52000 + windowId}/acp/token-${windowId}`,
      workingDir,
      errorLog: [],
      certFingerprint: null,
      cleanup: async () => {},
      hasExited: () => false,
      getExitDetails: () => ({ code: null, signal: null }),
      startupDiagnosticsPath: null,
      getStartupDiagnostics: () => null,
      recordStartupEvent: () => {},
    },
    `secret-${windowId}`
  );
  agentServeLeases.attachWindow(windowId, lease);
  return lease;
}

function attachExternalAgentLease(windowId: number) {
  const lease = agentServeLeases.createExternal(
    `ws://127.0.0.1:${53000 + windowId}/acp/ext-${windowId}`,
    `ext-secret-${windowId}`
  );
  agentServeLeases.attachWindow(windowId, lease);
  return lease;
}

function makeIpcEvent(
  win: RegisteredWindowMock,
  overrideFrame?: Partial<RegisteredWindowMock['webContents']['mainFrame']>
): IpcMainInvokeEvent {
  return {
    sender: win.webContents,
    senderFrame: overrideFrame ?? win.webContents.mainFrame,
  } as unknown as IpcMainInvokeEvent;
}

function seedPythonTask(
  workspaceDir: string,
  sessionId: string,
  taskHexChar: string,
  options: {
    revision?: number;
    seq?: number;
    intentState?: string;
    taskStatus?: string;
    instruction?: string;
  } = {}
): string {
  const taskId = `python-${taskHexChar.repeat(32)}`;
  const taskDir = path.join(workspaceDir, '.particraft', 'python', 'tasks', taskId);
  fs.mkdirSync(taskDir, { recursive: true });
  fs.writeFileSync(
    path.join(taskDir, 'follow_up.json'),
    JSON.stringify({
      kind: 'project_python',
      op_id: taskId,
      session_id: sessionId,
      intent_revision: options.revision ?? 1,
      state: options.intentState ?? 'waiting',
      instruction: options.instruction ?? `Summarize Python output for ${sessionId}`,
    }),
    'utf8'
  );
  fs.writeFileSync(
    path.join(taskDir, 'task.json'),
    JSON.stringify({
      task_id: taskId,
      _session_id: sessionId,
      seq: options.seq ?? 2,
      status: options.taskStatus ?? 'completed',
      log_path: path.join(taskDir, 'stdout.log'),
    }),
    'utf8'
  );
  return taskId;
}

describe.skipIf(!fs.existsSync(RESOLVED_PYTHON))(
  'initializeJobs production PythonContinuations window/session/repository routing',
  () => {
    let tmpRoot: string;

    async function invokeJobsPython(
      win: RegisteredWindowMock,
      command: PythonCommand,
      overrideFrame?: Partial<RegisteredWindowMock['webContents']['mainFrame']>
    ): Promise<PythonEvent | undefined> {
      const handler = harness.ipcHandlers.get('jobs:python');
      expect(handler).toBeTypeOf('function');
      return (await handler!(makeIpcEvent(win, overrideFrame), command)) as PythonEvent | undefined;
    }

    beforeEach(() => {
      harness.pythonExe = RESOLVED_PYTHON;
      harness.ipcHandlers.clear();
      harness.windows.clear();
      tmpRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'hub092-j1-jobs-'));
      harness.dataRootDir = path.join(tmpRoot, 'data');
      harness.registryPath = path.join(harness.dataRootDir, 'mpm-projects.json');
      fs.mkdirSync(harness.dataRootDir, { recursive: true });
      initializeJobs();
    });

    afterEach(async () => {
      jobHost?.stop();
      await agentServeLeases.cleanupAll();
      harness.windows.clear();
      harness.ipcHandlers.clear();
      fs.rmSync(tmpRoot, { recursive: true, force: true });
    });

    it('handles normal root startups (projectsRoot, recent projectRoot, homedir), clean empty stop, and atomic single dispatch', async () => {
      const projectsRoot = path.join(tmpRoot, 'projects');
      const projDir = path.join(projectsRoot, '测试项目 滑坡算例');
      const fakeHome = path.join(tmpRoot, 'home-目录');
      fs.mkdirSync(projDir, { recursive: true });
      fs.mkdirSync(fakeHome, { recursive: true });

      const repo = new ProjectRepository(harness.registryPath);
      const wsA = repo.prepare(projDir);
      const sessionA = 'session-desktop-A';
      repo.bind(wsA.path, sessionA);

      for (const [idx, startupDir] of [projectsRoot, projDir, fakeHome].entries()) {
        const winId = idx + 1;
        const win = createMockWindow(winId, '#/');
        attachLocalAgentLease(winId, startupDir);

        // Before entering a conversation on Hub (#/), scans quietly return undefined.
        expect(await invokeJobsPython(win, { action: 'scan' })).toBeUndefined();
        expect(await invokeJobsPython(win, { action: 'scan_interrupted' })).toBeUndefined();

        // Enter Conversation A via HashRouter route.
        navigateHash(win, `#/pair?resumeSessionId=${sessionA}`);

        // Stop click when NO Python tasks exist must NOT throw false revocation error.
        await expect(
          invokeJobsPython(win, { action: 'cancel', session: sessionA })
        ).resolves.toBeUndefined();

        await closeWindow(win);
      }

      // Now verify full scan -> claim -> check -> atomic single dispatch -> post-dispatch cancel error
      const win = createMockWindow(10, `#/pair?resumeSessionId=${sessionA}`);
      attachLocalAgentLease(10, projectsRoot);
      const taskId = seedPythonTask(wsA.path, sessionA, 'a', { revision: 1, seq: 2 });

      const scanned = await invokeJobsPython(win, { action: 'scan' });
      expect(scanned).toMatchObject({
        task: taskId,
        revision: 1,
        seq: 2,
        session: sessionA,
        status: 'completed',
      });

      const claimed = await invokeJobsPython(win, { action: 'claim', event: scanned! });
      expect(claimed?.instruction).toContain(sessionA);
      expect(await invokeJobsPython(win, { action: 'check', event: scanned! })).toBeTruthy();

      // Atomic single dispatch: two concurrent dispatch requests grant at most 1 permit.
      const dispatches = await Promise.all([
        invokeJobsPython(win, { action: 'dispatch', event: scanned! }),
        invokeJobsPython(win, { action: 'dispatch', event: scanned! }),
      ]);
      expect(dispatches.filter(Boolean)).toHaveLength(1);

      // Once dispatch_committed is recorded, cancel MUST NOT swallow the unconfirmed revocation!
      await expect(
        invokeJobsPython(win, { action: 'cancel', session: sessionA })
      ).rejects.toThrow('Python continuation revocation unconfirmed');

      await invokeJobsPython(win, { action: 'completed', event: scanned! });
      expect(await invokeJobsPython(win, { action: 'scan' })).toBeUndefined();
      expect(await invokeJobsPython(win, { action: 'scan_interrupted' })).toBeUndefined();
    }, 25000);

    it('switches safely between conversations A <-> B in the same window, rotates lease tokens, and surfaces recovery banner', async () => {
      const projDir = path.join(tmpRoot, 'projects', '边坡多对话切换');
      fs.mkdirSync(projDir, { recursive: true });
      const repo = new ProjectRepository(harness.registryPath);

      const wsA = repo.prepare(projDir);
      const sessionA = 'session-switch-A';
      repo.bind(wsA.path, sessionA);

      const wsB = repo.prepare(projDir);
      const sessionB = 'session-switch-B';
      repo.bind(wsB.path, sessionB);

      // Reproduce Scenario 3: window initially launched directly into wsA, then switched to wsB.
      const win = createMockWindow(20, `#/pair?resumeSessionId=${sessionA}`);
      attachLocalAgentLease(20, wsA.path);

      await expect(
        invokeJobsPython(win, { action: 'cancel', session: sessionA })
      ).resolves.toBeUndefined();

      // Switch in the same window to Conversation B.
      navigateHash(win, `#/pair?resumeSessionId=${sessionB}`);
      await expect(
        invokeJobsPython(win, { action: 'cancel', session: sessionB })
      ).resolves.toBeUndefined();

      const taskB = seedPythonTask(wsB.path, sessionB, 'b', { revision: 1, seq: 3 });
      // Also seed a task in A; while on B, scan must ONLY see B's task, never A's.
      const taskA = seedPythonTask(wsA.path, sessionA, 'c', { revision: 1, seq: 4 });

      const scannedOnB = await invokeJobsPython(win, { action: 'scan' });
      expect(scannedOnB?.task).toBe(taskB);
      expect(scannedOnB?.session).toBe(sessionB);

      // Navigating temporarily to #/jobs keeps Conversation B as the window's active background session.
      navigateHash(win, '#/jobs');
      expect((await invokeJobsPython(win, { action: 'scan' }))?.session).toBe(sessionB);

      // Switch back to Conversation A, claim taskA, then switch A -> B -> A before dispatch.
      navigateHash(win, `#/pair?resumeSessionId=${sessionA}`);
      const scannedOnA = await invokeJobsPython(win, { action: 'scan' });
      expect(scannedOnA?.task).toBe(taskA);
      const claimedOnA = await invokeJobsPython(win, { action: 'claim', event: scannedOnA! });
      expect(claimedOnA?.instruction).toBeTruthy();

      // Switch away to B and back to A -> token MUST rotate!
      navigateHash(win, `#/pair?resumeSessionId=${sessionB}`);
      expect(
        await invokeJobsPython(win, { action: 'dispatch', event: scannedOnA! })
      ).toBeUndefined();

      navigateHash(win, `#/pair?resumeSessionId=${sessionA}`);
      // Old pre-switch claim cannot dispatch under the rotated token and never auto-replays via scan.
      expect(
        await invokeJobsPython(win, { action: 'dispatch', event: scannedOnA! })
      ).toBeUndefined();
      expect(await invokeJobsPython(win, { action: 'scan' })).toBeUndefined();

      // Recovery banner probe (scan_interrupted) surfaces the orphaned running permit!
      const interrupted = await invokeJobsPython(win, {
        action: 'scan_interrupted',
        session: sessionA,
      });
      expect(interrupted).toMatchObject({
        task: taskA,
        revision: 1,
        seq: 4,
        session: sessionA,
        interrupted: true,
      });

      // Dismissing the banner records desktop-1.json and clears scan_interrupted.
      await invokeJobsPython(win, { action: 'dismiss', event: interrupted! });
      expect(
        await invokeJobsPython(win, { action: 'scan_interrupted', session: sessionA })
      ).toBeUndefined();
    }, 25000);

    it('enforces cross-window isolation, blocks untrusted frames, avoids per-poll SQLite opens for repository sessions, and caches CLI SQLite fallback', async () => {
      const projectsRoot = path.join(tmpRoot, 'projects');
      const projDir = path.join(projectsRoot, '多窗口隔离工程');
      fs.mkdirSync(projDir, { recursive: true });
      const repo = new ProjectRepository(harness.registryPath);

      const wsA = repo.prepare(projDir);
      const sessionA = 'session-win1-A';
      repo.bind(wsA.path, sessionA);

      const wsB = repo.prepare(projDir);
      const sessionB = 'session-win2-B';
      repo.bind(wsB.path, sessionB);

      // Duplicate sessionId across two workspaces must fail closed.
      const wsDup1 = repo.prepare(projDir);
      const wsDup2 = repo.prepare(projDir);
      const sessionDup = 'session-duplicate-binding';
      repo.bind(wsDup1.path, sessionDup);
      repo.bind(wsDup2.path, sessionDup);
      seedPythonTask(wsDup1.path, sessionDup, '7', { revision: 1, seq: 2 });

      // Seed particraft-agent/sessions.sqlite3 with:
      // 1) a pure CLI/non-project session (no conversation.json) -> allowed via cached SQLite fallback;
      // 2) an unregistered folder containing conversation.json -> rejected;
      // 3) a stale/mismatched cwd for sessionA -> ignored because trusted ProjectRepository is authoritative.
      const agentStateDir = path.join(harness.dataRootDir, 'particraft-agent');
      fs.mkdirSync(agentStateDir, { recursive: true });
      const cliSessionDir = path.join(tmpRoot, 'cli-non-project-cwd');
      const unregisteredConvDir = path.join(tmpRoot, 'unregistered-conv-cwd');
      const staleOtherDir = path.join(tmpRoot, 'stale-other-cwd');
      fs.mkdirSync(cliSessionDir, { recursive: true });
      fs.mkdirSync(unregisteredConvDir, { recursive: true });
      fs.mkdirSync(staleOtherDir, { recursive: true });
      fs.writeFileSync(
        path.join(unregisteredConvDir, 'conversation.json'),
        JSON.stringify({ sessionId: 'session-unregistered-conv' }),
        'utf8'
      );

      const dbPath = path.join(agentStateDir, 'sessions.sqlite3');
      const db = new DatabaseSync(dbPath);
      try {
        db.exec(`
          CREATE TABLE conversations (
            id TEXT PRIMARY KEY,
            version INTEGER NOT NULL,
            updated_at TEXT NOT NULL,
            payload TEXT NOT NULL,
            cwd TEXT
          )
        `);
        const insert = db.prepare(
          'INSERT INTO conversations (id, version, updated_at, payload, cwd) VALUES (?, 1, ?, ?, ?)'
        );
        for (const [sid, dir] of [
          [sessionA, staleOtherDir],
          ['session-cli-fallback', cliSessionDir],
          ['session-unregistered-conv', unregisteredConvDir],
        ] as const) {
          insert.run(sid, '2026-12-20T00:00:00Z', JSON.stringify({ id: sid, cwd: dir }), dir);
        }
      } finally {
        db.close();
      }

      const win1 = createMockWindow(31, `#/pair?resumeSessionId=${sessionA}`);
      attachLocalAgentLease(31, projectsRoot);
      const win2 = createMockWindow(32, `#/pair?resumeSessionId=${sessionB}`);
      attachLocalAgentLease(32, projectsRoot);

      const taskA = seedPythonTask(wsA.path, sessionA, 'd', { revision: 1, seq: 2 });
      const eventA = await invokeJobsPython(win1, { action: 'scan' });
      expect(eventA?.task).toBe(taskA);

      // Window 2 cannot scan, claim, dispatch, dismiss, or cancel Window 1's sessionA via self-reported session!
      expect(await invokeJobsPython(win2, { action: 'scan' })).toBeUndefined();
      expect(await invokeJobsPython(win2, { action: 'claim', event: eventA! })).toBeUndefined();
      await expect(
        invokeJobsPython(win2, { action: 'cancel', session: sessionA })
      ).rejects.toThrow('Python continuation revocation unconfirmed');

      // Even if Window 2 navigates its own hash to sessionA while Window 1 actively holds sessionA,
      // cross-window exclusivity denies Window 2 a lease on sessionA!
      navigateHash(win2, `#/pair?resumeSessionId=${sessionA}`);
      expect(await invokeJobsPython(win2, { action: 'scan' })).toBeUndefined();
      expect(await invokeJobsPython(win2, { action: 'claim', event: eventA! })).toBeUndefined();
      await expect(
        invokeJobsPython(win2, { action: 'cancel', session: sessionA })
      ).rejects.toThrow('Python continuation revocation unconfirmed');

      // Unregistered session with 0 tasks on disk: scan returns undefined, cancel does NOT throw false toast.
      navigateHash(win2, '#/pair?resumeSessionId=forged-nonexistent-session');
      expect(await invokeJobsPython(win2, { action: 'scan' })).toBeUndefined();
      await expect(
        invokeJobsPython(win2, { action: 'cancel', session: 'forged-nonexistent-session' })
      ).resolves.toBeUndefined();

      // Ambiguous duplicate sessionId in ProjectRepository fails closed on scan AND rejects cancel when task exists!
      navigateHash(win2, `#/pair?resumeSessionId=${sessionDup}`);
      expect(await invokeJobsPython(win2, { action: 'scan' })).toBeUndefined();
      await expect(
        invokeJobsPython(win2, { action: 'cancel', session: sessionDup })
      ).rejects.toThrow('Python continuation revocation unconfirmed');

      // Pure CLI/non-project session resolves via cached SQLite fallback; unregistered conversation.json folder fails closed.
      const taskCli = seedPythonTask(cliSessionDir, 'session-cli-fallback', '8', {
        revision: 1,
        seq: 2,
      });
      navigateHash(win2, '#/pair?resumeSessionId=session-cli-fallback');
      expect((await invokeJobsPython(win2, { action: 'scan' }))?.task).toBe(taskCli);
      // Repeated poll hits cache and continues working cleanly.
      expect((await invokeJobsPython(win2, { action: 'scan' }))?.task).toBe(taskCli);

      navigateHash(win2, '#/pair?resumeSessionId=session-unregistered-conv');
      expect(await invokeJobsPython(win2, { action: 'scan' })).toBeUndefined();

      // Subframe / wrong origin IPC calls are rejected at the window authorization gate.
      await expect(
        invokeJobsPython(win1, { action: 'scan' }, {
          url: win1.webContents.mainFrame.url,
          routingId: 99999,
          processId: win1.webContents.mainFrame.processId,
          isDestroyed: () => false,
          send: vi.fn(),
        })
      ).rejects.toThrow('This renderer is not authorized for local file access');

      // Once Window 1 closes, Window 2 can legitimately acquire sessionA.
      await closeWindow(win1);
      navigateHash(win2, `#/pair?resumeSessionId=${sessionA}`);
      expect((await invokeJobsPython(win2, { action: 'scan' }))?.task).toBe(taskA);
    }, 25000);

    it('drops late responses across window reload and close, surfaces post-reload recovery banner, and preserves real cancel errors', async () => {
      const projectsRoot = path.join(tmpRoot, 'projects');
      const projDir = path.join(projectsRoot, '重载与关闭竞态工程');
      fs.mkdirSync(projDir, { recursive: true });
      const repo = new ProjectRepository(harness.registryPath);

      const wsReload = repo.prepare(projDir);
      const sessionReload = 'session-reload-race';
      repo.bind(wsReload.path, sessionReload);

      const winReload = createMockWindow(41, `#/pair?resumeSessionId=${sessionReload}`);
      attachLocalAgentLease(41, projectsRoot);
      const taskReload = seedPythonTask(wsReload.path, sessionReload, 'e', { revision: 2, seq: 5 });

      const scannedReload = await invokeJobsPython(winReload, { action: 'scan' });
      expect(scannedReload?.task).toBe(taskReload);

      // 1) Reload before claim subprocess commits: late pre-reload claim drops without burning waiting state.
      const abortedBeforeSpawnClaim = invokeJobsPython(winReload, {
        action: 'claim',
        event: scannedReload!,
      });
      reloadWindow(winReload, `#/pair?resumeSessionId=${sessionReload}`);
      expect(await abortedBeforeSpawnClaim).toBeUndefined();

      // 2) Claim succeeds pre-reload, then window reloads while dispatch is in flight:
      // late dispatch drops, token rotates, auto-scan does not replay, and scan_interrupted surfaces banner!
      const claimedPreReload = await invokeJobsPython(winReload, {
        action: 'claim',
        event: scannedReload!,
      });
      expect(claimedPreReload?.instruction).toBeTruthy();

      const inFlightDispatchOnReload = invokeJobsPython(winReload, {
        action: 'dispatch',
        event: scannedReload!,
      });
      reloadWindow(winReload, `#/pair?resumeSessionId=${sessionReload}`);
      expect(await inFlightDispatchOnReload).toBeUndefined();
      expect(
        await invokeJobsPython(winReload, { action: 'dispatch', event: scannedReload! })
      ).toBeUndefined();

      // After reload, auto-scan must NOT replay, while scan_interrupted MUST surface the recovery banner!
      expect(await invokeJobsPython(winReload, { action: 'scan' })).toBeUndefined();
      const bannerAfterReload = await invokeJobsPython(winReload, {
        action: 'scan_interrupted',
        session: sessionReload,
      });
      expect(bannerAfterReload).toMatchObject({
        task: taskReload,
        revision: 2,
        seq: 5,
        session: sessionReload,
        interrupted: true,
      });

      // Verify late response after window close is also dropped.
      const wsClose = repo.prepare(projDir);
      const sessionClose = 'session-close-race';
      repo.bind(wsClose.path, sessionClose);
      const winClose = createMockWindow(42, `#/pair?resumeSessionId=${sessionClose}`);
      attachLocalAgentLease(42, projectsRoot);
      seedPythonTask(wsClose.path, sessionClose, 'f', { revision: 1, seq: 2 });
      const scannedClose = await invokeJobsPython(winClose, { action: 'scan' });
      const inFlightClaimOnClose = invokeJobsPython(winClose, {
        action: 'claim',
        event: scannedClose!,
      });
      // Give fs reads ~15ms so Python host subprocess is mid-flight when the window closes.
      await new Promise((resolve) => setTimeout(resolve, 15));
      await closeWindow(winClose);
      expect(await inFlightClaimOnClose).toBeUndefined();

      // Verify atomic revocation on a claimed-but-undispatched task AND preservation of real cancel errors.
      const wsCancel = repo.prepare(projDir);
      const sessionCancel = 'session-cancel-verify';
      repo.bind(wsCancel.path, sessionCancel);
      const winCancel = createMockWindow(43, `#/pair?resumeSessionId=${sessionCancel}`);
      attachLocalAgentLease(43, projectsRoot);
      seedPythonTask(wsCancel.path, sessionCancel, '1', { revision: 1, seq: 6 });

      const scannedCancel = await invokeJobsPython(winCancel, { action: 'scan' });
      expect(await invokeJobsPython(winCancel, { action: 'claim', event: scannedCancel! })).toBeTruthy();

      // Real revocation via revoke_python succeeds while undispatched, and prevents check/dispatch.
      await expect(
        invokeJobsPython(winCancel, { action: 'cancel', session: sessionCancel })
      ).resolves.toBeUndefined();
      expect(
        await invokeJobsPython(winCancel, { action: 'check', event: scannedCancel! })
      ).toBeUndefined();
      expect(
        await invokeJobsPython(winCancel, { action: 'dispatch', event: scannedCancel! })
      ).toBeUndefined();

      // Real cancellation failure (corrupted follow_up.json on disk) MUST throw and never be swallowed!
      const badTaskDir = path.join(
        wsCancel.path,
        '.particraft',
        'python',
        'tasks',
        `python-${'2'.repeat(32)}`
      );
      fs.mkdirSync(badTaskDir, { recursive: true });
      fs.writeFileSync(path.join(badTaskDir, 'follow_up.json'), '{broken-json', 'utf8');
      await expect(
        invokeJobsPython(winCancel, { action: 'cancel', session: sessionCancel })
      ).rejects.toThrow('Python continuation revocation unconfirmed');
    }, 30000);

    it('supports Windows NTFS Junction / symlinked project roots across scan -> claim -> dispatch -> cancel', async () => {
      const realProjectsRoot = path.join(tmpRoot, 'real-storage');
      const realProjDir = path.join(realProjectsRoot, '水坝流固耦合项目');
      const mountedRoot = path.join(tmpRoot, 'mounted-junctions');
      const junctionProjDir = path.join(mountedRoot, '水坝流固耦合项目');
      fs.mkdirSync(realProjDir, { recursive: true });
      fs.mkdirSync(mountedRoot, { recursive: true });
      fs.symlinkSync(
        realProjDir,
        junctionProjDir,
        process.platform === 'win32' ? 'junction' : 'dir'
      );

      // Register the project using the junction path directly (simulating a user mounting a project root via NTFS Junction).
      const repo = new ProjectRepository(harness.registryPath);
      const prepared = repo.prepare(realProjDir);
      const sessionJ = 'session-junction-root';
      repo.bind(prepared.path, sessionJ);
      const registry = JSON.parse(fs.readFileSync(harness.registryPath, 'utf8')) as {
        projects: Array<{ id: string; rootPath: string }>;
      };
      registry.projects[0].rootPath = junctionProjDir;
      fs.writeFileSync(harness.registryPath, JSON.stringify(registry, null, 2), 'utf8');

      // Window starts with workingDir pointing through the NTFS Junction.
      const win = createMockWindow(51, `#/pair?resumeSessionId=${sessionJ}`);
      attachLocalAgentLease(51, junctionProjDir);

      // 1) scan -> claim -> cancel revokes task cleanly under junction project root.
      const task1 = seedPythonTask(prepared.path, sessionJ, '3', { revision: 1, seq: 2 });
      const scanned1 = await invokeJobsPython(win, { action: 'scan' });
      expect(scanned1).toMatchObject({ task: task1, session: sessionJ, revision: 1, seq: 2 });
      const claimed1 = await invokeJobsPython(win, { action: 'claim', event: scanned1! });
      expect(claimed1?.instruction).toContain(sessionJ);
      expect(await invokeJobsPython(win, { action: 'check', event: scanned1! })).toBeTruthy();

      await expect(
        invokeJobsPython(win, { action: 'cancel', session: sessionJ })
      ).resolves.toBeUndefined();
      const revokedIntent = JSON.parse(
        fs.readFileSync(
          path.join(prepared.path, '.particraft', 'python', 'tasks', task1, 'follow_up.json'),
          'utf8'
        )
      ) as { state: string };
      expect(revokedIntent.state).toBe('cancelled');
      expect(await invokeJobsPython(win, { action: 'dispatch', event: scanned1! })).toBeUndefined();

      // 2) scan -> claim -> dispatch -> completed succeeds end-to-end under junction project root.
      const task2 = seedPythonTask(prepared.path, sessionJ, '4', { revision: 1, seq: 3 });
      const scanned2 = await invokeJobsPython(win, { action: 'scan' });
      expect(scanned2?.task).toBe(task2);
      expect(await invokeJobsPython(win, { action: 'claim', event: scanned2! })).toBeTruthy();
      expect(await invokeJobsPython(win, { action: 'dispatch', event: scanned2! })).toBeTruthy();
      await invokeJobsPython(win, { action: 'completed', event: scanned2! });
      expect(await invokeJobsPython(win, { action: 'scan' })).toBeUndefined();

      // 3) Reparse point directly on a task directory itself is still rejected!
      const externalTargetDir = path.join(tmpRoot, 'outside-task-target');
      fs.mkdirSync(externalTargetDir, { recursive: true });
      const symlinkTaskId = `python-${'5'.repeat(32)}`;
      fs.writeFileSync(
        path.join(externalTargetDir, 'follow_up.json'),
        JSON.stringify({
          kind: 'project_python',
          op_id: symlinkTaskId,
          session_id: sessionJ,
          intent_revision: 1,
          state: 'waiting',
          instruction: 'escape',
        }),
        'utf8'
      );
      fs.symlinkSync(
        externalTargetDir,
        path.join(prepared.path, '.particraft', 'python', 'tasks', symlinkTaskId),
        process.platform === 'win32' ? 'junction' : 'dir'
      );
      await expect(
        invokeJobsPython(win, { action: 'cancel', session: sessionJ })
      ).rejects.toThrow('Python continuation revocation unconfirmed');
    }, 25000);

    it('handles external ACP backend and unsynced new-chat stop cleanly while revoking real pending tasks and preserving errors', async () => {
      const projectsRoot = path.join(tmpRoot, 'projects');
      const projDir = path.join(projectsRoot, '外部后端与新建会话停止工程');
      fs.mkdirSync(projDir, { recursive: true });
      const repo = new ProjectRepository(harness.registryPath);

      const wsExtClean = repo.prepare(projDir);
      const sessionExtClean = 'session-ext-clean';
      repo.bind(wsExtClean.path, sessionExtClean);

      const wsExtPending = repo.prepare(projDir);
      const sessionExtPending = 'session-ext-pending';
      repo.bind(wsExtPending.path, sessionExtPending);
      seedPythonTask(wsExtPending.path, sessionExtPending, '9', { revision: 1, seq: 2 });

      const wsExtCorrupt = repo.prepare(projDir);
      const sessionExtCorrupt = 'session-ext-corrupt';
      repo.bind(wsExtCorrupt.path, sessionExtCorrupt);
      const corruptDir = path.join(
        wsExtCorrupt.path,
        '.particraft',
        'python',
        'tasks',
        `python-${'a'.repeat(32)}`
      );
      fs.mkdirSync(corruptDir, { recursive: true });
      fs.writeFileSync(path.join(corruptDir, 'follow_up.json'), '{broken-json', 'utf8');

      const wsOwner = repo.prepare(projDir);
      const sessionOwned = 'session-owned-by-other-win';
      repo.bind(wsOwner.path, sessionOwned);

      // Another window explicitly holds sessionOwned on /pair?resumeSessionId=...
      const winOwner = createMockWindow(60, `#/pair?resumeSessionId=${sessionOwned}`);
      attachLocalAgentLease(60, projectsRoot);

      // Part A: External ACP backend window (no local continuationOwner).
      const winExt = createMockWindow(61, `#/pair?resumeSessionId=${sessionExtClean}`);
      attachExternalAgentLease(61);

      expect(await invokeJobsPython(winExt, { action: 'scan' })).toBeUndefined();
      // Taskless registered session & brand-new unsaved chat on external backend: zero false error toast!
      await expect(
        invokeJobsPython(winExt, { action: 'cancel', session: sessionExtClean })
      ).resolves.toBeUndefined();
      await expect(
        invokeJobsPython(winExt, { action: 'cancel', session: 'session-ext-brand-new-chat' })
      ).resolves.toBeUndefined();

      // External backend MUST STILL reject if a real pending or corrupted follow_up.json exists for that session,
      // or if another window owns that session!
      await expect(
        invokeJobsPython(winExt, { action: 'cancel', session: sessionExtPending })
      ).rejects.toThrow('Python continuation revocation unconfirmed');
      await expect(
        invokeJobsPython(winExt, { action: 'cancel', session: sessionExtCorrupt })
      ).rejects.toThrow('Python continuation revocation unconfirmed');
      await expect(
        invokeJobsPython(winExt, { action: 'cancel', session: sessionOwned })
      ).rejects.toThrow('Python continuation revocation unconfirmed');

      // Part B: Local ACP backend window whose URL hash has NOT written ?resumeSessionId= yet (#/pair or #/settings).
      const wsUnsynced = repo.prepare(projDir);
      const sessionUnsynced = 'session-unsynced-route';
      repo.bind(wsUnsynced.path, sessionUnsynced);
      const unsyncedTask = seedPythonTask(wsUnsynced.path, sessionUnsynced, 'b', {
        revision: 1,
        seq: 2,
      });

      const winLocal = createMockWindow(62, '#/pair');
      attachLocalAgentLease(62, projectsRoot);

      // Brand-new pure chat with 0 tasks on disk while hash is still #/pair: zero false error toast!
      await expect(
        invokeJobsPython(winLocal, { action: 'cancel', session: 'session-local-brand-new-chat' })
      ).resolves.toBeUndefined();

      // Bound session with a real pending follow_up.json while hash is still #/pair (or #/settings):
      // cancel actually revokes follow_up.json on disk instead of throwing or missing it!
      await expect(
        invokeJobsPython(winLocal, { action: 'cancel', session: sessionUnsynced })
      ).resolves.toBeUndefined();
      const revokedOnDisk = JSON.parse(
        fs.readFileSync(
          path.join(wsUnsynced.path, '.particraft', 'python', 'tasks', unsyncedTask, 'follow_up.json'),
          'utf8'
        )
      ) as { state: string };
      expect(revokedOnDisk.state).toBe('cancelled');

      // Navigating onto #/pair?resumeSessionId=sessionUnsynced confirms task is gone from scan.
      navigateHash(winLocal, `#/pair?resumeSessionId=${sessionUnsynced}`);
      expect(await invokeJobsPython(winLocal, { action: 'scan' })).toBeUndefined();

      // Navigating to #/settings still rejects cross-window cancel and corrupted receipt cancel!
      navigateHash(winLocal, '#/settings');
      await expect(
        invokeJobsPython(winLocal, { action: 'cancel', session: sessionOwned })
      ).rejects.toThrow('Python continuation revocation unconfirmed');
      await expect(
        invokeJobsPython(winLocal, { action: 'cancel', session: sessionExtCorrupt })
      ).rejects.toThrow('Python continuation revocation unconfirmed');

      await closeWindow(winOwner);
    }, 25000);

    it('fails closed on corrupted SQLite store, broken reparse / non-directory stored.cwd, and empty external tasks symlink/junction', async () => {
      const projectsRoot = path.join(tmpRoot, 'projects');
      const projDir = path.join(projectsRoot, '异常与空重解析防御工程');
      fs.mkdirSync(projDir, { recursive: true });
      const repo = new ProjectRepository(harness.registryPath);

      const wsCleanRepo = repo.prepare(projDir);
      const sessionCleanRepo = 'session-clean-repo';
      repo.bind(wsCleanRepo.path, sessionCleanRepo);

      const agentStateDir = path.join(harness.dataRootDir, 'particraft-agent');
      fs.mkdirSync(agentStateDir, { recursive: true });
      const dbPath = path.join(agentStateDir, 'sessions.sqlite3');

      const winExt = createMockWindow(71, `#/pair?resumeSessionId=${sessionCleanRepo}`);
      attachExternalAgentLease(71);

      // 1) Corrupted / unreadable SQLite database must fail closed on unmatched session cancel,
      // while uniquely matched clean ProjectRepository session remains unaffected.
      fs.writeFileSync(dbPath, 'corrupted-sqlite-header-not-a-valid-db', 'utf8');
      await expect(
        invokeJobsPython(winExt, { action: 'cancel', session: 'session-unmatched-corrupt-db' })
      ).rejects.toThrow('Python continuation revocation unconfirmed');
      await expect(
        invokeJobsPython(winExt, { action: 'cancel', session: sessionCleanRepo })
      ).resolves.toBeUndefined();

      // Non-regular / reparse-point SQLite DB path is also rejected fail-closed.
      const fakeDbTargetDir = path.join(tmpRoot, 'fake-db-reparse-target');
      fs.mkdirSync(fakeDbTargetDir, { recursive: true });
      fs.rmSync(dbPath, { force: true });
      fs.symlinkSync(
        fakeDbTargetDir,
        dbPath,
        process.platform === 'win32' ? 'junction' : 'dir'
      );
      await expect(
        invokeJobsPython(winExt, { action: 'cancel', session: 'session-unmatched-reparse-db' })
      ).rejects.toThrow('Python continuation revocation unconfirmed');
      fs.rmSync(dbPath, { recursive: true, force: true });

      // 2) Valid SQLite DB where stored.cwd is a regular file or broken reparse point fails closed,
      // while a benign non-existent ENOENT chat cwd resolves cleanly.
      const regularFileCwd = path.join(tmpRoot, 'cwd-is-a-regular-file.txt');
      fs.writeFileSync(regularFileCwd, 'not a directory', 'utf8');

      const vanishingTargetDir = path.join(tmpRoot, 'vanishing-junction-target');
      const brokenJunctionCwd = path.join(tmpRoot, 'broken-junction-cwd');
      fs.mkdirSync(vanishingTargetDir, { recursive: true });
      fs.symlinkSync(
        vanishingTargetDir,
        brokenJunctionCwd,
        process.platform === 'win32' ? 'junction' : 'dir'
      );
      fs.rmSync(vanishingTargetDir, { recursive: true, force: true });

      const benignMissingCwd = path.join(tmpRoot, 'pure-chat-cwd-not-created-yet');

      const db = new DatabaseSync(dbPath);
      try {
        db.exec(`
          CREATE TABLE conversations (
            id TEXT PRIMARY KEY,
            version INTEGER NOT NULL,
            updated_at TEXT NOT NULL,
            payload TEXT NOT NULL,
            cwd TEXT
          )
        `);
        const insert = db.prepare(
          'INSERT INTO conversations (id, version, updated_at, payload, cwd) VALUES (?, 1, ?, ?, ?)'
        );
        for (const [sid, dir] of [
          ['session-cwd-file', regularFileCwd],
          ['session-cwd-broken-reparse', brokenJunctionCwd],
          ['session-cwd-benign-enoent', benignMissingCwd],
        ] as const) {
          insert.run(sid, '2026-12-20T00:00:00Z', JSON.stringify({ id: sid, cwd: dir }), dir);
        }
      } finally {
        db.close();
      }

      await expect(
        invokeJobsPython(winExt, { action: 'cancel', session: 'session-cwd-file' })
      ).rejects.toThrow('Python continuation revocation unconfirmed');
      await expect(
        invokeJobsPython(winExt, { action: 'cancel', session: 'session-cwd-broken-reparse' })
      ).rejects.toThrow('Python continuation revocation unconfirmed');
      await expect(
        invokeJobsPython(winExt, { action: 'cancel', session: 'session-cwd-benign-enoent' })
      ).resolves.toBeUndefined();

      // 3) .particraft/python/tasks replaced with symlink/junction to an EMPTY external directory
      // must fail closed in both lease-less (external) and leased (local) cancel paths!
      const outsideEmptyTasksDir = path.join(tmpRoot, 'outside-empty-tasks-dir');
      fs.mkdirSync(outsideEmptyTasksDir, { recursive: true });

      const wsEmptyHijack = repo.prepare(projDir);
      const sessionEmptyHijack = 'session-empty-tasks-reparse';
      repo.bind(wsEmptyHijack.path, sessionEmptyHijack);
      const pythonRoot = path.join(wsEmptyHijack.path, '.particraft', 'python');
      fs.mkdirSync(pythonRoot, { recursive: true });
      fs.symlinkSync(
        outsideEmptyTasksDir,
        path.join(pythonRoot, 'tasks'),
        process.platform === 'win32' ? 'junction' : 'dir'
      );

      await expect(
        invokeJobsPython(winExt, { action: 'cancel', session: sessionEmptyHijack })
      ).rejects.toThrow('Python continuation revocation unconfirmed');

      const winLocal = createMockWindow(72, `#/pair?resumeSessionId=${sessionEmptyHijack}`);
      attachLocalAgentLease(72, projectsRoot);
      await expect(
        invokeJobsPython(winLocal, { action: 'cancel', session: sessionEmptyHijack })
      ).rejects.toThrow('Python continuation revocation unconfirmed');

      await closeWindow(winExt);
      await closeWindow(winLocal);
    }, 25000);
  }
);
