import { app, type BrowserWindow } from 'electron';
import { randomUUID } from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import type { AgentTaskOwner } from '../agentServeLeaseRegistry';
import { isAppRendererUrl } from '../desktopFileAccess';
import { JobService } from '../jobs/jobService';
import {
  PythonContinuations,
  type PythonContinuationLease,
} from '../jobs/pythonContinuations';
import type { ManagedJob, PythonCommand } from '../jobs/types';
import type { ProjectRepository } from '../projects/projectRepository';
import type { ConversationWorkspace, ProjectRegistry } from '../projects/types';
import { dataRoot } from '../tianix/bootstrap';
import { JobHost } from '../tianix/jobHost';
import { LocalTaskHost } from '../tianix/localTaskHost';
import { ownedSolverBackends, startSolverService } from '../tianix/solverProcess';
import log from '../utils/logger';
import { agentServeLeases } from './agentProcess';
import { getAppUrl } from './configuration';
import { projectRepository } from './projects';
import { telemetryPulse } from './telemetryPulse';
import { createChat, getRegularWindows, requireRegularRendererWindow } from './windows';

export let jobHost: JobHost;

type WindowFrameLike = {
  url: string;
  isDestroyed?: () => boolean;
  routingId?: number;
  processId?: number;
};

type WindowNavigationState = {
  lease: object | null;
  frameRef: WindowFrameLike | null;
  routingId?: number;
  processId?: number;
  reloadEpoch: number;
  reloading: boolean;
  lastViewedSessionId?: string;
};

type WindowLeaseRecord = {
  lease: object;
  pid: number;
  frameKey: string;
  root: string;
  sessionId: string;
  pinned: boolean;
  source: 'repository' | 'agent-store';
  token: string;
};

function normalizePathKey(targetPath: string): string {
  const resolved = path.resolve(targetPath);
  return process.platform === 'win32' ? resolved.toLowerCase() : resolved;
}

function isValidSessionIdentifier(value: unknown): value is string {
  return (
    typeof value === 'string' &&
    value.length > 0 &&
    value.length <= 256 &&
    value.trim() === value &&
    ![...value].some((character) => character.charCodeAt(0) < 32)
  );
}

function parseTrustedWindowRoute(
  frameUrl: string,
  expectedAppUrl: URL
): { routePath: string; sessionId?: string } | null {
  if (!frameUrl || !isAppRendererUrl(frameUrl, expectedAppUrl)) return null;
  try {
    const parsed = new URL(frameUrl);
    const rawHash = parsed.hash.startsWith('#') ? parsed.hash.slice(1) : parsed.hash;
    const queryIndex = rawHash.indexOf('?');
    const rawPath = (queryIndex >= 0 ? rawHash.slice(0, queryIndex) : rawHash).trim();
    const routePath = !rawPath ? '/' : rawPath.length > 1 ? rawPath.replace(/\/+$/, '') : rawPath;
    const routeSearch = queryIndex >= 0 ? rawHash.slice(queryIndex + 1) : '';
    if (routePath === '/pair') {
      const candidate = new URLSearchParams(routeSearch).get('resumeSessionId') ?? undefined;
      return {
        routePath: '/pair',
        sessionId: isValidSessionIdentifier(candidate) ? candidate : undefined,
      };
    }
    return { routePath };
  } catch {
    return null;
  }
}

const PYTHON_TASK_ID_PATTERN = /^python-[0-9a-f]{32}$/;

type SqliteSessionCacheEntry = {
  versionKey: string;
  query: string | null;
  sessions: Map<string, string | null>;
};

type StoredSessionCwdResult =
  | { found: true; cwd: string; hadReadError: false }
  | { found: false; hadReadError: boolean };

function isRegularNonSymlinkFile(filePath: string): boolean {
  try {
    const stats = fs.lstatSync(filePath);
    return stats.isFile() && !stats.isSymbolicLink();
  } catch {
    return false;
  }
}

function resolveCanonicalDirectory(dirPath: string): string | null {
  try {
    if (!fs.statSync(dirPath).isDirectory()) return null;
    return fs.realpathSync(dirPath);
  } catch {
    return null;
  }
}

