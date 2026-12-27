import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { createMemoryRouter, MemoryRouter, RouterProvider } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { AppEvents } from '../../constants/events';
import type { NativeGeometryState } from '../../geometry/types';
import { PYTHON_MODELING_SOURCE_RE, SimulationWorkspace } from './SimulationWorkspace';
import { TurnDeliverables, extractTurnDeliverables } from '../TurnDeliverables';
import { SolverRequestError } from './simulationClient';

const currentDirectory = '/project/current';
const jobId = 'job-restore';
const harness = vi.hoisted(() => ({
  resultView: null as { jobId: string; revision: number; manifestRevision: string } | null,
  toast: vi.fn(),
  request: vi.fn(),
  loadPointCloud: vi.fn(),
  nativeState: null as NativeGeometryState | null,
  initialNativeState: null as NativeGeometryState | null,
  readState: vi.fn(),
  resolve: vi.fn(),
  geometryState: vi.fn(),
  computeState: vi.fn(),
  computeRequest: vi.fn(),
  selectProject: vi.fn(),
  setIsNavExpanded: vi.fn(),
}));

vi.mock('../../toasts', () => ({ toastError: harness.toast }));
vi.mock('../../i18n', () => ({
  defineMessages: (messages: unknown) => messages,
  useIntl: () => ({
    locale: 'en',
    formatMessage: ({ defaultMessage }: { defaultMessage: string }) => defaultMessage,
    formatNumber: (value: number, options?: Intl.NumberFormatOptions) =>
      new Intl.NumberFormat('en', options).format(value),
  }),
}));
vi.mock('../../acp/sessions', () => ({
  acpGetSessionListItem: async (sessionId: string) => ({ workingDir: `/project/${sessionId}` }),
}));
vi.mock('../../projects/ProjectContext', () => ({
  useProject: () => ({ selectProject: harness.selectProject }),
}));
vi.mock('../../workflow/useWorkflow', () => ({ useWorkflow: () => ({ state: harness.resultView && { nativeResultView: harness.resultView } }) }));
vi.mock('../Layout/NavigationContext', () => ({
  useNavigationContext: () => ({ isNavExpanded: true, setIsNavExpanded: harness.setIsNavExpanded }),
}));
vi.mock('../Geometry/NativeGeometryPanel', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../Geometry/NativeGeometryPanel')>();
  return {
    hasNativeGeometry: actual.hasNativeGeometry,
    useNativeGeometryState: (directory: string | null) =>
      directory ? harness.nativeState : harness.initialNativeState,
    NativeGeometryPanel: ({ sessionId }: { sessionId: string }) => (
      <div data-testid="native-publication" data-session-owner={sessionId} />
    ),
  };
});
vi.mock('./simulationClient', async (importOriginal) => ({
  ...(await importOriginal<typeof import('./simulationClient')>()),
  simulationRequest: harness.request,
  solverRequest: vi.fn(),
  loadPointCloud: harness.loadPointCloud,
}));
vi.mock('../Geometry/PrecisionCadViewport', () => ({
  PrecisionCadViewport: ({ documentId, revision, wireframe }: {
    documentId?: string; revision?: number; wireframe?: boolean;
  }) => <canvas data-testid="precision-view" data-doc={documentId} data-revision={revision} data-wire={wireframe} />,
}));
vi.mock('./ParticlePreview', () => ({ ParticlePreview: () => <div>Geometry preview</div> }));
vi.mock('./ResultPlayback', async (importOriginal) => ({
  ...(await importOriginal<typeof import('./ResultPlayback')>()),
  ResultPlayback: () => null,
}));
vi.mock('./FieldLegend', () => ({ FieldLegend: () => null }));

const originalElectron = window.electron;

function registryState(): NativeGeometryState {
  return {
    ok: true,
    summary: 'Registry only',
    engine: null,
    document: null,
    task: null,
    references: [],
    integration_job_ids: [jobId],
  };
}

function content() {
  return (
    <MemoryRouter initialEntries={['/pair?resumeSessionId=current']}>
      <SimulationWorkspace />
    </MemoryRouter>
  );
}

function geometryRequests() {
  return harness.request.mock.calls.filter(([route]) => route === '/tools/get_geometry_artifact');
}

function jobRequests() {
  return harness.request.mock.calls.filter(([route]) => route === '/tools/get_job_status');
}

function frameRequests() {
  return harness.request.mock.calls.filter(([route]) => route === '/tools/get_particle_frame');
}

function completedManifest() {
  return {
    fields: [{ key: 'pressure', unit: 'Pa' }],
    frames: Array.from({ length: 46 }, (_, index) => ({
      frame_id: String(index),
      time: index / 10,
    })),
  };
}

function resultFrame(index: number) {
  return { frame_index: index, time: index / 10, points: [] };
}

function completedRequest(route: string, args: Record<string, unknown>) {
  if (route === '/tools/get_job_status')
    return Promise.resolve({ job_id: args.job_id, status: 'completed', progress: 1 });
  if (route === '/tools/get_result_manifest') return Promise.resolve(completedManifest());
  if (route === '/tools/get_geometry_artifact')
    return Promise.resolve({ geometry_id: 'legacy-source', units: 'm' });
  if (route === '/tools/get_particle_frame')
    return Promise.resolve(resultFrame(Number(args.frame_index)));
  throw new Error(`Unexpected completed-job request: ${route}`);
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}

