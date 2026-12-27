import { spawn } from 'node:child_process';
import fs from 'node:fs';
import net from 'node:net';
import os from 'node:os';
import path from 'node:path';
import { afterEach, describe, expect, it } from 'vitest';
import YAML from 'yaml';
import {
  clearRuntimeState,
  computeInstallHash12,
  inspectProcessIdentity,
  isSquirrelCleanupArg,
  isSquirrelLifecycleArg,
  isStaleRuntimeState,
  isVerifiedManagedProcess,
  readRuntimeState,
  recoverStaleStartupState,
  resolveAvailableLoopbackPort,
  runtimeStatePath,
  squirrelOrphans,
  writeRuntimeState,
} from './startupRecovery';

const tempDirs: string[] = [];

function makeTempDir(prefix: string): string {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), prefix));
  tempDirs.push(dir);
  return dir;
}

afterEach(() => {
  while (tempDirs.length) {
    const dir = tempDirs.pop()!;
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

describe('startupRecovery', () => {
  it('detects Squirrel install/update/uninstall/obsolete lifecycle flags', () => {
    expect(isSquirrelCleanupArg(['PartiCraft.exe', '--squirrel-updated'])).toBe(true);
    expect(isSquirrelCleanupArg(['PartiCraft.exe', '--squirrel-install'])).toBe(true);
    expect(isSquirrelCleanupArg(['PartiCraft.exe', '--squirrel-obsolete'])).toBe(true);
    expect(isSquirrelCleanupArg(['PartiCraft.exe', '--squirrel-firstrun'])).toBe(false);
    expect(isSquirrelLifecycleArg(['PartiCraft.exe', '--squirrel-firstrun'])).toBe(true);
    expect(isSquirrelLifecycleArg(['PartiCraft.exe'])).toBe(false);
  });

  it('reaps verified PartiCraft orphan PIDs and repairs stale paths after overwrite install or deleted .exe', () => {
    const root = makeTempDir('particraft-recovery-');
    const dataRoot = path.join(root, 'data');
    const userDataDir = path.join(dataRoot, 'studio');
    const particraftPathRoot = path.join(dataRoot, 'agent');
    const currentRuntime = path.join(root, 'app-1.8.6', 'resources', 'runtime');
    const currentPython = path.join(currentRuntime, 'python', 'python.exe');
    const currentExe = path.join(root, 'app-1.8.6', 'PartiCraft.exe');
    const oldPython = path.join(root, 'app-1.8.5', 'resources', 'runtime', 'python', 'python.exe');

    fs.mkdirSync(path.dirname(currentPython), { recursive: true });
    fs.mkdirSync(userDataDir, { recursive: true });
    fs.mkdirSync(path.join(particraftPathRoot, 'config'), { recursive: true });
    fs.writeFileSync(currentPython, 'mock-python');
    fs.writeFileSync(currentExe, 'mock-exe');

    const spawnTime = 1_760_000_000_000;
    writeRuntimeState(dataRoot, {
      ownerPid: 42001,
      appVersion: '1.8.5',
      exePath: path.join(root, 'app-1.8.5', 'PartiCraft.exe'),
      runtimeRoot: path.join(root, 'app-1.8.5', 'resources', 'runtime'),
      services: {
        mpm: {
          pid: 42002,
          executable: oldPython,
          expectedToken: 'mpm-launcher.py',
          startedAtMs: spawnTime,
        },
        compute: {
          pid: 42003,
          executable: oldPython,
          expectedToken: 'tianix_compute.server',
          startedAtMs: spawnTime,
        },
      },
      updatedAt: '2026-11-20T00:00:00Z',
    });

    fs.writeFileSync(
      path.join(particraftPathRoot, 'config', 'config.yaml'),
      YAML.stringify({
        extensions: {
          'mpm-solver-api': {
            bundled: true,
            cmd: oldPython,
          },
        },
      }),
      'utf8'
    );
    fs.writeFileSync(
      path.join(userDataDir, 'settings.json'),
      JSON.stringify({
        externalAgent: {
          enabled: false,
          workingDir: path.join(root, 'deleted-folder'),
        },
      }),
      'utf8'
    );

    const terminated: number[] = [];
    const alivePids = new Set([42002, 42003]);
    const report = recoverStaleStartupState({
      dataRoot,
      userDataDir,
      particraftPathRoot,
      currentExePath: currentExe,
      currentRuntimeRoot: currentRuntime,
      currentPythonPath: currentPython,
      currentAppVersion: '1.8.6',
      currentPid: 99000,
      isAlive: (pid) => alivePids.has(pid),
      inspectProcess: (pid) =>
        pid === 42002
          ? {
              pid: 42002,
              name: 'python.exe',
              executablePath: oldPython,
              commandLine: `"${oldPython}" -I -u -X utf8 C:\\Apps\\PartiCraft\\runtime\\mpm-launcher.py service`,
              startedAtMs: spawnTime + 500,
            }
          : {
              pid: 42003,
              name: 'python.exe',
              executablePath: oldPython,
              commandLine: `"${oldPython}" -I -u -X utf8 -m tianix_compute.server --port 18788`,
              startedAtMs: spawnTime + 800,
            },
      terminatePid: (pid) => {
        terminated.push(pid);
        alivePids.delete(pid);
      },
    });

    expect(report.staleInstallDetected).toBe(true);
    expect(terminated).toEqual([42003, 42002]);
    expect(report.reapedPids).toEqual([42003, 42002]);
    expect(report.skippedPids).toEqual([]);
    expect(report.repairedConfigs).toHaveLength(2);

    const repairedYaml = YAML.parse(
      fs.readFileSync(path.join(particraftPathRoot, 'config', 'config.yaml'), 'utf8')
    );
    expect(repairedYaml.extensions['mpm-solver-api'].cmd).toBe(currentPython);

    const repairedSettings = JSON.parse(
      fs.readFileSync(path.join(userDataDir, 'settings.json'), 'utf8')
    );
    expect(repairedSettings.externalAgent.workingDir).toBeUndefined();

    const updatedState = readRuntimeState(dataRoot, currentRuntime);
    expect(updatedState?.ownerPid).toBe(99000);
    expect(updatedState?.appVersion).toBe('1.8.6');

    clearRuntimeState(dataRoot, 99000, currentRuntime);
    expect(readRuntimeState(dataRoot, currentRuntime)).toBeNull();
  });

  it('isolates runtime-state-<hash12>.json per install and never kills a live sibling version', () => {
    const root = makeTempDir('particraft-coexist-');
    const dataRoot = path.join(root, 'data');
    const v192Runtime = path.join(root, 'PartiCraft v1.9.2', 'resources', 'runtime');
    const v192Exe = path.join(root, 'PartiCraft v1.9.2', 'PartiCraft.exe');
    const v192Python = path.join(v192Runtime, 'python', 'python.exe');
    const v193Runtime = path.join(root, 'PartiCraft v1.9.3', 'resources', 'runtime');
    const v193Exe = path.join(root, 'PartiCraft v1.9.3', 'PartiCraft.exe');
    const v193Python = path.join(v193Runtime, 'python', 'python.exe');

    for (const file of [v192Exe, v192Python, v193Exe, v193Python]) {
      fs.mkdirSync(path.dirname(file), { recursive: true });
      fs.writeFileSync(file, 'mock-bin');
    }

    const v192StateFile = runtimeStatePath(dataRoot, v192Runtime);
    const v193StateFile = runtimeStatePath(dataRoot, v193Runtime);
    expect(path.basename(v192StateFile)).toBe(
      `runtime-state-${computeInstallHash12(v192Runtime)}.json`
    );
    expect(path.basename(v193StateFile)).toBe(
      `runtime-state-${computeInstallHash12(v193Runtime)}.json`
    );
    expect(v192StateFile).not.toBe(v193StateFile);

    const liveV192State = {
      ownerPid: 61001,
      appVersion: '1.9.2',
      exePath: v192Exe,
      runtimeRoot: v192Runtime,
      services: {
        mpm: {
          pid: 61002,
          executable: v192Python,
          expectedToken: 'mpm-launcher.py',
          startedAtMs: 1_760_000_000_000,
        },
        compute: {
          pid: 61003,
          executable: v192Python,
          expectedToken: 'tianix_compute.server',
          startedAtMs: 1_760_000_000_000,
        },
      },
      updatedAt: '2026-12-07T00:00:00Z',
    };
    writeRuntimeState(dataRoot, liveV192State, v192Runtime);

    const alivePids = new Set([61001, 61002, 61003]);
    expect(
      isStaleRuntimeState(
        liveV192State,
        { ownerPid: 62001, exePath: v193Exe, runtimeRoot: v193Runtime },
        (pid) => alivePids.has(pid)
      )
    ).toBe(false);

    const terminated: number[] = [];
    const report = recoverStaleStartupState({
      dataRoot,
      currentExePath: v193Exe,
      currentRuntimeRoot: v193Runtime,
      currentPythonPath: v193Python,
      currentAppVersion: '1.9.3',
      currentPid: 62001,
      isAlive: (pid) => alivePids.has(pid),
      inspectProcess: (pid) => ({
        pid,
        name: 'python.exe',
        executablePath: v192Python,
        commandLine: `"${v192Python}" -m tianix_compute.server`,
        startedAtMs: 1_760_000_000_500,
      }),
      terminatePid: (pid) => terminated.push(pid),
    });

    expect(report.staleInstallDetected).toBe(false);
    expect(terminated).toEqual([]);
    expect(report.reapedPids).toEqual([]);
    // Both versions keep their independent runtime-state-<hash12>.json files intact.
    expect(readRuntimeState(dataRoot, v192Runtime)?.ownerPid).toBe(61001);
    expect(readRuntimeState(dataRoot, v193Runtime)?.ownerPid).toBe(62001);
  });

  it('never terminates recycled PIDs belonging to unrelated apps (chrome.exe, explorer.exe, user python, or unverified)', () => {
    const root = makeTempDir('particraft-pid-guard-');
    const dataRoot = path.join(root, 'data');
    const currentRuntime = path.join(root, 'app-1.8.6', 'resources', 'runtime');
    const currentPython = path.join(currentRuntime, 'python', 'python.exe');
    const currentExe = path.join(root, 'app-1.8.6', 'PartiCraft.exe');

    fs.mkdirSync(path.dirname(currentPython), { recursive: true });
    fs.writeFileSync(currentPython, 'mock-python');
    fs.writeFileSync(currentExe, 'mock-exe');

    writeRuntimeState(dataRoot, {
      ownerPid: 10001,
      appVersion: '1.8.5',
      exePath: path.join(root, 'app-1.8.5', 'PartiCraft.exe'),
      runtimeRoot: path.join(root, 'app-1.8.5', 'resources', 'runtime'),
      services: {
        mpm: {
          pid: 2048,
          executable: 'C:\\Fixtures\\alice\\AppData\\Local\\PartiCraft\\app-1.8.5\\resources\\runtime\\python\\python.exe',
          expectedToken: 'mpm-launcher.py',
          startedAtMs: 1_700_000_000_000,
        },
        compute: {
          pid: 4096,
          executable: 'C:\\Fixtures\\alice\\AppData\\Local\\PartiCraft\\app-1.8.5\\resources\\runtime\\python\\python.exe',
          expectedToken: 'tianix_compute.server',
          startedAtMs: 1_700_000_000_000,
        },
      },
      updatedAt: '2026-11-20T00:00:00Z',
    });

    const terminated: number[] = [];
    const report = recoverStaleStartupState({
      dataRoot,
      currentExePath: currentExe,
      currentRuntimeRoot: currentRuntime,
      currentPythonPath: currentPython,
      currentAppVersion: '1.8.6',
      currentPid: 55000,
      isAlive: (pid) => pid !== 10001,
      inspectProcess: (pid) =>
        pid === 2048
          ? {
              pid: 2048,
              name: 'chrome.exe',
              executablePath: 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe',
              commandLine: '"C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe" --type=renderer',
            }
          : {
              pid: 4096,
              name: 'explorer.exe',
              executablePath: 'C:\\Windows\\explorer.exe',
              commandLine: 'C:\\Windows\\Explorer.EXE',
            },
      terminatePid: (pid) => terminated.push(pid),
    });

    expect(terminated).toEqual([]);
    expect(report.reapedPids).toEqual([]);
    expect(report.skippedPids).toEqual([4096, 2048]);

    // Also verify null inspection failure, unrelated user python, and recycled timestamp rejection
    expect(isVerifiedManagedProcess({ pid: 5000, expectedToken: 'tianix_compute.server' }, null)).toBe(false);
    expect(
      isVerifiedManagedProcess(
        { pid: 5001, expectedToken: 'tianix_compute.server' },
        {
          pid: 5001,
          name: 'python.exe',
          executablePath: 'C:\\Python313\\python.exe',
          commandLine: 'python.exe C:\\Fixtures\\alice\\Desktop\\train_model.py',
        }
      )
    ).toBe(false);
    expect(
      isVerifiedManagedProcess(
        { pid: 5002, expectedToken: 'tianix_compute.server', startedAtMs: 1_700_000_000_000 },
        {
          pid: 5002,
          name: 'python.exe',
          executablePath: 'C:\\Apps\\PartiCraft\\runtime\\python\\python.exe',
          commandLine: 'python.exe -m tianix_compute.server',
          startedAtMs: 1_700_003_600_000, // 1 hour later -> recycled PID
        }
      )
    ).toBe(false);
  });

  it('preserves a live same-root owner after its executable is moved and checks PID reuse', () => {
    const dataRoot = makeTempDir('live-owner-');
    const runtimeRoot = path.join(dataRoot, 'runtime');
    const exePath = path.join(dataRoot, 'moved.exe');
    const state = {
      ownerPid: 77, appVersion: '1', runtimeRoot, exePath, updatedAt: new Date(10000).toISOString(),
      services: { mpm: { pid: 78, startedAtMs: 9000, executable: path.join(runtimeRoot, 'mpm-solver.exe') } },
    };
    writeRuntimeState(dataRoot, state);
    const inspect = (pid: number) => ({
      pid, startedAtMs: 9000, executablePath: state.services.mpm.executable, name: 'mpm-solver.exe',
    });
    const killed: number[] = [];
    recoverStaleStartupState({
      dataRoot, currentRuntimeRoot: runtimeRoot, currentExePath: exePath, currentPythonPath: '',
      currentPid: 79, currentAppVersion: '2', isAlive: () => true,
      inspectProcess: inspect, terminatePid: pid => killed.push(pid),
    });
    expect(readRuntimeState(dataRoot, runtimeRoot)?.ownerPid).toBe(77);
    expect(killed).toEqual([]);
    expect(isStaleRuntimeState(state, { ...state, ownerPid: 79 }, () => true,
      pid => ({ pid, startedAtMs: 22000 }))).toBe(true);
    expect(squirrelOrphans(state, exePath, runtimeRoot, () => true, inspect)).toEqual([]);
    expect(squirrelOrphans(state, exePath, runtimeRoot, () => false, inspect)).toEqual([78]);
    expect(squirrelOrphans(state, exePath, runtimeRoot, () => false,
      pid => ({ ...inspect(pid), executablePath: path.join(dataRoot, 'other', 'mpm-solver.exe') }))).toEqual([]);
    expect(squirrelOrphans(state, exePath, runtimeRoot, () => false,
      pid => ({ ...inspect(pid), startedAtMs: 24000 }))).toEqual([]);
  });

  it('reserves ports across independent preflights until handoff', async () => {
    const release: Array<() => void> = [];
    try {
      const first = await resolveAvailableLoopbackPort(0, fn => release.push(fn));
      const second = await resolveAvailableLoopbackPort(first, fn => release.push(fn));
      expect(second).not.toBe(first);
    } finally {
      release.forEach(fn => fn());
    }
  });

  it('falls back to a free ephemeral loopback port when the preferred port is occupied', async () => {
    const blocker = net.createServer();
    await new Promise<void>((resolve) => blocker.listen(0, '127.0.0.1', resolve));
    const occupiedPort = (blocker.address() as net.AddressInfo).port;
    try {
      const resolved = await resolveAvailableLoopbackPort(occupiedPort);
      expect(resolved).toBeGreaterThan(0);
      expect(resolved).not.toBe(occupiedPort);
    } finally {
      await new Promise<void>((resolve) => blocker.close(() => resolve()));
    }
  });

  it('preserves UTF-8 Chinese and GBK 0x5C trail-byte characters (淺/閲) in real inspectProcessIdentity', async () => {
    const marker = '--particraft-utf8-tag=PartiCraft_工程仿真示例_淺水波_閲讀';
    const child = spawn(
      process.execPath,
      ['-e', 'setTimeout(() => {}, 15000)', '--', marker],
      { windowsHide: true, stdio: 'ignore' }
    );
    expect(child.pid).toBeTypeOf('number');
    try {
      const snapshot = inspectProcessIdentity(child.pid!);
      expect(snapshot).not.toBeNull();
      expect(snapshot?.pid).toBe(child.pid);
      expect(snapshot?.executablePath ?? '').not.toContain('\uFFFD');
      expect(snapshot?.commandLine ?? '').not.toContain('\uFFFD');
      expect(snapshot?.commandLine ?? '').toContain('PartiCraft_工程仿真示例_淺水波_閲讀');
    } finally {
      try {
        child.kill('SIGKILL');
      } catch {
        // ignore if already exited
      }
    }
  });
});
