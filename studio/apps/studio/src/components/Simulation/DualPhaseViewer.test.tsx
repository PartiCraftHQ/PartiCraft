import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { describe, expect, it, vi, beforeEach } from 'vitest';
import {
  DualPhaseLegendGroup,
  FieldLegend,
  ScaleSettingsPopover,
  type PhaseScaleConfig,
} from './FieldLegend';
import { IndependentResultPreview } from './IndependentResultPreview';
import { postStateStorageKey, readPostProcessState } from './postProcessStorage';
import * as playback from './ResultPlayback';
import { ParticleCloudLayer } from './ParticleCloudLayer';
import type { CadResultFrame } from '../../geometry/precisionCad';
import type { PointCloud } from './pointCloud';
import type { ParticleFrame } from './simulationClient';
import {
  ALL_PALETTES,
  PALETTES,
  SOLID_PALETTES,
  WATER_PALETTES,
  clampNearZero,
  formatScaleNumber,
  paletteGradientCss,
} from './viewerColors';

vi.mock('../../i18n', () => ({
  defineMessages: (messages: unknown) => messages,
  useIntl: () => ({
    locale: 'en-US',
    formatMessage: ({ defaultMessage }: { defaultMessage: string }) => defaultMessage,
    formatNumber: (value: number, opts?: Intl.NumberFormatOptions) =>
      new Intl.NumberFormat('en-US', opts).format(value),
  }),
}));

const sceneMock = vi.hoisted(() => ({
  fail: false,
  detached: vi.fn(),
  instances: [] as Array<{
    setHighlightedFaces: ReturnType<typeof vi.fn>;
    setPhaseOptions: ReturnType<typeof vi.fn>;
    update: ReturnType<typeof vi.fn>;
    setOrientationBottomOffset: ReturnType<typeof vi.fn>;
    setDisplaySettings: ReturnType<typeof vi.fn>;
  }>,
}));

vi.mock('./SimulationScene', () => ({
  SimulationScene: class {
    selectionMode = 'surface';
    supportsWater = false;
    setPhaseOptions = vi.fn();
    update = vi.fn();
    setHighlightedFaces = vi.fn();
    setOrientationBottomOffset = vi.fn();
    setDisplaySettings = vi.fn();
    cameraState = vi.fn(() => null);
    restoreCamera = vi.fn();
    fitFrameIfOffscreen = vi.fn();
    resetView = vi.fn();
    setAxisView = vi.fn();
    focusSelection = vi.fn();
    clearSelection = vi.fn();
    dispose = () => sceneMock.detached(this.canvas.getRootNode());
    constructor(private canvas: HTMLCanvasElement) {
      if (sceneMock.fail) throw new Error('No graphics context');
      sceneMock.instances.push(this);
    }
  },
}));

function makeCloud(count = 2): PointCloud {
  return {
    positions: new Float32Array(count * 3),
    ids: new Uint32Array(Array.from({ length: count }, (_, i) => i)),
    fields: {
      displacement_magnitude: new Float32Array([0.1, 0.9].slice(0, count)),
      velocity_magnitude: new Float32Array([1.235e-16, 2.0965].slice(0, count)),
    },
    ranges: {
      displacement_magnitude: [0.1, 0.9],
      velocity_magnitude: [1.235e-16, 2.0965],
    },
    bounds: [
      [0, 0, 0],
      [1, 1, 1],
    ],
    count,
    totalCount: count,
    sampled: false,
    fieldRangeScope: 'full',
  };
}

describe('viewerColors scientific scales', () => {
  it('clamps floating point noise near zero to clean 0 for tick labels', () => {
    expect(clampNearZero(1.235e-16, 2.0965)).toBe(0);
    expect(formatScaleNumber(1.235e-16, 2.0965)).toBe('0');
    expect(formatScaleNumber(2.0965, 2.0965)).toBe('2.096');
    expect(formatScaleNumber(0.52413, 2.0965)).toBe('0.5241');
  });

  it('provides distinct 5-stop perceptual palettes including Fast and ABAQUS Rainbow', () => {
    expect(PALETTES.rainbow.stops).toEqual(['#0000ff', '#00ffff', '#00ff00', '#ffff00', '#ff0000']);
    expect(PALETTES.fast.stops).toHaveLength(5);
    expect(PALETTES.ochre.stops).toHaveLength(5);
    expect(PALETTES.abyssal.stops).toHaveLength(5);
    expect(paletteGradientCss('rainbow', 'right')).toContain('to right');
    expect(paletteGradientCss('fast', 'top')).toContain('to top');
  });
});

describe('ParticleCloudLayer depth & palette controls', () => {
  it('configures palette stops, translucent pore-water depth-test, and depthBias cleanly', () => {
    const layer = new ParticleCloudLayer(makeCloud(2));
    layer.setPalette('abyssal');
    layer.setOpacity(0.78);
    layer.setDepthBias(0.00025);

    const mat = layer.mesh.material as unknown as {
      transparent: boolean;
      depthTest: boolean;
      depthWrite: boolean;
      uniforms: {
        opacity: { value: number };
        depthBias: { value: number };
        uniformColor: { value: { getHexString: () => string } };
      };
    };

    expect(mat.transparent).toBe(true);
    expect(mat.depthTest).toBe(true);
    expect(mat.depthWrite).toBe(false);
    expect(mat.uniforms.opacity.value).toBeCloseTo(0.78);
    expect(mat.uniforms.depthBias.value).toBeCloseTo(0.00025);
    expect(mat.uniforms.uniformColor.value.getHexString()).toBe(
      PALETTES.abyssal.uniformHex.slice(1).toLowerCase()
    );
    layer.setUniformColor(true);
    layer.setPalette('cividis');
    expect(mat.uniforms.uniformColor.value.getHexString()).toBe('7c7b78');

    layer.setOpacity(1);
    expect(mat.transparent).toBe(false);
    expect(mat.depthWrite).toBe(true);
    layer.mesh.geometry.dispose();
    (layer.mesh.material as { dispose: () => void }).dispose();
  });
});

