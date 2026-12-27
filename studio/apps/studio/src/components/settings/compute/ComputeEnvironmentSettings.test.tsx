import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { IntlTestWrapper } from '../../../i18n/test-utils';
import type { EnvironmentReport, GpuRenderState } from '../../../compute/types';
import { ComputeEnvironmentSettings } from './ComputeEnvironmentSettings';

const amdReport: EnvironmentReport = {
  graphics: 'hardware',
  results: 'ready',
  solver: 'remote-ready',
  freeDiskBytes: 64 * 2 ** 30,
  cuda: 'unsupported',
  gpuAdapters: [
    {
      name: 'AMD Radeon RX 7800 XT',
      vendorId: '0x1002',
      vendorName: 'AMD',
      driverVersion: '31.0.24002.92',
      active: true,
      isSoftware: false,
      memoryMB: 16384,
    },
  ],
  graphicsDetails: {
    webgl: 'enabled',
    webgl2: 'enabled',
    activeBackend: 'auto',
    configuredBackend: 'auto',
    restartRequired: false,
  },
  gpuRenderState: {
    graphicsBackend: 'auto',
    renderQualityPreset: 'auto',
    preferHighPerformanceGpu: true,
    activeGraphicsBackend: 'auto',
    restartRequired: false,
  },
};

const originalElectron = window.electron;

describe('ComputeEnvironmentSettings', () => {
  beforeEach(() => {
    vi.stubGlobal('appConfig', { get: () => undefined });
  });

  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
    window.electron = originalElectron;
    vi.resetAllMocks();
  });

  it('displays AMD GPUs cleanly, supports live fluency changes and backend restart CTA, and explains CUDA limits honestly', async () => {
    const checkEnvironment = vi.fn().mockResolvedValue(amdReport);
    const getGpuRenderState = vi.fn().mockResolvedValue(amdReport.gpuRenderState);
    const configureGpuRendering = vi
      .fn<(patch: Partial<GpuRenderState>) => Promise<GpuRenderState>>()
      .mockImplementation(async (patch) => ({
        graphicsBackend: patch.graphicsBackend ?? 'auto',
        renderQualityPreset: patch.renderQualityPreset ?? 'auto',
        preferHighPerformanceGpu: patch.preferHighPerformanceGpu ?? true,
        activeGraphicsBackend: 'auto',
        restartRequired: (patch.graphicsBackend ?? 'auto') !== 'auto',
      }));
    const relaunchApp = vi.fn().mockResolvedValue(undefined);
    const getCudaSetup = vi.fn().mockResolvedValue(null);

    window.electron = {
      ...originalElectron,
      on: vi.fn(),
      off: vi.fn(),
      compute: {
        ...originalElectron.compute,
        checkEnvironment,
        getGpuRenderState,
        configureGpuRendering,
        relaunchApp,
        getCudaSetup,
        onGpuRenderSettingsChanged: () => () => {},
      },
    };

    render(
      <IntlTestWrapper>
        <ComputeEnvironmentSettings />
      </IntlTestWrapper>
    );

    expect(await screen.findByText('AMD Radeon RX 7800 XT')).toBeTruthy();
    expect(screen.queryByText(/vendor-neutral WebGL GPU acceleration/)).toBeNull();
    expect(screen.getByText(/Local CUDA acceleration requires an NVIDIA GPU/)).toBeTruthy();

    const presetSelect = screen.getByLabelText('Viewport fluency preset');
    fireEvent.keyDown(presetSelect, { key: 'ArrowDown' });
    fireEvent.click(screen.getByRole('option', { name: 'Performance (Smoothest interaction)' }));
    await waitFor(() =>
      expect(configureGpuRendering).toHaveBeenCalledWith({ renderQualityPreset: 'performance' })
    );
    expect(screen.queryByRole('button', { name: 'Restart to apply' })).toBeNull();

    const backendSelect = screen.getByLabelText('Graphics backend');
    fireEvent.keyDown(backendSelect, { key: 'ArrowDown' });
    fireEvent.click(
      screen.getByRole('option', { name: 'Vulkan (Modern discrete / integrated GPUs)' })
    );
    await waitFor(() =>
      expect(configureGpuRendering).toHaveBeenCalledWith({ graphicsBackend: 'vulkan' })
    );
    const restartBtn = await screen.findByRole('button', { name: 'Restart to apply' });
    fireEvent.click(restartBtn);
    expect(relaunchApp).toHaveBeenCalledTimes(1);
  });
});
