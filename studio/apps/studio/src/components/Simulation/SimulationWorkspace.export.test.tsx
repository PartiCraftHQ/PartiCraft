import { Blob as NodeBlob } from 'node:buffer';
import { act, fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { SimulationWorkspace } from './SimulationWorkspace';

type Playback = {
  index: number;
  exporting: boolean;
  onExport: (
    format: 'gif' | 'webm' | 'mp4',
    speed: number,
    resolution: 'source',
    target?: string
  ) => Promise<string | null>;
  onCancelExport: () => void;
};
const harness = vi.hoisted(() => ({
  backend: 'compute' as 'compute' | 'mpm',
  jobId: 'original-job',
  playback: null as Playback | null,
  request: vi.fn(),
  computeState: vi.fn(),
  computeRequest: vi.fn(),
  readState: vi.fn(),
  showSaveDialog: vi.fn(),
  showMessageBox: vi.fn(),
  writeBinaryFile: vi.fn(),
  holdEncoderStop: false,
  finishEncoder: null as null | (() => void),
  encoderStarted: false,
  stopTrack: vi.fn(),
  recordingEvents: [] as Array<{ event: string; time: number }>,
  manualCapture: true,
  captureRates: [] as number[],
  capturedFrameRequests: vi.fn(),
  workflowState: null as Record<string, unknown> | null,
}));

vi.mock('../../i18n', () => ({
  defineMessages: (messages: unknown) => messages,
  useIntl: () => ({
    formatMessage: ({ defaultMessage }: { defaultMessage: string }) => defaultMessage,
    formatNumber: (value: number) => String(value),
  }),
}));
vi.mock('../../acp/sessions', () => ({
  acpGetSessionListItem: async () => ({ workingDir: '/project/current' }),
}));
vi.mock('../../projects/ProjectContext', () => ({
  useProject: () => ({ selectProject: vi.fn() }),
}));
vi.mock('../../workflow/useWorkflow', () => ({
  useWorkflow: () => ({ state: harness.workflowState }),
}));
vi.mock('../Layout/NavigationContext', () => ({
  useNavigationContext: () => ({ isNavExpanded: false, setIsNavExpanded: vi.fn() }),
}));
vi.mock('../Geometry/NativeGeometryPanel', () => ({
  hasNativeGeometry: () => false,
  useNativeGeometryState: () => null,
  NativeGeometryPanel: () => null,
}));
vi.mock('./simulationClient', async (importOriginal) => ({
  ...(await importOriginal<typeof import('./simulationClient')>()),
  simulationRequest: harness.request,
  solverRequest: vi.fn(),
  loadPointCloud: vi.fn(),
}));
vi.mock('./ParticlePreview', async () => {
  const React = await import('react');
  return {
    ParticlePreview: ({
      onCanvasReady,
    }: {
      onCanvasReady?: (canvas: HTMLCanvasElement | null) => void;
    }) => {
      React.useEffect(() => {
        const canvas = document.createElement('canvas');
        canvas.width = canvas.height = 16;
        onCanvasReady?.(canvas);
        return () => onCanvasReady?.(null);
      }, [onCanvasReady]);
      return <div>Result canvas fixture</div>;
    },
  };
});
vi.mock('./ResultPlayback', () => ({
  ResultPlayback: (props: Playback) => {
    harness.playback = props;
    return null;
  },
}));
vi.mock('./FieldLegend', () => ({ FieldLegend: () => null }));

const originalElectron = window.electron;
const originalCaptureStream = Object.getOwnPropertyDescriptor(
  HTMLCanvasElement.prototype,
  'captureStream'
);
const directory = '/project/current';

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}

function manifest(jobId: string) {
  return {
    fields: [
      { key: 'pressure', unit: 'Pa' },
      { key: 'density', unit: 'kg/m³' },
    ],
    phases: ['solid', 'water'],
    frames: Array.from({ length: jobId === 'original-job' ? 4 : 5 }, (_, index) => ({
      frame_id: String(index),
      time: index / 10,
    })),
  };
}