function saveResultSelection(sessionId = 'current', selectedJobId = jobId) {
  localStorage.setItem(
    `mpm-studio.workspace.v2.${sessionId}`,
    JSON.stringify({
      jobId: selectedJobId,
      tab: 'result',
      open: true,
      selectedFrame: 12,
    })
  );
}

async function expectJobRestored() {
  await waitFor(() => expect(jobRequests().length).toBeGreaterThan(0));
  expect(screen.getByRole('complementary')).toHaveAttribute('data-job-id', jobId);
}

beforeEach(() => {
  vi.clearAllMocks();
  harness.resultView = null;
  localStorage.clear();
  harness.nativeState = null;
  harness.initialNativeState = null;
  harness.resolve.mockResolvedValue({
    sessionId: 'current',
    path: currentDirectory,
    project: { name: 'Current project' },
  });
  harness.geometryState.mockResolvedValue(null);
  harness.loadPointCloud.mockResolvedValue(undefined);
  harness.readState.mockResolvedValue({ revision: 'source-1', job_id: jobId });
  harness.request.mockImplementation(async (route: string) => {
    if (route === '/tools/get_job_status')
      return { job_id: jobId, status: 'running', progress: 0.4 };
    if (route === '/tools/get_geometry_artifact')
      return {
        geometry_id: 'legacy-source',
        units: 'm',
        bounding_box: [
          [0, 0, 0],
          [1, 1, 1],
        ],
      };
    throw new Error(`Unexpected request in restore test: ${route}`);
  });
  window.electron = {
    ...originalElectron,
    projects: { resolve: harness.resolve, readState: harness.readState },
    workflow: { read: vi.fn().mockResolvedValue({ solver: { id: 'mpm', adapter: 'mpm' } }) },
    geometry: { state: harness.geometryState },
    compute: { state: harness.computeState, request: harness.computeRequest },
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
      throw new Error('Network is forbidden in restore tests');
    })
  );
});

afterEach(() => {
  window.electron = originalElectron;
  vi.unstubAllGlobals();
});