function resolveStoredSessionDirectory(
  dirPath: string
): { canonicalDir: string | null; hadError: boolean } {
  let lstat: fs.Stats;
  try {
    lstat = fs.lstatSync(dirPath);
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code !== 'ENOENT') {
      return { canonicalDir: null, hadError: true };
    }
    let cursor = path.dirname(path.resolve(dirPath));
    for (;;) {
      let existsOnDisk = false;
      try {
        fs.lstatSync(cursor);
        existsOnDisk = true;
      } catch (ancestorLstatError) {
        if ((ancestorLstatError as NodeJS.ErrnoException).code !== 'ENOENT') {
          return { canonicalDir: null, hadError: true };
        }
      }
      if (existsOnDisk) {
        try {
          if (!fs.statSync(cursor).isDirectory()) {
            return { canonicalDir: null, hadError: true };
          }
          fs.realpathSync(cursor);
          return { canonicalDir: null, hadError: false };
        } catch {
          return { canonicalDir: null, hadError: true };
        }
      }
      const parent = path.dirname(cursor);
      if (parent === cursor) {
        return { canonicalDir: null, hadError: true };
      }
      cursor = parent;
    }
  }

  try {
    if (!lstat.isDirectory() && !lstat.isSymbolicLink()) {
      return { canonicalDir: null, hadError: true };
    }
    if (!fs.statSync(dirPath).isDirectory()) {
      return { canonicalDir: null, hadError: true };
    }
    return { canonicalDir: fs.realpathSync(dirPath), hadError: false };
  } catch {
    return { canonicalDir: null, hadError: true };
  }
}

function createAgentStoredSessionCwdReader() {
  const sqliteCache = new Map<string, SqliteSessionCacheEntry>();

  const getVersionKey = (dbPath: string): { versionKey: string | null; hadReadError: boolean } => {
    try {
      const lstat = fs.lstatSync(dbPath);
      if (!lstat.isFile() || lstat.isSymbolicLink()) {
        return { versionKey: null, hadReadError: true };
      }
      const mainStat = fs.statSync(dbPath);
      let walPart = '0:0';
      try {
        const walLstat = fs.lstatSync(`${dbPath}-wal`);
        if (!walLstat.isFile() || walLstat.isSymbolicLink()) {
          return { versionKey: null, hadReadError: true };
        }
        walPart = `${walLstat.mtimeMs}:${walLstat.size}`;
      } catch (walError) {
        if ((walError as NodeJS.ErrnoException).code !== 'ENOENT') {
          return { versionKey: null, hadReadError: true };
        }
      }
      return {
        versionKey: `${mainStat.mtimeMs}:${mainStat.size}|${walPart}`,
        hadReadError: false,
      };
    } catch (error) {
      return {
        versionKey: null,
        hadReadError: (error as NodeJS.ErrnoException).code !== 'ENOENT',
      };
    }
  };

  const queryCachedDb = (
    dbPath: string,
    sessionId: string,
    resolveQuery: (db: DatabaseSync) => string | null
  ): { cwd: string | null; hadReadError: boolean } => {
    const { versionKey, hadReadError } = getVersionKey(dbPath);
    if (!versionKey) {
      sqliteCache.delete(dbPath);
      return { cwd: null, hadReadError };
    }

    let entry = sqliteCache.get(dbPath);
    if (entry && entry.versionKey === versionKey) {
      if (entry.query === null) return { cwd: null, hadReadError: false };
      if (entry.sessions.has(sessionId)) {
        return { cwd: entry.sessions.get(sessionId) ?? null, hadReadError: false };
      }
    } else {
      entry = undefined;
    }

    let db: DatabaseSync | undefined;
    try {
      db = new DatabaseSync(dbPath, { readOnly: true });
      const query = entry ? entry.query : resolveQuery(db);
      if (!entry) {
        entry = { versionKey, query, sessions: new Map() };
        sqliteCache.set(dbPath, entry);
      }
      if (!query) return { cwd: null, hadReadError: false };
      const row = db.prepare(query).get(sessionId) as { cwd?: unknown } | undefined;
      const cwd = row && typeof row.cwd === 'string' && row.cwd.trim() ? row.cwd.trim() : null;
      if (entry.sessions.size >= 512) {
        entry.sessions.clear();
      }
      entry.sessions.set(sessionId, cwd);
      return { cwd, hadReadError: false };
    } catch {
      // Transient SQLite busy/corrupted/unreadable error: do not poison the cache.
      sqliteCache.delete(dbPath);
      return { cwd: null, hadReadError: true };
    } finally {
      try {
        db?.close();
      } catch {
        // Ignore close errors on read-only connection.
      }
    }
  };

  return (
    activeDataRoot: string | undefined,
    sessionId: string
  ): StoredSessionCwdResult => {
    if (!activeDataRoot) return { found: false, hadReadError: false };

    const independentDbPath = path.join(activeDataRoot, 'particraft-agent', 'sessions.sqlite3');
    const independent = queryCachedDb(independentDbPath, sessionId, (db) => {
      const hasTable = db
        .prepare("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'conversations'")
        .get();
      if (!hasTable) return null;
      const columns = new Set(
        db
          .prepare('PRAGMA table_info(conversations)')
          .all()
          .map((row) => String((row as { name?: unknown }).name ?? ''))
      );
      return columns.has('cwd')
        ? "SELECT coalesce(nullif(cwd, ''), json_extract(payload, '$.cwd')) AS cwd FROM conversations WHERE id = ?"
        : "SELECT json_extract(payload, '$.cwd') AS cwd FROM conversations WHERE id = ?";
    });
    if (independent.hadReadError) return { found: false, hadReadError: true };
    if (independent.cwd) return { found: true, cwd: independent.cwd, hadReadError: false };

    const legacyDbPath = path.join(activeDataRoot, 'agent', 'data', 'sessions', 'sessions.db');
    const legacy = queryCachedDb(legacyDbPath, sessionId, (db) => {
      const hasTable = db
        .prepare("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'sessions'")
        .get();
      return hasTable ? 'SELECT working_dir AS cwd FROM sessions WHERE id = ?' : null;
    });
    if (legacy.hadReadError) return { found: false, hadReadError: true };
    if (legacy.cwd) return { found: true, cwd: legacy.cwd, hadReadError: false };

    return { found: false, hadReadError: false };
  };
}