function frame(index: number) {
  return { frame_index: index, time: index / 10, time_unit: 's', points: [] };
}

function content(hidden = false) {
  return (
    <MemoryRouter initialEntries={['/pair?resumeSessionId=current']}>
      <SimulationWorkspace hidden={hidden} />
    </MemoryRouter>
  );
}

function sourceState() {
  return {
    revision: harness.jobId,
    job_id: harness.jobId,
    geometry_id: 'source-geometry',
    geometry: { geometry: { geometry_id: 'source-geometry', units: 'm' } },
  };
}

async function advance(ms = 50) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

async function until(predicate: () => boolean, timeout = 4000) {
  for (let elapsed = 0; elapsed < timeout && !predicate(); elapsed += 50) await advance();
  expect(predicate()).toBe(true);
}

async function ready(backend: 'compute' | 'mpm' = 'compute') {
  harness.backend = backend;
  vi.useFakeTimers({
    toFake: [
      'setTimeout',
      'clearTimeout',
      'requestAnimationFrame',
      'cancelAnimationFrame',
      'performance',
    ],
  });
  const result = render(content());
  await until(
    () =>
      harness.playback?.index === 2 &&
      screen.getByRole('complementary').getAttribute('data-frame') === '2'
  );
  return result;
}

async function start(format: 'gif' | 'webm' | 'mp4' = 'gif', target: string | null = '/owned.gif') {
  const outcome: { done: boolean; path?: string | null; error?: Error } = { done: false };
  await act(async () => {
    void harness.playback!.onExport(format, 10, 'source', target ?? undefined).then(
      (path) => {
        outcome.done = true;
        outcome.path = path;
      },
      (error: Error) => {
        outcome.done = true;
        outcome.error = error;
      }
    );
  });
  return outcome;
}