describe('Frameless DualPhaseLegendGroup & ScaleSettingsPopover', () => {
  const dualFrame: ParticleFrame = {
    points: [],
    step: 589,
    time: 0.8,
    time_unit: 's',
    phases: {
      solid: {
        phase: 'solid',
        label: '固相',
        cloud: makeCloud(2),
        totalCount: 2,
        fields: [{ key: 'displacement_magnitude', label: '位移', unit: 'm' }],
        ranges: { displacement_magnitude: [0.25161, 1.0724] },
      },
      water: {
        phase: 'water',
        label: '液相',
        cloud: makeCloud(2),
        totalCount: 2,
        fields: [{ key: 'velocity_magnitude', label: '速度', unit: 'm/s' }],
        ranges: { velocity_magnitude: [1.235e-16, 2.0965] },
      },
    },
  };

  const configs: PhaseScaleConfig[] = [
    {
      phase: 'solid',
      visible: true,
      field: 'displacement_magnitude',
      label: 'Displacement',
      unit: 'm',
      palette: 'ochre',
      uniformColor: false,
      customRange: null,
    },
    {
      phase: 'water',
      visible: true,
      field: 'velocity_magnitude',
      label: 'Velocity',
      unit: 'm/s',
      palette: 'abyssal',
      uniformColor: false,
      customRange: null,
      opacity: 0.78,
    },
  ];

  it('renders frameless dual legends with clamped zero ticks and triggers popover', () => {
    const onOpen = vi.fn();
    render(
      <DualPhaseLegendGroup
        frame={dualFrame}
        phases={configs}
        layout="horiz-stack"
        background="#ffffff"
        onOpenPopover={onOpen}
      />
    );
    const group = screen.getByTestId('dual-phase-legends');
    expect(group.getAttribute('data-layout')).toBe('horiz-stack');
    expect(screen.getByText('0')).toBeInTheDocument();
    expect(screen.queryByText('1.235e-16')).not.toBeInTheDocument();
    const figures = screen.getAllByRole('figure');
    expect(figures).toHaveLength(2);
    expect(figures[0].querySelectorAll('.bg-current')).toHaveLength(3);
    fireEvent.click(figures[1]);
    expect(onOpen).toHaveBeenCalledWith('water');
  });

  it('supports vertical legend layout and uniform color indicator', () => {
    render(
      <FieldLegend
        frame={dualFrame}
        phase="solid"
        field="displacement_magnitude"
        label="Displacement"
        unit="m"
        orientation="vertical"
        background="#0d0d0f"
      />
    );
    expect(screen.getByRole('figure')).toBeInTheDocument();

    const { rerender } = render(
      <FieldLegend
        frame={dualFrame}
        phase="water"
        field="velocity_magnitude"
        label="Velocity"
        uniformColor
        background="#0d0d0f"
      />
    );
    expect(screen.getByText(/Uniform/)).toBeInTheDocument();
    rerender(<div />);
  });

  it('allows customizing palette, min/max range, optional opacity for both phases, and layout in ScaleSettingsPopover', () => {
    const onPalette = vi.fn();
    const onRange = vi.fn();
    const onOpacity = vi.fn();
    const onLayout = vi.fn();
    const opaqueConfigs: PhaseScaleConfig[] = configs.map((c) => ({ ...c, opacity: 1.0 }));
    const { rerender } = render(
      <ScaleSettingsPopover
        activePhase="water"
        phases={opaqueConfigs}
        frame={dualFrame}
        layout="horiz-stack"
        onSelectPhase={vi.fn()}
        onPaletteChange={onPalette}
        onCustomRangeChange={onRange}
        onOpacityChange={onOpacity}
        onLayoutChange={onLayout}
        onClose={vi.fn()}
      />
    );
    fireEvent.click(screen.getByText('Fast'));
    expect(onPalette).toHaveBeenCalledWith('water', 'fast');
    expect(screen.queryByText('Turbo')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'More' }));
    fireEvent.click(screen.getByText('Turbo'));
    expect(onPalette).toHaveBeenCalledWith('water', 'turbo');

    const minInput = screen.getByLabelText('Min');
    fireEvent.change(minInput, { target: { value: '0.2' } });
    fireEvent.blur(minInput);
    expect(onRange).toHaveBeenCalledWith('water', [0.2, 2.096]);

    fireEvent.click(screen.getByText('Auto'));
    expect(onRange).toHaveBeenCalledWith('water', null);

    fireEvent.click(screen.getByText('Vertical'));
    expect(onLayout).toHaveBeenCalledWith('vert-dual');

    // Default opaque (1.0): translucent switch is OFF and slider is hidden
    const waterToggle = screen.getByTestId('phase-translucent-toggle');
    expect(waterToggle).toHaveAttribute('aria-checked', 'false');
    expect(screen.queryByTestId('phase-opacity-slider')).toBeNull();

    // Turning translucent ON enables optional transparency for fluid
    fireEvent.click(waterToggle);
    expect(onOpacity).toHaveBeenCalledWith('water', 0.75);

    rerender(
      <ScaleSettingsPopover
        activePhase="water"
        phases={opaqueConfigs.map((c) => (c.phase === 'water' ? { ...c, opacity: 0.75 } : c))}
        frame={dualFrame}
        layout="horiz-stack"
        onSelectPhase={vi.fn()}
        onPaletteChange={onPalette}
        onCustomRangeChange={onRange}
        onOpacityChange={onOpacity}
        onLayoutChange={onLayout}
        onClose={vi.fn()}
      />
    );
    const waterSlider = screen.getByTestId('phase-opacity-slider');
    fireEvent.change(waterSlider, { target: { value: '60' } });
    expect(onOpacity).toHaveBeenCalledWith('water', 0.6);

    // Solid phase also has optional translucent toggle & slider
    rerender(
      <ScaleSettingsPopover
        activePhase="solid"
        phases={opaqueConfigs}
        frame={dualFrame}
        layout="horiz-stack"
        onSelectPhase={vi.fn()}
        onPaletteChange={onPalette}
        onCustomRangeChange={onRange}
        onOpacityChange={onOpacity}
        onLayoutChange={onLayout}
        onClose={vi.fn()}
      />
    );
    const solidToggle = screen.getByTestId('phase-translucent-toggle');
    expect(solidToggle).toHaveAttribute('aria-checked', 'false');
    fireEvent.click(solidToggle);
    expect(onOpacity).toHaveBeenCalledWith('solid', 0.72);

    rerender(
      <ScaleSettingsPopover
        activePhase="solid"
        phases={opaqueConfigs.map((c) => (c.phase === 'solid' ? { ...c, opacity: 0.72 } : c))}
        frame={dualFrame}
        layout="horiz-stack"
        onSelectPhase={vi.fn()}
        onPaletteChange={onPalette}
        onCustomRangeChange={onRange}
        onOpacityChange={onOpacity}
        onLayoutChange={onLayout}
        onClose={vi.fn()}
      />
    );
    const solidSlider = screen.getByTestId('phase-opacity-slider');
    fireEvent.change(solidSlider, { target: { value: '50' } });
    expect(onOpacity).toHaveBeenCalledWith('solid', 0.5);

    // Turning translucent OFF snaps back to 1.0 opaque
    fireEvent.click(screen.getByTestId('phase-translucent-toggle'));
    expect(onOpacity).toHaveBeenCalledWith('solid', 1.0);
  });
});