function resolveWorkspaceReadOnly(
  repo: ProjectRepository,
  registry: ProjectRegistry,
  canonicalDir: string
): ConversationWorkspace | null {
  if (!isRegularNonSymlinkFile(path.join(canonicalDir, 'conversation.json'))) return null;
  try {
    return typeof repo.resolveReadOnly === 'function'
      ? repo.resolveReadOnly(canonicalDir, registry)
      : repo.resolve(canonicalDir);
  } catch {
    return null;
  }
}

function collectRegisteredConversationDirs(registry: ProjectRegistry): {
  dirs: string[];
  hadReadError: boolean;
} {
  const dirs: string[] = [];
  const seen = new Set<string>();
  let hadReadError = false;

  for (const project of registry.projects) {
    if (!project?.rootPath) continue;
    const canonicalProjectRoot = resolveCanonicalDirectory(project.rootPath);
    if (!canonicalProjectRoot) {
      try {
        fs.lstatSync(project.rootPath);
        hadReadError = true;
      } catch (error) {
        if ((error as NodeJS.ErrnoException).code !== 'ENOENT') hadReadError = true;
      }
      continue;
    }

    const conversationsPath = path.join(canonicalProjectRoot, 'conversations');
    let conversationsRoot: string;
    try {
      if (!fs.statSync(conversationsPath).isDirectory()) continue;
      conversationsRoot = fs.realpathSync(conversationsPath);
    } catch (error) {
      const code = (error as NodeJS.ErrnoException).code;
      if (code !== 'ENOENT' && code !== 'ENOTDIR') hadReadError = true;
      continue;
    }

    let entries: fs.Dirent[];
    try {
      entries = fs.readdirSync(conversationsRoot, { withFileTypes: true });
    } catch {
      hadReadError = true;
      continue;
    }

    for (const entry of entries) {
      if (!entry.isDirectory() && !entry.isSymbolicLink()) continue;
      const canonicalCandidate = resolveCanonicalDirectory(path.join(conversationsRoot, entry.name));
      if (!canonicalCandidate) continue;
      const rel = path.relative(conversationsRoot, canonicalCandidate);
      if (!rel || rel.startsWith('..') || path.isAbsolute(rel) || rel.includes(path.sep)) {
        continue;
      }
      const key = normalizePathKey(canonicalCandidate);
      if (seen.has(key)) continue;
      seen.add(key);
      dirs.push(canonicalCandidate);
    }
  }

  return { dirs, hadReadError };
}

function resolveOwnerConversationWorkspace(
  repo: ProjectRepository,
  registry: ProjectRegistry,
  workingDir: string
): ConversationWorkspace | null {
  if (!workingDir) return null;
  const canonicalDir = resolveCanonicalDirectory(workingDir);
  if (!canonicalDir) return null;
  const resolved = resolveWorkspaceReadOnly(repo, registry, canonicalDir);
  return resolved && isValidSessionIdentifier(resolved.sessionId) ? resolved : null;
}

function resolveVerifiedSessionWorkspace(
  repo: ProjectRepository,
  registry: ProjectRegistry,
  sessionId: string,
  activeDataRoot: string | undefined,
  readAgentStoredSessionCwd: (
    dataRootPath: string | undefined,
    id: string
  ) => StoredSessionCwdResult
): { root: string; sessionId: string; source: 'repository' | 'agent-store' } | undefined {
  const matches: ConversationWorkspace[] = [];
  for (const canonicalCandidate of collectRegisteredConversationDirs(registry).dirs) {
    const ws = resolveWorkspaceReadOnly(repo, registry, canonicalCandidate);
    if (ws?.sessionId === sessionId) {
      matches.push(ws);
      if (matches.length > 1) return undefined;
    }
  }

  // Trusted main-process ProjectRepository is authoritative when uniquely matched:
  // avoid opening sessions.sqlite3 on every poll.
  if (matches.length === 1) {
    return { root: matches[0].path, sessionId, source: 'repository' };
  }

  const stored = readAgentStoredSessionCwd(activeDataRoot, sessionId);
  if (stored.found && path.isAbsolute(stored.cwd)) {
    const canonicalCwd = resolveCanonicalDirectory(stored.cwd);
    if (canonicalCwd && !fs.existsSync(path.join(canonicalCwd, 'conversation.json'))) {
      return { root: canonicalCwd, sessionId, source: 'agent-store' };
    }
  }

  return undefined;
}