beforeEach(() => {
  vi.clearAllMocks();
  localStorage.clear();
  localStorage.setItem(
    'mpm-studio.workspace.v2.current',
    JSON.stringify({
      jobId: 'original-job',
      tab: 'result',
      open: true,
      selectedFrame: 2,
    })
  );
  harness.backend = 'compute';
  harness.jobId = 'original-job';
  harness.workflowState = null;
  harness.playback = null;
  harness.holdEncoderStop = false;
  harness.finishEncoder = null;
  harness.encoderStarted = false;
  harness.recordingEvents = [];
  harness.manualCapture = true;
  harness.captureRates = [];
  harness.showSaveDialog.mockResolvedValue({ canceled: false, filePath: '/dialog.gif' });
  harness.showMessageBox.mockResolvedValue({ response: 0 });
  harness.writeBinaryFile.mockResolvedValue(true);
  harness.readState.mockImplementation(async () => sourceState());
  harness.computeState.mockImplementation(async () => sourceState());
  harness.computeRequest.mockImplementation(async (_root: string, route: string) => {
    const jobId = route.split('/')[2];
    if (route.endsWith('/results')) return manifest(jobId);
    const match = /\/frames\/(\d+)$/.exec(route);
    return match ? frame(Number(match[1])) : { job_id: jobId, status: 'completed', progress: 1 };
  });
  harness.request.mockImplementation(async (route: string, args: Record<string, unknown>) => {
    if (route === '/tools/get_geometry_artifact')
      return { geometry_id: 'source-geometry', units: 'm' };
    if (route === '/tools/get_job_status')
      return { job_id: args.job_id, status: 'completed', progress: 1 };
    if (route === '/tools/get_result_manifest') return manifest(String(args.job_id));
    if (route === '/tools/get_particle_frame') return frame(Number(args.frame_index));
    throw new Error(`Unexpected isolated request: ${route}`);
  });
  window.electron = {
    ...originalElectron,
    projects: {
      resolve: vi.fn().mockResolvedValue({
        path: directory,
        sessionId: 'current',
        project: { name: 'Export lifecycle fixture' },
      }),
      readState: harness.readState,
    },
    workflow: {
      read: vi.fn(async () => ({
        solver: { id: harness.backend, adapter: harness.backend === 'compute' ? 'abaqus' : 'mpm' },
      })),
    },
    compute: { state: harness.computeState, request: harness.computeRequest },
    geometry: { state: vi.fn().mockResolvedValue(null) },
    showSaveDialog: harness.showSaveDialog,
    showMessageBox: harness.showMessageBox,
    writeBinaryFile: harness.writeBinaryFile,
  } as unknown as typeof window.electron;
  vi.stubGlobal(
    'ResizeObserver',
    class {
      observe() {}
      disconnect() {}
    }
  );
  vi.stubGlobal(
    'fetch',
    vi.fn(() => {
      throw new Error('Network is forbidden in export tests');
    })
  );
  vi.stubGlobal('Blob', NodeBlob);
  const context = {
    clearRect: vi.fn(),
    drawImage: vi.fn(),
    save: vi.fn(),
    restore: vi.fn(),
    fillRect: vi.fn(),
    fillText: vi.fn(),
    translate: vi.fn(),
    rotate: vi.fn(),
    measureText: () => ({ width: 20 }),
    createLinearGradient: () => ({ addColorStop() {} }),
    getImageData: () => ({ width: 16, height: 16, data: new Uint8ClampedArray(16 * 16 * 4) }),
  };
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(
    context as unknown as CanvasRenderingContext2D
  );
  Object.defineProperty(HTMLCanvasElement.prototype, 'captureStream', {
    configurable: true,
    value: (rate: number) => {
      harness.captureRates.push(rate);
      const track = {
        stop: harness.stopTrack,
        ...(harness.manualCapture ? { requestFrame: harness.capturedFrameRequests } : {}),
      };
      return { getTracks: () => [track], getVideoTracks: () => [track] };
    },
  });
  vi.stubGlobal(
    'MediaRecorder',
    class extends EventTarget {
      static isTypeSupported() {
        return true;
      }
      state = 'inactive';
      ondataavailable: null | ((event: { data: NodeBlob }) => void) = null;
      onstop: null | (() => void) = null;
      start() {
        this.state = 'recording';
        harness.encoderStarted = true;
        queueMicrotask(() => {
          harness.recordingEvents.push({ event: 'start', time: performance.now() });
          this.dispatchEvent(new Event('start'));
        });
      }
      pause() {
        this.state = 'paused';
        queueMicrotask(() => {
          harness.recordingEvents.push({ event: 'pause', time: performance.now() });
          this.dispatchEvent(new Event('pause'));
        });
      }
      resume() {
        this.state = 'recording';
        queueMicrotask(() => {
          harness.recordingEvents.push({ event: 'resume', time: performance.now() });
          this.dispatchEvent(new Event('resume'));
        });
      }
      stop() {
        this.state = 'inactive';
        harness.recordingEvents.push({ event: 'stop', time: performance.now() });
        const finish = () => {
          this.ondataavailable?.({ data: new NodeBlob([new Uint8Array(256)]) });
          this.onstop?.();
        };
        if (harness.holdEncoderStop) harness.finishEncoder = finish;
        else queueMicrotask(finish);
      }
    }
  );
});

afterEach(() => {
  window.electron = originalElectron;
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  if (originalCaptureStream)
    Object.defineProperty(HTMLCanvasElement.prototype, 'captureStream', originalCaptureStream);
  else Reflect.deleteProperty(HTMLCanvasElement.prototype, 'captureStream');
});

