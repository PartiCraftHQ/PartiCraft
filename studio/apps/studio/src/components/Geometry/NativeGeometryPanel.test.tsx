import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type {
  NativeGeometryAPI,
  NativeGeometryState,
  NativeResultReference,
} from '../../geometry/types';
import { IntlTestWrapper } from '../../i18n/test-utils';
import { NativeGeometryPanel, useNativeGeometryState } from './NativeGeometryPanel';
import {
  confirmSessionLifecycleCreated,
  confirmSessionLifecycleDeleted,
} from '../../acp/sessionLifecycle';
import { darkTokens, lightTokens } from '../../theme/theme-tokens';

const theme = vi.hoisted(() => ({ resolvedThemeId: 'light' as 'light' | 'dark' }));
vi.mock('../../contexts/ThemeContext', () => ({ useTheme: () => theme }));
// The native viewport follows the desktop theme tokens, so derive expectations
// from the same map instead of pinning a palette that the UI may restyle.
const lightAppearance = {
  theme: 'light',
  background: lightTokens['--color-background-primary'],
  surface: lightTokens['--color-background-secondary'],
  text: lightTokens['--color-text-primary'],
  muted: lightTokens['--color-text-secondary'],
  border: lightTokens['--color-border-primary'],
  accent: lightTokens['--color-background-info'],
};

const originalGeometry = window.electron.geometry;
let api: NativeGeometryAPI;
let slotBounds: ReturnType<HTMLElement['getBoundingClientRect']>;
const bounds = (left: number, top: number, width: number, height: number) =>
  ({
    left,
    top,
    right: left + width,
    bottom: top + height,
    x: left,
    y: top,
    width,
    height,
    toJSON: () => ({}),
  }) as ReturnType<HTMLElement['getBoundingClientRect']>;
const nativeState = (): NativeGeometryState => ({
  ok: true,
  summary: 'Ready',
  engine: { provider: 'native', pid: 10, status: 'ready', native_window: '123' },
  task: {
    task_id: 'modeling-1',
    title: '穿孔法兰',
    status: 'running',
    source_path: 'scripts/flange.py',
    checkpoints: [{ revision: 2, label: '创建法兰圆孔', time: 1 }],
  },
  document: { provider: 'native', revision: 2, label: '穿孔法兰', documents: [] },
  references: [],
});

