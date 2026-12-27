import os from 'node:os';
import path from 'node:path';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const mockState = vi.hoisted(() => ({
  settings: {
    graphicsBackend: 'auto',
    renderQualityPreset: 'auto',
    preferHighPerformanceGpu: true,
  },
  windows: [] as Array<{ isDestroyed: () => boolean; webContents: { send: ReturnType<typeof vi.fn> } }>,
}));

vi.mock('electron', () => ({
  app: {
    getPath: vi.fn(() => path.join(os.tmpdir(), 'particraft-gpu-config-test')),
    commandLine: { appendSwitch: vi.fn() },
    disableHardwareAcceleration: vi.fn(),
    getGPUInfo: vi.fn().mockResolvedValue({ gpuDevice: [] }),
  },
  BrowserWindow: {
    getAllWindows: () => mockState.windows,
  },
}));

vi.mock('./settings', () => ({
  getSettings: () => mockState.settings,
  updateSettings: (updater: (settings: typeof mockState.settings) => void) => {
    updater(mockState.settings);
  },
}));

import {
  applyStartupGpuSwitches,
  configureGpuRendering,
  getActiveStartupBackend,
  getGpuRenderState,
  mergeGpuAdapters,
  sanitizeViewSettingsPatch,
  vendorNameFromId,
} from './gpuConfig';

describe('main/gpuConfig', () => {
  beforeEach(() => {
    mockState.settings = {
      graphicsBackend: 'auto',
      renderQualityPreset: 'auto',
      preferHighPerformanceGpu: true,
    };
    mockState.windows = [];
  });

  it('maps common GPU PCI vendor IDs without discrimination', () => {
    expect(vendorNameFromId(0x10de)).toBe('NVIDIA');
    expect(vendorNameFromId(0x1002)).toBe('AMD');
    expect(vendorNameFromId(0x8086)).toBe('Intel');
    expect(vendorNameFromId('0x1002')).toBe('AMD');
  });

  it('applies Chromium startup flags for selected backend and tracks restart requirement', () => {
    const appendSwitch = vi.fn();
    const disableHardwareAcceleration = vi.fn();
    const mockApp = {
      commandLine: { appendSwitch },
      disableHardwareAcceleration,
    };

    expect(applyStartupGpuSwitches({ graphicsBackend: 'd3d11' }, mockApp as never)).toBe('d3d11');
    expect(appendSwitch).toHaveBeenCalledWith('use-gl', 'angle');
    expect(appendSwitch).toHaveBeenCalledWith('use-angle', 'd3d11');
    expect(disableHardwareAcceleration).not.toHaveBeenCalled();
    expect(getActiveStartupBackend()).toBe('d3d11');

    appendSwitch.mockClear();
    expect(applyStartupGpuSwitches({ graphicsBackend: 'swiftshader' }, mockApp as never)).toBe(
      'swiftshader'
    );
    expect(disableHardwareAcceleration).toHaveBeenCalledTimes(1);
    expect(appendSwitch).toHaveBeenCalledWith('use-angle', 'swiftshader');
    expect(appendSwitch).toHaveBeenCalledWith('enable-unsafe-swiftshader');

    // Reset active backend to 'auto' for subsequent assertions
    applyStartupGpuSwitches({ graphicsBackend: 'auto' }, mockApp as never);
    const send = vi.fn();
    mockState.windows = [{ isDestroyed: () => false, webContents: { send } }];

    const updatedPreset = configureGpuRendering({ renderQualityPreset: 'performance' });
    expect(updatedPreset.restartRequired).toBe(false);
    expect(updatedPreset.renderQualityPreset).toBe('performance');
    expect(send).toHaveBeenCalledWith('gpu-render-settings-changed', updatedPreset);

    const updatedBackend = configureGpuRendering({ graphicsBackend: 'vulkan' });
    expect(updatedBackend.activeGraphicsBackend).toBe('auto');
    expect(updatedBackend.restartRequired).toBe(true);
    expect(getGpuRenderState().graphicsBackend).toBe('vulkan');
  });

  it('validates graphicsBackend and renderQualityPreset before saving', () => {
    expect(() => configureGpuRendering({ graphicsBackend: 'invalid' as never })).toThrow();
    expect(() => configureGpuRendering({ renderQualityPreset: 'ultra' as never })).toThrow();
  });

  it('merges Electron GPU devices and Python adapters evenly for NVIDIA, AMD, and Intel', () => {
    const merged = mergeGpuAdapters(
      {
        gpuDevice: [
          { vendorId: 0x1002, deviceString: 'AMD Radeon RX 7800 XT', active: true },
          { vendorId: 0x8086, deviceString: 'Intel(R) UHD Graphics 770', active: false },
        ],
      },
      [
        {
          name: 'AMD Radeon RX 7800 XT',
          vendorId: '0x1002',
          vendorName: 'AMD',
          driverVersion: '31.0.24002.92',
          memoryMB: 16384,
        },
        {
          name: 'Microsoft Basic Render Driver',
          vendorId: '0x1414',
          vendorName: 'Microsoft',
          isSoftware: true,
        },
      ]
    );
    expect(merged[0]).toMatchObject({
      name: 'AMD Radeon RX 7800 XT',
      vendorName: 'AMD',
      active: true,
      isSoftware: false,
      driverVersion: '31.0.24002.92',
      memoryMB: 16384,
    });
    expect(merged.some((d) => d.vendorName === 'Intel')).toBe(true);
    expect(merged.find((d) => d.name.includes('Basic Render'))?.isSoftware).toBe(true);
  });

  it('sanitizes live viewport patches for both post-processing and pre-processing CAD controls', () => {
    const patch = sanitizeViewSettingsPatch({
      appearance: 'water',
      particleShape: 'sphere',
      particleScale: 10,
      backgroundStyle: 'studio',
      background: '#112233',
      followTheme: true,
      geometryStyle: 'by_geometry',
      cadBackgroundStyle: 'grid',
      showEdges: false,
      particleSizeScale: 0.1,
      ignoredField: 'nope',
    });
    expect(patch).toEqual({
      appearance: 'water',
      particleShape: 'sphere',
      particleScale: 4,
      backgroundStyle: 'studio',
      background: '#112233',
      followTheme: true,
      geometryStyle: 'by_geometry',
      cadBackgroundStyle: 'grid',
      showEdges: false,
      particleSizeScale: 0.4,
    });
    expect(
      sanitizeViewSettingsPatch({
        backgroundStyle: 'blueprint',
        cadBackgroundStyle: 'paper',
        geometryStyle: 'sapphire_cad',
      })
    ).toEqual({});
  });
});
