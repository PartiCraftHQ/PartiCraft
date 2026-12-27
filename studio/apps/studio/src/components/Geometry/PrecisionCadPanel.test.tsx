import { sampling } from './sampling.fixture';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, it, expect, vi } from 'vitest';
import type { ReactNode } from 'react';
import { AppEvents } from '../../constants/events';
import type { CadDiscretizationPreview, CadDisplay, CadLiveStatus, CadReply, CadRequest, CadViewRequest } from '../../geometry/precisionCad';
import { IntlTestWrapper } from '../../i18n/test-utils';
import type { CadEntityInspection } from './cadEntityStats';
import * as toasts from '../../toasts';
import { PrecisionCadPanel } from './PrecisionCadPanel';
import { resolvePreview } from './discretePreview';
import type {
  PrecisionCadFaceSelection,
  PrecisionCadLayerControls,
} from './PrecisionCadViewport';

async function expectPreviewB() {
  const canvas = screen.getByTestId('cad-canvas');
  await waitFor(() => expect(canvas).toHaveAttribute('data-unsampled', '2'));
  expect(canvas).toHaveAttribute('data-preview-warnings', '1');
  expect(screen.getByTestId('cad-viewport-mock')).not.toHaveTextContent(
    /Preview counts may change|No strict interior samples|B only/
  );
}

vi.mock('./PrecisionCadViewport', () => ({
  PrecisionCadViewport: ({
    fitSignal,
    documentId,
    revision,
    selectedFaceId,
    showBody,
    showDomain,
    showGrid,
    showParticles,
    showSolidParticles,
    showFluidParticles,
    discretization,
    topLeftOverlay,
    layerControls,
    onFaceSelected,
    onCiteEntity,
  }: {
    fitSignal?: number;
    documentId: string | null;
    revision: number | null;
    selectedFaceId: string | null;
    showBody?: boolean;
    showDomain?: boolean;
    showGrid?: boolean;
    showParticles?: boolean;
    showSolidParticles?: boolean;
    showFluidParticles?: boolean;
    discretization?: CadDiscretizationPreview;
    topLeftOverlay?: ReactNode;
    layerControls?: PrecisionCadLayerControls;
    onFaceSelected: (selection: PrecisionCadFaceSelection | null) => void;
    onCiteEntity?: (entity: CadEntityInspection) => void;
  }) => (
    <div data-testid="cad-viewport-mock">
      {topLeftOverlay}
      <canvas
        data-testid="cad-canvas"
        data-fit={fitSignal}
        data-revision={revision ?? ''}
        data-selected-face={selectedFaceId ?? ''}
        data-show-body={showBody === undefined ? '' : String(showBody)}
        data-domain={showDomain === undefined ? '' : String(showDomain)}
        data-grid={showGrid === undefined ? '' : String(showGrid)}
        data-particles={showParticles === undefined ? '' : String(showParticles)}
        data-solid-particles={showSolidParticles === undefined ? '' : String(showSolidParticles)}
        data-fluid-particles={showFluidParticles === undefined ? '' : String(showFluidParticles)}
        data-preview-x={discretization?.particles_mm?.[0]?.[0]}
        data-unsampled={discretization?.cad_diagnostics?.unsampled_solid_count}
        data-preview-warnings={discretization?.warnings?.length}
        data-metadata-only={discretization?.metadata_only}
      />
      {documentId && revision != null && (
        <button
          type="button"
          data-testid="mock-pick-top"
          onClick={() => onFaceSelected({ documentId, revision, faceId: 'top' })}
        >
          Pick top
        </button>
      )}
      {onCiteEntity && (
        <button
          type="button"
          data-testid="mock-cite-top"
          onClick={() =>
            onCiteEntity({
              faceId: 'top',
              faceLabel: 'Top',
              faceAreaMm2: 1200,
              faceTriangleCount: 2,
              faceNormal: [0, 0, 1],
              bodyKey: 'instance:hull',
              bodyId: 'hull',
              bodyLabel: 'Main Hull',
              modelingKind: 'loft',
              material: 'steel',
              phase: 'solid',
              bodyDimensionsMm: [40, 30, 10],
              bodySurfaceAreaMm2: 3800,
              bodyVolumeMm3: 11700,
              bodyFaceCount: 6,
              bodyTriangleCount: 12,
            })
          }
        >
          Cite top
        </button>
      )}
      {layerControls && (
        <div data-testid="mock-layer-controls">
          <button
            type="button"
            data-testid="mock-toggle-grid"
            onClick={layerControls.onToggleGrid}
          >
            Toggle grid
          </button>
          <button
            type="button"
            data-testid="mock-toggle-solid"
            onClick={layerControls.onToggleSolidParticles}
          >
            Toggle solid
          </button>
          <button
            type="button"
            data-testid="mock-toggle-fluid"
            onClick={layerControls.onToggleFluidParticles}
          >
            Toggle fluid
          </button>
          <button
            type="button"
            data-testid="mock-particles-only"
            onClick={layerControls.onParticlesOnly}
          >
            Particles only
          </button>
        </div>
      )}
    </div>
  ),
}));

const originalElectron = window.electron;

afterEach(() => {
  cleanup();
  window.electron = originalElectron;
  vi.useRealTimers();
});

function plate(revision: number): CadDisplay {
  return {
    document: {
      id: 'document-1',
      unit: 'mm',
      model_type: 'rectangular_through_hole_plate',
      revision,
      parameters: { width_mm: 40, depth_mm: 30, thickness_mm: 9 + revision, hole_radius_mm: 3 },
    },
    measurements: { volume_mm3: 1170 * (9 + revision) },
    mesh: {
      vertices: [
        [0, 0, 0],
        [1, 0, 0],
        [0, 1, 0],
      ],
      triangles: [[0, 1, 2]],
      face_ids: ['top'],
    },
  };
}

function view(
  request: (directory: string, sessionId: string, call: CadRequest) => Promise<CadReply>,
  revealFile = vi.fn(async () => undefined)
) {
  window.electron = {
    precisionCad: { request },
    projects: { revealFile },
  } as unknown as typeof originalElectron;
  return render(<PrecisionCadPanel directory="/project" sessionId="current" />, {
    wrapper: IntlTestWrapper,
  });
}

function completed(sessionId: string) {
  window.dispatchEvent(
    new CustomEvent(AppEvents.SESSION_TOOL_COMPLETED, { detail: { sessionId } })
  );
}