beforeEach(() => {
  vi.useFakeTimers();
  theme.resolvedThemeId = 'light';
  api = {
    state: vi.fn().mockResolvedValue(nativeState()),
    host: vi.fn().mockResolvedValue({ ok: true }),
    command: vi.fn().mockResolvedValue({ ok: true }),
    open: vi.fn().mockResolvedValue({
      ok: true,
      engine: { provider: 'native', pid: 11, status: 'starting' },
    }),
    selectReferences: vi.fn().mockResolvedValue({ ok: true }),
    cancelTasks: vi.fn().mockResolvedValue({ ok: true, requested: [], errors: [], summary: '' }),
    resources: vi.fn().mockResolvedValue({ ok: true }),
    taskFacts: vi.fn().mockResolvedValue(null),
    resourceHealth: vi.fn().mockResolvedValue({ observed_at: 0, memory: null, disk: null }),
  };
  Object.assign(window.electron, { geometry: api });
  slotBounds = bounds(600, 100, 400, 420);
  vi.stubGlobal(
    'ResizeObserver',
    class {
      observe() {}
      disconnect() {}
    }
  );
  vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (
    this: HTMLElement
  ) {
    return this.hasAttribute('data-native-geometry-slot') ? slotBounds : bounds(0, 0, 200, 100);
  });
  Object.defineProperty(window, 'innerWidth', { configurable: true, value: 1200 });
  Object.defineProperty(window, 'innerHeight', { configurable: true, value: 900 });
});
afterEach(async () => {
  await act(async () => {
    await Promise.resolve();
  });
  Object.assign(window.electron, { geometry: originalGeometry });
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

async function refreshLayout() {
  await act(async () => {
    window.dispatchEvent(new Event('resize'));
    vi.advanceTimersByTime(30);
    await Promise.resolve();
  });
}
function panel(
  state = nativeState(),
  visible = true,
  directory = '/project/current',
  sessionId = 'native-panel-owner'
) {
  return (
    <NativeGeometryPanel
      directory={directory}
      sessionId={sessionId}
      state={state}
      visible={visible}
    />
  );
}

describe('native geometry viewport lifecycle', () => {
  it('keeps committed deferred geometry hidden until the user explicitly restores its version', async () => {
    const state = nativeState();
    state.engine = {
      ...state.engine!,
      publication_pending: true,
      deferred_publication_id: 'saved-version',
    };
    state.document!.documents = [
      { name: 'Saved', label: 'Saved', units: 'mm', path: 'models/saved.step', features: [] },
    ];
    render(panel(state), { wrapper: IntlTestWrapper });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000);
    });
    expect(
      screen.getByText('The model is saved. Restore the view when you are ready to display it.')
    ).toBeVisible();
    expect(api.open).not.toHaveBeenCalled();
    expect(vi.mocked(api.host).mock.calls.every((call) => call[1] === null)).toBe(true);
    expect(screen.getByRole('button', { name: 'Reference selection in chat' })).toBeDisabled();
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Restore native view' }));
    });
    expect(api.open).toHaveBeenCalledExactlyOnceWith('/project/current', 'native', {
      restoreDeferred: 'saved-version',
    });
  });
  it('waits for capacity and automatically restores the saved view without replaying modeling', async () => {
    const state = nativeState();
    state.engine = { provider: 'native', pid: 0, status: 'waiting', capacity_wait: true };
    state.task!.status = 'completed';
    const view = render(panel(state), { wrapper: IntlTestWrapper });
    expect(screen.getByText(/Other native views are currently using/)).toBeVisible();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(4999);
    });
    expect(api.open).not.toHaveBeenCalled();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1);
    });
    expect(api.open).toHaveBeenCalledExactlyOnceWith('/project/current', 'native');
    view.rerender(panel({ ...state, engine: nativeState().engine }));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(15000);
    });
    expect(api.open).toHaveBeenCalledTimes(1);
    expect(api.command).not.toHaveBeenCalled();
  });

  it('does not retry a capacity wait while the model panel is hidden', async () => {
    const state = nativeState();
    state.engine = { provider: 'native', pid: 0, status: 'waiting', capacity_wait: true };
    state.task!.status = 'completed';
    const view = render(panel(state, false), { wrapper: IntlTestWrapper });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(30000);
    });
    expect(api.open).not.toHaveBeenCalled();
    view.rerender(panel(state, true));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(4000);
    });
    view.rerender(panel(state, false));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(15000);
    });
    expect(api.open).not.toHaveBeenCalled();
    view.rerender(panel(state, true));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1);
    });
    expect(api.open).toHaveBeenCalledTimes(1);
    expect(api.command).not.toHaveBeenCalled();
  });

  it('recovers a transient host timeout automatically without replaying modeling', async () => {
    vi.mocked(api.host).mockResolvedValue({
      ok: false,
      summary: 'The native task is still completing',
      reason: {
        code: 'host_timeout',
        message: 'The native task is still completing',
        retryable: true,
      },
    });
    const state = nativeState();
    state.task!.status = 'completed';
    render(panel(state), { wrapper: IntlTestWrapper });
    await refreshLayout();
    expect(screen.getByText('Connecting the native modeling view…')).toBeVisible();
    const calls = vi.mocked(api.host).mock.calls.length;
    vi.mocked(api.host).mockResolvedValue({ ok: true });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(550);
    });
    expect(screen.queryByText('Connecting the native modeling view…')).not.toBeInTheDocument();
    expect(api.host).toHaveBeenCalledTimes(calls + 1);
    expect(api.open).not.toHaveBeenCalled();
    expect(api.command).not.toHaveBeenCalled();
  });
  it('keeps a ready engine visibly connecting until the host acknowledges this panel', async () => {
    let acknowledge!: (result: { ok: boolean }) => void;
    vi.mocked(api.host).mockImplementationOnce(
      () => new Promise((resolve) => (acknowledge = resolve))
    );
    const state = nativeState();
    state.engine!.viewport_controls = true;
    state.task!.status = 'completed';
    render(panel(state), { wrapper: IntlTestWrapper });
    await refreshLayout();
    expect(screen.getByText('Connecting the native modeling view…')).toBeVisible();
    await act(async () => acknowledge({ ok: true }));
    expect(screen.queryByText('Connecting the native modeling view…')).not.toBeInTheDocument();
  });

  it('shows failed hosting and retries the connection without restarting or replaying modeling', async () => {
    vi.mocked(api.host).mockResolvedValue({ ok: false, summary: 'Native parent did not match' });
    const state = nativeState();
    state.engine!.viewport_controls = true;
    state.task!.status = 'completed';
    render(panel(state), { wrapper: IntlTestWrapper });
    await refreshLayout();
    expect(screen.getByRole('alert')).toHaveTextContent('Native parent did not match');
    expect(screen.getByText('The native view could not connect to this panel.')).toBeVisible();
    const calls = vi.mocked(api.host).mock.calls.length;
    await refreshLayout();
    expect(api.host).toHaveBeenCalledTimes(calls);
    vi.mocked(api.host).mockResolvedValue({ ok: true });
    await act(async () =>
      fireEvent.click(screen.getByRole('button', { name: 'Retry view connection' }))
    );
    expect(api.host).toHaveBeenCalledTimes(calls + 1);
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(api.open).not.toHaveBeenCalled();
    expect(api.command).not.toHaveBeenCalled();
  });

  it('reports rejected host IPC and does not retain readiness across native identities', async () => {
    const state = nativeState();
    state.task!.status = 'completed';
    const view = render(panel(state), { wrapper: IntlTestWrapper });
    await refreshLayout();
    expect(screen.queryByText('Connecting the native modeling view…')).not.toBeInTheDocument();
    vi.mocked(api.host).mockRejectedValue(new Error('Host IPC disconnected'));
    view.rerender(panel({ ...state, engine: { ...state.engine!, runtime_id: 'new-runtime' } }));
    await refreshLayout();
    expect(screen.getByRole('alert')).toHaveTextContent('Host IPC disconnected');
  });

  it('shows a failure status even when the rejected host reply has no summary', async () => {
    vi.mocked(api.host).mockResolvedValue({ ok: false });
    render(panel(), { wrapper: IntlTestWrapper });
    await refreshLayout();
    expect(screen.getByText('The native view could not connect to this panel.')).toBeVisible();
    expect(screen.getByRole('button', { name: 'Retry view connection' })).toBeVisible();
  });

  it('retains the original session owner when selection binding completes in the background', async () => {
    const sessionId = 'native-delivery-background-owner';
    const state = nativeState();
    const selected = {
      id: 'background-owned-face',
      provider: 'native',
      label: '原会话的面',
      revision: 1,
      created_at: 1,
      document: 'Owned',
      object: 'Feature',
      source_path: 'models/owned.step',
    };
    let finish!: (result: { ok: boolean }) => void;
    vi.mocked(api.selectReferences).mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          finish = resolve;
        })
    );
    const inserted = vi.fn();
    window.addEventListener('particraft:native-geometry-reference', inserted);
    try {
      const view = render(panel(state, true, '/project/current', sessionId), {
        wrapper: IntlTestWrapper,
      });
      state.references = [selected];
      await act(async () => {
        view.rerender(panel({ ...state }, true, '/project/current', sessionId));
      });
      expect(api.selectReferences).toHaveBeenCalledOnce();
      view.rerender(panel({ ...state }, false, '/project/current', sessionId));
      await act(async () => {
        finish({ ok: true });
      });
      expect(inserted).toHaveBeenCalledOnce();
      expect((inserted.mock.calls[0][0] as CustomEvent).detail).toEqual({
        directory: '/project/current',
        sessionId,
        references: [selected],
      });
    } finally {
      await act(async () => {
        finish?.({ ok: true });
      });
      window.removeEventListener('particraft:native-geometry-reference', inserted);
    }
  });

  it('does not publish an old selection after deletion and a new session reuses its ID', async () => {
    const sessionId = 'native-delivery-reused-owner';
    const state = nativeState();
    let finish!: (result: { ok: boolean }) => void;
    vi.mocked(api.selectReferences).mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          finish = resolve;
        })
    );
    const inserted = vi.fn();
    window.addEventListener('particraft:native-geometry-reference', inserted);
    try {
      const view = render(panel(state, true, '/project/current', sessionId), {
        wrapper: IntlTestWrapper,
      });
      state.references = [
        {
          id: 'old-face',
          provider: 'native',
          label: '旧代次的面',
          revision: 1,
          created_at: 1,
          document: 'Owned',
          object: 'Feature',
          source_path: 'models/owned.step',
        },
      ];
      await act(async () => {
        view.rerender(panel({ ...state }, true, '/project/current', sessionId));
      });
      expect(api.selectReferences).toHaveBeenCalledOnce();
      confirmSessionLifecycleDeleted(sessionId);
      confirmSessionLifecycleCreated(sessionId);
      await act(async () => {
        finish({ ok: true });
      });
      expect(inserted).not.toHaveBeenCalled();
    } finally {
      await act(async () => {
        finish?.({ ok: true });
      });
      window.removeEventListener('particraft:native-geometry-reference', inserted);
    }
  });

  it('delivers a new result face reference intact across native publication and selection binding', async () => {
    const reference: NativeResultReference = {
      id: 'actual-result-face',
      kind: 'result',
      provider: 'native',
      label: '夹爪的所选面',
      revision: 7,
      created_at: 123,
      source_path: 'results/real-job/catalog.json',
      result_selection: {
        kind: 'result-display-face',
        scene: 'visual',
        label: '夹爪',
        body_id: 'jaw-left',
        display_face: 2,
        face_origin: 'mapped',
        mesh_sha256: 'actual-mesh-content',
        job_id: 'real-job',
        manifest_revision: 'frozen-revision',
        dataset_id: 'real-dataset',
        catalog_path: 'results/real-job/catalog.json',
        sample_id: 'sample-15',
      },
    };
    const listener = vi.fn();
    window.addEventListener('particraft:native-geometry-reference', listener);
    const view = render(panel(), { wrapper: IntlTestWrapper });
    const state = nativeState();
    state.references = JSON.parse(JSON.stringify([reference]));
    state.selected_references = state.references;
    view.rerender(panel(state));
    await act(async () => {
      await Promise.resolve();
    });
    expect(api.selectReferences).toHaveBeenCalledWith('/project/current', ['actual-result-face']);
    expect(listener).toHaveBeenCalledOnce();
    const delivered = (listener.mock.calls[0][0] as CustomEvent).detail;
    expect(delivered).toEqual({
      directory: '/project/current',
      sessionId: 'native-panel-owner',
      references: [reference],
    });
    expect(delivered.references[0].result_selection).toEqual(reference.result_selection);
    expect(delivered.references[0]).not.toHaveProperty('document');
    expect(delivered.references[0]).not.toHaveProperty('object');
    expect(delivered.references[0]).not.toHaveProperty('subelements');
    window.removeEventListener('particraft:native-geometry-reference', listener);
  });

  it('attaches to its real slot and hides on collapse, modal, and unmount', async () => {
    const view = render(panel(), { wrapper: IntlTestWrapper });
    await act(async () => {
      await Promise.resolve();
    });
    expect(api.host).toHaveBeenLastCalledWith(
      '/project/current',
      {
        x: 600,
        y: 100,
        width: 400,
        height: 420,
      },
      lightAppearance
    );
    view.rerender(panel(nativeState(), false));
    await act(async () => {
      await Promise.resolve();
    });
    expect(api.host).toHaveBeenLastCalledWith('/project/current', null);
    view.rerender(panel());
    await act(async () => {
      await Promise.resolve();
    });
    expect(api.host).toHaveBeenLastCalledWith(
      '/project/current',
      expect.any(Object),
      lightAppearance
    );
    const dialog = document.createElement('div');
    dialog.setAttribute('role', 'dialog');
    dialog.getBoundingClientRect = () => bounds(110, 110, 300, 300);
    document.body.appendChild(dialog);
    const callsBeforePopup = vi.mocked(api.host).mock.calls.length;
    await refreshLayout();
    expect(api.host).toHaveBeenCalledTimes(callsBeforePopup);
    expect(screen.queryByText('Connecting the native modeling view…')).not.toBeInTheDocument();
    dialog.getBoundingClientRect = () => bounds(650, 110, 300, 300);
    await refreshLayout();
    expect(api.host).toHaveBeenLastCalledWith('/project/current', null);
    expect(screen.queryByText('Connecting the native modeling view…')).not.toBeInTheDocument();
    dialog.remove();
    await refreshLayout();
    expect(api.host).toHaveBeenLastCalledWith(
      '/project/current',
      expect.any(Object),
      lightAppearance
    );
    view.unmount();
    await act(async () => {
      await Promise.resolve();
    });
    expect(api.host).toHaveBeenLastCalledWith('/project/current', null);
  });

  it('serializes delayed host work across tab unmount and remount without hiding the new view', async () => {
    let attached!: (result: { ok: boolean }) => void;
    vi.mocked(api.host).mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          attached = resolve;
        })
    );
    const old = render(panel(), { wrapper: IntlTestWrapper });
    expect(api.host).toHaveBeenCalledTimes(1);
    old.unmount();
    slotBounds = bounds(550, 100, 450, 420);
    render(panel(), { wrapper: IntlTestWrapper });
    expect(api.host).toHaveBeenCalledTimes(1);
    await act(async () => {
      attached({ ok: true });
      await Promise.resolve();
    });
    expect(api.host).toHaveBeenLastCalledWith(
      '/project/current',
      {
        x: 550,
        y: 100,
        width: 450,
        height: 420,
      },
      lightAppearance
    );
  });

  it('restores unchanged bounds when a delayed hide is superseded by showing the same view', async () => {
    const view = render(panel(), { wrapper: IntlTestWrapper });
    await act(async () => {
      await Promise.resolve();
    });
    const initialCalls = vi.mocked(api.host).mock.calls.length;
    expect(initialCalls).toBeGreaterThan(0);
    let hidden!: (result: { ok: boolean }) => void;
    vi.mocked(api.host).mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          hidden = resolve;
        })
    );
    view.rerender(panel(nativeState(), false));
    await act(async () => {
      await Promise.resolve();
    });
    expect(api.host).toHaveBeenLastCalledWith('/project/current', null);
    view.rerender(panel());
    await act(async () => {
      await Promise.resolve();
    });
    expect(api.host).toHaveBeenCalledTimes(initialCalls + 1);
    await act(async () => {
      hidden({ ok: true });
      await Promise.resolve();
    });
    expect(api.host).toHaveBeenCalledTimes(initialCalls + 2);
    expect(api.host).toHaveBeenLastCalledWith(
      '/project/current',
      {
        x: 600,
        y: 100,
        width: 400,
        height: 420,
      },
      lightAppearance
    );
  });

  it('does not block a different project behind an old busy host acknowledgement', async () => {
    let attached!: (result: { ok: boolean }) => void;
    vi.mocked(api.host).mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          attached = resolve;
        })
    );
    const old = render(panel(), { wrapper: IntlTestWrapper });
    old.unmount();
    render(panel(nativeState(), true, '/project/other'), { wrapper: IntlTestWrapper });
    try {
      // New-project attach must start while the old native GUI is still busy.
      expect(api.host).toHaveBeenCalledWith(
        '/project/other',
        { x: 600, y: 100, width: 400, height: 420 },
        lightAppearance
      );
    } finally {
      await act(async () => {
        attached({ ok: true });
        await Promise.resolve();
      });
    }
    expect(vi.mocked(api.host).mock.calls.slice(0, 2)).toEqual([
      ['/project/current', { x: 600, y: 100, width: 400, height: 420 }, lightAppearance],
      ['/project/other', { x: 600, y: 100, width: 400, height: 420 }, lightAppearance],
    ]);
    expect(api.host).toHaveBeenCalledWith('/project/current', null);
  });

  it('uses the full measured height and follows a taller viewport after resize', async () => {
    const state = nativeState();
    state.engine!.viewport_controls = true;
    slotBounds = bounds(600, 100, 400, 700);
    render(panel(state), { wrapper: IntlTestWrapper });
    await act(async () => {
      await Promise.resolve();
    });
    expect(api.host).toHaveBeenLastCalledWith(
      '/project/current',
      { x: 600, y: 100, width: 400, height: 700 },
      lightAppearance
    );
    slotBounds = bounds(600, 100, 400, 740);
    await refreshLayout();
    expect(api.host).toHaveBeenLastCalledWith(
      '/project/current',
      { x: 600, y: 100, width: 400, height: 740 },
      lightAppearance
    );
  });

  it('removes the standalone toolbar only when the running native UI provides viewport tools', async () => {
    const state = nativeState();
    state.engine!.viewport_controls = true;
    state.engine!.feature_map = true;
    const view = render(panel(state), { wrapper: IntlTestWrapper });
    await act(async () => {
      await Promise.resolve();
    });
    expect(screen.queryByRole('toolbar', { name: 'Geometry controls' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Fit to view' })).not.toBeInTheDocument();
    expect(screen.getByRole('status')).toHaveTextContent('创建法兰圆孔');
    expect(screen.getByRole('status').parentElement).toHaveClass('sr-only');
    expect(screen.getByLabelText('Native model, results and engineering tree')).toHaveClass(
      'flex-1',
      'min-h-0'
    );

    // Switching to an older live runtime must bring its usable controls back;
    // native capabilities cannot leak from the previous process publication.
    view.rerender(panel(nativeState()));
    expect(screen.getByRole('toolbar', { name: 'Geometry controls' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Fit to view' })).not.toBeDisabled();
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Fit to view' }));
    });
    expect(api.command).toHaveBeenLastCalledWith('/project/current', { action: 'fit' });
    expect(api.open).not.toHaveBeenCalled();
  });

  it('delivers native references to chat without a reference strip below the viewport', async () => {
    const state = nativeState();
    state.engine!.viewport_controls = true;
    state.task!.status = 'failed';
    const inserted = vi.fn();
    window.addEventListener('particraft:native-geometry-reference', inserted);
    const view = render(panel(state), { wrapper: IntlTestWrapper });
    expect(
      screen.queryByText('The operation did not complete. Review the diagnosis in chat.')
    ).not.toBeInTheDocument();
    expect(screen.queryByRole('toolbar')).not.toBeInTheDocument();
    expect(inserted).not.toHaveBeenCalled();
    state.references = [
      {
        id: 'viewport-face',
        provider: 'native',
        document: 'Flange',
        object: 'Pocket',
        label: '法兰内孔面',
        subelements: ['Face4'],
        revision: 2,
        source_path: 'models/flange.step',
        created_at: 1,
      },
    ];
    await act(async () => {
      view.rerender(panel({ ...state }));
    });
    expect(api.selectReferences).toHaveBeenCalledWith('/project/current', ['viewport-face']);
    expect(inserted).toHaveBeenCalledTimes(1);
    expect((inserted.mock.calls[0][0] as CustomEvent).detail.references).toEqual(state.references);
    expect(screen.queryByLabelText('Referenced features and faces')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '法兰内孔面' })).not.toBeInTheDocument();
    expect(api.command).not.toHaveBeenCalled();
    window.removeEventListener('particraft:native-geometry-reference', inserted);
  });

  it('updates unchanged native bounds for dark and custom palettes without hiding the view', async () => {
    const view = render(panel(), { wrapper: IntlTestWrapper });
    await act(async () => {
      await Promise.resolve();
    });
    vi.mocked(api.host).mockClear();
    theme.resolvedThemeId = 'dark';
    view.rerender(panel());
    await act(async () => {
      await Promise.resolve();
    });
    expect(api.host).toHaveBeenCalledTimes(1);
    expect(api.host).toHaveBeenLastCalledWith(
      '/project/current',
      { x: 600, y: 100, width: 400, height: 420 },
      expect.objectContaining({
        theme: 'dark',
        background: darkTokens['--color-background-primary'],
      })
    );
    theme.resolvedThemeId = 'light';
    view.rerender(panel());
    await act(async () => {
      await Promise.resolve();
    });
    expect(api.host).toHaveBeenCalledTimes(2);
    expect(api.host).toHaveBeenLastCalledWith(
      '/project/current',
      { x: 600, y: 100, width: 400, height: 420 },
      expect.objectContaining({
        theme: 'light',
        background: lightTokens['--color-background-primary'],
        accent: lightTokens['--color-background-info'],
      })
    );
    expect(vi.mocked(api.host).mock.calls.every((call) => call[1] !== null)).toBe(true);
  });

  it('reattaches the active project after shared-runtime context changes without hiding or starting it', async () => {
    const state = nativeState();
    state.engine = {
      ...state.engine!,
      runtime_id: 'shared-1',
      active_directory: '/project/current',
      context_generation: 1,
    };
    const view = render(panel(state), { wrapper: IntlTestWrapper });
    await act(async () => {
      await Promise.resolve();
    });
    vi.mocked(api.host).mockClear();
    view.rerender(
      panel({
        ...state,
        engine: { ...state.engine!, active_directory: '/project/other', context_generation: 2 },
      })
    );
    await act(async () => {
      await Promise.resolve();
    });
    expect(api.host).toHaveBeenCalledTimes(1);
    expect(api.host).toHaveBeenLastCalledWith(
      '/project/current',
      expect.any(Object),
      lightAppearance
    );
    view.rerender(
      panel({
        ...state,
        engine: { ...state.engine!, active_directory: '/project/current', context_generation: 3 },
      })
    );
    await act(async () => {
      await Promise.resolve();
    });
    expect(api.host).toHaveBeenCalledTimes(2);
    expect(vi.mocked(api.host).mock.calls.every((call) => call[1] !== null)).toBe(true);
    expect(api.open).not.toHaveBeenCalled();
  });

  it('routes display/selection controls to native methods and publishes scoped real references', async () => {
    const state = nativeState();
    state.references = [
      {
        id: 'ref-1',
        provider: 'native',
        document: 'Flange',
        object: 'Pocket',
        label: '法兰 · 内孔面',
        subelements: ['Face4'],
        revision: 2,
        source_path: 'models/flange.step',
        created_at: 1,
      },
    ];
    const references = vi.fn();
    window.addEventListener('particraft:native-geometry-reference', references);
    const view = render(panel(), { wrapper: IntlTestWrapper });
    view.rerender(panel(state));
    await act(async () => {
      await Promise.resolve();
    });
    expect(api.selectReferences).toHaveBeenCalledWith('/project/current', ['ref-1']);
    expect(references).toHaveBeenCalledTimes(1);
    expect((references.mock.calls[0][0] as CustomEvent).detail).toEqual({
      directory: '/project/current',
      sessionId: 'native-panel-owner',
      references: state.references,
    });
    expect(screen.queryByRole('button', { name: '法兰 · 内孔面' })).not.toBeInTheDocument();
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Hide selected faces' }));
    });
    expect(api.command).toHaveBeenLastCalledWith('/project/current', {
      action: 'hide_selected_faces',
    });
    expect(state.references[0].subelements).toEqual(['Face4']);
    view.rerender(panel({ ...state }));
    expect(references).toHaveBeenCalledTimes(1);
    view.unmount();
    render(panel(state), { wrapper: IntlTestWrapper });
    expect(references).toHaveBeenCalledTimes(1);
    expect(api.selectReferences).toHaveBeenCalledTimes(1);
    window.removeEventListener('particraft:native-geometry-reference', references);
  });

  it('keeps unavailable native controls disabled and never launches an engine from rendering', async () => {
    const state = nativeState();
    state.engine = { provider: 'native', status: 'starting', pid: 10 };
    render(panel(state), { wrapper: IntlTestWrapper });
    expect(screen.getByRole('button', { name: 'Reference selection in chat' })).toBeDisabled();
    await act(async () => {
      await Promise.resolve();
    });
    expect(api.host).toHaveBeenCalledWith('/project/current', null);
    expect(api.command).not.toHaveBeenCalled();
  });

  it('does not inject historical references and reports failed binding before delivering a new selection', async () => {
    const state = nativeState();
    state.references = [
      {
        id: 'old-face',
        provider: 'native',
        document: 'Flange',
        object: 'Pocket',
        label: '法兰内孔面',
        subelements: ['Face4'],
        revision: 2,
        source_path: 'models/flange.step',
        created_at: 1,
      },
    ];
    const inserted = vi.fn();
    window.addEventListener('particraft:native-geometry-reference', inserted);
    const view = render(panel(state), { wrapper: IntlTestWrapper });
    expect(inserted).not.toHaveBeenCalled();
    expect(screen.queryByRole('button', { name: '法兰内孔面' })).not.toBeInTheDocument();
    vi.mocked(api.selectReferences).mockResolvedValueOnce({ ok: false });
    const failedSelection = { ...state.references[0], id: 'new-face', created_at: 2 };
    await act(async () => {
      view.rerender(panel({ ...state, references: [...state.references, failedSelection] }));
    });
    expect(api.selectReferences).toHaveBeenCalledWith('/project/current', ['new-face']);
    expect(inserted).not.toHaveBeenCalled();
    expect(screen.getByRole('alert')).toHaveTextContent('could not be bound');
    const newSelection = { ...failedSelection, id: 'reselected-face', created_at: 3 };
    await act(async () => {
      view.rerender(
        panel({ ...state, references: [...state.references, failedSelection, newSelection] })
      );
    });
    expect(api.selectReferences).toHaveBeenLastCalledWith('/project/current', ['reselected-face']);
    expect(inserted).toHaveBeenCalledTimes(1);
    expect((inserted.mock.calls[0][0] as CustomEvent).detail).toEqual({
      directory: '/project/current',
      sessionId: 'native-panel-owner',
      references: [newSelection],
    });
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    window.removeEventListener('particraft:native-geometry-reference', inserted);
  });
});

