import * as crypto from 'crypto';
import fs from 'node:fs';
import path from 'node:path';
import { app } from 'electron';
import { appDisplayName, appUserModelId } from '../tianix/bootstrap';

const COMPARE_SEED_FLAG = 'PartiCraft-Compare-Seeded.flag';
const MAX_LOCAL_STORAGE_SEED_BYTES = 10 * 1024 * 1024;
const MAX_TOP_LEVEL_JSON_BYTES = 2 * 1024 * 1024;

interface UserDataOverrideAppLike {
  getPath: (name: 'userData' | 'appData') => string;
  setPath: (name: 'userData', value: string) => void;
}

function measureDirectoryBytesBounded(dir: string, limitBytes: number): number {
  let total = 0;
  const stack = [dir];
  while (stack.length > 0) {
    const current = stack.pop()!;
    let entries: fs.Dirent[];
    try {
      entries = fs.readdirSync(current, { withFileTypes: true });
    } catch {
      continue;
    }
    for (const entry of entries) {
      const fullPath = path.join(current, entry.name);
      if (entry.isDirectory()) {
        stack.push(fullPath);
      } else if (entry.isFile()) {
        try {
          total += fs.statSync(fullPath).size;
          if (total > limitBytes) return total;
        } catch {
          // Skip transient or locked files while estimating size.
        }
      }
    }
  }
  return total;
}

function listNewestVersionedStudioDirs(tianixDir: string): string[] {
  if (!fs.existsSync(tianixDir)) return [];
  try {
    return fs
      .readdirSync(tianixDir, { withFileTypes: true })
      .filter((entry) => entry.isDirectory() && /^studio-v.+$/i.test(entry.name))
      .map((entry) => entry.name)
      .sort((a, b) => b.localeCompare(a, undefined, { numeric: true, sensitivity: 'base' }))
      .map((name) => path.join(tianixDir, name));
  } catch {
    return [];
  }
}

function hasLightSeedableConfig(dir: string): boolean {
  if (!fs.existsSync(dir)) return false;
  if (fs.existsSync(path.join(dir, 'settings.json'))) return true;
  if (fs.existsSync(path.join(dir, 'Partitions', 'particraft', 'Local Storage'))) return true;
  try {
    return fs
      .readdirSync(dir, { withFileTypes: true })
      .some((entry) => entry.isFile() && entry.name.toLowerCase().endsWith('.json'));
  } catch {
    return false;
  }
}

function seedCompareUserDataDir(
  targetDir: string,
  candidates: readonly string[]
): string | null {
  const resolvedTargetLower = path.resolve(targetDir).toLowerCase();
  const seen = new Set<string>([resolvedTargetLower]);
  const sourceDir = candidates.find((candidate) => {
    if (!candidate) return false;
    const resolved = path.resolve(candidate);
    const key = resolved.toLowerCase();
    if (seen.has(key)) return false;
    seen.add(key);
    return hasLightSeedableConfig(resolved);
  });
  if (!sourceDir) return null;

  // 1. Lightweight copy of top-level *.json settings files only (skip large caches).
  try {
    for (const entry of fs.readdirSync(sourceDir, { withFileTypes: true })) {
      if (!entry.isFile() || !entry.name.toLowerCase().endsWith('.json')) continue;
      const srcFile = path.join(sourceDir, entry.name);
      const dstFile = path.join(targetDir, entry.name);
      if (fs.existsSync(dstFile)) continue;
      try {
        if (fs.statSync(srcFile).size <= MAX_TOP_LEVEL_JSON_BYTES) {
          fs.copyFileSync(srcFile, dstFile);
        }
      } catch {
        // Ignore transient locks from a concurrently running baseline client.
      }
    }
  } catch {
    // Directory enumeration errors must never block startup.
  }

  // 2. Copy Partitions/particraft/Local Storage only when <= 10 MiB (never Cache/GPUCache).
  const srcLocalStorage = path.join(sourceDir, 'Partitions', 'particraft', 'Local Storage');
  const dstLocalStorage = path.join(targetDir, 'Partitions', 'particraft', 'Local Storage');
  if (fs.existsSync(srcLocalStorage) && !fs.existsSync(dstLocalStorage)) {
    const sizeBytes = measureDirectoryBytesBounded(
      srcLocalStorage,
      MAX_LOCAL_STORAGE_SEED_BYTES + 1
    );
    if (sizeBytes <= MAX_LOCAL_STORAGE_SEED_BYTES) {
      try {
        fs.mkdirSync(path.dirname(dstLocalStorage), { recursive: true });
        fs.cpSync(srcLocalStorage, dstLocalStorage, { recursive: true, force: false });
      } catch {
        // Ignore transient LevelDB LOCK conflicts when baseline client is open.
      }
    }
  }

  return sourceDir;
}

/**
 * Supports running an isolated comparison instance side-by-side without hitting
 * Electron's single-instance userData lock. Runs immediately after app.setName()
 * and before migrateLegacyRendererPartition() / requestSingleInstanceLock().
 */
export function applyUserDataDirOverride(options?: {
  env?: NodeJS.ProcessEnv;
  electronApp?: UserDataOverrideAppLike;
  seedCandidates?: readonly string[];
}): string | null {
  const env = options?.env ?? process.env;
  const electronApp = options?.electronApp ?? app;
  const rawOverride = env.PARTICRAFT_USER_DATA_DIR?.trim();
  if (!rawOverride) return null;

  const resolvedDir = path.resolve(rawOverride);
  fs.mkdirSync(resolvedDir, { recursive: true });

  const flagFile = path.join(resolvedDir, COMPARE_SEED_FLAG);
  if (!fs.existsSync(flagFile)) {
    let defaultUserData = '';
    let appDataDir = env.APPDATA?.trim() || '';
    try {
      defaultUserData = electronApp.getPath('userData');
    } catch {
      defaultUserData = '';
    }
    if (!appDataDir) {
      try {
        appDataDir = electronApp.getPath('appData');
      } catch {
        appDataDir = '';
      }
    }

    const candidates = options?.seedCandidates ?? [
      ...(defaultUserData ? [defaultUserData] : []),
      ...(appDataDir
        ? [
            ...listNewestVersionedStudioDirs(path.join(appDataDir, 'Tianix')),
            path.join(appDataDir, 'Tianix', 'studio'),
            path.join(appDataDir, 'PartiCraft 1.9.10'),
            path.join(appDataDir, 'PartiCraft'),
          ]
        : []),
    ];

    const seededFrom = seedCompareUserDataDir(resolvedDir, candidates);
    try {
      fs.writeFileSync(
        flagFile,
        `seededAt=${new Date().toISOString()}\nsource=${seededFrom ?? 'none'}\n`,
        'utf8'
      );
    } catch {
      // Non-fatal; never block startup if flag write fails.
    }
  }

  electronApp.setPath('userData', resolvedDir);
  return resolvedDir;
}

// Keep the runtime identity version-qualified so Windows groups taskbar buttons
// and notifications independently when multiple PartiCraft versions coexist.
app.setName(appDisplayName);
app.setAppUserModelId(appUserModelId);
applyUserDataDirOverride();
export { appDisplayName, appUserModelId };
// Machine ownership metadata for background native engines started by MCP.
export const desktopOwner = { instance: crypto.randomUUID(), pid: process.pid };
process.env.PARTICRAFT_DESKTOP_OWNER = desktopOwner.instance;
process.env.PARTICRAFT_DESKTOP_PID = String(desktopOwner.pid);