it('refreshes on the matching session tool completion and omits bottom footer chrome', async () => {
  vi.useFakeTimers();
  let head = plate(1);
  let release: (reply: CadReply) => void = () => {
    throw new Error('No model request to release');
  };
  const request = vi.fn(
    async (_directory: string, _sessionId: string, { action }: CadRequest): Promise<CadReply> => {
      if (action === 'workspace_state') {
        return {
          ok: true,
          result: {
            documents: [head.document],
            selection: {
              document_id: head.document.id,
              expected_revision: 1,
              face_id: 'top',
            },
          },
        };
      }
      if (action === 'get_document' && head.document.revision === 2) {
        return new Promise((resolve) => {
          release = resolve;
        });
      }
      return { ok: true, result: head };
    }
  );
  await act(async () => {
    view(request);
  });
  const canvas = screen.getByTestId('cad-canvas');
  expect(screen.getByRole('combobox', { name: 'Model tree' })).toBeTruthy();
  expect(screen.queryByRole('combobox', { name: 'Face' })).toBeNull();
  expect(screen.queryByText('Grid, particles and mesh')).toBeNull();
  expect(canvas.getAttribute('data-revision')).toBe('1');
  expect(canvas.getAttribute('data-selected-face')).toBe('top');
  head = plate(2);

  await act(async () => {
    completed('other');
    await vi.advanceTimersByTimeAsync(100);
  });
  expect(request).toHaveBeenCalledTimes(2);
  await act(async () => {
    completed('current');
    await vi.advanceTimersByTimeAsync(100);
  });
  expect(request).toHaveBeenCalledTimes(4);
  expect(canvas.getAttribute('data-revision')).toBe('1');
  await act(async () => {
    release({ ok: true, result: head });
  });
  expect(canvas.getAttribute('data-revision')).toBe('2');
  expect(canvas.getAttribute('data-selected-face')).toBe('');
});

it('selects face from viewport and dispatches chat reference citation on cite', async () => {
  const display: CadDisplay = {
    ...plate(1),
    document: {
      id: 'document-1',
      unit: 'mm',
      revision: 1,
      model_type: 'feature_model',
      parameters: { features: [{ id: 'offset', kind: 'offset_face' }] },
    },
  };
  const request = vi.fn(
    async (_directory: string, _sessionId: string, call: CadRequest): Promise<CadReply> => {
      if (call.action === 'workspace_state')
        return { ok: true, result: { documents: [display.document], selection: null } };
      if (call.action === 'select_face') {
        const { document_id, expected_revision, face_id } = call;
        return {
          ok: true,
          result: { selection: face_id ? { document_id, expected_revision, face_id } : null },
        };
      }
      return { ok: true, result: display };
    }
  );
  const citedEvents: CustomEvent[] = [];
  const listener = (e: Event) => citedEvents.push(e as CustomEvent);
  window.addEventListener('particraft:native-geometry-reference', listener);

  try {
    view(request);
    fireEvent.click(await screen.findByTestId('mock-pick-top'));
    await waitFor(() =>
      expect(screen.getByTestId('cad-canvas').getAttribute('data-selected-face')).toBe('top')
    );
    expect(request.mock.calls.map(([, , call]) => call)).toEqual([
      { action: 'workspace_state' },
      { action: 'get_document', document_id: 'document-1', revision: 1 },
      { action: 'select_face', document_id: 'document-1', expected_revision: 1, face_id: 'top' },
    ]);

    fireEvent.click(screen.getByTestId('mock-cite-top'));
    expect(citedEvents).toHaveLength(1);
    expect(citedEvents[0].detail.directory).toBe('/project');
    expect(citedEvents[0].detail.sessionId).toBe('current');
    expect(citedEvents[0].detail.references[0].label).toBe('Main Hull · Top');
    expect(citedEvents[0].detail.references[0].subelements).toEqual(['top']);
  } finally {
    window.removeEventListener('particraft:native-geometry-reference', listener);
  }
});

it('auto-loads discretization preview for displayed revision and exposes layer toggles via viewport controls', async () => {
  const display = plate(2);
  const manifest = 'models/discretization-current/manifest.json';
  const mesh = 'models/mesh-current.msh';
  const request = vi.fn(
    async (_directory: string, _sessionId: string, call: CadRequest): Promise<CadReply> => {
      if (call.action === 'workspace_state') {
        return {
          ok: true,
          result: {
            documents: [display.document],
            selection: null,
            datasets: [
              {
                kind: 'discretization',
                document_id: 'document-1',
                revision: 1,
                manifest_path: 'models/discretization-old/manifest.json',
                cell_count: 1,
                particle_count: 0,
              },
              {
                kind: 'discretization',
                document_id: 'document-1',
                revision: 2,
                manifest_path: manifest,
                cell_count: 8,
                particle_count: 1,
              },
              {
                kind: 'mesh',
                document_id: 'document-1',
                revision: 2,
                mesh_path: mesh,
                node_count: 308,
                element_count: 940,
              },
            ],
          },
        };
      }
      if (call.action === 'get_discretization_preview') {
        return {
          ok: true,
          result: {
            preview: {
              unit: 'mm',
              axes_mm: { x: [0, 1], y: [0, 1], z: [0, 1] },
              particles_mm: [[0.5, 0.5, 0.5]],
              total_particles: 1,
              particle_stride: 1,
            },
          },
        };
      }
      return { ok: true, result: display };
    }
  );
  const revealFile = vi.fn(async () => undefined);
  view(request, revealFile);

  const canvas = await screen.findByTestId('cad-canvas');
  await waitFor(() => expect(canvas.getAttribute('data-domain')).toBe('true'));
  expect(canvas.getAttribute('data-grid')).toBe('false');
  expect(canvas.getAttribute('data-particles')).toBe('false');
  expect(canvas.getAttribute('data-solid-particles')).toBe('false');
  expect(canvas.getAttribute('data-fluid-particles')).toBe('false');

  fireEvent.click(screen.getByTestId('mock-toggle-solid'));
  expect(canvas.getAttribute('data-particles')).toBe('true');
  expect(canvas.getAttribute('data-solid-particles')).toBe('true');

  fireEvent.click(screen.getByTestId('mock-toggle-solid'));
  expect(canvas.getAttribute('data-particles')).toBe('false');
  expect(canvas.getAttribute('data-solid-particles')).toBe('false');
  expect(screen.queryByRole('combobox', { name: 'Dataset' })).toBeNull();
  expect(screen.queryByRole('button', { name: 'Reveal dataset' })).toBeNull();
  expect(revealFile).not.toHaveBeenCalled();
});

