import * as THREE from 'three';
import { describe, expect, it, vi } from 'vitest';
import { hydrateBinaryViews } from '../../geometry/frameViews';
import type { CadReply, CadRequest, PrecisionCadApi } from '../../geometry/precisionCad';
import { hasDomainGrid } from './computationalDomain';
import { FrameReader } from './frameReader';
import { SimulationScene } from './SimulationScene';
import type { ComputationalDomain, ParticleFrame } from './simulationClient';
import { isOctreeInstancedGrid } from '../Viewport/OctreeInstancedGrid';

function createMockSceneForGrid() {
  const canvas = document.createElement('canvas');
  const scene = Object.create(SimulationScene.prototype) as unknown as {
    canvas: HTMLCanvasElement;
    gridLayer: THREE.Group;
    sectionSliceLayer: THREE.Group;
    gridVisible: boolean;
    lastGrid: { grid: ComputationalDomain['grid']; scale: number } | null;
    previousGridFingerprint: string;
    sectionPlane: THREE.Plane | null;
    bounds: THREE.Box3;
    background: string;
    settings: { sectionEnabled: boolean; sectionAxis: 'x' | 'y' | 'z'; sectionPosition: number };
    render: ReturnType<typeof vi.fn>;
    rebuildSectionSlice: () => void;
    updateComputationalGrid: SimulationScene['updateComputationalGrid'];
  };
  scene.canvas = canvas;
  scene.gridLayer = new THREE.Group();
  scene.sectionSliceLayer = new THREE.Group();
  scene.gridVisible = false;
  scene.lastGrid = null;
  scene.previousGridFingerprint = '';
  scene.sectionPlane = null;
  scene.bounds = new THREE.Box3(new THREE.Vector3(0, 0, 0), new THREE.Vector3(1, 1, 1));
  scene.background = '#101215';
  scene.settings = { sectionEnabled: false, sectionAxis: 'z', sectionPosition: 0.5 };
  scene.render = vi.fn();
  return scene;
}

