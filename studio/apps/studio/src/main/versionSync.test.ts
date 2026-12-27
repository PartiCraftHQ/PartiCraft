import fs from 'node:fs';
import { createRequire } from 'node:module';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { afterEach, describe, expect, it } from 'vitest';
import {
  buildAppDisplayName,
  buildAppUserModelId,
  formatAppVersionTag,
  normalizeAppVersion,
  toAumidVersionToken,
  toSafeVersionToken,
} from '../utils/appVersion';

const require = createRequire(import.meta.url);
const currentDir = path.dirname(fileURLToPath(import.meta.url));
const studioDir = path.resolve(currentDir, '../..');
const solverVersionPath = path.resolve(studioDir, '../../../unified-mpm-solver/VERSION');
const publicContractVersionPath = path.resolve(studioDir, '../../contracts/solver_public/VERSION');
const studioPackagePath = path.join(studioDir, 'package.json');
const forgeConfigPath = path.join(studioDir, 'forge.config.ts');
const tempDirs: string[] = [];

function readNormalizedVersion(filePath: string): string {
  return fs
    .readFileSync(filePath, 'utf8')
    .trim()
    .replace(/^[vV]/, '');
}

function loadFreshForgeConfig(envOverrides?: Record<string, string | undefined>) {
  const saved: Record<string, string | undefined> = {};
  if (envOverrides) {
    for (const [key, value] of Object.entries(envOverrides)) {
      saved[key] = process.env[key];
      if (value === undefined) delete process.env[key];
      else process.env[key] = value;
    }
  }
  const resolvedPath = require.resolve(forgeConfigPath);
  delete require.cache[resolvedPath];
  try {
    return require(resolvedPath) as {
      packagerConfig: {
        name: string;
        asar: boolean;
        appBundleId: string;
        appVersion: string;
        buildVersion: string;
        win32metadata?: {
          ProductName?: string;
          FileDescription?: string;
        };
        afterCopy?: Array<
          (
            buildPath: string,
            electronVersion: string,
            platform: string,
            arch: string,
            done?: (err?: Error) => void
          ) => Promise<void> | void
        >;
      };
      plugins?: Array<{
        name?: string;
        fusesConfig?: Record<string | number, unknown>;
      }>;
    };
  } finally {
    delete require.cache[resolvedPath];
    if (envOverrides) {
      for (const [key, value] of Object.entries(saved)) {
        if (value === undefined) delete process.env[key];
        else process.env[key] = value;
      }
    }
  }
}

function makeTempDir(prefix: string): string {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), prefix));
  tempDirs.push(dir);
  return dir;
}

afterEach(() => {
  while (tempDirs.length) {
    fs.rmSync(tempDirs.pop()!, { recursive: true, force: true });
  }
});

