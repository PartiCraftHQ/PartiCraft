import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { CadReply, CadRequest } from '../../geometry/precisionCad';
import type { ComputationalDomain } from './simulationClient';
import { IndependentResultPreview } from './IndependentResultPreview';

vi.mock('../../i18n', () => ({
  defineMessages: (messages: unknown) => messages,
  useIntl: () => ({
    locale: 'en-US',
    formatMessage: ({ defaultMessage }: { defaultMessage: string }, values?: Record<string, unknown>) =>
      defaultMessage.replace(/\{(\w+)\}/g, (_m, k: string) => String(values?.[k] ?? '')),
    formatNumber: (value: number, opts?: Intl.NumberFormatOptions) =>
      new Intl.NumberFormat('en-US', opts).format(value),
  }),
}));

const sceneGridCalls = vi.hoisted(() => ({
  calls: [] as Array<{
    domain: ComputationalDomain | undefined;
    units: string | undefined;
    visible: boolean;
  }>,
}));

vi.mock('./SimulationScene', () => ({
  SimulationScene: class {
    selectionMode = 'surface';
    supportsWater = false;
    setPhaseOptions = vi.fn();
    update = vi.fn();
    updateComputationalGrid = vi.fn(
      (domain?: ComputationalDomain, units?: string, visible = false) => {
        sceneGridCalls.calls.push({ domain, units, visible });
      }
    );
    getSectionBounds = vi.fn(() => null);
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
    dispose = vi.fn();
  },
}));

function makeDualPhaseFrameReply(
  sourcePath: string,
  step: number,
  time: number,
  metadataDigest?: string
): CadReply {
  return {
    ok: true,
    result: {
      result_frame: {
        source_path: sourcePath,
        step,
        time,
        time_unit: 's',
        total_points: 2,
        points: [],
        ranges: { displacement_magnitude: [0, 1] },
        fields: [],
        bounding_box: [
          [0, 0, 0],
          [1, 1, 1],
        ],
        computational_domain: {
          solver: 'mpm',
          source: 'input',
          units: 'm',
          bounding_box: [
            [0, 0, 0],
            [1, 1, 1],
          ],
          fixed_planes: [],
          outlet_planes: [],
          grid: {
            kind: 'octree',
            leaf_count: 2,
            max_level: 1,
            ...(metadataDigest !== undefined ? { topology_digest: metadataDigest } : {}),
            axes_m: { x: [0, 0.5, 1], y: [0, 0.5, 1], z: [0, 0.5, 1] },
          },
        },
        phases: {
          solid: {
            phase: 'solid',
            label: '固相',
            total_points: 2,
            bounding_box: [
              [0, 0, 0],
              [1, 1, 1],
            ],
            positions: [0.1, 0.1, 0.1, 0.8, 0.8, 0.8],
            particle_ids: [0, 1],
            scalars: { displacement_magnitude: [0.1, 0.9] },
            ranges: { displacement_magnitude: [0.1, 0.9] },
            fields: [{ key: 'displacement_magnitude', label: '位移', unit: 'm' }],
          },
        },
      },
    },
  };
}

function makeOctreeGridBinaryReply(boxes: Float32Array, digest?: string): CadReply {
  const binary = new ArrayBuffer(boxes.byteLength);
  new Float32Array(binary).set(boxes);
  return {
    ok: true,
    binary,
    result: {
      octree_grid: {
        grid_kind: 'octree',
        leaf_count: Math.floor(boxes.length / 6),
        cell_count: Math.floor(boxes.length / 6),
        max_level: boxes.length > 12 ? 2 : 1,
        ...(digest !== undefined ? { topology_digest: digest } : {}),
        leaf_boxes_binary_view: {
          offset: 0,
          length: boxes.length,
          nbytes: boxes.byteLength,
          dtype: '<f4',
          shape: [Math.floor(boxes.length / 6), 6],
          unit: 'm',
        },
      },
    },
  };
}