describe('compatible/external result export lifecycle', () => {
  it.each(['complete', 'cancel', 'drop'] as const)('MP4 waits for final sample (%s)', async mode => {
    const stamps: number[] = [];
    const close = vi.fn();
    vi.stubGlobal('VideoFrame', class {
      constructor(_: unknown, readonly init: VideoFrameInit) {}
      close() {}
    });
    vi.stubGlobal('VideoEncoder', class {
      constructor(private callbacks: VideoEncoderInit) {}
      configure() {}
      close = close;
      encode(frame: { init: VideoFrameInit }) {
        const timestamp = frame.init.timestamp!;
        stamps.push(timestamp);
        if (stamps.length === 4 && mode !== 'complete') return;
        this.callbacks.output({ timestamp, type: 'key', byteLength: 32, copyTo: vi.fn() } as unknown as EncodedVideoChunk,
          { decoderConfig: { codec: 'avc1.420033', description: new Uint8Array([1, 66, 0, 51]) } });
      }
      async flush() {
        if (stamps.length === 4 && mode === 'cancel') await new Promise(() => {});
      }
    });
    await ready();
    const outcome = await start('mp4', '/owned.mp4');
    await until(() => stamps.length === 4);
    if (mode === 'cancel') await act(async () => harness.playback!.onCancelExport());
    await until(() => outcome.done);
    expect(stamps[0]).toBe(0);
    expect(stamps.every((t, i) => !i || t > stamps[i - 1])).toBe(true);
    expect(harness.captureRates).toEqual([]);
    expect(close).toHaveBeenCalledOnce();
    expect(harness.writeBinaryFile).toHaveBeenCalledTimes(mode === 'complete' ? 1 : 0);
    if (mode === 'complete') expect(outcome.path).toBe('/owned.mp4');
    else expect(outcome.error).toBeDefined();
  });

  it.each([true, false])(
    'creates capture only after the first painted frame and supports manual capture=%s',
    async (manual) => {
      harness.manualCapture = manual;
      await ready();
      const outcome = await start('webm');
      expect(harness.captureRates).toHaveLength(0);
      await until(() => outcome.done);
      expect(outcome.error).toBeUndefined();
      expect(harness.captureRates).toEqual(manual ? [0] : [0, 60]);
      expect(harness.capturedFrameRequests).toHaveBeenCalledTimes(manual ? 3 : 0);
      expect(harness.stopTrack).toHaveBeenCalledTimes(harness.captureRates.length);
    }
  );
  it('cancels while the recorder is paused for a slow next frame without waiting for that frame', async () => {
    const pending = deferred<ReturnType<typeof frame>>();
    harness.computeRequest.mockImplementation(async (_root: string, route: string) => {
      if (route.endsWith('/results')) return manifest('original-job');
      const match = /\/frames\/(\d+)$/.exec(route);
      if (match) return Number(match[1]) === 1 ? pending.promise : frame(Number(match[1]));
      return { job_id: 'original-job', status: 'completed', progress: 1 };
    });
    await ready();
    const outcome = await start('webm');
    await until(() => harness.recordingEvents.some((item) => item.event === 'pause'));
    await act(async () => harness.playback!.onCancelExport());
    await until(() => outcome.done);
    expect(outcome.error?.message).toContain('取消');
    expect(harness.stopTrack).toHaveBeenCalledTimes(harness.captureRates.length);
    expect(harness.showMessageBox).not.toHaveBeenCalled();
    expect(harness.writeBinaryFile).not.toHaveBeenCalled();
    await act(async () => pending.resolve(frame(1)));
  });

  it('reports a recorder start failure without waiting forever for an impossible stop event', async () => {
    const AvailableRecorder = MediaRecorder;
    vi.stubGlobal(
      'MediaRecorder',
      class extends AvailableRecorder {
        start() {
          throw new Error('真实编码器启动失败');
        }
      }
    );
    await ready();
    const outcome = await start('webm');
    await until(() => outcome.done);
    expect(outcome.error?.message).toContain('真实编码器启动失败');
    expect(harness.stopTrack).toHaveBeenCalledTimes(harness.captureRates.length);
    expect(harness.writeBinaryFile).not.toHaveBeenCalled();
  });

  it('holds video by nonuniform physical time while paused frame reads add no media duration', async () => {
    const times = [0, 0.2, 0.7, 1.1];
    const pending = [
      deferred<ReturnType<typeof frame>>(),
      deferred<ReturnType<typeof frame>>(),
      null,
      deferred<ReturnType<typeof frame>>(),
    ];
    harness.computeRequest.mockImplementation(async (_root: string, route: string) => {
      if (route.endsWith('/results'))
        return {
          ...manifest('original-job'),
          frames: times.map((time, index) => ({ frame_id: String(index), time, time_unit: 's' })),
        };
      const match = /\/frames\/(\d+)$/.exec(route);
      if (match) {
        const index = Number(match[1]);
        return index === 2 ? { ...frame(index), time: times[index] } : pending[index]!.promise;
      }
      return { job_id: 'original-job', status: 'completed', progress: 1 };
    });
    await ready();
    const outcome = { done: false, error: undefined as Error | undefined };
    await act(async () => {
      void harness.playback!.onExport('webm', 2, 'source', '/physical.webm').then(
        () => {
          outcome.done = true;
        },
        (error: Error) => {
          outcome.done = true;
          outcome.error = error;
        }
      );
    });
    await act(async () => pending[0]!.resolve({ ...frame(0), time: times[0] }));
    await until(() => harness.recordingEvents.some((item) => item.event === 'pause'));
    await advance(500);
    await act(async () => pending[1]!.resolve({ ...frame(1), time: times[1] }));
    await until(
      () => harness.recordingEvents.filter((item) => item.event === 'pause').length === 3
    );
    await advance(500);
    await act(async () => pending[3]!.resolve({ ...frame(3), time: times[3] }));
    await until(() => outcome.done);
    expect(outcome.error).toBeUndefined();
    const segments: number[] = [];
    let start = 0;
    for (const item of harness.recordingEvents) {
      if (item.event === 'start' || item.event === 'resume') start = item.time;
      else segments.push(item.time - start);
    }
    expect(segments).toHaveLength(4);
    [50, 120, 100, 90].forEach((expected, index) =>
      expect(Math.abs(segments[index] - expected)).toBeLessThan(2)
    );
    expect(Math.abs(segments.reduce((sum, value) => sum + value, 0) - 360)).toBeLessThan(2);
    expect(harness.stopTrack).toHaveBeenCalledTimes(harness.captureRates.length);
    expect(harness.playback!.index).toBe(2);
  });

  it('exports GIF smoothly via S2-GIF-TIMING-V1 uniform fallback when physical time units or timestamps are absent', async () => {
    harness.computeRequest.mockImplementation(async (_root: string, route: string) => {
      if (route.endsWith('/results'))
        return {
          ...manifest('original-job'),
          frames: Array.from({ length: 4 }, (_, index) => ({ frame_id: String(index) })),
        };
      const match = /\/frames\/(\d+)$/.exec(route);
      if (match) return { ...frame(Number(match[1])), time: undefined, time_unit: undefined };
      return { job_id: 'original-job', status: 'completed', progress: 1 };
    });
    await ready();
    const outcome = await start('gif');
    await until(() => outcome.done);
    expect(outcome.error).toBeUndefined();
    expect(outcome.path).toBe('/owned.gif');
    expect(harness.writeBinaryFile).toHaveBeenCalledOnce();
    expect(harness.showMessageBox).not.toHaveBeenCalled();
  });
  it('exports an ordinary GIF with its real encoder and restores the original frame', async () => {
    await ready();
    const outcome = await start();
    await until(() => outcome.done);
    expect(outcome.error).toBeUndefined();
    expect(outcome.path).toBe('/owned.gif');
    const [path, bytes] = harness.writeBinaryFile.mock.calls[0];
    expect(path).toBe('/owned.gif');
    expect(String.fromCharCode(...bytes.slice(0, 6))).toBe('GIF89a');
    expect(harness.playback?.index).toBe(2);
    expect(harness.showMessageBox).not.toHaveBeenCalled();
  });

  it.each(['compute', 'mpm'] as const)(
    'cancels a pending %s export when its conversation unmounts',
    async (backend) => {
      const { unmount } = await ready(backend);
      const outcome = await start('webm');
      unmount();
      await until(() => outcome.done, 500);
      expect(outcome.error?.message).toBe('导出已取消');
      expect(harness.stopTrack).toHaveBeenCalledTimes(harness.captureRates.length);
      expect(harness.showMessageBox).not.toHaveBeenCalled();
      expect(harness.writeBinaryFile).not.toHaveBeenCalled();
    }
  );

  it.each(['frame', 'paint'] as const)(
    'cancels during the %s wait even when background animation callbacks stop',
    async (stage) => {
      const { unmount } = await ready();
      const callbacks: FrameRequestCallback[] = [];
      vi.spyOn(window, 'requestAnimationFrame').mockImplementation((callback) => {
        callbacks.push(callback);
        return callbacks.length;
      });
      const outcome = await start('webm');
      if (stage === 'paint') {
        await until(() => screen.getByRole('complementary').getAttribute('data-frame') === '0');
        await act(async () => {
          callbacks.shift()!(window.performance.now());
        });
        expect(callbacks).toHaveLength(1);
      }
      await act(async () => {
        unmount();
      });
      // No RAF callback or clock advancement: cleanup must use cancellation,
      // including when the browser suspended frame callbacks in the background.
      expect(outcome.done).toBe(true);
      expect(outcome.error?.message).toBe('导出已取消');
      expect(harness.stopTrack).toHaveBeenCalledTimes(harness.captureRates.length);
      expect(harness.showMessageBox).not.toHaveBeenCalled();
      expect(harness.writeBinaryFile).not.toHaveBeenCalled();
    }
  );

  it.each(['hide', 'collapse', 'pre-processing', 'field', 'phase', 'manual'] as const)(
    'cancels export after %s without a stale failure dialog',
    async (action) => {
      const { rerender } = await ready();
      const outcome = await start();
      if (action === 'field') {
        fireEvent.keyDown(screen.getByRole('combobox', { name: 'Result field' }), {
          key: 'ArrowDown',
        });
        fireEvent.click(screen.getByRole('option', { name: /density/i }));
      } else if (action === 'phase') {
        fireEvent.keyDown(screen.getByRole('combobox', { name: 'Material' }), {
          key: 'ArrowDown',
        });
        fireEvent.click(screen.getByRole('option', { name: /solid/i }));
      } else {
        await act(async () => {
          if (action === 'hide') rerender(content(true));
          else if (action === 'collapse')
            fireEvent.click(screen.getByRole('button', { name: 'Collapse simulation workspace' }));
          else if (action === 'pre-processing')
            fireEvent.click(screen.getByRole('tab', { name: 'Pre-processing' }));
          else harness.playback!.onCancelExport();
        });
      }
      await until(() => outcome.done, 500);
      expect(outcome.error?.message).toBe('导出已取消');
      expect(harness.showMessageBox).not.toHaveBeenCalled();
      expect(harness.writeBinaryFile).not.toHaveBeenCalled();
      if (action === 'manual') expect(harness.playback?.index).toBe(2);
    }
  );

  it('does not restore the old frame after a result change while encoder cleanup is delayed', async () => {
    await ready();
    harness.holdEncoderStop = true;
    const outcome = await start('webm');
    await until(() => harness.encoderStarted);
    harness.jobId = 'next-job';
    await until(() => screen.getByRole('complementary').getAttribute('data-job-id') === 'next-job');
    await until(() => harness.playback?.index === 4 && harness.finishEncoder !== null);
    expect(outcome.done).toBe(false);
    await act(async () => {
      harness.finishEncoder!();
    });
    await until(() => outcome.done);
    expect(outcome.error?.message).toBe('导出已取消');
    expect(harness.playback?.index).toBe(4);
    expect(harness.stopTrack).toHaveBeenCalledTimes(harness.captureRates.length);
    expect(harness.showMessageBox).not.toHaveBeenCalled();
    expect(harness.writeBinaryFile).not.toHaveBeenCalled();
  });

  it('does not write a file after cancellation while the save dialog is open', async () => {
    const dialog = deferred<{ canceled: boolean; filePath: string }>();
    harness.showSaveDialog.mockReturnValue(dialog.promise);
    const { unmount } = await ready();
    const outcome = await start('gif', null);
    await until(() => harness.showSaveDialog.mock.calls.length === 1);
    unmount();
    await act(async () => {
      dialog.resolve({ canceled: false, filePath: '/chosen.gif' });
    });
    await until(() => outcome.done);
    expect(outcome.path).toBeNull();
    expect(harness.writeBinaryFile).not.toHaveBeenCalled();
    expect(harness.showMessageBox).not.toHaveBeenCalled();
  });

  it('does not write a file after cancellation during Blob conversion', async () => {
    const bytes = deferred<ArrayBuffer>();
    const convert = vi.spyOn(NodeBlob.prototype, 'arrayBuffer').mockReturnValue(bytes.promise);
    await ready();
    const outcome = await start();
    await until(() => convert.mock.calls.length === 1);
    await act(async () => {
      harness.playback!.onCancelExport();
    });
    await act(async () => {
      bytes.resolve(new ArrayBuffer(256));
    });
    await until(() => outcome.done);
    expect(outcome.error?.message).toBe('导出已取消');
    expect(harness.writeBinaryFile).not.toHaveBeenCalled();
    expect(harness.showMessageBox).not.toHaveBeenCalled();
    expect(harness.playback?.index).toBe(2);
  });

  it('restores the original frame when the user dismisses the save dialog', async () => {
    harness.showSaveDialog.mockResolvedValue({ canceled: true });
    await ready();
    const outcome = await start('gif', null);
    await until(() => outcome.done);
    expect(outcome.path).toBeNull();
    expect(outcome.error).toBeUndefined();
    expect(harness.writeBinaryFile).not.toHaveBeenCalled();
    expect(harness.showMessageBox).not.toHaveBeenCalled();
    expect(harness.playback?.index).toBe(2);
    expect(harness.playback?.exporting).toBe(false);
  });

  it('still reports a real file-write failure and releases the export state', async () => {
    harness.writeBinaryFile.mockResolvedValue(false);
    await ready();
    const outcome = await start();
    await until(() => outcome.done);
    expect(outcome.error?.message).toBe('无法写入导出文件');
    expect(harness.showMessageBox).toHaveBeenCalledExactlyOnceWith({
      type: 'error',
      title: '导出视频失败',
      message: '无法写入导出文件',
    });
    expect(harness.playback?.index).toBe(2);
    expect(harness.playback?.exporting).toBe(false);
  });
});

