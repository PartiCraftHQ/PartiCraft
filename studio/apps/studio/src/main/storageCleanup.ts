import { lstat, readdir, rm } from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import log from '../utils/logger';

export interface StorageCleanupOptions {
  userDataDir: string;
  tempDir?: string;
  registeredProjectRoots?: string[];
  nowMs?: number;
  portableMaxAgeMs?: number;
  dictationMaxAgeMs?: number;
  projectTempMaxAgeMs?: number;
}

export interface StorageCleanupReport {
  removedPaths: string[];
  skippedPaths: string[];
}

const DEFAULT_PORTABLE_MAX_AGE_MS = 2 * 60 * 60 * 1000; // 2 hours
const DEFAULT_DICTATION_MAX_AGE_MS = 24 * 60 * 60 * 1000; // 24 hours
const DEFAULT_PROJECT_TEMP_MAX_AGE_MS = 6 * 60 * 60 * 1000; // 6 hours
const ORPHAN_PROJECT_PREFIXES = ['.precision-cad-', '.cad-asset-', '.import-', '.exchange-'];

function normalizePathKey(target: string): string {
  const resolved = path.resolve(target);
  return process.platform === 'win32' ? resolved.toLowerCase() : resolved;
}

async function removeIfStale(
  targetPath: string,
  nowMs: number,
  maxAgeMs: number,
  report: StorageCleanupReport
): Promise<void> {
  try {
    const stat = await lstat(targetPath);
    if (stat.isSymbolicLink()) {
      report.skippedPaths.push(targetPath);
      return;
    }
    const ageMs = nowMs - stat.mtimeMs;
    if (ageMs < maxAgeMs) {
      report.skippedPaths.push(targetPath);
      return;
    }
    await rm(targetPath, { recursive: true, force: true });
    report.removedPaths.push(targetPath);
  } catch {
    report.skippedPaths.push(targetPath);
  }
}

async function sweepProjectTempDirs(
  rootDir: string,
  nowMs: number,
  maxAgeMs: number,
  report: StorageCleanupReport,
  depth = 0
): Promise<void> {
  if (depth > 3) return;
  let entries;
  try {
    entries = await readdir(rootDir, { withFileTypes: true });
  } catch {
    return;
  }
  for (const entry of entries) {
    if (entry.isSymbolicLink()) continue;
    const fullPath = path.join(rootDir, entry.name);
    if (ORPHAN_PROJECT_PREFIXES.some((prefix) => entry.name.startsWith(prefix))) {
      await removeIfStale(fullPath, nowMs, maxAgeMs, report);
      continue;
    }
    if (
      entry.isDirectory() &&
      depth < 3 &&
      (entry.name === 'conversations' ||
        entry.name.startsWith('对话-') ||
        entry.name === '.particraft' ||
        entry.name === 'cad')
    ) {
      await sweepProjectTempDirs(fullPath, nowMs, maxAgeMs, report, depth + 1);
    }
  }
}

export async function runStorageCleanup(
  options: StorageCleanupOptions
): Promise<StorageCleanupReport> {
  const report: StorageCleanupReport = { removedPaths: [], skippedPaths: [] };
  const nowMs = options.nowMs ?? Date.now();
  const portableMaxAgeMs = options.portableMaxAgeMs ?? DEFAULT_PORTABLE_MAX_AGE_MS;
  const dictationMaxAgeMs = options.dictationMaxAgeMs ?? DEFAULT_DICTATION_MAX_AGE_MS;
  const projectTempMaxAgeMs = options.projectTempMaxAgeMs ?? DEFAULT_PROJECT_TEMP_MAX_AGE_MS;
  const registeredRoots = new Set(
    (options.registeredProjectRoots ?? []).map((root) => normalizePathKey(root))
  );

  // 1. Clean stale portable-projects/save-* and unregistered mount-* directories
  const portableRoot = path.join(options.userDataDir, 'portable-projects');
  try {
    const entries = await readdir(portableRoot, { withFileTypes: true });
    for (const entry of entries) {
      if (!entry.isDirectory() || entry.isSymbolicLink()) continue;
      const fullPath = path.join(portableRoot, entry.name);
      if (entry.name.startsWith('save-')) {
        await removeIfStale(fullPath, nowMs, portableMaxAgeMs, report);
      } else if (entry.name.startsWith('mount-')) {
        if (!registeredRoots.has(normalizePathKey(fullPath))) {
          await removeIfStale(fullPath, nowMs, portableMaxAgeMs, report);
        } else {
          report.skippedPaths.push(fullPath);
        }
      }
    }
  } catch {
    // Directory may not exist yet
  }

  // 2. Clean stale dictation temp files/dirs in OS temp dir
  const tempDir = options.tempDir ?? os.tmpdir();
  try {
    const entries = await readdir(tempDir, { withFileTypes: true });
    for (const entry of entries) {
      if (!entry.name.startsWith('particraft-dictation-')) continue;
      await removeIfStale(path.join(tempDir, entry.name), nowMs, dictationMaxAgeMs, report);
    }
  } catch {
    // Ignore temp dir scan failures
  }

  // 3. Clean orphaned atomic-staging temp dirs in registered projects
  for (const projectRoot of options.registeredProjectRoots ?? []) {
    await sweepProjectTempDirs(projectRoot, nowMs, projectTempMaxAgeMs, report, 0);
  }

  return report;
}

export function scheduleStartupStorageCleanup(
  getUserDataDir: () => string,
  getRegisteredProjectRoots: () => string[],
  delayMs = 8000
): NodeJS.Timeout {
  const timer = setTimeout(() => {
    void (async () => {
      try {
        const report = await runStorageCleanup({
          userDataDir: getUserDataDir(),
          registeredProjectRoots: getRegisteredProjectRoots(),
        });
        if (report.removedPaths.length > 0) {
          log.info(
            `[StorageCleanup] Reclaimed ${report.removedPaths.length} stale temp/cache entries`
          );
        }
      } catch (error) {
        log.warn('[StorageCleanup] Background cleanup failed:', error);
      }
    })();
  }, delayMs);
  timer.unref?.();
  return timer;
}