describe('IndependentResultPreview dynamic AMR octree per-frame fetch & static digest reuse', () => {
  beforeEach(() => {
    localStorage.clear();
    sceneGridCalls.calls = [];
  });

  afterEach(() => {
    cleanup();
  });

  it.each([
    { label: 'with static metadata topology_digest', metadataDigest: 'static-case-digest' },
    { label: 'without frame metadata topology_digest', metadataDigest: undefined },
  ])(
    'fetches get_result_octree_grid on step-000001 ($label), updates 2 leaves -> 4 leaves, and reuses Float32Array when digest matches',
    async ({ metadataDigest }) => {
      const step0Path = 'results/imported-amr/frames/step-000000.json';
      const step1Path = 'results/imported-amr/frames/step-000001.json';
      const step2Path = 'results/imported-amr/frames/step-000002.json';

      const twoLeaves = new Float32Array([
        0, 0, 0, 0.5, 1, 1,
        0.5, 0, 0, 0.5, 1, 1,
      ]);
      const fourLeaves = new Float32Array([
        0, 0, 0, 0.5, 0.5, 1,
        0, 0.5, 0, 0.5, 0.5, 1,
        0.5, 0, 0, 0.5, 0.5, 1,
        0.5, 0.5, 0, 0.5, 0.5, 1,
      ]);

      const octreeRequests: string[] = [];
      const requestMock = vi.fn(async (_dir: string, _sid: string, req: CadRequest): Promise<CadReply> => {
        if (req.action === 'get_result_frame') {
          const step = req.source_path.includes('000002')
            ? 2
            : req.source_path.includes('000001')
              ? 1
              : 0;
          return makeDualPhaseFrameReply(req.source_path, step, step * 0.1, metadataDigest);
        }
        if (req.action === 'get_result_octree_grid') {
          octreeRequests.push(req.source_path);
          if (req.source_path === step0Path) {
            return makeOctreeGridBinaryReply(twoLeaves, metadataDigest ?? 'amr-2-leaves');
          }
          return makeOctreeGridBinaryReply(fourLeaves, 'amr-4-leaves');
        }
        throw new Error(`Unexpected action: ${req.action}`);
      });

      Object.assign(window.electron, {
        precisionCad: {
          available: async () => true,
          independent: async () => true,
          importResults: async () => null,
          releaseFrames: vi.fn(),
          request: requestMock,
        },
      });

      render(
        <IndependentResultPreview
          directory="/tmp/amr-project"
          sessionId="sess-amr"
          series={{
            kind: 'unified-dual-phase',
            title: 'Dynamic AMR',
            frames: [
              { path: step0Path, name: 'step-000000', step: 0, time: 0.0, time_unit: 's' },
              { path: step1Path, name: 'step-000001', step: 1, time: 0.1, time_unit: 's' },
              { path: step2Path, name: 'step-000002', step: 2, time: 0.2, time_unit: 's' },
            ],
          }}
          onSeries={vi.fn()}
        >
          <div>empty</div>
        </IndependentResultPreview>
      );

      const panel = () => screen.getByTestId('independent-vtu-result');
      await waitFor(() => expect(panel()).toHaveAttribute('data-frame-source', 'step-000000'));
      // Grid starts hidden -> zero octree grid IPC calls
      expect(octreeRequests).toEqual([]);

      // Toggle Octree grid ON via View controls
      fireEvent.click(screen.getByRole('button', { name: 'View controls' }));
      fireEvent.click(screen.getByRole('switch', { name: 'Octree grid' }));

      await waitFor(() => {
        expect(octreeRequests).toEqual([step0Path]);
        const latestWithLeaves = [...sceneGridCalls.calls]
          .reverse()
          .find((c) => c.visible && (c.domain?.grid?.leaf_boxes_m?.length ?? 0) >= 6);
        expect(latestWithLeaves?.domain?.grid?.leaf_count).toBe(2);
        expect(latestWithLeaves?.domain?.grid?.leaf_boxes_m?.length).toBe(12);
      });

      // Step to frame 1 (step-000001): MUST request get_result_octree_grid(step1Path) and update to 4 leaves
      act(() => {
        fireEvent.keyDown(panel(), { key: 'ArrowRight' });
      });

      let step1LeafBoxes: Float32Array | undefined;
      await waitFor(() => {
        expect(panel()).toHaveAttribute('data-frame-source', 'step-000001');
        expect(octreeRequests).toContain(step1Path);
        const latestWith4 = [...sceneGridCalls.calls]
          .reverse()
          .find((c) => c.visible && c.domain?.grid?.leaf_boxes_m?.length === 24);
        expect(latestWith4?.domain?.grid?.leaf_count).toBe(4);
        step1LeafBoxes = latestWith4?.domain?.grid?.leaf_boxes_m;
        expect(step1LeafBoxes).toBeInstanceOf(Float32Array);
      });

      // Step to frame 2 (step-000002) with identical topology_digest 'amr-4-leaves':
      // verifies per-frame check runs AND reuses exact Float32Array buffer without duplicate retention
      const callIdxBeforeStep2 = sceneGridCalls.calls.length;
      act(() => {
        fireEvent.keyDown(panel(), { key: 'ArrowRight' });
      });

      await waitFor(() => {
        expect(panel()).toHaveAttribute('data-frame-source', 'step-000002');
        expect(octreeRequests).toContain(step2Path);
        const step2Call = sceneGridCalls.calls
          .slice(callIdxBeforeStep2)
          .find((c) => c.visible && c.domain?.grid?.leaf_boxes_m?.length === 24);
        expect(step2Call).toBeDefined();
        expect(step2Call?.domain?.grid?.leaf_boxes_m).toBe(step1LeafBoxes);
      });
    }
  );
});