describe('saved native model recovery', () => {
  function stoppedState() {
    const state = nativeState();
    state.engine = { provider: 'native', pid: 10, status: 'stopped' };
    state.task!.status = 'completed';
    state.document!.documents = [
      { name: 'Flange', label: '法兰', path: 'models/flange.step', units: 'mm', features: [] },
    ];
    return state;
  }
  it('restores existing native documents once across remounts and waits for authoritative readiness', async () => {
    const state = stoppedState();
    const view = render(panel(state), { wrapper: IntlTestWrapper });
    await act(async () => {
      await Promise.resolve();
    });
    expect(api.open).toHaveBeenCalledTimes(1);
    expect(api.open).toHaveBeenCalledWith('/project/current', 'native');
    expect(screen.getByText('Opening the saved native model…')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Reference selection in chat' })).toBeDisabled();
    view.unmount();
    const reopened = render(panel(state), { wrapper: IntlTestWrapper });
    await act(async () => {
      await Promise.resolve();
    });
    expect(api.open).toHaveBeenCalledTimes(1);
    reopened.rerender(
      panel({
        ...state,
        engine: { provider: 'native', pid: 11, status: 'ready', native_window: '456' },
      })
    );
    await act(async () => {
      await Promise.resolve();
    });
    expect(screen.queryByText('Opening the saved native model…')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Reference selection in chat' })).not.toBeDisabled();
    expect(api.command).not.toHaveBeenCalled();
  });
  it('retains the saved-view recovery placeholder without reserving a modern toolbar row', async () => {
    const state = stoppedState();
    state.engine!.viewport_controls = true;
    const view = render(panel(state), { wrapper: IntlTestWrapper });
    await act(async () => {
      await Promise.resolve();
    });
    expect(screen.getByText('Opening the saved native model…')).toBeInTheDocument();
    expect(screen.queryByRole('toolbar')).not.toBeInTheDocument();
    expect(screen.getByRole('status').parentElement).toHaveClass('sr-only');
    expect(api.open).toHaveBeenCalledTimes(1);
    view.rerender(
      panel({
        ...state,
        engine: { ...state.engine!, pid: 11, status: 'ready', native_window: '456' },
      })
    );
    await act(async () => {
      await Promise.resolve();
    });
    expect(screen.queryByText('Opening the saved native model…')).not.toBeInTheDocument();
    expect(screen.queryByRole('toolbar')).not.toBeInTheDocument();
    expect(api.open).toHaveBeenCalledTimes(1);
    expect(api.command).not.toHaveBeenCalled();
  });
  it('starts one new automatic restore after a previously recovered process stops again', async () => {
    const initial = stoppedState();
    const view = render(panel(initial), { wrapper: IntlTestWrapper });
    await act(async () => {
      await Promise.resolve();
    });
    const ready = {
      ...initial,
      engine: {
        provider: 'native',
        pid: 11,
        status: 'ready',
        native_window: '456',
        runtime_id: 'first-recovered-runtime',
        active_directory: '/project/current',
      },
    };
    view.rerender(panel(ready));
    await act(async () => {
      await Promise.resolve();
    });
    expect(api.open).toHaveBeenCalledTimes(1);
    view.unmount();
    vi.mocked(api.open).mockResolvedValueOnce({
      ok: true,
      engine: { provider: 'native', pid: 22, status: 'starting', runtime_id: 'second-runtime' },
    });
    const stoppedAgain = { ...ready, engine: { ...ready.engine, status: 'stopped' } };
    const returned = render(panel(stoppedAgain), { wrapper: IntlTestWrapper });
    await act(async () => {
      await Promise.resolve();
    });
    expect(api.open).toHaveBeenCalledTimes(2);
    returned.rerender(panel({ ...stoppedAgain }));
    await act(async () => {
      vi.advanceTimersByTime(1000);
      await Promise.resolve();
    });
    expect(api.open).toHaveBeenCalledTimes(2);
    returned.rerender(
      panel({ ...ready, engine: { ...ready.engine, pid: 22, runtime_id: 'second-runtime' } })
    );
    await act(async () => {
      await Promise.resolve();
    });
    expect(screen.getByRole('button', { name: 'Reference selection in chat' })).not.toBeDisabled();
    expect(api.command).not.toHaveBeenCalled();
  });
  it('reconnects an old stopped project through normal open when another project owns the shared runtime', async () => {
    const initial = stoppedState();
    const view = render(panel(initial), { wrapper: IntlTestWrapper });
    await act(async () => {
      await Promise.resolve();
    });
    const ready = {
      ...initial,
      engine: {
        provider: 'native',
        pid: 11,
        status: 'ready',
        native_window: '456',
        runtime_id: 'shared-current',
        active_directory: '/project/current',
        context_generation: 2,
      },
    };
    view.rerender(panel(ready));
    await act(async () => {
      await Promise.resolve();
    });
    // A normal background ownership change itself must not start another engine.
    view.rerender(
      panel(
        {
          ...ready,
          engine: { ...ready.engine, active_directory: '/project/other', context_generation: 3 },
        },
        false
      )
    );
    await act(async () => {
      await Promise.resolve();
    });
    expect(api.open).toHaveBeenCalledTimes(1);
    vi.mocked(api.open).mockResolvedValueOnce({
      ok: true,
      engine: { ...ready.engine, active_directory: '/project/current', context_generation: 4 },
    });
    const staleProject = {
      ...ready,
      engine: {
        ...ready.engine,
        status: 'stopped',
        runtime_id: 'retired-project-receipt',
        context_generation: 1,
      },
    };
    view.rerender(panel(staleProject));
    await act(async () => {
      await Promise.resolve();
    });
    expect(api.open).toHaveBeenCalledTimes(2);
    expect(api.open).toHaveBeenLastCalledWith('/project/current', 'native');
    view.rerender(panel({ ...ready, engine: { ...ready.engine, context_generation: 4 } }));
    await act(async () => {
      await Promise.resolve();
    });
    expect(screen.getByRole('button', { name: 'Reference selection in chat' })).not.toBeDisabled();
    expect(api.command).not.toHaveBeenCalled();
  });
  it('does not automatically loop if the second recovery fails, including remount and visibility changes', async () => {
    const initial = stoppedState();
    const view = render(panel(initial), { wrapper: IntlTestWrapper });
    await act(async () => {
      await Promise.resolve();
    });
    const ready = {
      ...initial,
      engine: { provider: 'native', pid: 11, status: 'ready', native_window: '456' },
    };
    view.rerender(panel(ready));
    await act(async () => {
      await Promise.resolve();
    });
    vi.mocked(api.open).mockResolvedValueOnce({ ok: false, summary: 'Saved source unavailable' });
    const stoppedAgain = { ...ready, engine: { ...ready.engine, status: 'stopped' } };
    view.rerender(panel(stoppedAgain));
    await act(async () => {
      await Promise.resolve();
    });
    expect(api.open).toHaveBeenCalledTimes(2);
    view.rerender(panel(stoppedAgain, false));
    view.rerender(panel(stoppedAgain));
    view.unmount();
    render(panel(stoppedAgain), { wrapper: IntlTestWrapper });
    await act(async () => {
      vi.advanceTimersByTime(2000);
      await Promise.resolve();
    });
    expect(api.open).toHaveBeenCalledTimes(2);
    expect(screen.getByRole('button', { name: 'Retry restore' })).toBeInTheDocument();
  });
  it('retries a failed restore only when the user clicks retry', async () => {
    const state = stoppedState();
    vi.mocked(api.open).mockResolvedValueOnce({ ok: false, summary: 'No document' });
    const view = render(panel(state), { wrapper: IntlTestWrapper });
    await act(async () => {
      await Promise.resolve();
    });
    expect(screen.getByText(/Your saved model is retained/)).toBeInTheDocument();
    view.rerender(panel({ ...state }));
    expect(api.open).toHaveBeenCalledTimes(1);
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Retry restore' }));
    });
    expect(api.open).toHaveBeenCalledTimes(2);
    expect(api.command).not.toHaveBeenCalled();
  });
  it('offers a deliberate retry for an errored live engine without repeating automatic recovery', async () => {
    const state = stoppedState();
    state.engine = {
      provider: 'native',
      pid: 10,
      status: 'error',
      runtime_id: 'shared-1',
      context_generation: 3,
      active_directory: '/project/current',
      error: '模型恢复失败。',
    };
    const view = render(panel(state), { wrapper: IntlTestWrapper });
    await act(async () => {
      await Promise.resolve();
    });
    expect(screen.getByRole('alert')).toHaveTextContent('模型恢复失败。');
    view.rerender(panel({ ...state, engine: { ...state.engine!, context_generation: 4 } }));
    await act(async () => {
      vi.advanceTimersByTime(1000);
      await Promise.resolve();
    });
    expect(api.open).not.toHaveBeenCalled();
    vi.mocked(api.open).mockResolvedValueOnce({
      ok: true,
      engine: { ...state.engine!, status: 'ready', native_window: '123', context_generation: 5 },
    });
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Retry startup' }));
      await Promise.resolve();
    });
    expect(api.open).toHaveBeenCalledExactlyOnceWith('/project/current', 'native', {
      restartFailed: true,
    });
    expect(screen.getByText('Opening the saved native model…')).toBeInTheDocument();
    view.rerender(
      panel({
        ...state,
        engine: { ...state.engine!, status: 'ready', native_window: '123', context_generation: 5 },
      })
    );
    await act(async () => {
      await Promise.resolve();
    });
    expect(screen.getByRole('button', { name: 'Reference selection in chat' })).not.toBeDisabled();
    expect(api.open).toHaveBeenCalledTimes(1);
    expect(api.command).not.toHaveBeenCalled();
  });
  it('shows startup failure and explicit retry before any document is saved, even during a hidden task', async () => {
    const state = nativeState();
    state.document = null;
    state.engine = { provider: 'native', pid: 0, status: 'error', error: '原生几何路径无效。' };
    state.task_window = {
      active: true,
      hidden: true,
      task_id: state.task!.task_id,
      directory: '/project/current',
      runtime_id: 'failed-runtime',
      pid: 0,
    };
    render(panel(state), { wrapper: IntlTestWrapper });
    await act(async () => {
      await Promise.resolve();
    });
    expect(screen.getByRole('alert')).toHaveTextContent('原生几何路径无效');
    expect(screen.queryByTestId('native-task-background-status')).not.toBeInTheDocument();
    expect(api.open).not.toHaveBeenCalled();
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Retry startup' }));
    });
    expect(api.open).toHaveBeenCalledExactlyOnceWith('/project/current', 'native', {
      restartFailed: true,
    });
  });
  it('never starts empty conversations or restores a hidden panel', async () => {
    const empty = stoppedState();
    empty.document = null;
    const view = render(panel(empty), { wrapper: IntlTestWrapper });
    await act(async () => {
      await Promise.resolve();
    });
    expect(api.open).not.toHaveBeenCalled();
    view.rerender(panel(stoppedState(), false));
    await act(async () => {
      await Promise.resolve();
    });
    expect(api.open).not.toHaveBeenCalled();
    view.rerender(panel(stoppedState()));
    await act(async () => {
      await Promise.resolve();
    });
    expect(api.open).toHaveBeenCalledTimes(1);
  });
});