describe('IndependentResultPreview dual-phase dock & rendering', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    sceneMock.instances.length = 0;
    window.electron = {
      ...window.electron,
      precisionCad: {
        available: vi.fn().mockResolvedValue(true),
        independent: vi.fn().mockResolvedValue(true),
        importResults: vi.fn(),
        request: vi.fn(async (_dir, _session, req) => ({
          ok: true,
          result: {
            result_frame: {
              source_path: req.source_path,
              step: 589,
              time: 0.8,
              time_unit: 's',
              total_points: 4,
              points: [],
              ranges: { displacement_magnitude: [0.2, 1.0], velocity_magnitude: [0, 2.0] },
              fields: [],
              bounding_box: [
                [0, 0, 0],
                [1, 1, 1],
              ],
              phases: {
                solid: {
                  phase: 'solid',
                  label: '固相',
                  total_points: 2,
                  bounding_box: [
                    [0, 0, 0],
                    [1, 1, 1],
                  ],
                  positions: [0, 0, 0, 0.5, 0, 0],
                  particle_ids: [0, 1],
                  scalars: {
                    displacement_magnitude: [0.2, 1.0],
                    displacement_x: [0.1, 0.8],
                  },
                  ranges: {
                    displacement_magnitude: [0.2, 1.0],
                    displacement_x: [0.1, 0.8],
                  },
                  fields: [
                    { key: 'displacement_magnitude', label: '位移', unit: 'm' },
                    { key: 'displacement_x', label: '位移 X', unit: 'm' },
                  ],
                },
                water: {
                  phase: 'water',
                  label: '液相',
                  total_points: 2,
                  bounding_box: [
                    [0, 0, 0],
                    [1, 1, 1],
                  ],
                  positions: [0.2, 0.2, 0.2, 0.8, 0.2, 0.2],
                  particle_ids: [0, 1],
                  scalars: {
                    velocity_magnitude: [0, 2.0],
                    velocity_x: [-0.5, 1.5],
                  },
                  ranges: {
                    velocity_magnitude: [0, 2.0],
                    velocity_x: [-0.5, 1.5],
                  },
                  fields: [
                    { key: 'velocity_magnitude', label: '速度', unit: 'm/s' },
                    { key: 'velocity_x', label: '速度 X', unit: 'm/s' },
                  ],
                },
              },
            },
          },
        })),
      },
    } as unknown as typeof window.electron;
  });

  it('rejects a substituted scalar and ignores a late same-path response after changing fields', async () => {
    const request = vi.mocked(window.electron.precisionCad.request);
    const sample = await request('', '', { action: 'get_result_frame', source_path: 'target' });
    let release!: () => void;
    const slow = new Promise<void>(resolve => { release = resolve; });
    request.mockClear().mockImplementationOnce(async () => { await slow; return sample; });
    const view = (revision: number, water: string) => (
      <IndependentResultPreview key={revision} directory="/tmp/project" sessionId="s" onSeries={vi.fn()}
        nativeFields={{ revision, keys: { water } }}
        series={{ kind: 'unified-dual-phase', selected_frame_path: 'target',
          frames: [{ path: 'target', name: 'Target' }, { path: 'neighbor', name: 'Next' }] }}>
        <div>empty</div>
      </IndependentResultPreview>
    );
    const { rerender } = render(view(1, 'velocity_magnitude'));
    await waitFor(() => expect(request).toHaveBeenCalledTimes(1));
    rerender(view(2, 'pressure'));
    expect(await screen.findByRole('alert')).toHaveTextContent('当前帧缺少所选结果场');
    expect(request).toHaveBeenLastCalledWith('/tmp/project', 's', expect.objectContaining({
      source_path: 'target', phase_fields: expect.objectContaining({ water: 'pressure' }),
    }));
    await act(async () => { release(); await slow; });
    expect(screen.getByTestId('independent-vtu-result')).not.toHaveAttribute('data-rendered-path');
    expect(request).toHaveBeenCalledTimes(2);
    rerender(view(3, 'velocity_x'));
    await waitFor(() => expect(screen.getByTestId('independent-vtu-result')).toHaveAttribute('data-rendered-path', 'target'));
  });

  it('coalesces range input without redrawing unchanged overlays or showing intermediate frames', async () => {
    const frames = Array.from({ length: 49 }, (_, step) => ({ name: 'Step ' + step, path: 'f' + step }));
    const api = window.electron.precisionCad;
    api.releaseFrames = vi.fn();
    render(
      <IndependentResultPreview directory="/tmp/project" sessionId="s" onSeries={vi.fn()}
        series={{ kind: 'unified-dual-phase', frames }}>
        <div>empty</div>
      </IndependentResultPreview>
    );
    const panel = screen.getByTestId('independent-vtu-result');
    await waitFor(() => expect(panel).toHaveAttribute('data-rendered-path', 'f0'));
    const input = screen.getByRole('slider', { name: 'Result time frame' });
    const highlights = sceneMock.instances.at(-1)!.setHighlightedFaces;
    highlights.mockClear();
    vi.mocked(api.request).mockClear();
    for (let i = 0; i < 100; i++) {
      fireEvent.input(input, { target: { value: String((i * 17 + 4) % 49) } });
    }
    expect(panel).not.toHaveAttribute('data-rendered-path');
    expect(highlights).not.toHaveBeenCalled();
    await waitFor(() => expect(panel).toHaveAttribute('data-rendered-path', 'f21'));
    const reads = vi.mocked(api.request).mock.calls.map(([, , req]) => req);
    expect(reads.filter(req => req.action === 'get_result_frame' && !req.prefetch))
      .toEqual([expect.objectContaining({ source_path: 'f21' })]);
    expect(api.releaseFrames).not.toHaveBeenCalled();
  });

  it('disposes controls on the document where their keyboard listeners were installed', async () => {
    const { unmount } = render(
      <IndependentResultPreview directory="/tmp/project" sessionId="s" onSeries={vi.fn()}
        series={{ kind: 'unified-dual-phase', frames: [{ path: 'f', name: 'Step 1' }] }}>
        <div>empty</div>
      </IndependentResultPreview>
    );
    await screen.findByTestId('dual-phase-dock');
    unmount();
    expect(sceneMock.detached).toHaveBeenCalledWith(document);
  });

  it('does not confirm a draw when scene creation failed', async () => {
    sceneMock.fail = true;
    try {
      render(
        <IndependentResultPreview directory="/tmp/project" sessionId="s" onSeries={vi.fn()}
          series={{ kind: 'unified-dual-phase', frames: [
            { path: 'results/imported-1/frames/000001.json', name: 'Step 1' },
          ] }}>
          <div>empty</div>
        </IndependentResultPreview>
      );
      await screen.findByText(/No graphics context/);
      await act(() => new Promise<void>(resolve =>
        requestAnimationFrame(() => requestAnimationFrame(() => resolve()))));
      expect(screen.getByTestId('independent-vtu-result')).not.toHaveAttribute('data-rendered-path');
    } finally {
      sceneMock.fail = false;
    }
  });

  it.each(['displayed', 'next', 'dialog', 'draw', 'cancel', 'encoder'])('rejects a stale or failed export at %s', async stage => {
    const api = window.electron.precisionCad;
    const request = vi.mocked(api.request);
    const sample = await request('', '', { action: 'get_result_frame', source_path: 'sample' });
    if (!sample.ok || !('result_frame' in sample.result)) throw Error('Missing fixture');
    const template = sample.result.result_frame;
    const frames = [0, 1].map(step => ({ name: 'Step ' + step, path: 'f' + step, step }));
    let valid = true;
    api.verifyFrame = vi.fn(async () => valid);
    request.mockImplementation(async (_, __, req) => {
      if (req.action !== 'get_result_frame') throw Error('Unexpected request');
      if (stage === 'next' && req.source_path === 'f1') throw Error('Read failed');
      return { ok: true, result: { result_frame: {
        ...template, job_id: req.job_id, manifest_revision: req.manifest_revision, source_path: req.source_path,
      } } };
    });
    const dialog = vi.fn(async () => {
      valid = false;
      return { canceled: false, filePath: 'test.gif' };
    });
    const save = vi.fn(async () => true);
    Object.assign(window.electron, { showSaveDialog: dialog, writeBinaryFile: save });
    const drawImage = vi.fn();
    const context = new Proxy({
      drawImage, getImageData: () => ({ data: new Uint8ClampedArray(64), width: 4, height: 4 }),
    }, { get: (obj, key) => Reflect.get(obj, key) ?? vi.fn() });
    const getContext = vi.spyOn(HTMLCanvasElement.prototype, 'getContext')
      .mockReturnValue(context as unknown as CanvasRenderingContext2D);
    const player = vi.spyOn(playback, 'ResultPlayback');
    const props = () => player.mock.calls.at(-1)![0];
    try {
      render(<IndependentResultPreview directory="/tmp/project" sessionId="s" onSeries={vi.fn()}
        series={{ kind: 'unified-dual-phase', job_id: 'job', manifest_revision: 'A', frames }}>
        <div>empty</div>
      </IndependentResultPreview>);
      const panel = screen.getByTestId('independent-vtu-result');
      await waitFor(() => expect(panel).toHaveAttribute('data-rendered-path', 'f0'));
      const endFrame = stage === 'next' || stage === 'draw' ? 2 : 1;
      act(() => props().onExportOptionsChange!({ ...props().exportOptions!, includeLegend: false, endFrame }));
      if (stage === 'displayed') valid = false;
      if (stage === 'draw') sceneMock.instances.at(-1)!.update.mockImplementationOnce(() => {
        throw Error('Draw failed');
      });
      let resume!: (ok: boolean) => void;
      if (stage === 'cancel') {
        vi.mocked(api.verifyFrame!).mockImplementationOnce(
          () => new Promise<boolean>(resolve => { resume = resolve; })
        );
      }
      if (stage === 'encoder') {
        vi.stubGlobal('VideoFrame', class { close() {} });
        vi.stubGlobal('VideoEncoder', class {
          constructor(private callbacks: VideoEncoderInit) {}
          configure() {}
          encode() { this.callbacks.error(new DOMException('VP9 failed')); }
          flush() { return new Promise<void>(() => undefined); }
          close() {}
        });
      }
      const settled = vi.fn();
      act(() => { void props().onExport!(stage === 'encoder' ? 'webm' : 'gif', 1, 'source').then(settled); });
      if (stage === 'cancel') {
        await waitFor(() => expect(resume).toBeDefined());
        act(() => props().onCancelExport!());
      }
      await waitFor(() => expect(settled).toHaveBeenCalledWith(null));
      expect(props().exporting).toBe(false);
      if (stage === 'cancel' || stage === 'encoder') {
        if (stage === 'cancel') {
          await act(async () => resume(true));
          expect(drawImage).not.toHaveBeenCalled();
          expect(screen.queryByRole('alert')).toBeNull();
        } else expect(screen.getByRole('alert')).toHaveTextContent('VP9 failed');
        expect(dialog).not.toHaveBeenCalled();
        expect(save).not.toHaveBeenCalled();
        return;
      }
      expect(screen.getByRole('alert')).toHaveTextContent(
        stage === 'next' ? 'Read failed' : stage === 'draw' ? 'Draw failed' : '版本或路径不匹配'
      );
      expect(dialog).toHaveBeenCalledTimes(stage === 'dialog' ? 1 : 0);
      expect(save).not.toHaveBeenCalled();
      await waitFor(() => expect(panel).toHaveAttribute('aria-busy', 'false'));
      if (stage === 'next' || stage === 'draw') {
        await waitFor(() => expect(panel).toHaveAttribute('data-rendered-path', 'f0'));
      } else {
        expect(panel).not.toHaveAttribute('data-rendered-path');
      }
      if (stage === 'displayed') expect(drawImage).not.toHaveBeenCalled();
    } finally {
      vi.unstubAllGlobals();
      player.mockRestore();
      getContext.mockRestore();
    }
  });

  it('cancels an export awaiting its first frame on a new registration, without capturing stale pixels', async () => {
    const api = window.electron.precisionCad;
    const request = vi.mocked(api.request);
    const sample = await request('', '', { action: 'get_result_frame', source_path: 'sample' });
    if (!sample.ok || !('result_frame' in sample.result)) throw Error('Missing fixture');
    const template = sample.result.result_frame;
    const frames = [0, 1].map(step => ({ path: 'results/' + step + '.json', name: 'Step ' + step, step }));
    let finish!: () => void;
    const gate = new Promise<void>(resolve => { finish = resolve; });
    request.mockClear().mockImplementation(async (_directory, _session, req) => {
      if (req.action !== 'get_result_frame') throw Error('Unexpected request');
      if (req.source_path === frames[0].path) await gate;
      return { ok: true, result: { result_frame: { ...template, job_id: req.job_id, manifest_revision: req.manifest_revision, source_path: req.source_path } } };
    });
    const view = (revision: string) => (
      <IndependentResultPreview directory="/tmp/project" sessionId="s" onSeries={vi.fn()}
        series={{
          kind: 'unified-dual-phase', job_id: 'job-aa', manifest_revision: revision,
          selected_frame_path: frames[1].path, frames,
        }}>
        <div>empty</div>
      </IndependentResultPreview>
    );
    const player = vi.spyOn(playback, 'ResultPlayback');
    const drawImage = vi.fn();
    const getContext = vi.spyOn(HTMLCanvasElement.prototype, 'getContext')
      .mockReturnValue({ drawImage } as unknown as CanvasRenderingContext2D);
    try {
      const { rerender } = render(view('A'));
      const panel = () => screen.getByTestId('independent-vtu-result');
      await waitFor(() => expect(panel()).toHaveAttribute('data-rendered-revision', 'A'));
      let pending!: Promise<unknown>;
      act(() => { pending = player.mock.calls.at(-1)![0].onExport!('gif', 1, 'source'); });
      await waitFor(() => expect(request).toHaveBeenCalledWith('/tmp/project', 's',
        expect.objectContaining({ source_path: frames[0].path, manifest_revision: 'A' })));
      expect(panel()).toHaveAttribute('aria-busy', 'true');
      rerender(view('B'));
      finish();
      await act(async () => { expect(await pending).toBeNull(); });
      await waitFor(() => expect(panel()).toHaveAttribute('data-rendered-revision', 'B'));
      expect(drawImage).not.toHaveBeenCalled();
    } finally {
      finish();
      player.mockRestore();
      getContext.mockRestore();
    }
  });

  it('waits for the selected draw across manual seeks and a same-path revision change', async () => {
    const api = window.electron.precisionCad;
    api.releaseFrames = vi.fn();
    const request = vi.mocked(api.request);
    const sample = await request('', '', { action: 'get_result_frame', source_path: 'sample' });
    if (!sample.ok || !('result_frame' in sample.result)) throw Error('Missing fixture');
    const template = sample.result.result_frame;
    let finish!: () => void;
    const gate = new Promise<void>(resolve => { finish = resolve; });
    request.mockClear().mockImplementation(async (_directory, _session, req) => {
      if (req.action !== 'get_result_frame') throw Error('Unexpected request');
      if (req.manifest_revision === 'new') await gate;
      return { ok: true, result: { result_frame: { ...template, job_id: req.job_id, manifest_revision: req.manifest_revision, source_path: req.source_path } } };
    });
    const frames = [0, 1, 2].map(step => ({ path: 'results/' + step + '.json', name: 'Step ' + step, step }));
    const view = (revision: string) => (
      <IndependentResultPreview directory="/tmp/project" sessionId="s" onSeries={vi.fn()}
        series={{
          kind: 'unified-dual-phase', job_id: 'job-aa', manifest_revision: revision,
          materialization: 'on_demand', ready_frame_count: 2, selected_frame_path: frames[2].path,
          manifest_complete: false, frames,
        }}>
        <div>empty</div>
      </IndependentResultPreview>
    );
    const { rerender, unmount } = render(view('old'));
    const panel = () => screen.getByTestId('independent-vtu-result');
    expect(request).toHaveBeenNthCalledWith(1, '/tmp/project', 's', expect.objectContaining({
      source_path: frames[2].path, manifest_revision: 'old', job_id: 'job-aa', prefetch: false,
    }));
    await waitFor(() => expect(panel()).toHaveAttribute('data-rendered-revision', 'old'));
    expect(screen.getByText('Partial results')).toBeInTheDocument();
    expect(request).toHaveBeenCalledWith('/tmp/project', 's', expect.objectContaining({
      source_path: frames[1].path, manifest_revision: 'old', prefetch: true,
    }));
    for (const [key, step] of [['Home', 0], ['End', 2]] as const) {
      fireEvent.keyDown(panel(), { key });
      expect(panel()).not.toHaveAttribute('data-rendered-path');
      await waitFor(() => expect(panel()).toHaveAttribute('data-rendered-path', frames[step].path));
    }
    rerender(view('new'));
    expect(api.releaseFrames).toHaveBeenCalled();
    expect(panel()).toHaveAttribute('aria-busy', 'true');
    expect(panel()).not.toHaveAttribute('data-rendered-revision');
    expect(panel()).not.toHaveAttribute('data-rendered-path');
    finish();
    await waitFor(() => expect(panel()).toHaveAttribute('data-rendered-revision', 'new'));
    expect(panel()).toHaveAttribute('data-rendered-path', frames[2].path);
    expect(panel()).toHaveAttribute('aria-busy', 'false');
    unmount();
    expect(api.releaseFrames).toHaveBeenCalledTimes(2);
  });

  it('decodes dual-phase frame, displays HUD stamp and symmetric dock, and updates phase visibility', async () => {
    render(
      <IndependentResultPreview
        directory="/tmp/project"
        sessionId="sess-1"
        series={{
          kind: 'unified-dual-phase',
          title: '海底滑坡',
          frames: [
            { path: 'results/imported-1/frames/000001.json', name: 'Step 589 · 0.800 s', step: 589, time: 0.8, time_unit: 's' },
            { path: 'results/imported-1/frames/000002.json', name: 'Step 600 · 1.000 s', step: 600, time: 1.0, time_unit: 's' },
          ],
        }}
        onSeries={vi.fn()}
      >
        <div>empty</div>
      </IndependentResultPreview>
    );

    await waitFor(() => expect(screen.getByTestId('dual-phase-dock')).toBeInTheDocument());
    expect(screen.getByText('T = 0.800 s')).toBeInTheDocument();
    expect(screen.getByText(/STEP 589 · Solid 2 · Fluid 2/)).toBeInTheDocument();
    expect(screen.queryByText(/海底滑坡/)).toBeNull();
    await waitFor(() =>
      expect(screen.getByTestId('independent-vtu-result')).toHaveAttribute(
        'data-frame-source',
        'Step 589 · 0.800 s'
      )
    );
    expect(screen.getByTestId('phase-channel-solid')).toBeInTheDocument();
    expect(screen.getByTestId('phase-channel-water')).toBeInTheDocument();
    expect(screen.getByTestId('dual-phase-legends')).toBeInTheDocument();
    expect(screen.getByTestId('result-playback')).toBeInTheDocument();
    const solidScaleBtn = screen.getByRole('button', { name: /Solid Scale settings/i });
    expect(solidScaleBtn.querySelector('span[style*="linear-gradient"]')).toBeNull();

    const eyeButton = screen.getByRole('button', { name: /Solid: Toggle phase visibility/i });
    await act(async () => {
      fireEvent.click(eyeButton);
    });
    expect(sceneMock.instances[0].setPhaseOptions).toHaveBeenCalledWith(
      'solid',
      expect.objectContaining({ visible: false })
    );
    expect(sceneMock.instances[0].setOrientationBottomOffset).toHaveBeenCalledWith(92);

    const waterEyeButton = screen.getByRole('button', { name: /Fluid: Toggle phase visibility/i });
    await act(async () => {
      fireEvent.click(waterEyeButton);
    });
    expect(screen.getByText(/All material phases are currently hidden/i)).toBeInTheDocument();
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: /Show all/i }));
    });
    expect(screen.queryByText(/All material phases are currently hidden/i)).toBeNull();
    expect(screen.getByRole('button', { name: /Save image/i })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Export video/i })).toBeInTheDocument();
    const topRight = screen.getByTestId('viewport-topright-actions');
    const topRightButtons = topRight.querySelectorAll(':scope > button, :scope > div > button');
    expect(topRightButtons).toHaveLength(2);
    expect(topRightButtons[0]).toHaveAttribute('aria-label', 'Save image');
    expect(topRightButtons[1]).toHaveAttribute('aria-label', 'View controls');
  });

  it('adapts initial viewport background and style to dark/light themes and expands unified 14 palettes via More toggle', async () => {
    localStorage.clear();
    document.documentElement.classList.add('dark');
    try {
      expect(ALL_PALETTES.length).toBeGreaterThanOrEqual(14);
      expect(SOLID_PALETTES).toEqual(ALL_PALETTES);
      expect(WATER_PALETTES).toEqual(ALL_PALETTES);

      const onClose = vi.fn();
      const onReset = vi.fn();
      const onPaletteChange = vi.fn();
      render(
        <IndependentResultPreview
          directory="/tmp/project"
          sessionId="sess-dark"
          series={{
            kind: 'unified-dual-phase',
            frames: [{ path: 'results/f1.json', name: 'Step 1 · 0.000 s', step: 1, time: 0 }],
          }}
          onSeries={vi.fn()}
        >
          <div>empty</div>
        </IndependentResultPreview>
      );
      await waitFor(() => expect(screen.getByTestId('dual-phase-dock')).toBeInTheDocument());
      expect(sceneMock.instances.at(-1)?.setDisplaySettings).toHaveBeenLastCalledWith(
        expect.objectContaining({
          background: '#1b1d22',
          backgroundStyle: 'studio',
        })
      );

      await act(async () => {
        document.documentElement.classList.remove('dark');
      });
      await waitFor(() =>
        expect(sceneMock.instances.at(-1)?.setDisplaySettings).toHaveBeenLastCalledWith(
          expect.objectContaining({
            background: '#f6f8fc',
            backgroundStyle: 'studio',
          })
        )
      );

      render(
        <ScaleSettingsPopover
          activePhase="solid"
          phases={[
            {
              phase: 'solid',
              visible: true,
              field: 'displacement_magnitude',
              label: 'Displacement',
              palette: 'rainbow',
              uniformColor: false,
              customRange: null,
            },
          ]}
          frame={{
            points: [],
            phases: {
              solid: {
                phase: 'solid',
                label: '固相',
                cloud: makeCloud(2),
                totalCount: 2,
                fields: [{ key: 'displacement_magnitude', label: '位移', unit: 'm' }],
                ranges: { displacement_magnitude: [0.1, 0.9] },
              },
            },
          }}
          layout="horiz-stack"
          onSelectPhase={vi.fn()}
          onPaletteChange={onPaletteChange}
          onCustomRangeChange={vi.fn()}
          onOpacityChange={vi.fn()}
          onLayoutChange={vi.fn()}
          onResetDefaults={onReset}
          onClose={onClose}
        />
      );
      expect(screen.getByRole('button', { name: 'Rainbow' })).toBeInTheDocument();
      expect(screen.getByRole('button', { name: 'Fast' })).toBeInTheDocument();
      expect(screen.queryByRole('button', { name: 'Turbo' })).toBeNull();

      fireEvent.click(screen.getByRole('button', { name: 'More' }));
      expect(screen.getByRole('button', { name: 'Less' })).toBeInTheDocument();
      for (const id of ALL_PALETTES) {
        expect(screen.getByRole('button', { name: PALETTES[id].defaultLabel })).toBeInTheDocument();
      }
      fireEvent.click(screen.getByRole('button', { name: 'Turbo' }));
      expect(onPaletteChange).toHaveBeenCalledWith('solid', 'turbo');

      fireEvent.click(screen.getByRole('button', { name: 'Reset defaults' }));
      expect(onReset).toHaveBeenCalledOnce();
      fireEvent.keyDown(window, { key: 'Escape' });
      expect(onClose).toHaveBeenCalledOnce();
    } finally {
      document.documentElement.classList.remove('dark');
      localStorage.clear();
    }
  });

  it('defaults both solid and fluid to 100% opaque and persists per-model post-processing settings across conversation switches without auto-reset', async () => {
    const seriesA = {
      kind: 'unified-dual-phase' as const,
      title: '波浪货船',
      frames: [
        { path: 'results/boat/frames/000001.json', name: 'Step 10 · 0.100 s', step: 10, time: 0.1, time_unit: 's' },
        { path: 'results/boat/frames/000002.json', name: 'Step 20 · 0.200 s', step: 20, time: 0.2, time_unit: 's' },
      ],
    };
    const seriesB = {
      kind: 'unified-dual-phase' as const,
      title: '溃坝模型',
      frames: [
        { path: 'results/dam/frames/000001.json', name: 'Step 1 · 0.010 s', step: 1, time: 0.01, time_unit: 's' },
      ],
    };

    const viewA = render(
      <IndependentResultPreview
        directory="/tmp/conv-boat"
        sessionId="sess-boat"
        series={seriesA}
        onSeries={vi.fn()}
      >
        <div>empty</div>
      </IndependentResultPreview>
    );

    await waitFor(() => expect(screen.getByTestId('dual-phase-dock')).toBeInTheDocument());

    // 1. Both solid and water MUST default to opaque (1.0)
    expect(sceneMock.instances[0].setPhaseOptions).toHaveBeenCalledWith(
      'solid',
      expect.objectContaining({ opacity: 1.0 })
    );
    expect(sceneMock.instances[0].setPhaseOptions).toHaveBeenCalledWith(
      'water',
      expect.objectContaining({ opacity: 1.0 })
    );

    // 2. Customize solid (translucent 55% + Viridis), water (translucent 68% + Plasma), layout Vertical, and step to frame 2
    fireEvent.click(screen.getByRole('button', { name: /Solid Scale settings/i }));
    expect(screen.getByTestId('phase-translucent-toggle')).toHaveAttribute('aria-checked', 'false');
    fireEvent.click(screen.getByTestId('phase-translucent-toggle'));
    fireEvent.change(screen.getByTestId('phase-opacity-slider'), { target: { value: '55' } });
    fireEvent.click(screen.getByRole('button', { name: 'Viridis' }));
    fireEvent.click(screen.getByRole('button', { name: 'Vertical' }));

    // Switch popover tab to Fluid and set translucent 68%
    const popover = screen.getByTestId('scale-settings-popover');
    fireEvent.click(popover.querySelectorAll('button')[1]);
    expect(screen.getByTestId('phase-translucent-toggle')).toHaveAttribute('aria-checked', 'false');
    fireEvent.click(screen.getByTestId('phase-translucent-toggle'));
    fireEvent.change(screen.getByTestId('phase-opacity-slider'), { target: { value: '68' } });
    fireEvent.click(screen.getByRole('button', { name: 'Close' }));

    // Step forward to frame 2 via keyboard ArrowRight
    fireEvent.keyDown(screen.getByTestId('independent-vtu-result'), { key: 'ArrowRight' });

    await waitFor(() => {
      expect(sceneMock.instances[0].setPhaseOptions).toHaveBeenLastCalledWith(
        'water',
        expect.objectContaining({ opacity: 0.68 })
      );
    });

    // Re-rendering with a brand-new identical series object reference must NOT reset anything
    viewA.rerender(
      <IndependentResultPreview
        directory="/tmp/conv-boat"
        sessionId="sess-boat"
        series={{
          ...seriesA,
          frames: seriesA.frames.map((f) => ({ ...f })),
        }}
        onSeries={vi.fn()}
      >
        <div>empty</div>
      </IndependentResultPreview>
    );
    expect(sceneMock.instances[0].setPhaseOptions).toHaveBeenLastCalledWith(
      'water',
      expect.objectContaining({ opacity: 0.68 })
    );

    // 3. Unmount Conversation A and mount Conversation B (isolated model)
    viewA.unmount();

    const viewB = render(
      <IndependentResultPreview
        directory="/tmp/conv-dam"
        sessionId="sess-dam"
        series={seriesB}
        onSeries={vi.fn()}
      >
        <div>empty</div>
      </IndependentResultPreview>
    );
    await waitFor(() => expect(screen.getByTestId('dual-phase-dock')).toBeInTheDocument());
    const sceneB = sceneMock.instances.at(-1)!;
    // Model B starts cleanly opaque (1.0) with default solid=rainbow & water=cool_warm
    expect(sceneB.setPhaseOptions).toHaveBeenCalledWith(
      'solid',
      expect.objectContaining({ opacity: 1.0, palette: 'rainbow' })
    );
    expect(sceneB.setPhaseOptions).toHaveBeenCalledWith(
      'water',
      expect.objectContaining({ opacity: 1.0, palette: 'cool_warm' })
    );
    viewB.unmount();

    // 4. Return to Conversation A with async series hydration (null -> seriesA, matching SimulationWorkspace)
    const viewAReturn = render(
      <IndependentResultPreview
        directory="/tmp/conv-boat"
        sessionId="sess-boat"
        series={null}
        onSeries={vi.fn()}
      >
        <div>empty</div>
      </IndependentResultPreview>
    );
    viewAReturn.rerender(
      <IndependentResultPreview
        directory="/tmp/conv-boat"
        sessionId="sess-boat"
        series={seriesA}
        onSeries={vi.fn()}
      >
        <div>empty</div>
      </IndependentResultPreview>
    );

    await waitFor(() => expect(screen.getByTestId('dual-phase-dock')).toBeInTheDocument());
    const sceneAReturn = sceneMock.instances.at(-1)!;
    expect(sceneAReturn.setPhaseOptions).toHaveBeenCalledWith(
      'solid',
      expect.objectContaining({ opacity: 0.55, palette: 'viridis' })
    );
    expect(sceneAReturn.setPhaseOptions).toHaveBeenCalledWith(
      'water',
      expect.objectContaining({ opacity: 0.68 })
    );
    // Verify frame 2 was requested directly (index 1 persisted, NOT reset to 0!)
    expect(window.electron.precisionCad.request).toHaveBeenCalledWith(
      '/tmp/conv-boat',
      'sess-boat',
      expect.objectContaining({
        action: 'get_result_frame',
        source_path: 'results/boat/frames/000002.json',
      })
    );
    // Verify Vertical layout was preserved
    expect(screen.getByTestId('dual-phase-legends').className).toContain('top-14');
    viewAReturn.unmount();
  });

  it.each(['contact_normal_force', 'stress_xx', 'body_index'])('drops cached rigid %s', (fieldKey) => {
    localStorage.setItem(postStateStorageKey('old'), JSON.stringify({
      rigidControl: { fieldKey, uniformColor: false, palette: 'rainbow', customRange: [0, 5] },
    }));
    expect(readPostProcessState('old', 1).rigidControl).toMatchObject({
      fieldKey: '', uniformColor: true, palette: 'cividis', customRange: null,
    });
  });

  it('filters standalone rigid VTU arrays by label even in a solid packet', async () => {
    const path = 'output/rigid_state.vtu';
    const fields = [{ key: 'vtu.a', label: 'contact_force' }, { key: 'vtu.b', label: 'velocity [1]' }];
    const solid = { fields, positions: [1, 0, 0], particle_ids: [0], total_points: 1, scalars: {}, ranges: {} };
    (window.electron.precisionCad.request as ReturnType<typeof vi.fn>).mockResolvedValueOnce({
      ok: true, result: { result_frame: { source_path: path, fields, phases: { solid } } },
    });
    render(<IndependentResultPreview directory="/tmp/vtu" sessionId="vtu" onSeries={vi.fn()}
      series={{ kind: 'vtu', frames: [{ path, name: path }] }}>empty</IndependentResultPreview>);
    const picker = await screen.findByRole('combobox', { name: 'Point field' });
    expect(sceneMock.instances.at(-1)!.setPhaseOptions).toHaveBeenCalledWith('rigid',
      expect.objectContaining({ field: '', palette: 'cividis', uniformColor: true }));
    fireEvent.keyDown(picker, { key: 'ArrowDown' });
    expect(screen.getAllByRole('option').map(o => o.textContent)).toEqual(['Uniform color', 'velocity [1]']);
  });

  it('distinguishes deformable solid and rigid body cleanly in mixed frames while keeping 2-slot dock', async () => {
    (window.electron.precisionCad.request as ReturnType<typeof vi.fn>).mockResolvedValueOnce({
      ok: true,
      result: {
        result_frame: {
          source_path: 'results/mixed-1/frames/000001.json',
          step: 42,
          time: 0.4,
          time_unit: 's',
          total_points: 7,
          points: [],
          ranges: { displacement_magnitude: [0.0, 0.5], velocity_magnitude: [0, 3.0] },
          fields: [],
          bounding_box: [
            [0, 0, 0],
            [2, 1, 1],
          ],
          phases: {
            solid: {
              phase: 'solid',
              label: '固相',
              total_points: 2,
              bounding_box: [
                [0, 0, 0],
                [1, 1, 1],
              ],
              positions: [0, 0, 0, 0.5, 0, 0],
              particle_ids: [0, 1],
              scalars: {
                displacement_magnitude: [0.0, 0.5],
                stress_von_mises: [10, 200],
              },
              ranges: {
                displacement_magnitude: [0.0, 0.5],
                stress_von_mises: [10, 200],
              },
              fields: [
                { key: 'displacement_magnitude', label: '位移', unit: 'm' },
                { key: 'stress_von_mises', label: 'Von Mises', unit: 'Pa' },
              ],
            },
            rigid: {
              phase: 'rigid',
              label: '刚体',
              representation: 'mesh',
              total_points: 3,
              bounding_box: [
                [1, 0, 0],
                [2, 1, 1],
              ],
              positions: [1, 0, 0, 2, 0, 0, 1.5, 1, 0],
              triangles: [0, 1, 2],
              particle_ids: [0, 1, 2],
              scalars: {
                displacement_magnitude: [1.2, 1.2, 1.2],
                velocity_magnitude: [0.5, 1.5, 2.5],
                contact_normal_force: [1, 2, 3],
              },
              ranges: {
                displacement_magnitude: [1.2, 1.2],
                velocity_magnitude: [0.5, 2.5],
              },
              fields: [
                { key: 'displacement_magnitude', label: '位移', unit: 'm' },
                { key: 'velocity_magnitude', label: '速度', unit: 'm/s' },
                { key: 'contact_normal_force', label: '法向接触力', unit: 'N' },
                { key: 'stress_xx', label: '应力', unit: 'Pa' },
              ],
            },
            water: {
              phase: 'water',
              label: '液相',
              total_points: 2,
              bounding_box: [
                [0, 0, 0],
                [2, 1, 1],
              ],
              positions: [0.2, 0.2, 0.2, 0.8, 0.2, 0.2],
              particle_ids: [0, 1],
              scalars: { velocity_magnitude: [0, 3.0] },
              ranges: { velocity_magnitude: [0, 3.0] },
              fields: [{ key: 'velocity_magnitude', label: '速度', unit: 'm/s' }],
            },
          },
        },
      },
    });

    const view = render(
      <IndependentResultPreview
        directory="/tmp/mixed-project"
        sessionId="sess-mixed"
        series={{
          kind: 'unified-dual-phase',
          title: '刚柔耦合',
          frames: [
            { path: 'results/mixed-1/frames/000001.json', name: 'Step 42 · 0.400 s', step: 42, time: 0.4, time_unit: 's' },
          ],
        }}
        onSeries={vi.fn()}
      >
        <div>empty</div>
      </IndependentResultPreview>
    );

    await waitFor(() => expect(screen.getByTestId('dual-phase-dock')).toBeInTheDocument());

    // Bottom dock stays strictly 2-slot (Solid | Fluid)
    expect(screen.getByTestId('phase-channel-solid')).toBeInTheDocument();
    expect(screen.getByTestId('phase-channel-water')).toBeInTheDocument();

    // HUD distinguishes Solid, Rigid, and Fluid counts
    expect(screen.getByText(/Solid 2 · Rigid 3 · Fluid 2/)).toBeInTheDocument();

    // Scene receives deformable solid (rainbow field) and rigid body (neutral cividis uniform) independently
    const scene = sceneMock.instances.at(-1)!;
    expect(scene.setPhaseOptions).toHaveBeenCalledWith(
      'solid',
      expect.objectContaining({ visible: true, palette: 'rainbow', uniformColor: false })
    );
    expect(scene.setPhaseOptions).toHaveBeenCalledWith(
      'rigid',
      expect.objectContaining({ visible: true, palette: 'cividis', uniformColor: true, field: '' })
    );

    // By default, uniform rigid does not clutter the legend; deformable solid & fluid legends are shown
    expect(screen.getByText(/Solid \(Deformable\) · Displacement/)).toBeInTheDocument();
    expect(screen.getByText(/Fluid · Velocity/)).toBeInTheDocument();
    expect(screen.queryByText(/Solid \(Rigid\)/)).toBeNull();

    // Opening Solid scale settings reveals Deformable / Rigid sub-target switcher
    fireEvent.click(screen.getByRole('button', { name: 'Solid Scale settings' }));
    expect(screen.getByTestId('solid-subtarget-switcher')).toBeInTheDocument();

    // Switch to Rigid sub-target and color by Velocity
    if (!Element.prototype.scrollIntoView) {
      Element.prototype.scrollIntoView = () => {};
    }
    fireEvent.click(screen.getByTestId('solid-subtarget-rigid'));
    fireEvent.keyDown(screen.getByTestId('solid-subtarget-field'), { key: 'ArrowDown' });
    expect(screen.getAllByRole('option').map(o => o.textContent)).toEqual(['Displacement', 'Velocity', 'Uniform color']);
    fireEvent.click(screen.getByRole('option', { name: /^Velocity/i }));

    await waitFor(() => {
      expect(screen.getByText(/Solid \(Rigid\) · Velocity/)).toBeInTheDocument();
    });
    expect(scene.setPhaseOptions).toHaveBeenLastCalledWith(
      'water',
      expect.any(Object)
    );
    expect(scene.setPhaseOptions).toHaveBeenCalledWith(
      'rigid',
      expect.objectContaining({
        visible: true,
        field: 'velocity_magnitude',
        uniformColor: false,
      })
    );

    // Toggle only Rigid visibility via inline eye button
    fireEvent.click(screen.getByTestId('solid-subtarget-rigid-eye'));
    await waitFor(() => {
      expect(scene.setPhaseOptions).toHaveBeenCalledWith(
        'rigid',
        expect.objectContaining({ visible: false })
      );
    });
    expect(screen.queryByText(/Solid \(Rigid\) · Velocity/)).toBeNull();
    expect(screen.getByText(/Solid \(Deformable\) · Displacement/)).toBeInTheDocument();

    view.unmount();
  });

  it('uses uniform Cividis without sub-target tabs when rigid is the only solid', async () => {
    (window.electron.precisionCad.request as ReturnType<typeof vi.fn>).mockResolvedValueOnce({
      ok: true,
      result: {
        result_frame: {
          source_path: 'results/rigid-only/frames/000001.json',
          step: 12,
          time: 0.2,
          time_unit: 's',
          total_points: 5,
          points: [],
          ranges: { displacement_magnitude: [0.0, 0.3], velocity_magnitude: [0, 1.5] },
          fields: [],
          bounding_box: [
            [0, 0, 0],
            [2, 1, 1],
          ],
          phases: {
            rigid: {
              phase: 'rigid',
              label: '刚体',
              representation: 'mesh',
              total_points: 3,
              bounding_box: [
                [0, 0, 0],
                [1, 1, 1],
              ],
              positions: [0, 0, 0, 1, 0, 0, 0.5, 1, 0],
              triangles: [0, 1, 2],
              particle_ids: [0, 1, 2],
              scalars: { displacement_magnitude: [0.0, 0.15, 0.3] },
              ranges: { displacement_magnitude: [0.0, 0.3] },
              fields: [{ key: 'displacement_magnitude', label: '位移', unit: 'm' }],
            },
            water: {
              phase: 'water',
              label: '液相',
              total_points: 2,
              bounding_box: [
                [0, 0, 0],
                [2, 1, 1],
              ],
              positions: [0.2, 0.2, 0.2, 0.8, 0.2, 0.2],
              particle_ids: [0, 1],
              scalars: { velocity_magnitude: [0, 1.5] },
              ranges: { velocity_magnitude: [0, 1.5] },
              fields: [{ key: 'velocity_magnitude', label: '速度', unit: 'm/s' }],
            },
          },
        },
      },
    });

    const view = render(
      <IndependentResultPreview
        directory="/tmp/rigid-only-project"
        sessionId="sess-rigid-only"
        series={{
          kind: 'unified-dual-phase',
          title: '波浪冲击刚体船',
          frames: [
            { path: 'results/rigid-only/frames/000001.json', name: 'Step 12 · 0.200 s', step: 12, time: 0.2, time_unit: 's' },
          ],
        }}
        onSeries={vi.fn()}
      >
        <div>empty</div>
      </IndependentResultPreview>
    );

    await waitFor(() => expect(screen.getByTestId('dual-phase-dock')).toBeInTheDocument());
    const scene = sceneMock.instances.at(-1)!;
    expect(scene.setPhaseOptions).toHaveBeenCalledWith(
      'rigid',
      expect.objectContaining({ visible: true, palette: 'cividis', uniformColor: true, field: '' })
    );
    expect(screen.getByText(/Rigid · Uniform/)).toBeInTheDocument();
    expect(screen.queryByText(/Solid · Displacement/)).toBeNull();
    // Open Rigid scale popover -> NO sub-target switcher when only rigid exists
    fireEvent.click(screen.getByRole('button', { name: 'Rigid Scale settings' }));
    expect(screen.queryByTestId('solid-subtarget-switcher')).toBeNull();

    view.unmount();
  });

  it('allows only uniform color, displacement and velocity even when rigid contact fields are published', async () => {
    const rigidTractionFrame = {
      source_path: 'results/rigid-pillar/frames/000001.json',
      step: 120,
      time: 1.2,
      time_unit: 's',
      total_points: 5,
      points: [],
      ranges: {
        contact_normal_force: [0, 8.439],
        contact_normal_traction: [0, 4250],
        displacement_magnitude: [0, 0],
        velocity_magnitude: [0, 2.4],
      },
      fields: [],
      bounding_box: [
        [0, 0, 0],
        [4, 2, 1],
      ],
      phases: {
        rigid: {
          phase: 'rigid',
          label: '刚体',
          representation: 'mesh',
          total_points: 3,
          bounding_box: [
            [1.5, 0.5, 0],
            [2.0, 1.0, 1],
          ],
          positions: [1.5, 0.5, 0, 2.0, 0.5, 0, 1.75, 1.0, 1],
          triangles: [0, 1, 2],
          particle_ids: [0, 1, 2],
          scalars: {
            contact_normal_force: [0, 4.22, 8.439],
            contact_normal_traction: [0, 2100, 4250],
            displacement_magnitude: [0, 0, 0],
            velocity_magnitude: [0, 1, 2],
          },
          ranges: {
            contact_normal_force: [0, 8.439],
            contact_normal_traction: [0, 4250],
            displacement_magnitude: [0, 0],
            velocity_magnitude: [0, 2],
          },
          fields: [
            { key: 'contact_normal_force', label: '法向接触力', unit: 'N' },
            { key: 'contact_normal_traction', label: '法向接触应力', unit: 'Pa' },
            { key: 'displacement_magnitude', label: '位移', unit: 'm' },
            { key: 'velocity_magnitude', label: '速度', unit: 'm/s' },
          ],
        },
        water: {
          phase: 'water',
          label: '液相',
          total_points: 2,
          bounding_box: [
            [0, 0, 0],
            [4, 2, 1],
          ],
          positions: [0.2, 0.2, 0.2, 0.8, 0.2, 0.2],
          particle_ids: [0, 1],
          scalars: { velocity_magnitude: [0, 2.4] },
          ranges: { velocity_magnitude: [0, 2.4] },
          fields: [{ key: 'velocity_magnitude', label: '速度', unit: 'm/s' }],
        },
      },
    } satisfies CadResultFrame;
    const requested: string[] = [];
    vi.mocked(window.electron.precisionCad.request).mockImplementation(async (_dir, _session, req) => {
      if (req.action !== 'get_result_frame') throw new Error(req.action);
      const key = req.phase_fields!.solid;
      requested.push(key);
      const frame = structuredClone(rigidTractionFrame);
      const rigid = frame.phases.rigid;
      for (const column of Object.keys(rigid.scalars) as (keyof typeof rigid.scalars)[]) {
        if (column !== key) {
          Reflect.deleteProperty(rigid.scalars, column);
          Reflect.deleteProperty(rigid.ranges, column);
        }
      }
      return { ok: true, result: { result_frame: frame } };
    });

    const view = render(
      <IndependentResultPreview
        directory="/tmp/rigid-pillar"
        sessionId="sess-rigid-pillar"
        series={{
          kind: 'unified-dual-phase',
          title: '水槽冲刷刚体柱',
          selectedSample: { hasSolid: false, sample_ids: { rigid: 'r' }, phase_fields: {} },
          frames: [
            { path: 'results/rigid-pillar/frames/000001.json', name: 'Step 120', step: 120, time: 1.2, time_unit: 's' },
          ],
        }}
        onSeries={vi.fn()}
      >
        <div>empty</div>
      </IndependentResultPreview>
    );

    await waitFor(() => expect(screen.getByTestId('dual-phase-dock')).toBeInTheDocument());
    await waitFor(() => {
      expect(screen.getByText(/Rigid · Uniform/)).toBeInTheDocument();
    });
    expect(screen.queryByText(/Solid ·/)).toBeNull();
    const scene = sceneMock.instances.at(-1)!;
    expect(scene.setPhaseOptions).toHaveBeenCalledWith(
      'rigid',
      expect.objectContaining({
        visible: true,
        field: '',
        palette: 'cividis',
        uniformColor: true,
      })
    );

    // Popover top tab also reads Rigid rather than Solid
    fireEvent.click(screen.getByRole('button', { name: 'Rigid Scale settings' }));
    const popover = screen.getByTestId('scale-settings-popover');
    expect(popover).toHaveTextContent('Rigid');
    expect(popover).not.toHaveTextContent('Solid');

    if (!Element.prototype.scrollIntoView) {
      Element.prototype.scrollIntoView = () => {};
    }
    const rigidFieldTrigger = screen.getByRole('combobox', { name: 'Rigid Select phase field' });
    fireEvent.keyDown(rigidFieldTrigger, { key: 'ArrowDown' });
    expect(screen.getAllByRole('option').map(o => o.textContent)).toEqual(['Displacement', 'Velocity', 'Uniform color']);
    fireEvent.click(screen.getByRole('option', { name: 'Velocity' }));
    await waitFor(() => {
      expect(screen.getByText(/Rigid · Velocity/)).toBeInTheDocument();
    });
    expect(scene.setPhaseOptions).toHaveBeenCalledWith(
      'rigid',
      expect.objectContaining({ field: 'velocity_magnitude', uniformColor: false })
    );

    expect(requested).toEqual(['position', 'velocity_magnitude']);
    view.unmount();
  });

  it('keeps playback canvas layout zero-jitter by floating frame-loading status with >=220ms debounce', async () => {
    let releaseFrame!: () => void;
    const gate = new Promise<void>((resolve) => {
      releaseFrame = resolve;
    });
    const requestMock = vi.mocked(window.electron.precisionCad.request);
    const defaultImpl = requestMock.getMockImplementation()!;
    requestMock.mockImplementationOnce(async (dir, sid, req) => {
      await gate;
      return defaultImpl(dir, sid, req);
    });

    const view = render(
      <IndependentResultPreview
        directory="/tmp/playback-jitter"
        sessionId="sess-jitter"
        series={{
          kind: 'unified-dual-phase',
          title: '播放防跳动测试',
          frames: [
            { path: 'results/jitter/frames/000001.json', name: 'Step 1', step: 1, time: 0.01, time_unit: 's' },
            { path: 'results/jitter/frames/000002.json', name: 'Step 2', step: 2, time: 0.02, time_unit: 's' },
          ],
        }}
        onSeries={vi.fn()}
      >
        <div>empty</div>
      </IndependentResultPreview>
    );

    const section = screen.getByTestId('independent-vtu-result');
    // Section must NEVER mount an in-flow <p> banner above the WebGL viewport container
    expect(section.children).toHaveLength(1);
    expect(section.querySelector(':scope > p')).toBeNull();
    // During <220ms loading window, floating status HUD stays hidden to prevent flicker
    expect(screen.queryByTestId('result-frame-status-hud')).toBeNull();

    // After >=220ms while still waiting, status appears as an out-of-flow absolute HUD inside the viewport
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 260));
    });
    const hud = screen.getByTestId('result-frame-status-hud');
    expect(hud.className).toContain('absolute');
    expect(hud.className).toContain('pointer-events-none');
    // Outer flex section child count remains strictly 1 (0px canvas height shift)
    expect(section.children).toHaveLength(1);

    // Once frame resolves and draws, floating HUD disappears cleanly
    releaseFrame();
    await waitFor(() => {
      expect(screen.queryByTestId('result-frame-status-hud')).toBeNull();
    });
    expect(section.children).toHaveLength(1);

    view.unmount();
  });

  it('handles scalar-less rigid VTU surface mesh cleanly alongside deformable soil and water', async () => {
    (window.electron.precisionCad.request as ReturnType<typeof vi.fn>).mockResolvedValueOnce({
      ok: true,
      result: {
        result_frame: {
          source_path: 'results/pile-vtu/frames/000001.json',
          step: 2107,
          time: 4.364,
          time_unit: 's',
          total_points: 7,
          points: [],
          ranges: { displacement_magnitude: [0.0, 2.5] },
          fields: [],
          bounding_box: [
            [-0.55, -0.55, -10.4],
            [10.5, 10.5, 44.0],
          ],
          phases: {
            solid: {
              phase: 'solid',
              label: '固相',
              representation: 'particles',
              total_points: 2,
              bounding_box: [
                [0, 0, -10],
                [10, 10, 42],
              ],
              positions: [1, 1, 10, 2, 2, 20],
              particle_ids: [0, 1],
              scalars: { displacement_magnitude: [0.2, 2.5] },
              ranges: { displacement_magnitude: [0.2, 2.5] },
              fields: [{ key: 'displacement_magnitude', label: '位移', unit: 'm' }],
            },
            rigid: {
              phase: 'rigid',
              label: '刚体',
              representation: 'mesh',
              total_points: 3,
              triangle_count: 1,
              bounding_box: [
                [-0.55, -0.55, 2.2],
                [0.55, 0.55, 44.0],
              ],
              positions: [-0.55, -0.55, 2.2, 0.55, -0.55, 2.2, 0, 0, 44.0],
              triangles: [0, 1, 2],
              particle_ids: [0, 1, 2],
              scalars: {},
              ranges: {},
              fields: [],
            },
            water: {
              phase: 'water',
              label: '液相',
              representation: 'particles',
              total_points: 2,
              bounding_box: [
                [0, 0, -10],
                [10, 10, 42],
              ],
              positions: [1, 1, 10, 2, 2, 20],
              particle_ids: [0, 1],
              scalars: { velocity_magnitude: [0.0, 1.2] },
              ranges: { velocity_magnitude: [0.0, 1.2] },
              fields: [{ key: 'velocity_magnitude', label: '速度', unit: 'm/s' }],
            },
          },
        },
      },
    });

    const view = render(
      <IndependentResultPreview
        directory="/tmp/pile-vtu-project"
        sessionId="sess-pile-vtu"
        series={{
          kind: 'unified-dual-phase',
          title: 'ma2024_fig9_octree',
          frames: [
            { path: 'results/pile-vtu/frames/000001.json', name: 'Step 2107 · 4.364 s', step: 2107, time: 4.364, time_unit: 's' },
          ],
        }}
        onSeries={vi.fn()}
      >
        <div>empty</div>
      </IndependentResultPreview>
    );

    await waitFor(() => expect(screen.getByTestId('dual-phase-dock')).toBeInTheDocument());
    const scene = sceneMock.instances.at(-1)!;
    expect(scene.setPhaseOptions).toHaveBeenCalledWith(
      'rigid',
      expect.objectContaining({ visible: true, palette: 'cividis', uniformColor: true, field: '' })
    );

    fireEvent.click(screen.getByRole('button', { name: 'Solid Scale settings' }));
    fireEvent.click(screen.getByTestId('solid-subtarget-rigid'));
    const rigidFieldSelect = screen.getByTestId('solid-subtarget-field');
    expect(rigidFieldSelect).toHaveAttribute('data-value', '__uniform__');

    // Can hide deformable soil to isolate the rigid pile
    fireEvent.click(screen.getByTestId('solid-subtarget-deformable-eye'));
    await waitFor(() => {
      expect(scene.setPhaseOptions).toHaveBeenCalledWith(
        'solid',
        expect.objectContaining({ visible: false })
      );
    });

    view.unmount();
  });
});