describe('SimulationWorkspace restore effect', () => {
  it('opens imported CAD and releases the full-height resize handle on cancel or blur', async () => {
    vi.stubGlobal('innerWidth', 1600);
    localStorage.setItem('mpm-studio.workspace-width.v2', '580');
    harness.nativeState = {
      ...registryState(),
      document: { documents: [{ path: 'models/imported.step' }] } as never,
    };
    render(content());
    const handle = await screen.findByRole('separator', { name: /resize/i });
    expect(handle).toHaveClass('inset-y-0', 'w-[12px]');
    const panel = screen.getByRole('complementary');
    const initialWidth = parseFloat(panel.style.width);
    fireEvent.pointerDown(handle, { pointerId: 1, button: 0, clientX: 700 });
    expect(document.body).toHaveClass('pc-resizing-workspace');
    fireEvent.pointerMove(window, { pointerId: 1, clientX: 740 });
    fireEvent.pointerCancel(window, { pointerId: 1 });
    expect(document.body).not.toHaveClass('pc-resizing-workspace');
    expect(parseFloat(panel.style.width)).toBe(initialWidth - 40);
    fireEvent.keyDown(handle, { key: 'ArrowLeft' });
    expect(parseFloat(panel.style.width)).toBe(initialWidth - 24);
    fireEvent.pointerDown(handle, { pointerId: 2, button: 0, clientX: 700 });
    fireEvent.blur(window);
    expect(document.body).not.toHaveClass('pc-resizing-workspace');
    expect(localStorage.getItem('mpm-studio.workspace-width.v2')).toBe(String(initialWidth - 24));
  });

  it('opens a newly requested native preview even when the workspace was saved collapsed', async () => {
    localStorage.setItem('mpm-studio.workspace.v2.current', JSON.stringify({ open: false }));
    const state = {
      ...registryState(),
      engine: {
        provider: 'native',
        pid: 12,
        runtime_id: 'runtime-current',
        status: 'ready',
        active_directory: currentDirectory,
        result_viewer: true,
      },
    };
    harness.nativeState = state;
    const { rerender } = render(content());
    await waitFor(() => expect(harness.resolve).toHaveBeenCalled());
    harness.nativeState = {
      ...state,
      workspace: {
        directory: currentDirectory,
        runtime_id: 'runtime-current',
        pid: 12,
        mode: 'pre',
        available: false,
        pending: true,
        revision: 1,
        display_request: 'motion-catalog|new-load',
      },
    };
    rerender(content());
    await waitFor(() => expect(screen.getByTestId('native-publication')).toBeVisible());
    expect(parseFloat(screen.getByRole('complementary').style.width)).toBeGreaterThan(0);
  });
  it('restores and polls a public protocol job without requesting invented CAD geometry', async () => {
    harness.readState.mockResolvedValue({
      revision: 'source-1',
      solver_protocol: 'tianix-solver-integration/1.0.0',
      job_id: jobId,
    });
    render(content());
    await expectJobRestored();
    await waitFor(() => expect(jobRequests().length).toBeGreaterThan(1), { timeout: 2200 });
    expect(geometryRequests()).toHaveLength(0);
    expect(screen.getByRole('complementary')).toHaveAttribute('data-geometry-id', '');
    expect(fetch).not.toHaveBeenCalled();
  });

  it('does not restore an old geometry cache for a public protocol input', async () => {
    localStorage.setItem(
      'mpm-studio.workspace.v2.current',
      JSON.stringify({
        geometryId: 'old-cached-model',
        jobId,
        tab: 'model',
        open: true,
      })
    );
    harness.readState.mockResolvedValue({
      revision: 'source-1',
      solver_protocol: 'tianix-solver-integration/1.0.0',
      job_id: jobId,
      geometry_id: 'old-cached-model',
      geometry: { geometry: { geometry_id: 'old-cached-model', units: 'mm' } },
      particle_set_id: 'old-cached-particles',
      preview_validation_id: 'old-cached-validation',
    });
    render(content());
    await expectJobRestored();
    expect(geometryRequests()).toHaveLength(0);
    expect(harness.loadPointCloud).not.toHaveBeenCalled();
    expect(fetch).not.toHaveBeenCalled();
    expect(screen.getByRole('complementary')).toHaveAttribute('data-geometry-id', '');
    expect(screen.queryByText('Geometry preview')).not.toBeInTheDocument();
  });

  it('uses the current directory registry even while the shared CAD engine belongs elsewhere', async () => {
    harness.nativeState = {
      ...registryState(),
      engine: { provider: 'native', pid: 12, status: 'ready', active_directory: '/project/other' },
    };
    harness.geometryState.mockResolvedValue(harness.nativeState);
    render(content());
    await waitFor(() => expect(jobRequests().length).toBeGreaterThan(0));
    expect(jobRequests()[0][1]).toEqual({ job_id: jobId });
    expect(geometryRequests()).toHaveLength(0);
  });

  it('retains job-bound geometry fallback for an unmarked legacy job', async () => {
    render(content());
    await expectJobRestored();
    expect(geometryRequests()).toHaveLength(1);
    expect(geometryRequests()[0]).toEqual([
      '/tools/get_geometry_artifact',
      { job_id: jobId },
      expect.any(AbortSignal),
    ]);
    expect(screen.getByRole('complementary')).toHaveAttribute('data-geometry-id', jobId);
  });

  it('keeps an existing native publication on its native restore path', async () => {
    harness.nativeState = {
      ...registryState(),
      engine: {
        provider: 'native',
        pid: 12,
        runtime_id: 'runtime-current',
        status: 'ready',
        active_directory: currentDirectory,
        result_viewer: true,
      },
      document: { provider: 'native', revision: 2, label: 'Current native model', documents: [] },
      workspace: {
        directory: currentDirectory,
        runtime_id: 'runtime-current',
        pid: 12,
        mode: 'post',
        available: true,
        revision: 2,
        job_id: jobId,
      },
    };
    harness.geometryState.mockResolvedValue(harness.nativeState);
    render(content());
    expect(await screen.findByTestId('native-publication')).toHaveAttribute(
      'data-session-owner',
      'current'
    );
    await act(async () => {
      await Promise.resolve();
    });
    expect(harness.readState).not.toHaveBeenCalled();
    expect(harness.request).not.toHaveBeenCalled();
    expect(screen.getByRole('complementary')).toHaveAttribute('data-job-id', jobId);
  });

  it('keeps restored native result qualifications visible without blocking or legacy requests', async () => {
    const notice = '公开姿态未提供，接触外形已省略；粒子结果照常显示。';
    harness.nativeState = {
      ...registryState(),
      engine: {
        provider: 'native',
        pid: 12,
        runtime_id: 'runtime-current',
        status: 'ready',
        active_directory: currentDirectory,
        result_viewer: true,
      },
      document: {
        provider: 'native',
        revision: 2,
        label: 'Restored native result',
        documents: [],
      },
      workspace: {
        directory: currentDirectory,
        runtime_id: 'runtime-current',
        pid: 12,
        mode: 'post',
        available: true,
        revision: 2,
        job_id: jobId,
        warnings: [notice, notice],
        rigid_diagnostics: {
          code: 'RIGID_POSE_UNAVAILABLE',
          shapes_displayed: false,
          message: notice,
        },
      },
    };
    harness.geometryState.mockResolvedValue(harness.nativeState);
    const { rerender } = render(content());
    const qualification = await screen.findByTestId('native-result-notices');
    expect(qualification.textContent).toBe(notice);
    expect(screen.getByRole('complementary')).toHaveAttribute('data-workspace-mode', 'post');
    expect(harness.readState).not.toHaveBeenCalled();
    expect(harness.request).not.toHaveBeenCalled();
    await act(async () => {
      harness.nativeState = {
        ...harness.nativeState!,
        workspace: { ...harness.nativeState!.workspace!, warnings: [], rigid_diagnostics: null },
      };
      rerender(content());
    });
    expect(screen.queryByTestId('native-result-notices')).not.toBeInTheDocument();
  });

  it('does not reuse a registry snapshot from before the current directory was bound', async () => {
    harness.initialNativeState = registryState();
    harness.geometryState.mockResolvedValue(null);
    render(content());
    await expectJobRestored();
    expect(harness.geometryState).toHaveBeenCalledWith(currentDirectory);
    expect(geometryRequests()).toHaveLength(1);
    expect(geometryRequests()[0][1]).toEqual({ job_id: jobId });
  });

  it.each(['RESULTS_NOT_READY', 'RESULT_NOT_READY'])('shows %s without hiding diagnostics as offline', async code => {
    saveResultSelection();
    harness.request.mockImplementation(async (route, args) => {
      if (route === '/tools/get_job_status') return {
        job_id: jobId, status: 'completed', progress: 1, diagnostic_artifacts: [{ artifact_id: 'log-id' }],
      };
      if (route === '/tools/get_result_manifest') throw new SolverRequestError('pending', 409, code);
      return completedRequest(route, args);
    });
    render(content());
    expect(await screen.findByText('Result manifest pending')).toBeInTheDocument();
    expect(screen.getByText(/log-id/)).toBeInTheDocument();
    expect(screen.queryByText(/Offline/)).toBeNull();
    expect(frameRequests()).toHaveLength(0);
  });

  it('reads a completed public manifest without legacy frames or prefetch while native CAD is not ready', async () => {
    saveResultSelection();
    harness.readState.mockResolvedValue({
      revision: 'public-complete',
      solver_protocol: 'tianix-solver-integration/1.0.0',
      job_id: jobId,
      particle_set_id: 'retired-particles',
      preview_validation_id: 'retired-validation',
    });
    harness.request.mockImplementation(completedRequest);
    render(content());
    await waitFor(() =>
      expect(harness.request).toHaveBeenCalledWith(
        '/tools/get_result_manifest',
        { job_id: jobId, phase: 'all' },
        expect.any(AbortSignal)
      )
    );
    await act(async () => {
      await new Promise((done) => setTimeout(done, 180));
    });
    expect(frameRequests()).toHaveLength(0);
    expect(harness.loadPointCloud).not.toHaveBeenCalled();
    expect(fetch).not.toHaveBeenCalled();
    expect(screen.getByRole('complementary')).toHaveAttribute('data-vision-ready', 'false');
  });

  it.each(['all', 'water', 'rigid_surface'])('restores a flat mixed manifest in %s', async phase => {
    saveResultSelection();
    const key = 'mpm-studio.workspace.v2.current';
    const contact = 'contact_normal_traction_pa';
    localStorage.setItem(key, JSON.stringify({
      ...JSON.parse(localStorage.getItem(key)!),
      selectedPhase: phase,
      selectedField: contact,
    }));
    harness.request.mockImplementation(async (route, args) => {
      if (route === '/tools/get_result_manifest') return {
        ...completedManifest(),
        phases: ['water', 'rigid_surface'],
        fields: [{ key: contact }, { key: 'pressure' }],
      };
      return completedRequest(route, args);
    });
    render(content());
    await waitFor(() => expect(frameRequests().length).toBeGreaterThan(0));
    expect(frameRequests()[0][1]).toMatchObject({
      phase,
      field: phase === 'rigid_surface' ? 'position' : 'pressure',
      phase_fields: {
        solid: 'position',
        water: phase === 'rigid_surface' ? 'position' : 'pressure',
        rigid: 'position',
      },
    });
  });

  it('still reads the selected completed legacy frame and warms its real playback window', async () => {
    saveResultSelection();
    harness.request.mockImplementation(completedRequest);
    render(content());
    await waitFor(() =>
      expect(new Set(frameRequests().map(([, args]) => args.frame_index)).size).toBeGreaterThan(1)
    );
    const indices = frameRequests().map(([, args]) => args.frame_index);
    expect(indices).toContain(12);
    expect(indices.some((index) => index !== 12)).toBe(true);
    expect(frameRequests().every(([, args]) => args.job_id === jobId)).toBe(true);
    expect(geometryRequests()).toHaveLength(1);
  });

  it('restores completed compute frames through the compute bridge without legacy particle requests', async () => {
    saveResultSelection();
    vi.mocked(window.electron.workflow.read).mockResolvedValue({
      solver: { id: 'external', adapter: 'abaqus' },
    } as never);
    harness.computeState.mockResolvedValue({ revision: 'compute-source', job_id: jobId });
    harness.computeRequest.mockImplementation(async (_directory: string, route: string) => {
      if (route.endsWith('/results')) return completedManifest();
      const frame = /\/frames\/(\d+)(?:\?|$)/.exec(route);
      if (frame) return resultFrame(Number(frame[1]));
      return { job_id: jobId, status: 'completed', progress: 1 };
    });
    render(content());
    await waitFor(() =>
      expect(harness.computeRequest).toHaveBeenCalledWith(
        currentDirectory,
        `/jobs/${jobId}/frames/12`,
        expect.objectContaining({
          phase: 'all',
          field: 'pressure',
          phase_fields: {
            solid: 'pressure',
            water: 'pressure',
            rigid: 'position',
          },
          prefetch: false,
          signal: expect.any(AbortSignal),
        })
      )
    );
    expect(harness.computeRequest).toHaveBeenCalledWith(currentDirectory, `/jobs/${jobId}/results`);
    expect(frameRequests()).toHaveLength(0);
    expect(harness.request).not.toHaveBeenCalled();
    expect(fetch).not.toHaveBeenCalled();
  });

  it('does not prefetch an old session or poll cached ownership while the next authority is unresolved', async () => {
    const oldJob = 'old-legacy-job';
    const nextJob = 'new-public-job';
    saveResultSelection('current', oldJob);
    saveResultSelection('next', nextJob);
    const pendingOldFrame = deferred<ReturnType<typeof resultFrame>>();
    const nextAuthority = deferred<Record<string, unknown>>();
    harness.resolve.mockImplementation(async (directory: string) => ({
      sessionId: directory.split('/').at(-1),
      path: directory,
      project: { name: directory },
    }));
    harness.readState.mockImplementation((directory: string) =>
      directory === currentDirectory
        ? Promise.resolve({ revision: 'old-source', job_id: oldJob })
        : nextAuthority.promise
    );
    harness.request.mockImplementation((route: string, args: Record<string, unknown>) =>
      route === '/tools/get_particle_frame' && args.job_id === oldJob
        ? pendingOldFrame.promise
        : completedRequest(route, args)
    );
    const router = createMemoryRouter([{ path: '/pair', element: <SimulationWorkspace /> }], {
      initialEntries: ['/pair?resumeSessionId=current'],
    });
    render(<RouterProvider router={router} />);
    await waitFor(() => expect(frameRequests()).toHaveLength(1));
    await act(async () => {
      await router.navigate('/pair?resumeSessionId=next');
    });
    await waitFor(() => expect(harness.readState).toHaveBeenCalledWith('/project/next', undefined));
    const requestBoundary = harness.request.mock.calls.length;
    await act(async () => {
      pendingOldFrame.resolve(resultFrame(12));
      await new Promise((done) => setTimeout(done, 180));
    });
    expect(harness.request.mock.calls.slice(requestBoundary)).toHaveLength(0);
    expect(screen.getByRole('complementary')).toHaveAttribute('data-job-id', '');
    await act(async () => {
      nextAuthority.resolve({
        revision: 'next-source',
        solver_protocol: 'tianix-solver-integration/1.0.0',
        job_id: nextJob,
      });
    });
    await waitFor(() =>
      expect(harness.request).toHaveBeenCalledWith(
        '/tools/get_result_manifest',
        { job_id: nextJob, phase: 'all' },
        expect.any(AbortSignal)
      )
    );
    await act(async () => {
      await new Promise((done) => setTimeout(done, 180));
    });
    expect(frameRequests()).toHaveLength(1);
    expect(frameRequests()[0][1].job_id).toBe(oldJob);
    expect(
      harness.request.mock.calls.slice(requestBoundary).every(([, args]) => args.job_id === nextJob)
    ).toBe(true);
    expect(screen.getByRole('complementary')).toHaveAttribute('data-job-id', nextJob);
  });

  it('keeps the right workspace closed when the user asks to search data before creating a model', async () => {
    harness.readState.mockResolvedValue({ revision: 'empty-1' });
    const router = createMemoryRouter([{ path: '/pair', element: <SimulationWorkspace /> }], {
      initialEntries: ['/pair?resumeSessionId=research-session'],
    });
    render(<RouterProvider router={router} />);

    await act(async () => {
      window.dispatchEvent(
        new CustomEvent(AppEvents.SESSION_PROMPT_STARTED, {
          detail: {
            sessionId: 'research-session',
            text: '能上网帮我查查看资料吗，我想创建一个轮船的模型，需要先获取一些数据',
          },
        })
      );
      window.dispatchEvent(
        new CustomEvent(AppEvents.SESSION_TOOL_STARTED, {
          detail: {
            sessionId: 'research-session',
            toolCallId: 'call-web-1',
            toolName: 'web_search',
            title: 'web_search',
            rawInput: { query: 'KCS 集装箱船 主尺度' },
          },
        })
      );
      window.dispatchEvent(
        new CustomEvent(AppEvents.SESSION_TOOL_STARTED, {
          detail: {
            sessionId: 'research-session',
            toolCallId: 'call-py-calc',
            toolName: 'run_project_python',
            title: '换算排水量单位',
            rawInput: { source: 'print(230.0 * 32.2 * 10.8 * 0.65)' },
          },
        })
      );
    });

    expect(harness.setIsNavExpanded).not.toHaveBeenCalled();
    const aside = screen.getByRole('complementary');
    expect(parseFloat(aside.style.width)).toBe(0);
  });

  it('opens the right workspace and collapses the left sidebar when an actual modeling tool starts', async () => {
    harness.readState.mockResolvedValue({ revision: 'empty-1' });
    const router = createMemoryRouter([{ path: '/pair', element: <SimulationWorkspace /> }], {
      initialEntries: ['/pair?resumeSessionId=modeling-session'],
    });
    render(<RouterProvider router={router} />);

    expect(parseFloat(screen.getByRole('complementary').style.width)).toBe(0);

    await act(async () => {
      window.dispatchEvent(
        new CustomEvent(AppEvents.SESSION_TOOL_STARTED, {
          detail: {
            sessionId: 'modeling-session',
            toolCallId: 'call-cad-1',
            toolName: 'run_project_python',
            title: '构建海域与流线船体',
            rawInput: {
              title: '构建海域与流线船体',
              source: 'from particraft_cad.sdk import Scene\nscene = Scene("货船")',
            },
          },
        })
      );
    });

    await waitFor(() => {
      const aside = screen.getByRole('complementary');
      expect(parseFloat(aside.style.width)).toBeGreaterThan(0);
    });
    expect(harness.setIsNavExpanded).toHaveBeenCalledWith(false);
  });

  it('settles modelingActive after 600ms sync window on modeling tool completion and cancels settle if another modeling tool starts', async () => {
    vi.useFakeTimers();
    try {
      harness.readState.mockResolvedValue({ revision: 'empty-1' });
      const router = createMemoryRouter([{ path: '/pair', element: <SimulationWorkspace /> }], {
        initialEntries: ['/pair?resumeSessionId=modeling-settle'],
      });
      render(<RouterProvider router={router} />);

      await act(async () => {
        window.dispatchEvent(
          new CustomEvent(AppEvents.SESSION_TOOL_STARTED, {
            detail: {
              sessionId: 'modeling-settle',
              toolCallId: 'call-cad-1',
              toolName: 'run_project_python',
              title: 'Step 1 Hull',
              rawInput: {
                title: 'Step 1 Hull',
                source: 'from particraft_cad.sdk import Scene\nscene = Scene("hull")',
              },
            },
          })
        );
      });

      expect(screen.getByText('Running modeling stage: Step 1 Hull…')).toBeVisible();

      await act(async () => {
        window.dispatchEvent(
          new CustomEvent(AppEvents.SESSION_TOOL_COMPLETED, {
            detail: { sessionId: 'modeling-settle' },
          })
        );
      });

      expect(screen.getByText('Syncing 3D viewport…')).toBeVisible();

      // Starting another modeling tool within the 600ms window cancels settlement.
      await act(async () => {
        await vi.advanceTimersByTimeAsync(300);
        window.dispatchEvent(
          new CustomEvent(AppEvents.SESSION_TOOL_STARTED, {
            detail: {
              sessionId: 'modeling-settle',
              toolCallId: 'call-cad-2',
              toolName: 'run_project_python',
              title: 'Step 2 Deck',
              rawInput: {
                title: 'Step 2 Deck',
                source: 'from particraft_cad.sdk import Scene\nscene = Scene("deck")',
              },
            },
          })
        );
        await vi.advanceTimersByTimeAsync(400);
      });

      expect(screen.getByText('Running modeling stage: Step 2 Deck…')).toBeVisible();

      // Completing the second modeling tool settles modelingActive to false after 600ms.
      await act(async () => {
        window.dispatchEvent(
          new CustomEvent(AppEvents.SESSION_TOOL_COMPLETED, {
            detail: { sessionId: 'modeling-settle' },
          })
        );
      });
      expect(screen.getByText('Syncing 3D viewport…')).toBeVisible();

      await act(async () => {
        await vi.advanceTimersByTimeAsync(600);
      });
      expect(screen.queryByText('Syncing 3D viewport…')).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it('renders live running job status instead of a blank panel when Result tab is open during solver execution', async () => {
    saveResultSelection('current', jobId);
    harness.readState.mockResolvedValue({
      revision: 'source-1',
      solver_protocol: 'tianix-solver-integration/1.0.0',
      job_id: jobId,
    });
    harness.request.mockImplementation(async (route: string) => {
      if (route === '/tools/get_job_status') {
        return {
          job_id: jobId,
          status: 'running',
          progress: 0.425,
          step: 85,
          steps: 200,
          message: 'Solving coupled pressure-displacement step',
        };
      }
      throw new Error(`Unexpected request: ${route}`);
    });

    render(content());
    await expectJobRestored();

    const statusCard = await screen.findByTestId('simulation-result-job-status');
    expect(statusCard).toHaveTextContent('Simulation is running…');
    expect(statusCard).toHaveTextContent('Step 85 / 200');
    expect(statusCard).toHaveTextContent('42.5%');
    expect(statusCard).toHaveTextContent('Solving coupled pressure-displacement step');
    expect(screen.getByRole('button', { name: 'View Pre-processing Model' })).toBeInTheDocument();
  });

  it.each([
    ['failed', 2, 6],
    ['completed', 1, 99],
  ] as const)('ignores stale %s before any terminal effects (attempt %i)', async (status, attempt, seq) => {
    saveResultSelection();
    const running = { job_id: jobId, status: 'running', event_seq: 5, progress_diagnostics: { attempt: 2 } };
    let polls = 0;
    let accepted = false;
    harness.request.mockImplementation(async (route: string) => {
      if (route === '/tools/cancel_job') {
        accepted = true;
        return { ...running, status: 'cancel_requested', event_seq: 7 };
      }
      if (!accepted || route !== '/tools/get_job_status') return running;
      if (++polls === 1) return { ...running, status, event_seq: seq, progress_diagnostics: { attempt } };
      return { ...running, status: 'failed', event_seq: 8, error: { code: 'ACTUAL_FAILURE' } };
    });
    render(content());
    fireEvent.click(await screen.findByTestId('simulation-cancel-job'));
    const card = screen.getByTestId('simulation-result-job-status');
    await waitFor(() => expect(card).toHaveTextContent('ACTUAL_FAILURE'), { timeout: 3800 });
    expect(polls).toBe(2);
    expect(harness.request.mock.calls.some(([route]) => route === '/tools/get_result_manifest')).toBe(false);
  });

  it('confirms a request immediately, keeps polling and preserves a real failure', async () => {
    saveResultSelection();
    const response = deferred<unknown>();
    const current = { job_id: jobId, status: 'running', progress: 0.00033333 };
    harness.request.mockImplementation(async (route: string) =>
      route === '/tools/cancel_job' ? response.promise : current);
    render(content());
    const button = await screen.findByTestId('simulation-cancel-job');
    const card = screen.getByTestId('simulation-result-job-status');
    expect(card).toHaveTextContent('0.033%');
    fireEvent.click(button);
    expect(card).toHaveTextContent('Sending cancellation');
    await act(async () => response.resolve({ ...current, status: 'cancel_requested',
      progress_diagnostics: { worker_state: 'reaped', native_stage: 'draining' } }));
    expect(card).toHaveTextContent('Worker reaped');
    expect(card).toHaveTextContent('Device release unconfirmed');
    expect(card).not.toHaveTextContent('Simulation job cancelled');
    expect(card).not.toHaveTextContent('Loading 3D');
    expect(screen.queryByTestId('simulation-cancel-job')).toBeNull();
    Object.assign(current, { status: 'failed', error: { code: 'DEVICE_ERROR', details: { returncode: -9 } } });
    await waitFor(() => expect(card).toHaveTextContent('DEVICE_ERROR · rc -9'), { timeout: 2500 });
    expect(card).toHaveTextContent('Simulation job failed');
  });
});


it.each([false, true])('opens the STEP revision from a collapsed result tab (independent %s)', async (independent) => {
  localStorage.setItem('mpm-studio.workspace.v2.current', JSON.stringify({ open: false, tab: 'result' }));
  harness.readState.mockResolvedValue({ revision: 'empty' });
  const doc = { id: 'part', name: '块体', revision: 3, model_type: 'feature_model', parameters: { features: [] } };
  const request = vi.fn(async (_dir: string, _id: string, call: { action: string; revision?: number }) =>
    call.action === 'workspace_state'
      ? { ok: true, result: { documents: [doc, { ...doc, id: 'other', name: 'Other' }] } }
      : { ok: true, result: {
          document: { ...doc, revision: call.revision }, measurements: { volume_mm3: 10 },
          mesh: { vertices: [], triangles: [], face_ids: [] },
        } }
  );
  window.electron.precisionCad = {
    available: async () => true, independent: async () => independent, request,
  } as unknown as typeof window.electron.precisionCad;
  const items = extractTurnDeliverables([{
    id: 'step-export', type: 'toolResponse',
    toolResult: { status: 'success', value: { structuredContent: {
      ...(independent ? {} : { document: { id: 'part', revision: 2 } }),
      export_path: independent ? 'models/.revisions/块体-r2.STEP' : 'models/output.stp',
    } } },
  }]);
  render(<>{content()}<TurnDeliverables items={items} sessionId="current" /></>);
  await waitFor(() => expect(harness.selectProject).toHaveBeenCalled());
  expect(screen.queryByTestId('precision-view')).toBeNull();
  fireEvent.click(screen.getByTestId('turn-deliverables-view-model'));
  const canvas = await screen.findByTestId('precision-view');
  await waitFor(() => expect(canvas).toHaveAttribute('data-revision', '2'));
  expect(canvas).toHaveAttribute('data-doc', 'part');
  expect(request).toHaveBeenCalledWith(currentDirectory, 'current', {
    action: 'get_document', document_id: 'part', revision: 2,
  });
  expect(screen.getByRole('complementary')).toHaveAttribute('data-vision-view', 'model');
  if (!independent) expect(screen.getByRole('button', { name: 'Precision CAD' })).toHaveAttribute('aria-pressed', 'true');
  fireEvent.click(screen.getByRole('tab', { name: 'Post-processing' }));
  expect(screen.queryByTestId('precision-view')).toBeNull();
  expect(screen.getByRole('complementary')).toHaveAttribute('data-vision-view', 'result');
  if (!independent) {
    act(() => { window.dispatchEvent(new CustomEvent('particraft:discrete-view', {
      detail: { sessionId: 'current', identity: 'task-B', layer: 'grid' },
    })); });
    expect(screen.getByRole('button', { name: 'Precision CAD' })).toHaveAttribute('aria-pressed', 'false');
    expect(screen.queryByTestId('precision-view')).toBeNull();
  }
});

it('wakes legacy CAD only for a fresh command in this session and respects a later manual switch', async () => {
  window.sessionStorage.clear();
  localStorage.setItem('mpm-studio.workspace.v2.current', JSON.stringify({ open: false }));
  harness.readState.mockResolvedValue({ revision: 'empty' });
  const doc = { id: 'block', revision: 2, model_type: 'feature_model', parameters: { features: [] } };
  const command = { nonce: 'old', render_mode: 'wireframe', document_id: doc.id, revision: 2, created_at_ms: Date.now() - 60000 };
  const request = vi.fn(async (_dir: string, _id: string, call: { action: string }) =>
    call.action === 'workspace_state'
      ? { ok: true, result: { documents: [doc], view_request: command } }
      : { ok: true, result: {
          document: doc, measurements: { volume_mm3: 10 },
          mesh: { vertices: [], triangles: [], face_ids: [] },
        } }
  );
  window.electron.precisionCad = {
    available: async () => true, independent: async () => false, request,
  } as unknown as typeof window.electron.precisionCad;
  render(content());
  await waitFor(() => expect(harness.selectProject).toHaveBeenCalled());
  const completed = async (sessionId: string) => act(async () => {
    window.dispatchEvent(new CustomEvent(AppEvents.SESSION_TOOL_COMPLETED, { detail: { sessionId } }));
  });
  await completed('current');
  expect(screen.queryByTestId('precision-view')).toBeNull();
  command.nonce = 'new';
  command.created_at_ms = Date.now();
  await completed('other');
  expect(screen.queryByTestId('precision-view')).toBeNull();
  await completed('current');
  await waitFor(() => expect(screen.getByTestId('precision-view')).toHaveAttribute('data-wire', 'true'));
  fireEvent.click(screen.getByRole('button', { name: 'Precision CAD' }));
  await completed('current');
  expect(screen.queryByTestId('precision-view')).toBeNull();
});

it('keeps a collapsed workspace closed for foreign, missing and unreadable validation links', async () => {
  localStorage.setItem('mpm-studio.workspace.v2.current', JSON.stringify({ open: false }));
  harness.readState.mockResolvedValue({ revision: 'empty' });
  const request = vi.fn(async (_dir: string, _session: string, call: { action: string }) =>
    call.action === 'workspace_state'
      ? { ok: true, result: { documents: [], datasets: [{
          kind: 'discretization', validation_id: 'B', document_id: '__solver_input__',
          revision: 1, manifest_path: 'B/manifest.json',
        }] } }
      : { ok: false, error: { message: 'Expired' } }
  );
  window.electron.precisionCad = {
    available: async () => true,
    independent: async () => true,
    request,
  } as unknown as typeof window.electron.precisionCad;
  render(content());
  await waitFor(() => expect(harness.selectProject).toHaveBeenCalled());
  const click = async (sessionId: string, identity: string) => {
    await act(async () => {
      window.dispatchEvent(new CustomEvent('particraft:discrete-view', {
        detail: { sessionId, identity, layer: 'particles' },
      }));
    });
  };
  request.mockClear();
  await click('other', 'validation-B');
  expect(request).not.toHaveBeenCalled();
  await click('current', 'validation-A');
  expect(request).toHaveBeenCalledTimes(1);
  expect(request).toHaveBeenCalledWith(currentDirectory, 'current', { action: 'workspace_state' });
  await click('current', 'validation-B');
  expect(harness.toast).toHaveBeenCalledTimes(2);
  expect(parseFloat(screen.getByRole('complementary').style.width)).toBe(0);
});

it('keeps the requested result unavailable when a superseded read finishes late', async () => {
  const pending = deferred<unknown>();
  const releaseFrames = vi.fn();
  const readResults = vi.fn(async (_dir, _session, _job, _viewer, rev) => rev === 'old' ? pending.promise : null);
  harness.resultView = { jobId: 'job-aa', revision: 1, manifestRevision: 'old' };
  window.electron.precisionCad = {
    available: async () => true, independent: async () => true, readResults, releaseFrames,
  } as unknown as typeof window.electron.precisionCad;
  const view = render(content());
  await waitFor(() => expect(readResults).toHaveBeenCalledWith(
    currentDirectory, 'current', 'job-aa', expect.any(String), 'old'
  ));
  const viewer = readResults.mock.calls.at(-1)![3];
  harness.resultView = { jobId: 'job-aa', revision: 2, manifestRevision: 'unavailable' };
  view.rerender(content());
  expect(await screen.findByText('Requested result index unavailable.')).toBeVisible();
  expect(releaseFrames).toHaveBeenCalledWith(viewer);
  await act(async () => pending.resolve({ job_id: 'job-aa', manifest_revision: 'old', frames: [] }));
  expect(screen.getByText('Requested result index unavailable.')).toBeVisible();
  expect(screen.queryByTestId('simulation-result-job-status')).toBeNull();
});

it('does not display an unrelated workspace job when an unpinned job link fails', async () => {
  window.electron.precisionCad = {
    available: async () => true, independent: async () => true, readResults: async () => null,
  } as unknown as typeof window.electron.precisionCad;
  render(
    <MemoryRouter initialEntries={['/pair?resumeSessionId=current&resultJob=job-aa']}>
      <SimulationWorkspace />
    </MemoryRouter>
  );
  expect(await screen.findByText('Requested result index unavailable.')).toBeVisible();
  expect(screen.queryByTestId('simulation-result-job-status')).toBeNull();
});

it('recognizes .obj, .stp, and .igs modeling scripts and keeps the 3D pane open without width CSS transitions in high-DPI half-screen windows', async () => {
  expect(PYTHON_MODELING_SOURCE_RE.test('mesh = trimesh.load("probe.obj")')).toBe(true);
  expect(PYTHON_MODELING_SOURCE_RE.test('import_part("housing.stp")')).toBe(true);
  expect(PYTHON_MODELING_SOURCE_RE.test('read_surface("blade.igs")')).toBe(true);

  const prevInnerWidth = window.innerWidth;
  let resizeCallback: (() => void) | null = null;
  vi.stubGlobal(
    'ResizeObserver',
    class {
      constructor(cb: () => void) {
        resizeCallback = cb;
      }
      observe() {}
      unobserve() {}
      disconnect() {}
    }
  );

  try {
    localStorage.setItem('mpm-studio.workspace.v2.current', JSON.stringify({ open: true, tab: 'model' }));
    harness.nativeState = {
      ...registryState(),
      document: { documents: [{ path: 'models/part.step' }] } as never,
    };
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: 680 });

    render(content());
    const aside = await screen.findByRole('complementary');
    expect(aside.className).not.toContain('transition-[width]');
    expect(aside.className).not.toContain('duration-300');

    Object.defineProperty(aside.parentElement!, 'clientWidth', {
      configurable: true,
      value: 620,
    });
    act(() => {
      resizeCallback?.();
    });

    // Must remain expanded (width > 0) rather than force-closing when window.innerWidth < 900
    expect(parseFloat(aside.style.width)).toBeGreaterThan(0);
  } finally {
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: prevInnerWidth });
    vi.unstubAllGlobals();
  }
});
