import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { SimulationWorkspace } from '../Simulation/SimulationWorkspace';
import { IntlTestWrapper } from '../../i18n/test-utils';
import type { NativeGeometryState } from '../../geometry/types';
import type { WorkflowState } from '../../workflow/types';

vi.mock('../../contexts/ThemeContext', () => ({ useTheme: () => ({ resolvedThemeId: 'light' }) }));

vi.mock('../../acp/sessions', () => ({
  acpGetSessionListItem: async () => ({ workingDir: '/project/current' }),
}));
vi.mock('../../projects/ProjectContext', () => ({
  useProject: () => ({ selectProject: vi.fn() }),
}));
let workflowState: Partial<WorkflowState> | null = null;
vi.mock('../../workflow/useWorkflow', () => ({ useWorkflow: () => ({ state: workflowState }) }));
vi.mock('../Layout/NavigationContext', () => ({
  useNavigationContext: () => ({
    isNavExpanded: false,
    setIsNavExpanded: vi.fn(),
  }),
}));
vi.mock('../Simulation/ParticlePreview', () => ({
  ParticlePreview: () => <div>Legacy preview</div>,
}));
vi.mock('./PrecisionCadViewport', () => ({
  PrecisionCadViewport: () => <div data-testid="precision-cad-canvas" />,
}));
const original = {
  geometry: window.electron.geometry,
  precisionCad: window.electron.precisionCad,
  projects: window.electron.projects,
  workflow: window.electron.workflow,
  compute: window.electron.compute,
};
const state: NativeGeometryState = {
  ok: true,
  summary: 'Ready',
  engine: {
    provider: 'native',
    status: 'ready',
    pid: 10,
    native_window: '123',
    runtime_id: 'runtime-1',
    active_directory: '/project/current',
    result_viewer: true,
  },
  workspace: {
    mode: 'pre',
    available: true,
    revision: 1,
    directory: '/project/current',
    runtime_id: 'runtime-1',
    pid: 10,
    job_id: 'job-real',
  },
  task: {
    task_id: 'native-1',
    title: '复杂支架',
    status: 'completed',
    source_path: 'scripts/bracket.py',
    checkpoints: [{ revision: 3, label: '完成加强筋与圆角', time: 1 }],
  },
  document: { provider: 'native', revision: 3, label: '复杂支架', documents: [] },
  references: [],
};
let host: ReturnType<typeof vi.fn>;
let published: NativeGeometryState;
let command: ReturnType<typeof vi.fn>;
beforeEach(() => {
  workflowState = null;
  localStorage.clear();
  host = vi.fn().mockResolvedValue({ ok: true });
  command = vi.fn().mockResolvedValue({ ok: true });
  published = globalThis.structuredClone(state);
  Object.assign(window.electron, {
    geometry: { state: vi.fn().mockImplementation(async () => published), host, command },
    projects: {
      resolve: vi.fn().mockResolvedValue({
        sessionId: 'current',
        path: '/project/current',
        project: { name: 'Project' },
      }),
      readState: vi.fn().mockRejectedValue(new Error('Legacy solver unavailable')),
    },
    workflow: { read: vi.fn().mockResolvedValue({ solver: { adapter: 'mpm' } }) },
  });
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
    const top = this.hasAttribute('data-native-geometry-slot') ? 150 : 100;
    return {
      x: 700,
      y: top,
      left: 700,
      top,
      width: 400,
      height: 420,
      right: 1100,
      bottom: top + 420,
      toJSON: () => ({}),
    };
  });
  Object.defineProperty(window, 'innerWidth', { configurable: true, value: 1200 });
  Object.defineProperty(window, 'innerHeight', { configurable: true, value: 900 });
});

function content() {
  return (
    <IntlTestWrapper>
      <MemoryRouter initialEntries={['/pair?resumeSessionId=current']}>
        <SimulationWorkspace />
      </MemoryRouter>
    </IntlTestWrapper>
  );
}