function verifyExistingLeaseWorkspace(
  record: WindowLeaseRecord,
  repo: ProjectRepository,
  registry: ProjectRegistry
): boolean {
  const canonicalRoot = resolveCanonicalDirectory(record.root);
  if (!canonicalRoot || normalizePathKey(canonicalRoot) !== normalizePathKey(record.root)) {
    return false;
  }
  if (record.source === 'repository') {
    const ws = resolveWorkspaceReadOnly(repo, registry, canonicalRoot);
    return Boolean(
      ws &&
        ws.sessionId === record.sessionId &&
        normalizePathKey(ws.path) === normalizePathKey(canonicalRoot)
    );
  }
  return !fs.existsSync(path.join(canonicalRoot, 'conversation.json'));
}

function inspectWorkspaceForPendingOrCorruptedSessionTasks(
  workspace: string,
  sessionId: string,
  workspaceSessionId: string | undefined
): boolean {
  const ownedByTargetOrUnknown = !workspaceSessionId || workspaceSessionId === sessionId;
  let canonicalWorkspace: string;
  try {
    canonicalWorkspace = fs.realpathSync(workspace);
  } catch {
    return ownedByTargetOrUnknown;
  }

  const expectedTasksRoot = path.join(canonicalWorkspace, '.particraft', 'python', 'tasks');
  const tasksRoot = expectedTasksRoot;
  let taskEntries: string[];
  try {
    taskEntries = fs.readdirSync(tasksRoot);
  } catch (error) {
    const code = (error as NodeJS.ErrnoException).code;
    if (code === 'ENOENT') {
      for (const segment of [
        path.join(canonicalWorkspace, '.particraft'),
        path.join(canonicalWorkspace, '.particraft', 'python'),
        expectedTasksRoot,
      ]) {
        try {
          const segStat = fs.lstatSync(segment);
          if (segStat.isSymbolicLink() || !segStat.isDirectory()) {
            return true;
          }
        } catch (segError) {
          return (segError as NodeJS.ErrnoException).code !== 'ENOENT' && ownedByTargetOrUnknown;
        }
      }
      return false;
    }
    return code === 'ENOTDIR' ? true : ownedByTargetOrUnknown;
  }

  try {
    const tasksRootLstat = fs.lstatSync(tasksRoot);
    const realTasksRoot = fs.realpathSync(tasksRoot);
    if (
      !tasksRootLstat.isDirectory() ||
      tasksRootLstat.isSymbolicLink() ||
      path.relative(normalizePathKey(expectedTasksRoot), normalizePathKey(realTasksRoot)) !== ''
    ) {
      return true;
    }
  } catch {
    return true;
  }

  for (const task of taskEntries) {
    if (!PYTHON_TASK_ID_PATTERN.test(task)) continue;
    const taskDir = path.join(tasksRoot, task);
    const followUpPath = path.join(taskDir, 'follow_up.json');
    try {
      if (
        fs.lstatSync(taskDir).isSymbolicLink() ||
        path.relative(normalizePathKey(taskDir), normalizePathKey(fs.realpathSync(taskDir))) !== ''
      ) {
        if (ownedByTargetOrUnknown) return true;
        continue;
      }
      const lstat = fs.lstatSync(followUpPath);
      if (
        !lstat.isFile() ||
        lstat.isSymbolicLink() ||
        lstat.size > 1024 * 1024 ||
        path.relative(
          normalizePathKey(followUpPath),
          normalizePathKey(fs.realpathSync(followUpPath))
        ) !== ''
      ) {
        if (ownedByTargetOrUnknown) return true;
        continue;
      }
      const parsed = JSON.parse(fs.readFileSync(followUpPath, 'utf8')) as Record<string, unknown>;
      if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
        if (ownedByTargetOrUnknown) return true;
        continue;
      }
      if (parsed.session_id !== sessionId) continue;
      if (
        parsed.op_id !== task ||
        parsed.kind !== 'project_python' ||
        !Number.isSafeInteger(parsed.intent_revision) ||
        parsed.state !== 'cancelled' ||
        Boolean(parsed.dispatch_committed)
      ) {
        return true;
      }
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code === 'ENOENT') continue;
      if (ownedByTargetOrUnknown) return true;
    }
  }

  return false;
}