function disableExportCapability(capability: string) {
  if (capability === 'encoder') vi.stubGlobal('MediaRecorder', undefined);
  if (capability === 'mime') vi.spyOn(MediaRecorder, 'isTypeSupported').mockReturnValue(false);
  if (capability === 'capture')
    Object.defineProperty(HTMLCanvasElement.prototype, 'captureStream', {
      configurable: true,
      value: undefined,
    });
  if (capability === 'context')
    vi.mocked(HTMLCanvasElement.prototype.getContext).mockReturnValue(null);
}
describe('compatible export capability and workflow receipts', () => {
  it.each(['encoder', 'mime', 'capture', 'context'])(
    'shows the ordinary manual failure for unavailable %s without claiming a file',
    async (capability) => {
      await ready();
      disableExportCapability(capability);
      const outcome = {
        done: false,
        path: undefined as string | null | undefined,
        error: undefined as Error | undefined,
      };
      await act(async () => {
        void harness.playback!.onExport('webm', 1, 'source').then(
          (path) => {
            outcome.done = true;
            outcome.path = path;
          },
          (error) => {
            outcome.done = true;
            outcome.error = error;
          }
        );
      });
      await until(() => outcome.done);
      expect(outcome.error).toBeUndefined();
      expect(outcome.path).toBeNull();
      expect(harness.showMessageBox).toHaveBeenCalledOnce();
      expect(harness.showMessageBox).toHaveBeenCalledWith(
        expect.objectContaining({ type: 'error', message: expect.any(String) })
      );
      expect(harness.writeBinaryFile).not.toHaveBeenCalled();
    }
  );
  it('reports a dismissed legacy workflow save dialog as incomplete rather than acknowledging its expected path', async () => {
    const rendered = await ready();
    const receipt = vi.fn().mockResolvedValue(undefined);
    window.electron.workflow.resultExported = receipt;
    harness.showSaveDialog.mockResolvedValue({ canceled: true });
    harness.workflowState = {
      resultExport: {
        jobId: 'original-job',
        backend: 'compute',
        phase: 'all',
        format: 'gif',
        speed: 1,
        resolution: 'source',
        outputPath: '',
        filename: 'legacy.gif',
        revision: 79,
      },
    };
    rendered.rerender(content());
    await until(() => receipt.mock.calls.length === 1);
    expect(receipt.mock.calls[0][2]).toBeUndefined();
    expect(receipt.mock.calls[0][3]).toContain('未完成');
    expect(harness.writeBinaryFile).not.toHaveBeenCalled();
  });
  it.each(['encoder', 'mime', 'capture', 'context'])(
    'rejects a requested target when %s is unavailable instead of returning a false-success path',
    async (capability) => {
      await ready();
      disableExportCapability(capability);
      const outcome = await start('webm');
      await until(() => outcome.done);
      expect(outcome.error).toBeInstanceOf(Error);
      expect(harness.writeBinaryFile).not.toHaveBeenCalled();
    }
  );
  it('does not acknowledge a workflow export target when no supported MIME can write it', async () => {
    const rendered = await ready();
    const receipt = vi.fn().mockResolvedValue(undefined);
    window.electron.workflow.resultExported = receipt;
    disableExportCapability('mime');
    harness.workflowState = {
      resultExport: {
        jobId: 'original-job',
        backend: 'compute',
        phase: 'all',
        format: 'webm',
        speed: 1,
        resolution: 'source',
        outputPath: '/expected.webm',
        filename: 'expected.webm',
        revision: 77,
      },
    };
    rendered.rerender(content());
    await until(() => receipt.mock.calls.length === 1);
    expect(receipt.mock.calls[0][2]).toBeUndefined();
    expect(receipt.mock.calls[0][3]).toMatch(/不支持.*编码/);
    expect(harness.writeBinaryFile).not.toHaveBeenCalled();
  });
  it('acknowledges cancellation as failed without claiming the workflow target exists', async () => {
    const rendered = await ready();
    const receipt = vi.fn().mockResolvedValue(undefined);
    window.electron.workflow.resultExported = receipt;
    harness.workflowState = {
      resultExport: {
        jobId: 'original-job',
        backend: 'compute',
        phase: 'all',
        format: 'webm',
        speed: 1,
        resolution: 'source',
        outputPath: '/cancelled.webm',
        filename: 'cancelled.webm',
        revision: 78,
      },
    };
    rendered.rerender(content());
    await until(() => harness.playback!.exporting);
    await act(async () => harness.playback!.onCancelExport());
    await until(() => receipt.mock.calls.length === 1);
    expect(receipt.mock.calls[0][2]).toBeUndefined();
    expect(receipt.mock.calls[0][3]).toContain('取消');
    expect(harness.writeBinaryFile).not.toHaveBeenCalled();
  });
});

it.each([0, 97])('shows local pressure without blocking the workspace at %i%% load', async load => {
  Object.assign(window.electron.geometry, { resourceHealth: async () => ({ observed_at: Date.now() / 1000,
    gpus: [{ index: 1, available_bytes: load ? 6 * 2 ** 30 : 2 ** 28, total_bytes: 8 * 2 ** 30, utilization: load }],
  }) });
  await ready();
  expect(screen.getByText(load ? /GPU .* high load · .*%/ : /GPU .* low VRAM/)).toBeVisible();
  expect(harness.playback?.index).toBe(2);
});