describe('SimulationScene octree instanced render & immediate dispose + FrameReader include_grid=false', () => {
  it('requests get_result_frame with include_grid: false by default', async () => {
    const requests: CadRequest[] = [];
    const api: PrecisionCadApi = {
      available: async () => true,
      independent: async () => true,
      importResults: async () => null,
      request: vi.fn(async (_dir, _sid, req): Promise<CadReply> => {
        requests.push(req);
        return {
          ok: true,
          result: {
            result_frame: {
              source_path: 'results/imported-1/frames/000000.json',
              points: [],
              total_points: 0,
              ranges: {},
              fields: [],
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
                grid: { kind: 'octree', leaf_count: 64, max_level: 2, topology_digest: 'abc' },
              },
            },
          },
        };
      }),
    };

    const reader = new FrameReader<ParticleFrame>(api, '/ws', 's1', (frame) => ({
      points: [],
      computational_domain: frame.computational_domain as ComputationalDomain | undefined,
    }));

    const loaded = await reader.load('results/imported-1/frames/000000.json', undefined);
    expect(requests).toHaveLength(1);
    expect(requests[0].action).toBe('get_result_frame');
    if (requests[0].action === 'get_result_frame') {
      expect(requests[0].include_grid).toBe(false);
    }
    // Metadata-only grid (leaf_count > 0 without edges_m or axes_m) keeps toolbar toggle enabled
    expect(hasDomainGrid(loaded.computational_domain, 'm')).toBe(true);
    reader.clear();
  });

  it('hydrates octree_grid into an independent Float32Array buffer', () => {
    const rawBoxes = new Float32Array([0, 0, 0, 0.5, 0.5, 0.5, 0.5, 0.5, 0.5, 0.5, 0.5, 0.5]);
    const hydrated = hydrateBinaryViews({
      ok: true,
      binary: rawBoxes.buffer.slice(0),
      result: {
        octree_grid: {
          grid_kind: 'octree',
          leaf_count: 2,
          max_level: 1,
          topology_digest: 'dig-1',
          leaf_boxes_binary_view: {
            offset: 0,
            length: rawBoxes.length,
            nbytes: rawBoxes.byteLength,
            dtype: '<f4',
            shape: [2, 6],
            unit: 'm',
          },
        },
      },
    });
    expect(hydrated.ok).toBe(true);
    if (hydrated.ok && 'octree_grid' in hydrated.result) {
      expect(hydrated.result.octree_grid.leaf_boxes_m).toBeInstanceOf(Float32Array);
      expect(hydrated.result.octree_grid.leaf_boxes_m?.length).toBe(12);
    }
  });

  it('detaches result_frame.computational_domain.grid.edges_m into an independent ArrayBuffer', () => {
    // Build a multi-phase packet buffer containing particle positions + particle_ids + 6-float edges_m
    const packetBuffer = new ArrayBuffer(256);
    new Float32Array(packetBuffer, 0, 6).set([1, 2, 3, 4, 5, 6]); // 2 particle positions (24 bytes)
    new Uint32Array(packetBuffer, 24, 2).set([10, 11]); // 2 particle ids (8 bytes)
    new Float32Array(packetBuffer, 32, 6).set([0, 0, 0, 1, 1, 1]); // 1 edge segment (24 bytes)

    const hydrated = hydrateBinaryViews({
      ok: true,
      binary: packetBuffer,
      result: {
        result_frame: {
          source_path: 'results/imported-1/frames/000000.json',
          points: [],
          total_points: 2,
          ranges: {},
          fields: [],
          phases: {
            solid: {
              phase: 'solid',
              label: '固相',
              total_points: 2,
              ranges: {},
              fields: [],
              binary_views: {
                positions: [0, 6],
                particle_ids: [24, 2],
                scalars: {},
              },
            } as unknown as never,
          },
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
              edges_binary_view: [32, 6],
            },
          } as unknown as Record<string, unknown>,
        },
      },
    });

    expect(hydrated.ok).toBe(true);
    if (hydrated.ok && 'result_frame' in hydrated.result) {
      const domain = hydrated.result.result_frame.computational_domain as {
        grid?: { edges_m?: Float32Array; edges_binary_view?: unknown };
      };
      const edges = domain?.grid?.edges_m;
      expect(edges).toBeInstanceOf(Float32Array);
      expect(edges?.buffer).not.toBe(packetBuffer);
      expect(edges?.buffer.byteLength).toBe(24);
      expect(Array.from(edges ?? [])).toEqual([0, 0, 0, 1, 1, 1]);
      expect(domain?.grid?.edges_binary_view).toBeUndefined();
    }
  });

  it('never draws coarse root axes_m as legacy uniform grid for octree and smoothly replaces leaves on AMR step', () => {
    const scene = createMockSceneForGrid();
    const metadataOnlyOctreeWithRootAxes: ComputationalDomain = {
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
        topology_digest: 'static-case-digest',
        axes_m: { x: [0, 0.5, 1], y: [0, 0.5, 1], z: [0, 0.5, 1] },
      },
    };

    // 1. Metadata-only octree before initial leaf_boxes_m arrives -> must NOT draw coarse axes_m LineSegments
    scene.updateComputationalGrid(metadataOnlyOctreeWithRootAxes, 'm', true);
    expect(scene.gridLayer.children.length).toBe(0);
    expect(scene.lastGrid).toBeNull();

    // 2. Step 0 arrives with 2 leaves
    const step0Boxes = new Float32Array([
      0, 0, 0, 0.5, 1, 1,
      0.5, 0, 0, 0.5, 1, 1,
    ]);
    scene.updateComputationalGrid(
      {
        ...metadataOnlyOctreeWithRootAxes,
        grid: {
          ...metadataOnlyOctreeWithRootAxes.grid!,
          topology_digest: 'amr-step-0',
          leaf_boxes_m: step0Boxes,
        },
      },
      'm',
      true
    );
    expect(scene.gridLayer.children.length).toBe(1);
    const step0Mesh = scene.gridLayer.children[0];
    expect(isOctreeInstancedGrid(step0Mesh)).toBe(true);
    if (isOctreeInstancedGrid(step0Mesh)) {
      expect(step0Mesh.leafCount).toBe(2);
    }

    // 3. Step 1 metadata-only window while get_result_octree_grid(step-1) is in flight:
    // preserves step 0 OctreeInstancedGrid without flashing coarse root axes_m LineSegments
    scene.updateComputationalGrid(metadataOnlyOctreeWithRootAxes, 'm', true);
    expect(scene.gridLayer.children.length).toBe(1);
    expect(scene.gridLayer.children[0]).toBe(step0Mesh);
    if (isOctreeInstancedGrid(step0Mesh)) {
      expect(step0Mesh.isDisposed).toBe(false);
    }

    // 4. Step 1 arrives with 4 AMR leaves -> disposes 2-leaf mesh and mounts 4-leaf mesh
    const step1Boxes = new Float32Array([
      0, 0, 0, 0.5, 0.5, 1,
      0, 0.5, 0, 0.5, 0.5, 1,
      0.5, 0, 0, 0.5, 0.5, 1,
      0.5, 0.5, 0, 0.5, 0.5, 1,
    ]);
    scene.updateComputationalGrid(
      {
        ...metadataOnlyOctreeWithRootAxes,
        grid: {
          ...metadataOnlyOctreeWithRootAxes.grid!,
          leaf_count: 4,
          max_level: 2,
          topology_digest: 'amr-step-1',
          leaf_boxes_m: step1Boxes,
        },
      },
      'm',
      true
    );
    if (isOctreeInstancedGrid(step0Mesh)) {
      expect(step0Mesh.isDisposed).toBe(true);
    }
    expect(scene.gridLayer.children.length).toBe(1);
    const step1Mesh = scene.gridLayer.children[0];
    expect(isOctreeInstancedGrid(step1Mesh)).toBe(true);
    if (isOctreeInstancedGrid(step1Mesh)) {
      expect(step1Mesh.leafCount).toBe(4);
    }
  });

  it('renders OctreeInstancedGrid when showGrid=true and immediately disposes + clears lastGrid on false', () => {
    const scene = createMockSceneForGrid();
    const leafBoxesM = new Float32Array([
      0, 0, 0, 0.5, 0.5, 0.5,
      0.5, 0, 0, 0.5, 0.5, 0.5,
      0, 0.5, 0, 0.5, 0.5, 0.5,
    ]);
    const domain: ComputationalDomain = {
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
        leaf_count: 3,
        max_level: 1,
        topology_digest: 'topo-a',
        leaf_boxes_m: leafBoxesM,
      },
    };

    // Initially hidden -> zero GPU objects, lastGrid stays null (no ArrayBuffer pin leak!)
    scene.updateComputationalGrid(domain, 'm', false);
    expect(scene.gridLayer.children.length).toBe(0);
    expect(scene.lastGrid).toBeNull();

    // Enable showGrid -> builds OctreeInstancedGrid with 3 instances
    scene.updateComputationalGrid(domain, 'm', true);
    expect(scene.gridLayer.visible).toBe(true);
    expect(scene.gridLayer.children.length).toBe(1);
    const instanced = scene.gridLayer.children[0];
    expect(isOctreeInstancedGrid(instanced)).toBe(true);
    if (isOctreeInstancedGrid(instanced)) {
      expect(instanced.leafCount).toBe(3);
      expect(instanced.geometry.instanceCount).toBe(3);
      expect(instanced.userData.octreeLeafBoxes).toBe(leafBoxesM);
    }

    // Toggle showGrid OFF -> immediately disposes OctreeInstancedGrid and clears lastGrid & fingerprint
    scene.updateComputationalGrid(domain, 'm', false);
    expect(scene.gridLayer.children.length).toBe(0);
    expect(scene.sectionSliceLayer.children.length).toBe(0);
    expect(scene.gridLayer.visible).toBe(false);
    expect(scene.lastGrid).toBeNull();
    expect(scene.previousGridFingerprint).toBe('');
    if (isOctreeInstancedGrid(instanced)) {
      expect(instanced.isDisposed).toBe(true);
      expect(instanced.userData.octreeLeafBoxes).toBeNull();
    }
  });
});