function hasPendingOrCorruptedPythonTasksForSession(
  repo: ProjectRepository,
  registry: ProjectRegistry,
  sessionId: string,
  activeDataRoot: string | undefined,
  readAgentStoredSessionCwd: (
    dataRootPath: string | undefined,
    id: string
  ) => StoredSessionCwdResult
): boolean {
  const { dirs, hadReadError } = collectRegisteredConversationDirs(registry);
  if (hadReadError) return true;

  const checkedRoots = new Set<string>();
  let matchedInRepository = 0;

  for (const canonicalCandidate of dirs) {
    checkedRoots.add(normalizePathKey(canonicalCandidate));
    const ws = resolveWorkspaceReadOnly(repo, registry, canonicalCandidate);
    const wsSessionId = ws && isValidSessionIdentifier(ws.sessionId) ? ws.sessionId : undefined;
    if (wsSessionId === sessionId) matchedInRepository += 1;
    if (inspectWorkspaceForPendingOrCorruptedSessionTasks(canonicalCandidate, sessionId, wsSessionId)) {
      return true;
    }
  }

  if (matchedInRepository === 1) return false;

  const stored = readAgentStoredSessionCwd(activeDataRoot, sessionId);
  if (stored.hadReadError) return true;
  if (stored.found && stored.cwd) {
    if (!path.isAbsolute(stored.cwd)) return true;
    const resolvedStoredCwd = resolveStoredSessionDirectory(stored.cwd);
    if (resolvedStoredCwd.hadError) return true;
    if (
      resolvedStoredCwd.canonicalDir &&
      !checkedRoots.has(normalizePathKey(resolvedStoredCwd.canonicalDir)) &&
      inspectWorkspaceForPendingOrCorruptedSessionTasks(
        resolvedStoredCwd.canonicalDir,
        sessionId,
        sessionId
      )
    ) {
      return true;
    }
  }

  return false;
}

