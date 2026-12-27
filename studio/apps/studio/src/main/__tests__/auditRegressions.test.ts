import fs from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import { describe, expect, it, vi } from 'vitest';
import { RequestError } from '@agentclientprotocol/sdk';
import { formatAcpError } from '../../acp/errors';
import { configureProxy } from '../../proxy';
import { buildCronForPeriod } from '../../utils/cronSchedule';
import {
  applyStartupGpuSwitches,
  mergeGpuAdapters,
  resolveSafeStartupBackend,
  stepDownGraphicsBackend,
} from '../gpuConfig';
import { runStorageCleanup } from '../storageCleanup';

vi.mock('electron', () => ({
  app: {
    getPath: () => path.join(os.tmpdir(), 'particraft-test-userdata'),
    commandLine: { appendSwitch: vi.fn() },
    disableHardwareAcceleration: vi.fn(),
    on: vi.fn(),
  },
  BrowserWindow: {
    getAllWindows: () => [],
  },
}));

describe('V12 comprehensive audit regressions', () => {
  it('formatAcpError does not misclassify generic -32000 as auth error', () => {
    const generic = formatAcpError(
      new RequestError(-32000, 'Model endpoint returned HTTP 400: context length exceeded')
    );
    expect(generic).toContain('context length exceeded');
    expect(generic).not.toBe('请先配置模型服务商或完成登录后重试。');

    const auth = formatAcpError(RequestError.authRequired());
    expect(auth).toBe('请先配置模型服务商或完成登录后重试。');
  });

  it('cronSchedule emits valid dayOfMonth and preserves invalid sentinel for validation', () => {
    const validMonthly = buildCronForPeriod({
      period: 'month',
      second: '0',
      minute: '30',
      hour24: 9,
      dayOfWeek: '1',
      dayOfMonth: '15',
      month: '1',
      quarterStartMonth: '1',
      customCron: '',
    });
    expect(validMonthly).toBe('0 30 9 15 * *');

    const invalidMonthly = buildCronForPeriod({
      period: 'month',
      second: '0',
      minute: '30',
      hour24: 9,
      dayOfWeek: '1',
      dayOfMonth: null,
      month: '1',
      quarterStartMonth: '1',
      customCron: '',
    });
    expect(invalidMonthly).toBe('0 30 9 0 * *');
  });

  it('gpuConfig honors high-performance switch, RDP fallback, and crash-loop step-down', () => {
    expect(stepDownGraphicsBackend('vulkan')).toBe('d3d11');
    expect(stepDownGraphicsBackend('gl')).toBe('d3d11');
    expect(stepDownGraphicsBackend('d3d11')).toBe('swiftshader');
    expect(stepDownGraphicsBackend('auto')).toBe('swiftshader');

    const stepped = resolveSafeStartupBackend('vulkan', { backend: 'vulkan', consecutiveCrashes: 2 });
    expect(stepped).toEqual({ backend: 'd3d11', steppedDown: true });

    const switches: Array<[string, string | undefined]> = [];
    const mockApp = {
      commandLine: {
        appendSwitch: (name: string, value?: string) => {
          switches.push([name, value]);
        },
      },
      disableHardwareAcceleration: vi.fn(),
    };
    const backend = applyStartupGpuSwitches(
      { graphicsBackend: 'auto', preferHighPerformanceGpu: false },
      mockApp as unknown as Parameters<typeof applyStartupGpuSwitches>[1],
      { bootState: null, env: { SESSIONNAME: 'RDP-Tcp#2' } }
    );
    expect(backend).toBe('auto');
    expect(switches).toContainEqual(['enable-unsafe-swiftshader', undefined]);
    expect(switches).toContainEqual(['force_low_power_gpu', undefined]);
  });

  it('mergeGpuAdapters deduplicates Electron and WMI entries by PCI IDs and normalized name', () => {
    const merged = mergeGpuAdapters(
      {
        gpuDevice: [
          {
            vendorId: 0x10de,
            deviceId: 0x2684,
            deviceString: 'NVIDIA GeForce RTX 4090',
            active: true,
          },
        ],
      },
      [
        {
          name: 'NVIDIA GeForce RTX(R) 4090',
          vendorId: '0x10DE',
          deviceId: '0x2684',
          vendorName: 'NVIDIA',
          driverVersion: '566.36',
          memoryMB: 24564,
        },
      ]
    );
    expect(merged).toHaveLength(1);
    expect(merged[0].memoryMB).toBe(24564);
    expect(merged[0].driverVersion).toBe('566.36');
    expect(merged[0].active).toBe(true);
  });

  it('configureProxy always merges loopback bypass rules', async () => {
    const calls: Array<{ proxyRules?: string; proxyBypassRules?: string; mode?: string }> = [];
    const session = {
      setProxy: async (cfg: { proxyRules?: string; proxyBypassRules?: string; mode?: string }) => {
        calls.push(cfg);
      },
    };
    await configureProxy(session, session, {
      HTTPS_PROXY: 'http://corp-proxy:8080',
      NO_PROXY: 'intranet.corp',
    });
    expect(calls).toHaveLength(2);
    expect(calls[0].proxyBypassRules).toContain('intranet.corp');
    expect(calls[0].proxyBypassRules).toContain('127.0.0.1');
    expect(calls[0].proxyBypassRules).toContain('localhost');
    expect(calls[0].proxyBypassRules).toContain('[::1]');
    expect(calls[0].proxyBypassRules).toContain('<local>');
  });

  it('runStorageCleanup removes stale temp dirs while preserving registered mounts and fresh entries', async () => {
    const root = await fs.mkdtemp(path.join(os.tmpdir(), 'particraft-cleanup-test-'));
    try {
      const userDataDir = path.join(root, 'userData');
      const tempDir = path.join(root, 'tmp');
      const portableRoot = path.join(userDataDir, 'portable-projects');
      const staleSave = path.join(portableRoot, 'save-old');
      const freshSave = path.join(portableRoot, 'save-new');
      const registeredMount = path.join(portableRoot, 'mount-active');
      const orphanMount = path.join(portableRoot, 'mount-orphan');
      const staleDictation = path.join(tempDir, 'particraft-dictation-old');
      const staleCadTmp = path.join(registeredMount, '.precision-cad-stale');

      await Promise.all([
        fs.mkdir(staleSave, { recursive: true }),
        fs.mkdir(freshSave, { recursive: true }),
        fs.mkdir(registeredMount, { recursive: true }),
        fs.mkdir(orphanMount, { recursive: true }),
        fs.mkdir(staleDictation, { recursive: true }),
        fs.mkdir(staleCadTmp, { recursive: true }),
      ]);

      const nowMs = Date.now();
      const oldDate = new Date(nowMs - 48 * 60 * 60 * 1000);
      for (const dir of [staleSave, registeredMount, orphanMount, staleDictation, staleCadTmp]) {
        await fs.utimes(dir, oldDate, oldDate);
      }

      const report = await runStorageCleanup({
        userDataDir,
        tempDir,
        registeredProjectRoots: [registeredMount],
        nowMs,
      });

      expect(report.removedPaths).toContain(staleSave);
      expect(report.removedPaths).toContain(orphanMount);
      expect(report.removedPaths).toContain(staleDictation);
      expect(report.removedPaths).toContain(staleCadTmp);
      expect(report.removedPaths).not.toContain(registeredMount);
      expect(report.removedPaths).not.toContain(freshSave);
    } finally {
      await fs.rm(root, { recursive: true, force: true });
    }
  });
});