it.each([true, false])(
  'uses the independent CAD distribution without touching the desktop host when CAD availability is %s',
  async (available) => {
    localStorage.setItem('mpm-studio.workspace.v2.current', JSON.stringify({ tab: 'model', open: true }));
    const request = vi.fn().mockResolvedValue({ ok: true, result: { documents: [], selection: null } });
    Object.assign(window.electron, {
      precisionCad: {
        independent: vi.fn().mockResolvedValue(true),
        available: vi.fn().mockResolvedValue(available),
        importFile: vi.fn(),
        request,
      },
    });
    render(content());
    if (available) {
      expect(await screen.findByTestId('precision-cad-canvas')).toBeVisible();
      expect(screen.queryByRole('button', { name: 'Create plate' })).toBeNull();
      expect(screen.queryByRole('button', { name: 'Precision CAD' })).toBeNull();
      expect(screen.queryByRole('combobox', { name: /dataset/i })).toBeNull();
      await waitFor(() => {
        expect(request).toHaveBeenCalledWith('/project/current', 'current', { action: 'workspace_state' });
      });
    } else {
      expect(await screen.findByText(/modeling runtime is unavailable/)).toBeVisible();
      expect(screen.queryByTestId('precision-cad-canvas')).toBeNull();
      expect(request).not.toHaveBeenCalled();
    }
    expect(window.electron.geometry.state).not.toHaveBeenCalled();
    expect(host).not.toHaveBeenCalled();
    expect(command).not.toHaveBeenCalled();
  }
);

it('keeps compatible result controls in one workspace with working field, direction, seeking and export options', async () => {
  localStorage.setItem(
    'mpm-studio.workspace.v2.current',
    JSON.stringify({
      jobId: 'layout-job',
      tab: 'result',
      open: true,
      selectedField: 'displacement_magnitude',
    })
  );
  published = { ...published, engine: null, task: null, document: null, workspace: undefined };
  vi.mocked(window.electron.workflow.read).mockResolvedValue({
    version: 1,
    revision: 1,
    mode: 'automatic',
    geometryId: null,
    validationId: null,
    particleSetId: null,
    approvals: {},
    pending: null,
    history: [],
    references: [],
    activeReferences: [],
    display: null,
    displayedRevision: null,
    editing: false,
    toolLease: null,
    solver: {
      id: 'external',
      adapter: 'abaqus',
      label: '外部求解器',
      version: '2024',
      status: 'ready',
    },
  });
  const request = vi.fn(async (_directory: string, path: string) => {
    if (path.endsWith('/results'))
      return {
        fields: [
          ...['magnitude', 'x', 'y', 'z'].map((component) => ({
            key: `displacement_${component}`,
            unit: 'm',
          })),
          { key: 'pressure', unit: 'Pa' },
        ],
        frames: [
          { frame_id: 'frame-0', time: 0 },
          { frame_id: 'frame-1', time: 0.001 },
        ],
      };
    if (path.includes('/frames/')) {
      const index = Number(path.split('/').pop());
      return { frame_index: index, time: index * 0.001, points: [] };
    }
    return { job_id: 'layout-job', status: 'completed', progress: 1 };
  });
  Object.assign(window.electron, {
    compute: {
      state: vi.fn().mockResolvedValue({ job_id: 'layout-job', revision: 'source' }),
      request,
    },
  });
  render(content());
  const footer = await screen.findByTestId('result-footer');
  const fields = screen.getByTestId('result-field-controls');
  const workspace = screen.getByRole('complementary');
  expect(screen.getAllByRole('complementary')).toHaveLength(1);
  expect(screen.getAllByTestId('result-footer')).toHaveLength(1);
  expect(workspace).toContainElement(footer);
  expect(footer).toContainElement(fields);
  const field = screen.getByLabelText('Result field');
  const direction = screen.getByLabelText('Component');
  expect(fields).toContainElement(field);
  expect(fields).toContainElement(direction);
  expect(direction).not.toBeDisabled();
  expect(direction).toHaveAttribute('data-value', 'magnitude');
  expect(direction).toHaveTextContent('Magnitude');
  const playback = screen.getByTestId('result-playback');
  const exportButton = screen.getByRole('button', { name: 'Export video' });
  const slider = screen.getByRole('slider', { name: 'Result time frame' });
  expect(footer).toContainElement(playback);
  expect(playback).toContainElement(exportButton);
  expect(playback).toContainElement(slider);
  expect(fields).not.toContainElement(playback);
  expect(slider).not.toBeDisabled();
  fireEvent.keyDown(direction, { key: 'ArrowDown' });
  fireEvent.click(screen.getByRole('option', { name: 'X' }));
  expect(direction).toHaveAttribute('data-value', 'x');
  expect(workspace).toHaveAttribute('data-field', 'displacement_x');
  fireEvent.keyDown(field, { key: 'ArrowDown' });
  fireEvent.click(screen.getByRole('option', { name: /Pressure/ }));
  expect(direction).toBeDisabled();
  expect(screen.getByLabelText('Result field')).toHaveAttribute('data-value', 'pressure');
  expect(workspace).toHaveAttribute('data-field', 'pressure');
  fireEvent.change(slider, { target: { value: '1' } });
  await waitFor(() => expect(workspace).toHaveAttribute('data-frame', '1'));
  expect(request).toHaveBeenCalledWith(
    '/project/current',
    '/jobs/layout-job/frames/1',
    expect.objectContaining({
      field: 'pressure',
      phase_fields: {
        solid: 'pressure',
        water: 'pressure',
        rigid: 'position',
      },
      signal: expect.any(AbortSignal),
    })
  );
  fireEvent.click(exportButton);
  const dialog = screen.getByRole('dialog', { name: 'Export result video' });
  expect(within(dialog).getAllByRole('radio')).toHaveLength(7);
  fireEvent.click(within(dialog).getAllByRole('button', { name: 'Cancel' })[0]);
  expect(screen.queryByRole('dialog', { name: 'Export result video' })).not.toBeInTheDocument();
  expect(screen.getByRole('complementary')).toBe(workspace);
});