function createWindowPythonLeaseResolver() {
  const navStates = new Map<number, WindowNavigationState>();
  const windowBindings = new Map<number, WindowLeaseRecord>();
  const observedWindows = new WeakSet<BrowserWindow>();
  const readAgentStoredSessionCwd = createAgentStoredSessionCwdReader();

  const getOrCreateNavState = (windowId: number): WindowNavigationState => {
    let state = navStates.get(windowId);
    if (!state) {
      state = {
        lease: null,
        frameRef: null,
        reloadEpoch: 0,
        reloading: false,
      };
      navStates.set(windowId, state);
    }
    return state;
  };

  const attachWindowLifecycle = (win: BrowserWindow) => {
    if (observedWindows.has(win)) return;
    observedWindows.add(win);
    const windowId = win.id;

    const resetForReload = (reloading: boolean) => {
      const state = getOrCreateNavState(windowId);
      state.reloadEpoch += 1;
      state.reloading = reloading;
      state.lastViewedSessionId = undefined;
      windowBindings.delete(windowId);
    };

    const dropWindow = () => {
      navStates.delete(windowId);
      windowBindings.delete(windowId);
    };

    if (typeof win.once === 'function') {
      win.once('closed', dropWindow);
    } else if (typeof win.on === 'function') {
      win.on('closed', dropWindow);
    }

    const contents = win.webContents as BrowserWindow['webContents'] & {
      on?: (event: string, listener: (...args: unknown[]) => void) => void;
    };
    if (typeof contents?.on === 'function') {
      contents.on('did-start-navigation', (_event, urlOrDetails, isInPlace, isMainFrame) => {
        if (typeof urlOrDetails === 'object' && urlOrDetails !== null) {
          const details = urlOrDetails as {
            isMainFrame?: boolean;
            isSameDocument?: boolean;
            isInPlace?: boolean;
          };
          if (details.isMainFrame !== false && !details.isSameDocument && !details.isInPlace) {
            resetForReload(true);
          }
          return;
        }
        if (isMainFrame !== false && !isInPlace) {
          resetForReload(true);
        }
      });
      contents.on('did-navigate', (_event, _url, _httpResponseCode, _httpStatusText) => {
        resetForReload(false);
      });
      contents.on('did-fail-load', (_event, _errorCode, _errorDescription, _validatedURL, isMainFrame) => {
        if (isMainFrame !== false) {
          resetForReload(false);
        }
      });
      contents.on('render-process-gone', () => {
        resetForReload(true);
      });
      contents.on('did-navigate-in-page', (_event, url, isMainFrame) => {
        if (isMainFrame === false || typeof url !== 'string') return;
        let expectedUrl: URL;
        try {
          expectedUrl = getAppUrl();
        } catch {
          return;
        }
        const route = parseTrustedWindowRoute(url, expectedUrl);
        if (!route) return;
        const state = getOrCreateNavState(windowId);
        if (route.routePath === '/pair') {
          state.lastViewedSessionId = route.sessionId;
        }
      });
    }
  };

  const validateWindowFrame = (
    win: BrowserWindow,
    lease: object | null,
    expectedAppUrl: URL
  ):
    | {
        route: { routePath: string; sessionId?: string };
        frameKey: string;
        state: WindowNavigationState;
      }
    | undefined => {
    if (win.isDestroyed() || win.webContents?.isDestroyed?.()) {
      navStates.delete(win.id);
      windowBindings.delete(win.id);
      return undefined;
    }
    const mainFrame = win.webContents?.mainFrame as WindowFrameLike | undefined;
    if (!mainFrame || (typeof mainFrame.isDestroyed === 'function' && mainFrame.isDestroyed())) {
      windowBindings.delete(win.id);
      return undefined;
    }

    attachWindowLifecycle(win);
    const state = getOrCreateNavState(win.id);

    if (state.lease !== null && lease !== null && state.lease !== lease) {
      state.reloadEpoch += 1;
      state.reloading = false;
      state.lastViewedSessionId = undefined;
      windowBindings.delete(win.id);
    }
    if (
      state.frameRef !== null &&
      (state.frameRef !== mainFrame ||
        state.routingId !== mainFrame.routingId ||
        state.processId !== mainFrame.processId)
    ) {
      state.reloadEpoch += 1;
      state.reloading = false;
      state.lastViewedSessionId = undefined;
      windowBindings.delete(win.id);
    }
    if (lease !== null) {
      state.lease = lease;
    }
    state.frameRef = mainFrame;
    state.routingId = mainFrame.routingId;
    state.processId = mainFrame.processId;

    if (state.reloading) {
      return undefined;
    }

    const route = parseTrustedWindowRoute(mainFrame.url, expectedAppUrl);
    if (!route) {
      windowBindings.delete(win.id);
      return undefined;
    }

    const frameKey = `${mainFrame.processId ?? 0}:${mainFrame.routingId ?? 0}:${state.reloadEpoch}`;
    return { route, frameKey, state };
  };

  const inspectWindowSession = (
    win: BrowserWindow,
    lease: object,
    owner: AgentTaskOwner,
    repo: ProjectRepository,
    registry: ProjectRegistry,
    expectedAppUrl: URL
  ): { sessionId: string; pinned: boolean; frameKey: string } | undefined => {
    const validated = validateWindowFrame(win, lease, expectedAppUrl);
    if (!validated) return undefined;
    const { route, frameKey, state } = validated;

    let sessionId: string | undefined;
    let pinned: boolean;
    if (route.routePath === '/pair') {
      state.lastViewedSessionId = route.sessionId;
      if (!route.sessionId) {
        windowBindings.delete(win.id);
        return undefined;
      }
      sessionId = route.sessionId;
      pinned = true;
    } else if (state.lastViewedSessionId) {
      sessionId = state.lastViewedSessionId;
      pinned = route.routePath !== '/';
    } else {
      const initialWs = resolveOwnerConversationWorkspace(repo, registry, owner.workingDir);
      if (!initialWs?.sessionId) {
        windowBindings.delete(win.id);
        return undefined;
      }
      sessionId = initialWs.sessionId;
      pinned = route.routePath !== '/';
    }

    return { sessionId, pinned, frameKey };
  };

  const isSessionClaimedByOtherWindow = (
    windowId: number,
    targetSessionId: string,
    regularWindows: BrowserWindow[],
    repo: ProjectRepository,
    registry: ProjectRegistry,
    expectedAppUrl: URL
  ): boolean => {
    for (const otherWin of regularWindows) {
      if (otherWin.id === windowId) continue;
      if (otherWin.isDestroyed() || otherWin.webContents?.isDestroyed?.()) {
        navStates.delete(otherWin.id);
        windowBindings.delete(otherWin.id);
        continue;
      }

      const otherFrame = otherWin.webContents?.mainFrame as WindowFrameLike | undefined;
      if (
        otherFrame &&
        !(typeof otherFrame.isDestroyed === 'function' && otherFrame.isDestroyed())
      ) {
        const otherRoute = parseTrustedWindowRoute(otherFrame.url, expectedAppUrl);
        if (otherRoute?.routePath === '/pair' && otherRoute.sessionId === targetSessionId) {
          return true;
        }
      }

      const otherRecord = windowBindings.get(otherWin.id);
      if (!otherRecord) continue;
      const otherLease = agentServeLeases.get(otherWin.id);
      const otherOwner = agentServeLeases.continuationOwner(otherWin.id);
      if (!otherLease || !otherOwner) {
        windowBindings.delete(otherWin.id);
        continue;
      }
      const otherInspection = inspectWindowSession(
        otherWin,
        otherLease,
        otherOwner,
        repo,
        registry,
        expectedAppUrl
      );
      if (
        !otherInspection ||
        otherLease !== otherRecord.lease ||
        otherOwner.pid !== otherRecord.pid ||
        otherInspection.frameKey !== otherRecord.frameKey ||
        otherInspection.sessionId !== otherRecord.sessionId
      ) {
        windowBindings.delete(otherWin.id);
        continue;
      }
      otherRecord.pinned = otherInspection.pinned;
      if (otherRecord.sessionId === targetSessionId && otherRecord.pinned) {
        return true;
      }
    }
    return false;
  };

  const resolveLease = (
    windowId: number,
    command?: PythonCommand
  ): PythonContinuationLease | undefined => {
    const regularWindows = getRegularWindows();
    const win = regularWindows.find((candidate) => candidate.id === windowId);
    const lease = agentServeLeases.get(windowId);
    const owner = agentServeLeases.continuationOwner(windowId);
    if (!win || !lease || !owner || !Number.isSafeInteger(owner.pid) || owner.pid <= 0) {
      windowBindings.delete(windowId);
      if (!win) navStates.delete(windowId);
      return undefined;
    }

    let expectedAppUrl: URL;
    try {
      expectedAppUrl = getAppUrl();
    } catch {
      windowBindings.delete(windowId);
      return undefined;
    }

    const repo = projectRepository();
    const registry = typeof repo.list === 'function' ? repo.list() : { projects: [] };
    const inspection = inspectWindowSession(win, lease, owner, repo, registry, expectedAppUrl);

    if (command?.action === 'cancel') {
      if (!isValidSessionIdentifier(command.session)) {
        return undefined;
      }
      const requestedSessionId = command.session;
      if (!inspection || inspection.sessionId !== requestedSessionId) {
        const validated = validateWindowFrame(win, lease, expectedAppUrl);
        if (!validated) return undefined;
        if (
          isSessionClaimedByOtherWindow(
            windowId,
            requestedSessionId,
            regularWindows,
            repo,
            registry,
            expectedAppUrl
          )
        ) {
          return undefined;
        }
        const verified = resolveVerifiedSessionWorkspace(
          repo,
          registry,
          requestedSessionId,
          dataRoot,
          readAgentStoredSessionCwd
        );
        if (!verified) return undefined;
        return {
          root: verified.root,
          sessionId: verified.sessionId,
          pid: owner.pid,
          token: `cancel:${validated.frameKey}:${verified.sessionId}`,
          frameKey: validated.frameKey,
        };
      }
    }

    if (!inspection) {
      windowBindings.delete(windowId);
      return undefined;
    }

    for (const [otherId, otherRecord] of [...windowBindings.entries()]) {
      if (otherId === windowId) continue;
      const otherWin = regularWindows.find((candidate) => candidate.id === otherId);
      const otherLease = agentServeLeases.get(otherId);
      const otherOwner = agentServeLeases.continuationOwner(otherId);
      if (!otherWin || !otherLease || !otherOwner) {
        windowBindings.delete(otherId);
        if (!otherWin) navStates.delete(otherId);
        continue;
      }
      const otherInspection = inspectWindowSession(
        otherWin,
        otherLease,
        otherOwner,
        repo,
        registry,
        expectedAppUrl
      );
      if (
        !otherInspection ||
        otherLease !== otherRecord.lease ||
        otherOwner.pid !== otherRecord.pid ||
        otherInspection.frameKey !== otherRecord.frameKey ||
        otherInspection.sessionId !== otherRecord.sessionId
      ) {
        windowBindings.delete(otherId);
        continue;
      }
      otherRecord.pinned = otherInspection.pinned;
      if (otherRecord.sessionId === inspection.sessionId) {
        if (otherRecord.pinned || !inspection.pinned) {
          if (windowBindings.get(windowId)?.sessionId === inspection.sessionId) {
            windowBindings.delete(windowId);
          }
          return undefined;
        }
        windowBindings.delete(otherId);
      }
    }

    const existing = windowBindings.get(windowId);
    if (
      existing &&
      existing.lease === lease &&
      existing.pid === owner.pid &&
      existing.frameKey === inspection.frameKey &&
      existing.sessionId === inspection.sessionId
    ) {
      if (!verifyExistingLeaseWorkspace(existing, repo, registry)) {
        windowBindings.delete(windowId);
        return undefined;
      }
      existing.pinned = inspection.pinned;
      return {
        root: existing.root,
        sessionId: existing.sessionId,
        pid: existing.pid,
        token: existing.token,
        frameKey: existing.frameKey,
      };
    }

    const verified = resolveVerifiedSessionWorkspace(
      repo,
      registry,
      inspection.sessionId,
      dataRoot,
      readAgentStoredSessionCwd
    );
    if (!verified) {
      windowBindings.delete(windowId);
      return undefined;
    }

    const nextRecord: WindowLeaseRecord = {
      lease,
      pid: owner.pid,
      frameKey: inspection.frameKey,
      root: verified.root,
      sessionId: verified.sessionId,
      pinned: inspection.pinned,
      source: verified.source,
      token: randomUUID(),
    };
    windowBindings.set(windowId, nextRecord);
    return {
      root: nextRecord.root,
      sessionId: nextRecord.sessionId,
      pid: nextRecord.pid,
      token: nextRecord.token,
      frameKey: nextRecord.frameKey,
    };
  };

  const confirmNoPendingTasksForCancel = (windowId: number, sessionId: string): boolean => {
    if (!isValidSessionIdentifier(sessionId)) return false;
    const regularWindows = getRegularWindows();
    const win = regularWindows.find((candidate) => candidate.id === windowId);
    if (!win) {
      navStates.delete(windowId);
      windowBindings.delete(windowId);
      return false;
    }

    let expectedAppUrl: URL;
    try {
      expectedAppUrl = getAppUrl();
    } catch {
      return false;
    }

    const lease = agentServeLeases.get(windowId);
    if (!validateWindowFrame(win, lease, expectedAppUrl)) {
      return false;
    }

    const repo = projectRepository();
    const registry = typeof repo.list === 'function' ? repo.list() : { projects: [] };
    if (
      isSessionClaimedByOtherWindow(
        windowId,
        sessionId,
        regularWindows,
        repo,
        registry,
        expectedAppUrl
      )
    ) {
      return false;
    }

    return !hasPendingOrCorruptedPythonTasksForSession(
      repo,
      registry,
      sessionId,
      dataRoot,
      readAgentStoredSessionCwd
    );
  };

  return { resolveLease, confirmNoPendingTasksForCancel };
}