it('plays intermediate 3D revisions sequentially without rendering a top progress strip', async () => {
  vi.useFakeTimers();
  const currentRev = 3;
  const liveStatus: CadLiveStatus = {
    status: 'running',
    title: 'Building cargo ship',
    steps: [
      { id: 'step-1', label: 'Step 1: Water', status: 'completed', revision: 1 },
      { id: 'step-2', label: 'Step 2: Hull', status: 'completed', revision: 2 },
      { id: 'step-3', label: 'Step 3: Containers', status: 'running', revision: 3 },
    ],
  };
  const request = vi.fn(
    async (_directory: string, _sessionId: string, call: CadRequest): Promise<CadReply> => {
      if (call.action === 'workspace_state') {
        return {
          ok: true,
          result: {
            documents: [plate(currentRev).document],
            selection: null,
            live_status: liveStatus,
          },
        };
      }
      if (call.action === 'get_document') {
        return { ok: true, result: plate(call.revision ?? currentRev) };
      }
      return { ok: true, result: plate(currentRev) };
    }
  );

  await act(async () => {
    window.electron = {
      precisionCad: { request },
      projects: { revealFile: vi.fn(async () => undefined) },
    } as unknown as typeof originalElectron;
    render(<PrecisionCadPanel directory="/project" sessionId="current" modelingActive />, {
      wrapper: IntlTestWrapper,
    });
  });

  // Top progress banner is removed completely
  expect(screen.queryByTestId('cad-live-progress')).toBeNull();
  expect(screen.getByTestId('cad-canvas').getAttribute('data-revision')).toBe('1');

  await act(async () => {
    await vi.advanceTimersByTimeAsync(270);
  });
  expect(screen.getByTestId('cad-canvas').getAttribute('data-revision')).toBe('2');

  await act(async () => {
    await vi.advanceTimersByTimeAsync(270);
  });
  expect(screen.getByTestId('cad-canvas').getAttribute('data-revision')).toBe('3');
});

it('keeps CAD body visible on particlesOnly when zero particles exist and hides body once particles exist', async () => {
  const display = plate(2);
  const gridOnlyManifest = 'preprocessing/grid-only/manifest.json';
  const particleManifest = 'inputs/cad-assets-op1/initial_particles.npz';
  const request = vi.fn(
    async (_directory: string, _sessionId: string, call: CadRequest): Promise<CadReply> => {
      if (call.action === 'workspace_state') {
        return {
          ok: true,
          result: {
            documents: [display.document],
            selection: null,
            datasets: [
              {
                kind: 'discretization',
                document_id: display.document.id,
                revision: 2,
                manifest_path: gridOnlyManifest,
                cell_count: 64,
                particle_count: 0,
              },
              {
                kind: 'discretization',
                document_id: display.document.id,
                revision: 2,
                manifest_path: particleManifest,
                cell_count: 64,
                particle_count: 2,
              },
            ],
          },
        };
      }
      if (call.action === 'get_discretization_preview') {
        const isGridOnly = call.manifest_path === gridOnlyManifest;
        return {
          ok: true,
          result: {
            preview: {
              unit: 'mm',
              axes_mm: { x: [0, 10], y: [0, 10], z: [0, 10] },
              particles_mm: isGridOnly ? [] : [[2, 2, 2], [4, 4, 4]],
              total_particles: isGridOnly ? 0 : 2,
              particle_stride: 1,
            },
          },
        };
      }
      return { ok: true, result: display };
    }
  );

  view(request);
  const canvas = await screen.findByTestId('cad-canvas');
  // Latest dataset (particleManifest) loads automatically with particles hidden by default -> particlesOnly shows particles and hides body
  await waitFor(() => expect(canvas.getAttribute('data-domain')).toBe('true'));
  expect(canvas.getAttribute('data-particles')).toBe('false');
  fireEvent.click(screen.getByTestId('mock-particles-only'));
  expect(canvas.getAttribute('data-particles')).toBe('true');
  expect(canvas.getAttribute('data-show-body')).toBe('false');
});

it('keeps CAD body visible on particlesOnly when only a grid-only dataset (zero particles) exists', async () => {
  const display = plate(2);
  const gridOnlyManifest = 'preprocessing/grid-only/manifest.json';
  const request = vi.fn(
    async (_directory: string, _sessionId: string, call: CadRequest): Promise<CadReply> => {
      if (call.action === 'workspace_state') {
        return {
          ok: true,
          result: {
            documents: [display.document],
            selection: null,
            datasets: [
              {
                kind: 'discretization',
                document_id: display.document.id,
                revision: 2,
                manifest_path: gridOnlyManifest,
                cell_count: 64,
                particle_count: 0,
              },
            ],
          },
        };
      }
      if (call.action === 'get_discretization_preview') {
        return {
          ok: true,
          result: {
            preview: {
              unit: 'mm',
              axes_mm: { x: [0, 10], y: [0, 10], z: [0, 10] },
              particles_mm: [],
              total_particles: 0,
              particle_stride: 1,
            },
          },
        };
      }
      return { ok: true, result: display };
    }
  );

  view(request);
  const canvas = await screen.findByTestId('cad-canvas');
  await waitFor(() => expect(canvas.getAttribute('data-domain')).toBe('true'));
  expect(canvas.getAttribute('data-particles')).toBe('false');
  fireEvent.click(screen.getByTestId('mock-particles-only'));
  expect(canvas.getAttribute('data-show-body')).toBe('true');
});

it('reloads discretization preview after same-path publish so toggling solid particles stays responsive', async () => {
  let head = plate(1);
  const sharedManifest = 'inputs/solver-preview/manifest.json';
  let previewCalls = 0;
  const request = vi.fn(
    async (_directory: string, _sessionId: string, call: CadRequest): Promise<CadReply> => {
      if (call.action === 'workspace_state') {
        return {
          ok: true,
          result: {
            documents: [head.document],
            selection: null,
            datasets: [
              {
                kind: 'discretization',
                document_id: '__solver_input__',
                revision: 1,
                manifest_path: sharedManifest,
                cell_count: 64,
                particle_count: 29832,
                solid_particle_count: 29832,
              },
            ],
          },
        };
      }
      if (call.action === 'get_discretization_preview') {
        previewCalls += 1;
        return {
          ok: true,
          result: {
            preview: {
              unit: 'mm',
              axes_mm: { x: [0, 10], y: [0, 10], z: [0, 10] },
              particles_mm: [[1, 1, 1]],
              total_particles: 29832,
              particle_stride: 10,
              phases: {
                solid: {
                  particles_mm: [[1, 1, 1]],
                  total_particles: 29832,
                  particle_stride: 10,
                },
              },
            },
          },
        };
      }
      return { ok: true, result: head };
    }
  );

  view(request);
  const canvas = await screen.findByTestId('cad-canvas');
  await waitFor(() => expect(canvas.getAttribute('data-domain')).toBe('true'));
  expect(previewCalls).toBe(1);

  // User manually enables solid particles
  fireEvent.click(screen.getByTestId('mock-toggle-solid'));
  expect(canvas.getAttribute('data-solid-particles')).toBe('true');

  // CAD document publishes a new revision while __solver_input__ keeps the exact same manifest_path
  head = plate(2);
  completed('current');
  await waitFor(() => expect(canvas.getAttribute('data-revision')).toBe('2'));
  await waitFor(() => expect(previewCalls).toBe(2));
  // User manual preference is preserved and layers are NOT stalled at null
  await waitFor(() => expect(canvas.getAttribute('data-solid-particles')).toBe('true'));

  // Clicking solid particle eye still toggles cleanly after same-path publish
  fireEvent.click(screen.getByTestId('mock-toggle-solid'));
  expect(canvas.getAttribute('data-solid-particles')).toBe('false');
  expect(canvas.getAttribute('data-particles')).toBe('false');
});

