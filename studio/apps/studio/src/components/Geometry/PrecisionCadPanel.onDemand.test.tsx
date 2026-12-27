import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { ReactNode } from 'react';
import type {
  CadDisplay,
  CadPreviewRigidMesh,
  CadReply,
  CadRequest,
} from '../../geometry/precisionCad';
import { IntlTestWrapper } from '../../i18n/test-utils';
import { PrecisionCadPanel } from './PrecisionCadPanel';
import type { PrecisionCadLayerControls } from './PrecisionCadViewport';

const viewportPropsLog: Array<{
  showGrid?: boolean;
  showSolidParticles?: boolean;
  showFluidParticles?: boolean;
  gridLeafBoxesM?: Float32Array | null;
  solidPositionsM?: Float32Array | null;
  fluidPositionsM?: Float32Array | null;
  binaryRigids?: CadPreviewRigidMesh[] | null;
}> = [];

vi.mock('./PrecisionCadViewport', () => ({
  PrecisionCadViewport: ({
    showDomain,
    showGrid,
    showSolidParticles,
    showFluidParticles,
    gridLeafBoxesM,
    solidPositionsM,
    fluidPositionsM,
    binaryRigids,
    topLeftOverlay,
    layerControls,
  }: {
    showDomain?: boolean;
    showGrid?: boolean;
    showSolidParticles?: boolean;
    showFluidParticles?: boolean;
    gridLeafBoxesM?: Float32Array | null;
    solidPositionsM?: Float32Array | null;
    fluidPositionsM?: Float32Array | null;
    binaryRigids?: CadPreviewRigidMesh[] | null;
    topLeftOverlay?: ReactNode;
    layerControls?: PrecisionCadLayerControls;
  }) => {
    viewportPropsLog.push({
      showGrid,
      showSolidParticles,
      showFluidParticles,
      gridLeafBoxesM,
      solidPositionsM,
      fluidPositionsM,
      binaryRigids,
    });
    return (
      <div data-testid="cad-viewport-ondemand">
        {topLeftOverlay}
        <canvas
          data-testid="cad-canvas"
          data-domain={String(Boolean(showDomain))}
          data-grid={String(Boolean(showGrid))}
          data-grid-leaves={String(gridLeafBoxesM ? Math.floor(gridLeafBoxesM.length / 6) : 0)}
          data-solid-count={String(solidPositionsM ? Math.floor(solidPositionsM.length / 3) : 0)}
          data-fluid-count={String(fluidPositionsM ? Math.floor(fluidPositionsM.length / 3) : 0)}
        />
        {layerControls && (
          <div>
            <button type="button" data-testid="toggle-grid" onClick={layerControls.onToggleGrid}>
              Grid
            </button>
            <button
              type="button"
              data-testid="toggle-solid"
              onClick={layerControls.onToggleSolidParticles}
            >
              Solid
            </button>
            <button
              type="button"
              data-testid="toggle-fluid"
              onClick={layerControls.onToggleFluidParticles}
            >
              Fluid
            </button>
          </div>
        )}
      </div>
    );
  },
}));

vi.mock('../../toasts', () => ({
  toastError: vi.fn(),
}));

const originalElectron = window.electron;

afterEach(() => {
  cleanup();
  window.electron = originalElectron;
  viewportPropsLog.length = 0;
  vi.clearAllMocks();
});

function sampleDoc(): CadDisplay {
  return {
    document: {
      id: 'doc-octree',
      revision: 1,
      unit: 'mm',
      model_type: 'rectangular_through_hole_plate',
      parameters: { width_mm: 1000, depth_mm: 1000, thickness_mm: 1000, hole_radius_mm: 100 },
    },
    measurements: { volume_mm3: 1e9 },
    mesh: {
      vertices: [
        [0, 0, 0],
        [1000, 0, 0],
        [0, 1000, 0],
      ],
      triangles: [[0, 1, 2]],
      face_ids: ['top'],
    },
  };
}