describe('native publication polling', () => {
  function Publication({ directory }: { directory: string | null }) {
    const state = useNativeGeometryState(directory);
    return <output>{state?.document?.label ?? 'empty'}</output>;
  }
  it('never renders a previous project publication under the next directory identity', async () => {
    const renders: Array<{ directory: string; label?: string }> = [];
    const old = nativeState();
    old.document!.label = '旧项目模型';
    vi.mocked(api.state)
      .mockResolvedValueOnce(old)
      .mockImplementationOnce(() => new Promise(() => {}));
    function ScopedPublication({ directory }: { directory: string }) {
      const state = useNativeGeometryState(directory);
      renders.push({ directory, label: state?.document?.label });
      return <output>{state?.document?.label ?? 'empty'}</output>;
    }
    const view = render(<ScopedPublication directory="/project/current" />);
    await act(async () => {
      await Promise.resolve();
    });
    expect(screen.getByText('旧项目模型')).toBeInTheDocument();
    view.rerender(<ScopedPublication directory="/project/other" />);
    expect(renders.filter((item) => item.directory === '/project/other')).toEqual([
      { directory: '/project/other', label: undefined },
    ]);
    expect(screen.getByText('empty')).toBeInTheDocument();
    expect(api.open).not.toHaveBeenCalled();
    expect(api.selectReferences).not.toHaveBeenCalled();
  });
  it('ignores late data from a previous directory and only polls the active project', async () => {
    let oldState!: (value: NativeGeometryState) => void;
    vi.mocked(api.state).mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          oldState = resolve;
        })
    );
    const view = render(<Publication directory="/project/current" />);
    view.rerender(<Publication directory="/project/other" />);
    await act(async () => {
      await Promise.resolve();
    });
    expect(screen.getByText('穿孔法兰')).toBeInTheDocument();
    const stale = nativeState();
    stale.document!.label = '旧模型';
    await act(async () => {
      oldState(stale);
      await Promise.resolve();
    });
    expect(screen.queryByText('旧模型')).not.toBeInTheDocument();
    await act(async () => {
      vi.advanceTimersByTime(500);
      await Promise.resolve();
    });
    expect(vi.mocked(api.state).mock.calls).toEqual([
      ['/project/current'],
      ['/project/other'],
      ['/project/other'],
    ]);
    expect(api.command).not.toHaveBeenCalled();
    expect(api.host).not.toHaveBeenCalled();
  });

  it('does not make native service requests for an unbound conversation', () => {
    render(<Publication directory={null} />);
    expect(api.state).not.toHaveBeenCalled();
  });
});