it('ignores stale cold-start view_request and applies fresh view_request nonce exactly once', async () => {
  const display = plate(1);
  const manifest = 'inputs/solver-preview/manifest.json';
  const staleCreatedAt = Date.now() - 60_000;
  let currentViewRequest: {
    nonce: string;
    created_at_ms?: number;
    manifest_path?: string;
    show_domain?: boolean;
    show_grid?: boolean;
    show_solid_particles?: boolean;
    show_fluid_particles?: boolean;
  } | null = {
    nonce: 'stale-nonce-1',
    created_at_ms: staleCreatedAt,
    manifest_path: manifest,
    show_domain: true,
    show_grid: true,
    show_solid_particles: true,
    show_fluid_particles: true,
  };

  const request = vi.fn(
    async (_directory: string, _sessionId: string, call: CadRequest): Promise<CadReply> => {
      if (call.action === 'workspace_state') {
        return {
          ok: true,
          result: {
            documents: [display.document],
            selection: null,
            datasets: [
              {
                kind: 'discretization',
                document_id: '__solver_input__',
                revision: 1,
                manifest_path: manifest,
                cell_count: 64,
                particle_count: 20,
                solid_particle_count: 10,
                fluid_particle_count: 10,
              },
            ],
            view_request: currentViewRequest,
          },
        };
      }
      if (call.action === 'get_discretization_preview') {
        return {
          ok: true,
          result: {
            preview: {
              unit: 'mm',
              axes_mm: { x: [0, 10], y: [0, 10], z: [0, 10] },
              particles_mm: [[1, 1, 1]],
              total_particles: 20,
              particle_stride: 1,
              phases: {
                solid: { particles_mm: [[1, 1, 1]], total_particles: 10, particle_stride: 1 },
                fluid: { particles_mm: [[2, 2, 2]], total_particles: 10, particle_stride: 1 },
              },
            },
          },
        };
      }
      return { ok: true, result: display };
    }
  );

  view(request);
  const canvas = await screen.findByTestId('cad-canvas');
  await waitFor(() => expect(canvas.getAttribute('data-domain')).toBe('true'));
  expect(screen.queryByRole('alert')).toBeNull();
  // Cold-start stale view_request must NOT turn on grid or particles
  expect(canvas.getAttribute('data-grid')).toBe('false');
  expect(canvas.getAttribute('data-solid-particles')).toBe('false');
  expect(canvas.getAttribute('data-fluid-particles')).toBe('false');

  // Fresh runtime view_request lights up requested layers once
  currentViewRequest = {
    nonce: 'fresh-nonce-2',
    created_at_ms: Date.now(),
    manifest_path: manifest,
    show_domain: true,
    show_grid: true,
    show_solid_particles: true,
    show_fluid_particles: false,
  };
  completed('current');
  await waitFor(() => expect(canvas.getAttribute('data-grid')).toBe('true'));
  expect(canvas.getAttribute('data-solid-particles')).toBe('true');
  expect(canvas.getAttribute('data-fluid-particles')).toBe('false');

  // User manually hides solid particles; another poll with the same nonce must NOT turn it back on
  fireEvent.click(screen.getByTestId('mock-toggle-solid'));
  expect(canvas.getAttribute('data-solid-particles')).toBe('false');
  completed('current');
  await new Promise((r) => setTimeout(r, 80));
  expect(canvas.getAttribute('data-solid-particles')).toBe('false');
});

const firstManifest = 'inputs/A/manifest.json';
const secondManifest = 'inputs/B/manifest.json';

it('clears independent overlays on CAD revision changes and pins exact validations sharing a path', async () => {
  let head = plate(1);
  const ids = ['A'];
  const reads: (string | undefined)[] = [];
  const request = async (_dir: string, _sid: string, call: CadRequest & { validation_id?: string }): Promise<CadReply> => {
    if (call.action === 'workspace_state') {
      return { ok: true, result: {
        documents: [head.document], selection: null,
        datasets: ids.map((validation_id) => ({
          kind: 'discretization' as const, document_id: '__solver_input__', revision: 0,
          manifest_path: firstManifest, validation_id, particle_count: 1, cell_count: 1,
        })),
      } };
    }
    if (call.action === 'get_discretization_preview') {
      reads.push(call.validation_id);
      const x = call.validation_id === 'A' ? 1 : 2;
      return { ok: true, result: { preview: {
        unit: 'mm', axes_mm: { x: [0, 10], y: [0, 10], z: [0, 10] },
        particles_mm: [[x, 0, 0]], total_particles: 1, particle_stride: 1,
      } } };
    }
    return { ok: true, result: head };
  };
  const { rerender } = view(request);
  const canvas = await screen.findByTestId('cad-canvas');
  await waitFor(() => expect(canvas).toHaveAttribute('data-preview-x', '1'));
  fireEvent.click(screen.getByTestId('mock-toggle-solid'));
  expect(canvas).toHaveAttribute('data-particles', 'true');
  head = plate(2);
  completed('current');
  await waitFor(() => expect(canvas).toHaveAttribute('data-revision', '2'));
  await waitFor(() => expect(canvas).toHaveAttribute('data-particles', 'false'));
  expect(canvas).toHaveAttribute('data-show-body', 'true');
  ids.push('B');
  const open = async (identity: string, nonce: number) => {
    await act(async () => rerender(
      <PrecisionCadPanel directory="/project" sessionId="current"
        discreteViewRequest={{ identity, layer: 'particles', nonce }} />
    ));
  };
  await open('validation-A', 1);
  expect(reads.at(-1)).toBe('A');
  expect(canvas).toHaveAttribute('data-preview-x', '1');
  expect(canvas).toHaveAttribute('data-particles', 'true');
  await act(async () => completed('current'));
  expect(canvas).toHaveAttribute('data-preview-x', '1');
  await open('validation-B', 2);
  expect(reads.at(-1)).toBe('B');
  expect(canvas).toHaveAttribute('data-preview-x', '2');
  expect(canvas).toHaveAttribute('data-particles', 'true');
  expect(reads).not.toContain(undefined);
  expect(screen.queryByText(/revalidate/i)).toBeNull();
});