it('changes modes only after the native receipt and keeps the same attached viewport', async () => {
  render(content());
  const slot = await screen.findByLabelText('Native model, results and engineering tree');
  expect(screen.getAllByLabelText('Native model, results and engineering tree')).toHaveLength(1);
  expect(screen.getAllByRole('complementary')).toHaveLength(1);
  expect(screen.queryByTestId('result-footer')).not.toBeInTheDocument();
  const pre = screen.getByRole('tab', { name: 'Pre-processing' });
  const post = screen.getByRole('tab', { name: 'Post-processing' });
  await waitFor(() =>
    expect(screen.getByRole('complementary')).toHaveAttribute('data-vision-ready', 'true')
  );
  host.mockClear();
  fireEvent.click(post);
  expect(command).toHaveBeenCalledWith('/project/current', {
    action: 'workspace_mode',
    mode: 'post',
    request_id: expect.any(String),
  });
  expect(pre).toHaveAttribute('aria-selected', 'true');
  expect(screen.getByLabelText('Native model, results and engineering tree')).toBe(slot);
  expect(screen.getAllByLabelText('Native model, results and engineering tree')).toHaveLength(1);
  expect(screen.queryByTestId('result-footer')).not.toBeInTheDocument();
  expect(screen.queryByText('Legacy preview')).not.toBeInTheDocument();
  published = { ...published, workspace: { ...published.workspace!, mode: 'post', revision: 2 } };
  await waitFor(() => expect(post).toHaveAttribute('aria-selected', 'true'));
  expect(screen.getByLabelText('Native model, results and engineering tree')).toBe(slot);
  expect(host).not.toHaveBeenCalledWith('/project/current', null);
  expect(screen.getByRole('complementary')).toHaveAttribute('data-vision-view', 'result');
  expect(screen.getByRole('complementary')).toHaveAttribute('data-job-id', 'job-real');
  fireEvent.click(pre);
  expect(post).toHaveAttribute('aria-selected', 'true');
  published = { ...published, workspace: { ...published.workspace!, mode: 'pre', revision: 3 } };
  await waitFor(() => expect(pre).toHaveAttribute('aria-selected', 'true'));
  expect(host).not.toHaveBeenCalledWith('/project/current', null);
});

it('keeps native MPM results away from legacy restoration, status and frame endpoints', async () => {
  localStorage.setItem(
    'mpm-studio.workspace.v2.current',
    JSON.stringify({ jobId: 'job-real', geometryId: 'retired-model', tab: 'result', open: true })
  );
  published.workspace = { ...published.workspace!, mode: 'post' };
  published.integration_job_ids = ['job-real'];
  const fetch = vi.fn();
  vi.stubGlobal('fetch', fetch);
  const readState = vi.mocked(window.electron.projects.readState);
  readState.mockResolvedValue({ geometry_id: 'retired-model', job_id: 'job-real' });
  render(content());
  await waitFor(() =>
    expect(screen.getByRole('complementary')).toHaveAttribute('data-job-id', 'job-real')
  );
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 1250));
  });
  expect(readState).not.toHaveBeenCalled();
  expect(fetch).not.toHaveBeenCalled();
  expect(screen.getByRole('tab', { name: 'Post-processing' })).toHaveAttribute(
    'aria-selected',
    'true'
  );
});

it('stops identical restore requests after a legacy model has permanently retired', async () => {
  published = {
    ...published,
    workspace: undefined,
    engine: { ...published.engine!, result_viewer: false },
  };
  const readState = vi.mocked(window.electron.projects.readState);
  readState.mockResolvedValue({ geometry_id: 'retired-model', revision: 'old' });
  const fetch = vi.fn().mockResolvedValue({
    ok: false,
    status: 410,
    json: async () => ({ error: { message: 'The legacy model has retired' } }),
  });
  vi.stubGlobal('fetch', fetch);
  render(content());
  await waitFor(() => expect(fetch).toHaveBeenCalledOnce());
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 1250));
  });
  expect(fetch).toHaveBeenCalledOnce();
  expect(readState).toHaveBeenCalledOnce();
  expect(fetch.mock.calls[0][0]).toContain('/v1/geometries/retired-model');
});