async function recordLocalSolve(service: JobService, job: ManagedJob) {
  if (job.backend !== 'mpm' || !['completed', 'succeeded'].includes(job.status) ||
      !telemetryPulse.canReportSolve() || !ownedSolverBackends().includes('mpm')) return;
  // The gateway exposes a verified frozen input only on local job detail.
  const { input_path } = await service.detail(job);
  if (!input_path || !telemetryPulse.canReportSolve()) return;
  const snapshot = JSON.parse(await fs.promises.readFile(input_path, 'utf8'));
  const { mpm, fluid, coupling, rigids, stages } = (snapshot.document ?? snapshot).parameters;
  const udf = mpm?.material?.custom || fluid?.material?.custom || coupling?.custom ||
    mpm?.regions?.some((r: { material?: { custom?: unknown } }) => r.material?.custom) ||
    rigids?.some((r: { motion?: { controller?: unknown } }) => r.motion?.controller);
  const quasiStatic = mpm?.quasi_static || stages?.some((s: { quasi_static?: boolean }) => s.quasi_static);
  const solverMode = udf ? 'udf' : mpm && fluid ? 'coupled' : fluid ? 'fluid'
    : rigids?.length || mpm?.contact?.enabled ? 'contact'
    : mpm ? (quasiStatic ? 'solid_quasistatic' : 'solid_dynamic') : undefined;
  telemetryPulse.recordSolveCompleted(solverMode);
}