async function previewWorkspace(emptyGrid = false) {
  const display = plate(1);
  const state = {
    manifests: [firstManifest],
    command: null as CadViewRequest | null,
    waitForB: Promise.resolve(),
    beforeRead: undefined as ((action: CadRequest['action']) => Promise<CadReply | undefined>) | undefined,
    failB: false,
    duplicateId: false,
    draftB: false,
  };
  const loads: string[] = [];
  const request = async (_dir: string, _session: string, call: CadRequest): Promise<CadReply> => {
    if (state.beforeRead) {
      const override = await state.beforeRead(call.action);
      if (override) return override;
    }
    if (call.action === 'workspace_state') {
      return {
        ok: true,
        result: {
          documents: [display.document],
          selection: null,
          datasets: state.manifests.map((manifest_path) => ({
            kind: 'discretization' as const,
            document_id: '__solver_input__',
            revision: 1,
            manifest_path,
            validation_id: state.draftB && manifest_path === secondManifest
              ? 'unified-input-' + 'a'.repeat(64)
              : state.duplicateId ? 'A' : manifest_path.split('/')[1],
            cell_count: 64,
            particle_count: 20,
          })),
          view_request: state.command,
        },
      };
    }
    if (call.action === 'get_discretization_preview') {
      loads.push(call.manifest_path);
      if (call.manifest_path === secondManifest) {
        await state.waitForB;
        if (state.failB) throw new Error('Preview not ready');
      }
      return {
        ok: true,
        result: {
          preview: {
            ...(emptyGrid ? { metadata_only: true, leaf_count: 0, cell_count: 0 } : {}),
            cad_diagnostics: call.manifest_path === secondManifest && _dir === '/project'
              ? sampling.both
              : null,
            warnings: call.manifest_path === secondManifest && _dir === '/project'
              ? [{ code: 'SEED_GEOMETRY_UNVERIFIED', message: 'B only' }]
              : [],
            unit: 'mm',
            axes_mm: { x: [0, 10], y: [0, 10], z: [0, 10] },
            particles_mm: [[1, 1, 1]],
            total_particles: 20,
            particle_stride: 1,
          },
        },
      };
    }
    return { ok: true, result: display };
  };
  const { rerender } = view(request);
  const grid = () => screen.getByTestId('cad-canvas').getAttribute('data-grid');
  const poll = async () => {
    await act(async () => {
      window.dispatchEvent(new Event('focus'));
    });
  };
  await waitFor(() => expect(grid()).toBe('false'));
  state.command = { nonce: 'for-B', manifest_path: 'INPUTS\\B\\manifest.json', show_grid: true };
  const handled = vi.fn(() => rerender(<PrecisionCadPanel directory="/project" sessionId="current" />));
  const open = async (identity: string, layer: 'particles' | 'grid' = 'grid') => {
    const discreteViewRequest = { identity, layer, nonce: handled.mock.calls.length };
    await act(async () => rerender(
      <PrecisionCadPanel directory="/project" sessionId="current"
        discreteViewRequest={discreteViewRequest} onDiscreteViewHandled={handled} />
    ));
  };
  return { state, grid, loads, poll, rerender, open, handled };

}

it('waits for both B and its preview, then respects manual close across polls', async () => {
  const { state, grid, loads, poll } = await previewWorkspace();
  await poll();
  expect(grid()).toBe('false');
  let release!: () => void;
  state.waitForB = new Promise<void>((resolve) => {
    release = resolve;
  });
  state.manifests.push(secondManifest);
  await poll();
  expect(loads).toEqual([firstManifest, secondManifest]);
  expect(grid()).toBe('');
  await act(async () => release());
  expect(grid()).toBe('true');
  fireEvent.click(screen.getByTestId('mock-toggle-grid'));
  await poll();
  expect(grid()).toBe('false');
});

it('leaves A unchanged when B never appears, even across repeated polls', async () => {
  const { grid, loads, poll } = await previewWorkspace();
  for (let i = 0; i < 3; i++) {
    await poll();
    expect(grid()).toBe('false');
  }
  expect(loads).toEqual([firstManifest]);
});

it('supports untargeted requests and ignores superseded or older requests', async () => {
  const { state, grid, poll } = await previewWorkspace();
  const original = state.command;
  await poll();
  const now = Date.now();
  state.command = { nonce: 'legacy', created_at_ms: now, show_grid: true };
  await poll();
  expect(grid()).toBe('true');
  fireEvent.click(screen.getByTestId('mock-toggle-grid'));
  state.command = { nonce: 'older', created_at_ms: now - 1, show_grid: true };
  await poll();
  expect(grid()).toBe('false');
  state.command = original;
  state.manifests.push(secondManifest);
  await poll();
  expect(grid()).toBe('false');
});

it('keeps the prior view when draft metadata fails and accepts a new nonce', async () => {
  const { state, grid, poll } = await previewWorkspace();
  state.manifests.push(secondManifest);
  state.draftB = state.failB = true;
  await poll();
  expect(screen.getByRole('alert').textContent).toContain('Preview not ready');
  expect(grid()).toBe('false');
  state.failB = false;
  state.command = { nonce: 'retry', manifest_path: secondManifest, show_grid: true };
  await poll();
  expect(grid()).toBe('true');
});

it('ignores a late draft after a newer request selects A', async () => {
  const { state, grid, poll } = await previewWorkspace();
  state.manifests.push(secondManifest);
  state.draftB = true;
  let release!: () => void;
  state.waitForB = new Promise<void>((resolve) => { release = resolve; });
  await poll();
  state.command = { nonce: 'back', manifest_path: firstManifest, show_grid: false };
  await poll();
  await act(async () => release());
  expect(grid()).toBe('false');
  expect(screen.getByTestId('cad-canvas')).not.toHaveAttribute('data-unsampled');
});

it('retries a failed B preview without applying the request to A on fallback', async () => {
  const { state, grid, poll } = await previewWorkspace();
  state.manifests.push(secondManifest);
  state.failB = true;
  await poll();
  expect(grid()).toBe('');
  state.failB = false;
  await poll();
  expect(grid()).toBe('true');
  state.manifests = [firstManifest];
  await poll();
  expect(grid()).toBe('false');
});

it('discards an in-flight targeted preview when the project directory changes', async () => {
  const { state, grid, poll, rerender } = await previewWorkspace();
  let release!: () => void;
  state.waitForB = new Promise<void>((resolve) => {
    release = resolve;
  });
  state.manifests.push(secondManifest);
  await poll();
  expect(grid()).toBe('');
  state.command = null;
  state.waitForB = Promise.resolve();
  rerender(<PrecisionCadPanel directory="/other" sessionId="current" />);
  await waitFor(() => expect(grid()).toBe('false'));
  await act(async () => release());
  expect(grid()).toBe('false');
  expect(screen.getByTestId('cad-canvas')).not.toHaveAttribute('data-unsampled');
});