it('follows tree/Agent result changes and does not reset mode when a geometry task publishes', async () => {
  const rendered = render(content());
  const slot = await screen.findByLabelText('Native model, results and engineering tree');
  published = {
    ...published,
    workspace: { ...published.workspace!, mode: 'post', revision: 2 },
    task: { ...published.task!, task_id: 'new-native-task' },
  };
  workflowState = { nativeResultView: { jobId: 'job-real', revision: 20 } };
  rendered.rerender(content());
  await waitFor(() =>
    expect(screen.getByRole('tab', { name: 'Post-processing' })).toHaveAttribute(
      'aria-selected',
      'true'
    )
  );
  expect(screen.getByLabelText('Native model, results and engineering tree')).toBe(slot);
  expect(command).not.toHaveBeenCalled();
  workflowState = { revision: 50, nativeResultView: { jobId: 'job-real', revision: 20 } };
  rendered.rerender(content());
  expect(screen.getByRole('tab', { name: 'Post-processing' })).toHaveAttribute(
    'aria-selected',
    'true'
  );
});

it('lets the user return to pre-processing while a result view is still preparing', async () => {
  render(content());
  const slot = await screen.findByLabelText('Native model, results and engineering tree');
  fireEvent.click(screen.getByRole('tab', { name: 'Post-processing' }));
  const pre = screen.getByRole('tab', { name: 'Pre-processing' });
  expect(pre).not.toBeDisabled();
  fireEvent.click(pre);
  expect(command).toHaveBeenLastCalledWith('/project/current', {
    action: 'workspace_mode',
    mode: 'pre',
    request_id: expect.any(String),
  });
  expect(pre).toHaveAttribute('aria-selected', 'true');
  expect(screen.getByLabelText('Native model, results and engineering tree')).toBe(slot);
});

it('retains the last visible mode when a switch fails', async () => {
  command.mockResolvedValue({ ok: false });
  render(content());
  const slot = await screen.findByLabelText('Native model, results and engineering tree');
  fireEvent.click(screen.getByRole('tab', { name: 'Post-processing' }));
  await screen.findByText('The view could not be changed. Review the diagnosis in chat.');
  expect(screen.getByRole('tab', { name: 'Pre-processing' })).toHaveAttribute(
    'aria-selected',
    'true'
  );
  expect(screen.getByLabelText('Native model, results and engineering tree')).toBe(slot);
});

afterEach(() => {
  Object.assign(window.electron, original);
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

it('shows native modeling without a legacy geometry ID and detaches on results or collapse', async () => {
  published = {
    ...published,
    workspace: undefined,
    engine: { ...published.engine!, result_viewer: false },
  };
  render(
    <IntlTestWrapper>
      <MemoryRouter initialEntries={['/pair?resumeSessionId=current']}>
        <SimulationWorkspace />
      </MemoryRouter>
    </IntlTestWrapper>
  );
  expect(
    await screen.findByLabelText('Native model, results and engineering tree')
  ).toBeInTheDocument();
  expect(screen.queryByText(/The model could not be loaded/)).not.toBeInTheDocument();
  expect(screen.queryByText('Legacy preview')).not.toBeInTheDocument();
  const workspace = screen.getByRole('complementary');
  await act(async () => {
    await Promise.resolve();
  });
  expect(workspace).toHaveAttribute('data-native-geometry', 'native');
  expect(workspace).toHaveAttribute('data-native-geometry-revision', '3');
  expect(workspace).toHaveAttribute('data-vision-ready', 'true');
  fireEvent.click(screen.getByRole('tab', { name: 'Post-processing' }));
  expect(screen.getByText('Simulation results will appear here.')).toBeInTheDocument();
  await act(async () => {
    await Promise.resolve();
  });
  expect(host).toHaveBeenLastCalledWith('/project/current', null);
  fireEvent.click(screen.getByRole('tab', { name: 'Pre-processing' }));
  expect(screen.getByLabelText('Native model, results and engineering tree')).toBeInTheDocument();
  await act(async () => {
    await Promise.resolve();
  });
  expect(host).toHaveBeenLastCalledWith(
    '/project/current',
    expect.any(Object),
    expect.objectContaining({ theme: 'light' })
  );
  fireEvent.click(screen.getByRole('button', { name: 'Collapse simulation workspace' }));
  await act(async () => {
    await Promise.resolve();
  });
  expect(host).toHaveBeenLastCalledWith('/project/current', null);
  expect(workspace).toHaveAttribute('data-vision-ready', 'false');
});