describe('PrecisionCadPanel on-demand binary layers & immediate release', () => {
  it('loads visible world rigids alongside CAD and fetches grid and particles only on toggle', async () => {
    const doc = sampleDoc();
    const manifestPath = 'preprocessing/octree/manifest.json';

    const source = { document_id: doc.document.id, revision: 1, feature_ids: ['a'] };
    const gridBoxes = new Float32Array([
      0, 0, 0, 0.5, 0.5, 0.5,
      0.5, 0, 0, 0.5, 0.5, 0.5,
    ]);
    const solidPos = new Float32Array([0.1, 0.2, 0.3, 0.4, 0.5, 0.6]);
    const fluidPos = new Float32Array([0.7, 0.8, 0.9]);

    const calls: CadRequest[] = [];
    const request = vi.fn(
      async (_dir: string, _sid: string, call: CadRequest): Promise<CadReply> => {
        calls.push(call);
        if (call.action === 'workspace_state') {
          return {
            ok: true,
            result: {
              documents: [doc.document],
              selection: null,
              datasets: [
                {
                  kind: 'discretization',
                  document_id: doc.document.id,
                  revision: 1,
                  manifest_path: manifestPath,
                  cell_count: 2,
                  particle_count: 3,
                  grid_kind: 'octree',
                  solid_particle_count: 2,
                  fluid_particle_count: 1,
                },
              ],
            },
          };
        }
        if (call.action === 'get_document') {
          return { ok: true, result: doc };
        }
        if (call.action === 'get_discretization_preview') {
          return {
            ok: true,
            result: {
              preview: {
                unit: 'mm',
                metadata_only: true,
                grid_kind: 'octree',
                cell_count: 2,
                leaf_count: 2,
                octree_max_level: 2,
                bounds_mm: [
                  [0, 0, 0],
                  [1000, 1000, 1000],
                ],
                axes_mm: { x: [0, 1000], y: [0, 1000], z: [0, 1000] },
                total_particles: 3,
                phases: {
                  solid: { total_particles: 2 },
                  fluid: { total_particles: 1 },
                },
                rigids_meta: [{ id: 'moving', cad_source: source }],
              },
            },
          };
        }
        if (call.action === 'get_discretization_layer') {
          if (call.layer === 'rigids') {
            const binary = new ArrayBuffer(48);
            new Float32Array(binary, 0, 9).set([0, 0, 0, 1, 0, 0, 0, 1, 0]);
            new Uint32Array(binary, 36).set([0, 1, 2]);
            return {
              ok: true,
              binary,
              result: {
                discretization_layer: {
                  layer: 'rigids',
                  rigids_binary_views: [{
                    id: 'moving',
                    cad_source: source,
                    vertices_m: { offset: 0, length: 9, nbytes: 36, dtype: '<f4', shape: [3, 3] },
                    triangles: { offset: 36, length: 3, nbytes: 12, dtype: '<u4', shape: [1, 3] },
                  }],
                },
              },
            };
          }
          if (call.layer === 'grid') {
            return {
              ok: true,
              binary: gridBoxes.buffer.slice(0),
              result: {
                discretization_layer: {
                  layer: 'grid',
                  grid_kind: 'octree',
                  leaf_count: 2,
                  leaf_boxes_binary_view: {
                    offset: 0,
                    length: gridBoxes.length,
                    nbytes: gridBoxes.byteLength,
                    dtype: '<f4',
                    shape: [2, 6],
                    unit: 'm',
                  },
                },
              },
            };
          }
          if (call.layer === 'particles' && call.phase === 'solid') {
            return {
              ok: true,
              binary: solidPos.buffer.slice(0),
              result: {
                discretization_layer: {
                  layer: 'particles',
                  phase: 'solid',
                  total_particles: 2,
                  positions_binary_view: {
                    offset: 0,
                    length: solidPos.length,
                    nbytes: solidPos.byteLength,
                    dtype: '<f4',
                    shape: [2, 3],
                    unit: 'm',
                  },
                },
              },
            };
          }
          if (call.layer === 'particles' && call.phase === 'fluid') {
            return {
              ok: true,
              binary: fluidPos.buffer.slice(0),
              result: {
                discretization_layer: {
                  layer: 'particles',
                  phase: 'fluid',
                  total_particles: 1,
                  positions_binary_view: {
                    offset: 0,
                    length: fluidPos.length,
                    nbytes: fluidPos.byteLength,
                    dtype: '<f4',
                    shape: [1, 3],
                    unit: 'm',
                  },
                },
              },
            };
          }
        }
        return { ok: true, result: doc };
      }
    );

    window.electron = {
      precisionCad: { request },
      projects: { revealFile: vi.fn(async () => undefined) },
    } as unknown as typeof originalElectron;

    render(<PrecisionCadPanel directory="/proj" sessionId="s1" />, {
      wrapper: IntlTestWrapper,
    });

    const canvas = await screen.findByTestId('cad-canvas');
    await waitFor(() => expect(canvas.getAttribute('data-domain')).toBe('true'));

    // Only the visible rigid layer should be fetched initially.
    const previewCall = calls.find((c) => c.action === 'get_discretization_preview');
    expect(previewCall).toBeDefined();
    expect(
      previewCall && 'metadata_only' in previewCall ? previewCall.metadata_only : false
    ).toBe(true);
    await waitFor(() => expect(viewportPropsLog.at(-1)?.binaryRigids?.[0].id).toBe('moving'));
    expect(viewportPropsLog.at(-1)?.binaryRigids?.[0].cad_source).toEqual(source);
    expect(calls.filter((c) => c.action === 'get_discretization_layer')).toHaveLength(1);
    expect(canvas.getAttribute('data-grid-leaves')).toBe('0');
    expect(canvas.getAttribute('data-solid-count')).toBe('0');
    expect(canvas.getAttribute('data-fluid-count')).toBe('0');

    // Toggle grid ON -> fetches binary leaf_boxes_m
    fireEvent.click(screen.getByTestId('toggle-grid'));
    await waitFor(() => expect(canvas.getAttribute('data-grid-leaves')).toBe('2'));
    const gridCall = calls.find(
      (c) => c.action === 'get_discretization_layer' && c.layer === 'grid'
    );
    expect(gridCall).toBeDefined();
    expect(viewportPropsLog[viewportPropsLog.length - 1]?.gridLeafBoxesM).toBeInstanceOf(
      Float32Array
    );

    // Toggle grid OFF -> immediately clears Float32Array reference to null
    fireEvent.click(screen.getByTestId('toggle-grid'));
    await waitFor(() => expect(canvas.getAttribute('data-grid-leaves')).toBe('0'));
    expect(viewportPropsLog[viewportPropsLog.length - 1]?.gridLeafBoxesM).toBeNull();

    // Toggle solid & fluid particles ON -> fetches binary positions_m
    fireEvent.click(screen.getByTestId('toggle-solid'));
    fireEvent.click(screen.getByTestId('toggle-fluid'));
    await waitFor(() => {
      expect(canvas.getAttribute('data-solid-count')).toBe('2');
      expect(canvas.getAttribute('data-fluid-count')).toBe('1');
    });

    // Toggle solid & fluid OFF -> immediately clears Float32Array references to null
    fireEvent.click(screen.getByTestId('toggle-solid'));
    fireEvent.click(screen.getByTestId('toggle-fluid'));
    await waitFor(() => {
      expect(canvas.getAttribute('data-solid-count')).toBe('0');
      expect(canvas.getAttribute('data-fluid-count')).toBe('0');
    });
    expect(viewportPropsLog[viewportPropsLog.length - 1]?.solidPositionsM).toBeNull();
    expect(viewportPropsLog[viewportPropsLog.length - 1]?.fluidPositionsM).toBeNull();
  });

  it('rolls back showGrid and alerts user when binary layer exceeds budget (result_too_large)', async () => {
    const doc = sampleDoc();
    const manifestPath = 'preprocessing/huge/manifest.json';
    const request = vi.fn(
      async (_dir: string, _sid: string, call: CadRequest): Promise<CadReply> => {
        if (call.action === 'workspace_state') {
          return {
            ok: true,
            result: {
              documents: [doc.document],
              selection: null,
              datasets: [
                {
                  kind: 'discretization',
                  document_id: doc.document.id,
                  revision: 1,
                  manifest_path: manifestPath,
                  cell_count: 50_000_000,
                  particle_count: 10,
                  grid_kind: 'octree',
                },
              ],
            },
          };
        }
        if (call.action === 'get_document') return { ok: true, result: doc };
        if (call.action === 'get_discretization_preview') {
          return {
            ok: true,
            result: {
              preview: {
                unit: 'mm',
                metadata_only: true,
                grid_kind: 'octree',
                leaf_count: 50_000_000,
                axes_mm: { x: [0, 1000], y: [0, 1000], z: [0, 1000] },
                total_particles: 10,
                phases: { solid: { total_particles: 10 } },
              },
            },
          };
        }
        if (call.action === 'get_discretization_layer') {
          return {
            ok: false,
            error: {
              code: 'result_too_large',
              message: 'Discretization binary layer exceeds packet byte budget.',
            },
          };
        }
        return { ok: true, result: doc };
      }
    );

    window.electron = {
      precisionCad: { request },
      projects: { revealFile: vi.fn(async () => undefined) },
    } as unknown as typeof originalElectron;

    render(<PrecisionCadPanel directory="/proj" sessionId="s2" />, {
      wrapper: IntlTestWrapper,
    });

    const canvas = await screen.findByTestId('cad-canvas');
    await waitFor(() => expect(canvas.getAttribute('data-domain')).toBe('true'));

    fireEvent.click(screen.getByTestId('toggle-grid'));
    await waitFor(() => expect(screen.getByRole('alert').textContent).toContain('exceeds packet'));
    expect(canvas.getAttribute('data-grid')).toBe('false');
  });
});