it.each(['grid', 'particles'] as const)('rejects missing validation %s without fitting or changing the current preview', async (layer) => {
  const { state, open, grid, poll, handled } = await previewWorkspace();
  state.command = null;
  const canvas = screen.getByTestId('cad-canvas');
  const fit = canvas.dataset.fit;
  await open('validation-B', layer);
  expect(grid()).toBe('false');
  expect(canvas.dataset.particles).toBe('false');
  expect(canvas.dataset.fit).toBe(fit);
  expect(screen.getByText(/revalidate|重新校验/i)).toBeTruthy();
  state.manifests.push(secondManifest);
  await poll();
  expect(grid()).toBe('false');
  expect(canvas.dataset.particles).toBe('false');
  expect(handled).toHaveBeenCalledTimes(1);
});

it('resolves a fresh exact validation, keeps legacy task links and rejects duplicate ids', async () => {
  const { state, open, grid, loads } = await previewWorkspace();
  state.command = null;
  state.manifests.push(secondManifest);
  await open('validation-B');
  await waitFor(() => expect(grid()).toBe('true'));
  expect(loads.at(-1)).toBe(secondManifest);
  await expectPreviewB();
  fireEvent.click(screen.getByTestId('mock-toggle-grid'));
  state.duplicateId = true;
  await open('validation-A');
  expect(grid()).toBe('false');
  expect(screen.getByText(/revalidate|重新校验/i)).toBeTruthy();
  await open('task-legacy');
  await waitFor(() => expect(grid()).toBe('true'));
});

it('replaces cached evidence when reopening the same validation with legacy metadata', async () => {
  const { state, open, loads } = await previewWorkspace();
  state.command = null;
  state.manifests.push(secondManifest);
  await open('validation-B');
  await expectPreviewB();
  state.beforeRead = async action => action === 'get_discretization_preview'
    ? { ok: true, result: { preview: {
        unit: 'mm', axes_mm: { x: [0, 10], y: [0, 10], z: [0, 10] },
        total_particles: 20, metadata_only: true,
      } } }
    : undefined;
  await open('validation-B');
  const canvas = screen.getByTestId('cad-canvas');
  await waitFor(() => expect(canvas).toHaveAttribute('data-metadata-only', 'true'));
  expect(canvas).not.toHaveAttribute('data-unsampled');
  expect(canvas).not.toHaveAttribute('data-preview-warnings');
  expect(loads).toEqual([firstManifest, secondManifest]);
});

it('discards a late preview after a newer link selects a different validation', async () => {
  const { state, open, grid } = await previewWorkspace();
  state.command = null;
  let release!: () => void;
  state.waitForB = new Promise<void>((resolve) => { release = resolve; });
  state.manifests.push(secondManifest);
  await open('validation-B', 'particles');
  await open('validation-A');
  await act(async () => release());
  expect(grid()).toBe('true');
  expect(screen.getByTestId('cad-canvas').dataset.particles).toBe('false');
  expect(screen.getByTestId('cad-canvas')).not.toHaveAttribute('data-unsampled');
});

it('does not select an unreadable preview or apply it after a manual change', async () => {
  const { state, grid, open } = await previewWorkspace();
  state.command = null;
  state.manifests.push(secondManifest);
  state.failB = true;
  await open('validation-B');
  expect(screen.getByText(/revalidate/i)).toBeTruthy();
  expect(grid()).toBe('false');
  state.failB = false;
  let release!: () => void;
  state.waitForB = new Promise<void>((resolve) => { release = resolve; });
  await open('validation-B', 'particles');
  fireEvent.click(screen.getByTestId('mock-toggle-grid'));
  await act(async () => release());
  expect(grid()).toBe('true');
  expect(screen.getByTestId('cad-canvas').dataset.particles).toBe('false');
});

it('rejects a validation removed while its preview loads', async () => {
  const { state, open, grid } = await previewWorkspace();
  state.command = null;
  state.manifests.push(secondManifest);
  let release!: () => void;
  state.waitForB = new Promise<void>((resolve) => { release = resolve; });
  await open('validation-B');
  state.manifests.pop();
  await act(async () => release());
  expect(grid()).toBe('false');
  expect(screen.getByText(/revalidate/i)).toBeTruthy();
});

it('retires an ambiguous manifest even if a later poll makes its path unique', async () => {
  const { state, poll, grid } = await previewWorkspace();
  state.manifests.push(secondManifest, secondManifest.toUpperCase());
  await poll();
  expect(screen.getByText(/revalidate/i)).toBeTruthy();
  state.manifests.pop();
  await poll();
  expect(grid()).toBe('false');
});

it('bounds missing manifest retries and never replays a timed-out nonce', async () => {
  const { state, poll, grid } = await previewWorkspace();
  for (let i = 0; i < 6; i++) await poll();
  expect(screen.getByText(/revalidate/i)).toBeTruthy();
  state.manifests.push(secondManifest);
  await poll();
  expect(grid()).toBe('false');
});

it.each(['close', 'project', 'session'])('discards late link metadata on %s change', async (change) => {
  const { state, rerender, open, grid } = await previewWorkspace();
  state.command = null;
  state.manifests.push(secondManifest);
  let release!: () => void;
  state.waitForB = new Promise<void>((resolve) => { release = resolve; });
  await open('validation-B');
  state.manifests.pop();
  rerender(<PrecisionCadPanel directory={change === 'project' ? '/other' : '/project'}
    sessionId={change === 'session' ? 'next' : 'current'} viewActive={change !== 'close'} />);
  await act(async () => release());
  if (change === 'close') rerender(<PrecisionCadPanel directory="/project" sessionId="current" />);
  await waitFor(() => expect(grid()).toBe('false'));
  expect(screen.queryByText(/revalidate/i)).toBeNull();
});

it('silently ignores viewer_cancelled replies without rendering an error alert banner', async () => {
  const req = vi.fn(async (_dir: string, _sid: string, payload: CadRequest): Promise<CadReply> => {
    if (payload.action === 'workspace_state') {
      return {
        ok: true,
        result: {
          documents: [{ id: 'doc-1', revision: 1, unit: 'mm', model_type: 'feature_model', parameters: { features: [] } }],
          selection: null,
        },
      };
    }
    if (payload.action === 'get_document') {
      return {
        ok: false,
        cancelled: true,
        error: { code: 'viewer_cancelled', message: '视图请求已取消。' },
      };
    }
    return { ok: true, result: { selection: null } };
  });
  Object.assign(window.electron, {
    precisionCad: {
      request: req,
      cancelDocument: vi.fn(),
    },
  });

  render(
    <IntlTestWrapper>
      <PrecisionCadPanel directory="/project" sessionId="cancel-test" />
    </IntlTestWrapper>
  );

  await waitFor(() => expect(req).toHaveBeenCalledWith('/project', 'cancel-test', { action: 'get_document', document_id: 'doc-1', revision: 1 }));
  expect(screen.queryByRole('alert')).toBeNull();
});