describe('single-source desktop app version sync', () => {
  it('keeps apps/studio/package.json aligned with contracts/solver_public/VERSION (and sibling solver VERSION when present)', () => {
    expect(fs.existsSync(publicContractVersionPath)).toBe(true);
    const contractVersion = readNormalizedVersion(publicContractVersionPath);
    const studioPkg = JSON.parse(fs.readFileSync(studioPackagePath, 'utf8')) as {
      version: string;
    };
    expect(studioPkg.version).toBe(contractVersion);
    if (fs.existsSync(solverVersionPath)) {
      expect(readNormalizedVersion(solverVersionPath)).toBe(contractVersion);
    }
  });

  it('prefers contracts/solver_public/VERSION for standalone open-source builds without a sibling unified-mpm-solver directory', () => {
    const { resolveCanonicalVersionFile, resolveProductVersion, syncStudioPackageVersion } =
      require(path.join(studioDir, 'scripts/prepare-mpm-desktop.cjs')) as {
        resolveCanonicalVersionFile: (
          solverFile?: string,
          contractFile?: string,
          env?: NodeJS.ProcessEnv
        ) => string;
        resolveProductVersion: (options?: {
          contractFile?: string;
          solverFile?: string;
          env?: NodeJS.ProcessEnv;
          fallbackVersion?: string | null;
        }) => string | null;
        syncStudioPackageVersion: (
          versionFile?: string,
          packageFile?: string
        ) => { synced: boolean; version: string | null };
      };

    const dir = makeTempDir('particraft-version-standalone-');
    const missingSolverVersion = path.join(dir, 'unified-mpm-solver', 'VERSION');
    const contractVersion = path.join(dir, 'contracts', 'solver_public', 'VERSION');
    const pkgFile = path.join(dir, 'package.json');
    fs.mkdirSync(path.dirname(contractVersion), { recursive: true });
    fs.writeFileSync(contractVersion, '1.9.16\n', 'utf8');
    fs.writeFileSync(
      pkgFile,
      '{\n  "name": "@tianix/studio",\n  "version": "1.9.10",\n  "private": true\n}\n',
      'utf8'
    );

    const resolvedStandalone = resolveCanonicalVersionFile(
      missingSolverVersion,
      contractVersion,
      {}
    );
    expect(resolvedStandalone).toBe(contractVersion);
    expect(
      resolveProductVersion({
        contractFile: contractVersion,
        solverFile: missingSolverVersion,
        env: {},
      })
    ).toBe('1.9.16');
    expect(syncStudioPackageVersion(resolvedStandalone, pkgFile)).toEqual({
      synced: true,
      version: '1.9.16',
    });
    expect(JSON.parse(fs.readFileSync(pkgFile, 'utf8')).version).toBe('1.9.16');

    // When a sibling solver VERSION matches, contracts/solver_public/VERSION remains the primary source.
    fs.mkdirSync(path.dirname(missingSolverVersion), { recursive: true });
    fs.writeFileSync(missingSolverVersion, '1.9.16\n', 'utf8');
    expect(resolveCanonicalVersionFile(missingSolverVersion, contractVersion, {})).toBe(
      contractVersion
    );
    expect(
      resolveProductVersion({
        contractFile: contractVersion,
        solverFile: missingSolverVersion,
        env: { PARTICRAFT_INTERNAL_RELEASE_CHECK: '1' },
      })
    ).toBe('1.9.16');
  });

  it('throws on version mismatch or missing sibling solver VERSION when PARTICRAFT_INTERNAL_RELEASE_CHECK=1 (and allows explicit opt-out with =0)', () => {
    const { resolveCanonicalVersionFile, resolveProductVersion } = require(
      path.join(studioDir, 'scripts/prepare-mpm-desktop.cjs')
    ) as {
      resolveCanonicalVersionFile: (
        solverFile?: string,
        contractFile?: string,
        env?: NodeJS.ProcessEnv
      ) => string;
      resolveProductVersion: (options?: {
        contractFile?: string;
        solverFile?: string;
        env?: NodeJS.ProcessEnv;
        fallbackVersion?: string | null;
      }) => string | null;
    };

    const dir = makeTempDir('particraft-version-internal-check-');
    const solverVersion = path.join(dir, 'unified-mpm-solver', 'VERSION');
    const contractVersion = path.join(dir, 'contracts', 'solver_public', 'VERSION');
    fs.mkdirSync(path.dirname(contractVersion), { recursive: true });
    fs.writeFileSync(contractVersion, '1.9.16\n', 'utf8');

    // Missing sibling VERSION fails under PARTICRAFT_INTERNAL_RELEASE_CHECK=1
    expect(() =>
      resolveProductVersion({
        contractFile: contractVersion,
        solverFile: solverVersion,
        env: { PARTICRAFT_INTERNAL_RELEASE_CHECK: '1' },
      })
    ).toThrow(/PARTICRAFT_INTERNAL_RELEASE_CHECK=1 failed.*sibling solver VERSION/i);

    // Mismatched sibling VERSION fails under PARTICRAFT_INTERNAL_RELEASE_CHECK=1 and default dual-repo check
    fs.mkdirSync(path.dirname(solverVersion), { recursive: true });
    fs.writeFileSync(solverVersion, '1.9.17\n', 'utf8');
    expect(() =>
      resolveProductVersion({
        contractFile: contractVersion,
        solverFile: solverVersion,
        env: { PARTICRAFT_INTERNAL_RELEASE_CHECK: '1' },
      })
    ).toThrow(/VERSION mismatch/i);
    expect(() => resolveCanonicalVersionFile(solverVersion, contractVersion, {})).toThrow(
      /VERSION mismatch/i
    );

    // Explicit opt-out (=0) ignores sibling solver VERSION for standalone open-source checks
    expect(
      resolveProductVersion({
        contractFile: contractVersion,
        solverFile: solverVersion,
        env: { PARTICRAFT_INTERNAL_RELEASE_CHECK: '0' },
      })
    ).toBe('1.9.16');
    expect(
      resolveCanonicalVersionFile(solverVersion, contractVersion, {
        PARTICRAFT_INTERNAL_RELEASE_CHECK: '0',
      })
    ).toBe(contractVersion);
  });

  it('syncStudioPackageVersion updates stale package.json and is idempotent', () => {
    const { syncStudioPackageVersion } = require(
      path.join(studioDir, 'scripts/prepare-mpm-desktop.cjs')
    ) as {
      syncStudioPackageVersion: (
        versionFile?: string,
        packageFile?: string
      ) => { synced: boolean; version: string | null };
    };

    const dir = makeTempDir('particraft-version-sync-');
    const verFile = path.join(dir, 'VERSION');
    const pkgFile = path.join(dir, 'package.json');
    fs.writeFileSync(verFile, 'v1.9.4\n', 'utf8');
    fs.writeFileSync(
      pkgFile,
      '{\n  "name": "@tianix/studio",\n  "version": "1.8.6",\n  "private": true\n}\n',
      'utf8'
    );

    const first = syncStudioPackageVersion(verFile, pkgFile);
    expect(first).toEqual({ synced: true, version: '1.9.4' });
    expect(JSON.parse(fs.readFileSync(pkgFile, 'utf8')).version).toBe('1.9.4');

    const second = syncStudioPackageVersion(verFile, pkgFile);
    expect(second).toEqual({ synced: false, version: '1.9.4' });
  });

  it('forge.config.ts defaults to open frontend directory mode with synced ASAR fuses and rewrites staged package.json', async () => {
    const { FuseV1Options } = require('@electron/fuses') as {
      FuseV1Options: {
        EnableEmbeddedAsarIntegrityValidation: number;
        OnlyLoadAppFromAsar: number;
      };
    };
    const expectedVersion = fs.existsSync(solverVersionPath)
      ? readNormalizedVersion(solverVersionPath)
      : readNormalizedVersion(publicContractVersionPath);

    const forgeConfig = loadFreshForgeConfig({ PARTICRAFT_OPEN_FRONTEND: undefined });
    const fusesPlugin = forgeConfig.plugins?.find((plugin) => plugin.fusesConfig !== undefined);

    expect(forgeConfig.packagerConfig.name).toBe('PartiCraft');
    expect(forgeConfig.packagerConfig.asar).toBe(false);
    expect(fusesPlugin?.fusesConfig?.[FuseV1Options.EnableEmbeddedAsarIntegrityValidation]).toBe(
      false
    );
    expect(fusesPlugin?.fusesConfig?.[FuseV1Options.OnlyLoadAppFromAsar]).toBe(false);
    expect(forgeConfig.packagerConfig.appBundleId).toBe(
      buildAppUserModelId(expectedVersion, false)
    );
    expect(forgeConfig.packagerConfig.appVersion).toBe(expectedVersion);
    expect(forgeConfig.packagerConfig.buildVersion).toBe(expectedVersion);
    expect(forgeConfig.packagerConfig.win32metadata?.ProductName).toBe(
      `PartiCraft v${expectedVersion}`
    );
    expect(forgeConfig.packagerConfig.win32metadata?.FileDescription).toBe(
      `PartiCraft Simulation Studio v${expectedVersion}`
    );
    expect(forgeConfig.packagerConfig.afterCopy?.length).toBeGreaterThan(0);

    const legacyAsarConfig = loadFreshForgeConfig({ PARTICRAFT_OPEN_FRONTEND: '0' });
    const legacyFusesPlugin = legacyAsarConfig.plugins?.find(
      (plugin) => plugin.fusesConfig !== undefined
    );
    expect(legacyAsarConfig.packagerConfig.asar).toBe(true);
    expect(
      legacyFusesPlugin?.fusesConfig?.[FuseV1Options.EnableEmbeddedAsarIntegrityValidation]
    ).toBe(true);
    expect(legacyFusesPlugin?.fusesConfig?.[FuseV1Options.OnlyLoadAppFromAsar]).toBe(true);

    const staging = makeTempDir('particraft-forge-staging-');
    const stagedPkg = path.join(staging, 'package.json');
    fs.writeFileSync(
      stagedPkg,
      JSON.stringify({ name: '@tianix/studio', version: '1.8.6' }, null, 2) + '\n',
      'utf8'
    );

    const hook = forgeConfig.packagerConfig.afterCopy![0]!;
    await new Promise<void>((resolve, reject) => {
      hook(staging, '42.3.3', 'win32', 'x64', (err) => {
        if (err) reject(err);
        else resolve();
      });
    });

    expect(JSON.parse(fs.readFileSync(stagedPkg, 'utf8')).version).toBe(expectedVersion);
  });

  it('formats version tags, safe directory tokens, display names, and Windows AUMIDs per cross-package contract', () => {
    expect(normalizeAppVersion('v1.9.3')).toBe('1.9.3');
    expect(normalizeAppVersion('VV2.0.0-beta.1')).toBe('2.0.0-beta.1');
    expect(formatAppVersionTag('1.9.3')).toBe('v1.9.3');
    expect(formatAppVersionTag('v1.9.3')).toBe('v1.9.3');
    expect(toSafeVersionToken('1.9.3-rc.1')).toBe('1.9.3-rc.1');
    expect(toAumidVersionToken('1.9.3')).toBe('1_9_3');
    expect(toAumidVersionToken('1.9.3-rc.1')).toBe('1_9_3_rc_1');
    expect(buildAppDisplayName('1.9.3', false)).toBe('PartiCraft v1.9.3');
    expect(buildAppDisplayName('1.9.3', true)).toBe('PartiCraft Preview v1.9.3');
    expect(buildAppUserModelId('1.9.3', false)).toBe('PartiCraft.Studio.v1_9_3');
    expect(buildAppUserModelId('1.9.3', true)).toBe('PartiCraft.Preview.v1_9_3');
  });
});