export function initializeJobs() {
  const jobService = new JobService(projectRepository);
  const { resolveLease, confirmNoPendingTasksForCancel } = createWindowPythonLeaseResolver();
  jobService.python = new PythonContinuations(resolveLease, { confirmNoPendingTasksForCancel });
  const jobIcon = app.isPackaged
    ? path.join(process.resourcesPath, 'images/particraft.ico')
    : path.join(app.getAppPath(), 'src/images/particraft.ico');
  jobHost = new JobHost(
    jobService,
    requireRegularRendererWindow,
    getRegularWindows,
    async () => {
      if (!getRegularWindows().length) await createChat(app);
    },
    jobIcon,
    ownedSolverBackends,
    new LocalTaskHost(
      (windowId) => agentServeLeases.taskOwners(windowId),
      () =>
        projectRepository()
          .list()
          .projects.map((project) => project.rootPath)
    ),
    startSolverService
  );
  // Concurrent callers share one monitor refresh and one set of status transitions.
  const { monitor } = jobHost;
  const refresh = monitor.refresh.bind(monitor);
  let observed: ReturnType<typeof refresh> | undefined;
  monitor.refresh = () => {
    const pending = refresh();
    if (pending !== observed) {
      observed = pending;
      void pending.then(({ completed }) => {
        for (const job of completed) void recordLocalSolve(jobService, job).catch(() => {});
      }).catch(() => {});
    }
    return pending;
  };
  app
    .whenReady()
    .then(() => startSolverService())
    .then(() => jobHost.start())
    .catch((error) => {
      log.error('作业服务连接失败，启动后台监控等待自动重连', error);
      jobHost.start();
    });
}