it('stops idle 3s workspace_state polling when idle or hidden and refreshes once when becoming visible', async () => {
  vi.useFakeTimers();
  const req = vi.fn(async (): Promise<CadReply> => ({
    ok: true,
    result: { documents: [], selection: null },
  }));
  Object.assign(window.electron, {
    precisionCad: {
      request: req,
      cancelDocument: vi.fn(),
    },
  });

  try {
    const { rerender } = render(
      <IntlTestWrapper>
        <PrecisionCadPanel directory="/project" sessionId="idle-poll" viewActive />
      </IntlTestWrapper>
    );

    await act(async () => {
      await Promise.resolve();
    });
    expect(req).toHaveBeenCalledTimes(1);

    // Advance 12 seconds while idle: zero extra background polls (allows 90s worker exit).
    await act(async () => {
      await vi.advanceTimersByTimeAsync(12_000);
    });
    expect(req).toHaveBeenCalledTimes(1);

    // Hide panel then re-open -> single on-demand refresh on becoming active.
    rerender(
      <IntlTestWrapper>
        <PrecisionCadPanel directory="/project" sessionId="idle-poll" viewActive={false} />
      </IntlTestWrapper>
    );
    await act(async () => {
      await vi.advanceTimersByTimeAsync(6_000);
    });
    expect(req).toHaveBeenCalledTimes(1);

    rerender(
      <IntlTestWrapper>
        <PrecisionCadPanel directory="/project" sessionId="idle-poll" viewActive />
      </IntlTestWrapper>
    );
    await act(async () => {
      await Promise.resolve();
    });
    expect(req).toHaveBeenCalledTimes(2);
  } finally {
    vi.useRealTimers();
  }
});

it('skips grid loading for an asset with explicitly empty topology', async () => {
  const { grid } = await previewWorkspace(true);
  fireEvent.click(await screen.findByTestId('mock-toggle-grid'));
  expect(grid()).toBe('false');
  expect(screen.queryByRole('alert')).toBeNull();
});

it('recovers an idle workspace read from contention without an alert', async () => {
  let reads = 0;
  view(async () => {
    if (++reads === 1) return { ok: false, error: { code: 'workspace_busy', message: 'busy' } };
    return { ok: true, result: { documents: [], selection: null } };
  });
  await waitFor(() => expect(reads).toBe(2));
  expect(screen.queryByRole('alert')).toBeNull();
});

it('keeps manual layer selection when a second dataset is published', async () => {
  const { state, poll, grid, loads } = await previewWorkspace();
  state.command = null;
  fireEvent.click(screen.getByTestId('mock-toggle-grid'));
  state.manifests.push(secondManifest);
  await poll();
  expect(grid()).toBe('true');
  expect(loads).toEqual([firstManifest]);
});

it('accepts a fresh command arriving while link metadata is outstanding', async () => {
  const { state, open, grid } = await previewWorkspace();
  state.command = null;
  state.manifests.push(secondManifest);
  let release!: () => void;
  state.waitForB = new Promise<void>((resolve) => { release = resolve; });
  await open('validation-B', 'particles');
  state.command = { nonce: 'later', created_at_ms: Date.now(), manifest_path: firstManifest, show_grid: true };
  await act(async () => release());
  await waitFor(() => expect(grid()).toBe('true'));
  expect(screen.getByTestId('cad-canvas')).not.toHaveAttribute('data-unsampled');
});

it('coalesces burst refreshes and clears only a recovered read error', async () => {
  let reads = 0;
  view(async () => {
    if (++reads === 1) throw new Error('disk failure');
    return { ok: true, result: { documents: [], selection: null } };
  });
  expect(await screen.findByRole('alert')).toHaveTextContent('disk failure');
  await act(async () => {
    for (let i = 0; i < 8; i++) window.dispatchEvent(new Event('focus'));
  });
  expect(reads).toBe(2);
  expect(screen.queryByRole('alert')).toBeNull();
});

it('reopens the published preview after an idle metadata failure and refresh', async () => {
  const { state, poll, loads } = await previewWorkspace();
  state.command = null;
  state.failB = true;
  state.manifests.push(secondManifest);
  await poll();
  expect(await screen.findByRole('alert')).toHaveTextContent('Preview not ready');
  state.failB = false;
  await poll();
  expect(loads.at(-1)).toBe(secondManifest);
  expect(loads.filter((path) => path === secondManifest)).toHaveLength(2);
  await expectPreviewB();
  expect(screen.getByTestId('cad-canvas')).toHaveAttribute('data-domain', 'true');
  expect(screen.queryByRole('alert')).toBeNull();
});

it('does not replay or clear a failed write on a successful read', async () => {
  const display = plate(1);
  let writes = 0;
  view(async (_, __, call) => {
    if (call.action === 'workspace_state') {
      return { ok: true, result: { documents: [display.document], selection: null } };
    }
    if (call.action === 'select_face') {
      writes++;
      return { ok: false, error: { code: 'workspace_busy', message: 'write rejected' } };
    }
    return { ok: true, result: display };
  });
  fireEvent.click(await screen.findByTestId('mock-pick-top'));
  expect(await screen.findByRole('alert')).toHaveTextContent('write rejected');
  await act(async () => { window.dispatchEvent(new Event('focus')); });
  expect(writes).toBe(1);
  expect(screen.getByRole('alert')).toHaveTextContent('write rejected');
});

it('honors a new command during the first link read exactly once', async () => {
  const { state, open, poll, grid, loads } = await previewWorkspace();
  state.manifests.push(secondManifest);
  state.command = null;
  let release!: () => void;
  const hold = new Promise<void>((resolve) => { release = resolve; });
  state.beforeRead = async () => {
    state.beforeRead = undefined;
    await hold;
    return undefined;
  };
  await open('validation-B', 'particles');
  state.command = { nonce: 'after-link', created_at_ms: Date.now(), manifest_path: firstManifest, show_grid: true };
  await act(async () => release());
  expect(grid()).toBe('true');
  fireEvent.click(screen.getByTestId('mock-toggle-grid'));
  await poll();
  await poll();
  expect(grid()).toBe('false');
  expect(loads).not.toContain(secondManifest);
});