describe('native publication delta identity', () => {
  it('keeps a full same-version document tree during lightweight task progress updates', async () => {
    const publication = {
      version: 'v1',
      document: 'doc-one',
      engineering: 'tree-one',
      references: 'refs-one',
      selected_references: 'sel-one',
    };
    const first = { ...nativeState(), publication };
    const delta = {
      ...nativeState(),
      task: { ...first.task!, title: 'Saving', status: 'completed' as const },
      document: null,
      publication: { ...publication, version: 'v2' },
      retained_fields: ['document' as const],
    };
    vi.mocked(api.state)
      .mockResolvedValueOnce(first)
      .mockResolvedValueOnce(delta)
      .mockResolvedValue({ ...delta, unchanged: true });
    function Publication() {
      const state = useNativeGeometryState('/project/current');
      return (
        <output>
          {state?.document?.label}:{state?.task?.title}
        </output>
      );
    }
    render(<Publication />);
    await act(async () => {
      await Promise.resolve();
    });
    expect(screen.getByText('穿孔法兰:穿孔法兰')).toBeInTheDocument();
    await act(async () => {
      vi.advanceTimersByTime(500);
      await Promise.resolve();
    });
    expect(api.state).toHaveBeenLastCalledWith('/project/current', publication);
    expect(screen.getByText('穿孔法兰:Saving')).toBeInTheDocument();
  });
});