it.each([1, 2, 3])('recovers contention at link read %i without restarting prior reads', async (at) => {
  const { state, open, handled } = await previewWorkspace();
  state.manifests.push(secondManifest);
  state.command = null;
  const reads: string[] = [];
  state.beforeRead = async (action) => {
    reads.push(action);
    if (reads.length === at) return { ok: false, error: { code: 'workspace_busy', message: 'busy' } };
    return undefined;
  };
  await open('validation-B', 'particles');
  await expectPreviewB();
  expect(handled).toHaveBeenCalledTimes(1);
  expect(screen.queryByRole('alert')).toBeNull();
  const expected = ['workspace_state', 'get_discretization_preview', 'workspace_state'];
  expected.splice(at, 0, expected[at - 1]);
  expect(reads).toEqual(expected);
});

it.each(['workspace_busy', 'invalid_request', 'close', 'project'])('limits link reads on %s', async (reason) => {
  const { state, open, rerender } = await previewWorkspace();
  state.command = null;
  let reads = 0;
  state.beforeRead = async () => {
    reads++;
    return { ok: false, error: { code: reason === 'invalid_request' ? reason : 'workspace_busy', message: 'error' } };
  };
  vi.useFakeTimers();
  try {
    await open('validation-B');
    expect(reads).toBe(1);
    if (reason === 'close' || reason === 'project') {
      rerender(<PrecisionCadPanel directory={reason === 'project' ? '/other' : '/project'} sessionId="current" viewActive={false} />);
    }
    await act(async () => vi.advanceTimersByTimeAsync(60_000));
    expect(reads).toBe(reason === 'workspace_busy' ? 4 : 1);
  } finally {
    vi.useRealTimers();
  }
});

it('ignores a pre-link command first seen on recheck or later focus', async () => {
  const { state, open, poll, grid } = await previewWorkspace();
  state.manifests.push(secondManifest);
  state.command = null;
  const old = { created_at_ms: Date.now() - 1000, manifest_path: firstManifest, show_grid: true };
  state.beforeRead = async (action) => {
    if (action === 'get_discretization_preview') state.command = { ...old, nonce: 'before-link' };
    return undefined;
  };
  await open('validation-B', 'particles');
  state.command = { ...old, nonce: 'also-before-link' };
  await poll();
  await expectPreviewB();
  expect(grid()).toBe('false');
});

it('resolves both historical and re-validated validation-* links on the same manifest_path, auto-upgrades unvalidated drafts, and toasts on expired in-view links', async () => {
  // 1. Same manifest_path re-validated twice: both validation-val-1 and validation-val-2 hit, and manifest_path picks latest
  const samePathDatasets = [
    {
      kind: 'discretization' as const,
      document_id: '__solver_input__',
      revision: 1,
      manifest_path: 'inputs/case/manifest.json',
      validation_id: 'val-1',
      cell_count: 64,
      particle_count: 100,
    },
    {
      kind: 'discretization' as const,
      document_id: '__solver_input__',
      revision: 1,
      manifest_path: 'inputs/case/manifest.json',
      validation_id: 'val-2',
      cell_count: 128,
      particle_count: 250,
    },
  ];
  expect(resolvePreview(samePathDatasets, { identity: 'validation-val-1' })?.validation_id).toBe(
    'val-1'
  );
  expect(resolvePreview(samePathDatasets, { identity: 'validation-val-2' })?.validation_id).toBe(
    'val-2'
  );
  expect(
    resolvePreview(samePathDatasets, { manifest_path: 'inputs/case/manifest.json' })?.validation_id
  ).toBe('val-2');
  expect(resolvePreview(samePathDatasets, {
    manifest_path: 'inputs/case/manifest.json', validation_id: 'val-1',
  })?.validation_id).toBe('val-1');
  expect(resolvePreview(samePathDatasets, {
    manifest_path: 'inputs/case/manifest.json', validation_id: 'missing',
  })).toBeUndefined();

  // 2. Auto-upgrade from unvalidated draft (validate=false / unified-input-*) to newly added formal validation_id
  const display = plate(1);
  const loadedManifests: string[] = [];
  let datasets = [
    {
      kind: 'discretization' as const,
      document_id: '__solver_input__',
      revision: 1,
      manifest_path: 'inputs/draft/manifest.json',
      validation_id: 'unified-input-' + '0'.repeat(64),
      cell_count: 64,
      particle_count: 80,
    },
  ];
  let viewCommand: CadViewRequest | null = {
    nonce: 'pin-draft',
    created_at_ms: Date.now(),
    manifest_path: 'inputs/draft/manifest.json',
    show_grid: true,
  };

  Object.assign(window.electron, {
    precisionCad: {
      cancelDocument: vi.fn(),
      request: vi.fn(async (_dir: string, _sid: string, call: CadRequest): Promise<CadReply> => {
        if (call.action === 'workspace_state') {
          return {
            ok: true,
            result: {
              documents: [display.document],
              selection: null,
              datasets,
              view_request: viewCommand,
            },
          };
        }
        if (call.action === 'get_document') {
          return { ok: true, result: display };
        }
        if (call.action === 'get_discretization_preview') {
          loadedManifests.push(call.manifest_path);
          return {
            ok: true,
            result: {
              preview: {
                unit: 'mm',
                axes_mm: { x: [0, 10], y: [0, 10], z: [0, 10] },
                particles_mm: [[1, 1, 1]],
                total_particles: 80,
                particle_stride: 1,
              },
            },
          };
        }
        return { ok: true, result: { selection: null } };
      }),
    },
  });

  const toastSpy = vi.spyOn(toasts, 'toastError').mockImplementation(() => 'toast-1');
  try {
    const { rerender } = render(
      <IntlTestWrapper>
        <PrecisionCadPanel directory="/project" sessionId="upgrade-session" viewActive />
      </IntlTestWrapper>
    );
    await waitFor(() => expect(loadedManifests).toContain('inputs/draft/manifest.json'));

    // Publish formal validation dataset without an explicit view_request -> auto-upgrades from draft!
    viewCommand = null;
    datasets = [
      ...datasets,
      {
        kind: 'discretization' as const,
        document_id: '__solver_input__',
        revision: 1,
        manifest_path: 'inputs/formal/manifest.json',
        validation_id: 'val-formal-99',
        cell_count: 128,
        particle_count: 160,
      },
    ];
    await act(async () => {
      window.dispatchEvent(new Event('focus'));
    });
    await waitFor(() => expect(loadedManifests.at(-1)).toBe('inputs/formal/manifest.json'));

    // 3. Clicking an expired discreteViewRequest link while already in preprocessing view emits toastError
    await act(async () => {
      rerender(
        <IntlTestWrapper>
          <PrecisionCadPanel
            directory="/project"
            sessionId="upgrade-session"
            viewActive
            discreteViewRequest={{ identity: 'validation-expired-missing', layer: 'grid', nonce: 77 }}
          />
        </IntlTestWrapper>
      );
    });
    await waitFor(() => expect(toastSpy).toHaveBeenCalled());
  } finally {
    toastSpy.mockRestore();
  }
});