it('keeps the viewport attached while a headless worker runs, even with an old hide marker', async () => {
  const state = nativeState();
  state.task!.execution = { mode: 'worker', reason: 'worker_available' };
  state.task_window = {
    active: true,
    hidden: true,
    task_id: state.task!.task_id,
    runtime_id: 'runtime-one',
    pid: 10,
    directory: '/project/current',
  };
  render(panel(state), { wrapper: IntlTestWrapper });
  await refreshLayout();
  expect(screen.queryByTestId('native-task-background-status')).not.toBeInTheDocument();
  expect(api.host).toHaveBeenLastCalledWith(
    '/project/current',
    { x: 600, y: 100, width: 400, height: 420 },
    lightAppearance
  );
});

it('shows real busy task progress without reattaching a hidden native task window', async () => {
  const state = nativeState();
  state.engine!.viewport_controls = true;
  state.task = {
    ...state.task!,
    title: 'Import robot assembly',
    phase: {
      code: 'inspect',
      label: 'Inspect native assembly',
      current: 140,
      total: 1401,
      unit: 'objects',
    },
    started_at: Date.now() / 1000 - 65,
  };
  state.task_window = {
    active: true,
    hidden: true,
    task_id: state.task.task_id,
    runtime_id: 'runtime-one',
    pid: 10,
    directory: '/project/current',
  };
  const view = render(panel(state), { wrapper: IntlTestWrapper });
  await act(async () => {
    await Promise.resolve();
  });
  expect(screen.getByTestId('native-task-background-status')).toBeVisible();
  expect(screen.getByText('Import robot assembly')).toBeVisible();
  expect(screen.getByText('Inspect native assembly')).toBeVisible();
  expect(screen.getByText('Elapsed 1:05')).toBeVisible();
  expect(screen.getByText('140 / 1401 objects')).toBeVisible();
  expect(screen.getByText('You can switch conversations while this task continues.')).toBeVisible();
  expect(vi.mocked(api.host).mock.calls.every((call) => call[1] === null)).toBe(true);
  view.rerender(panel({ ...state, task_window: { ...state.task_window, active: false } }));
  await act(async () => {
    await Promise.resolve();
  });
  expect(screen.queryByTestId('native-task-background-status')).not.toBeInTheDocument();
  expect(api.host).toHaveBeenLastCalledWith(
    '/project/current',
    { x: 600, y: 100, width: 400, height: 420 },
    lightAppearance
  );
});
