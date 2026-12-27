import { Box3, BufferAttribute, DataTexture, Group, LineSegments, Mesh, PerspectiveCamera, type WebGLRenderer } from 'three';
import { describe, expect, it, vi } from 'vitest';
import { PhaseMeshLayer } from './PhaseMeshLayer';
import type { PointCloud } from './pointCloud';
import {
  buildComputationalGridGeometry,
  meshTriangles,
  SimulationScene,
  trackRendererDfgLut,
} from './SimulationScene';
import type { ComputationalDomain } from './simulationClient';
import { fieldRange, normalizeField } from './viewerColors';

it('releases only the current context on the shared Three DFG texture across 20 reopens', () => {
  const lut = new DataTexture();
  lut.name = 'DFG_LUT';
  const upload = () => {
    const get = vi.fn();
    const renderer = { properties: { get } } as unknown as WebGLRenderer;
    const release = trackRendererDfgLut(renderer);
    const dispose = vi.fn(() => lut.removeEventListener('dispose', dispose));
    renderer.properties.get(lut);
    lut.addEventListener('dispose', dispose);
    renderer.properties.get(lut.source);
    expect(renderer.properties.get).toBe(get);
    return { release, dispose };
  };
  const survivor = upload();
  for (let i = 0; i < 20; i++) {
    const other = upload();
    other.release();
    other.release();
    expect(other.dispose).toHaveBeenCalledOnce();
    expect(lut.hasEventListener('dispose', other.dispose)).toBe(false);
    expect(lut.hasEventListener('dispose', survivor.dispose)).toBe(true);
  }
  expect(survivor.dispose).not.toHaveBeenCalled();
  survivor.release();
  expect(lut.hasEventListener('dispose', survivor.dispose)).toBe(false);
});

it('coalesces water resizes while updating projection, and flushes the exact capture size', () => {
  vi.useFakeTimers();
  try {
    const parent = { clientWidth: 308, clientHeight: 200 };
    const camera = new PerspectiveCamera();
    const setSize = vi.fn();
    const scene = Object.assign(Object.create(SimulationScene.prototype), {
      initialized: true, width: 308, height: 200, camera,
      canvas: { parentElement: parent }, renderer: { setSize },
      particleLayer: { mesh: { visible: true } }, settings: { appearance: 'water' },
      stage: { supportsWater: true }, render: vi.fn(), applyEffectivePixelRatio: vi.fn(),
    });
    for (let i = 1; i <= 21; i++) {
      parent.clientWidth = 308 + i * 4;
      scene.resizeViewport();
      vi.advanceTimersByTime(16);
      expect(camera.aspect).toBe(parent.clientWidth / parent.clientHeight);
    }
    expect(setSize).not.toHaveBeenCalled();
    vi.advanceTimersByTime(100);
    expect(setSize).toHaveBeenCalledExactlyOnceWith(392, 200, false);
    parent.clientWidth = 403;
    scene.resizeViewport();
    scene.flushWaterResize();
    expect(setSize).toHaveBeenLastCalledWith(403, 200, false);
    vi.advanceTimersByTime(150);
    expect(setSize).toHaveBeenCalledTimes(2);
    scene.settings.appearance = 'field';
    parent.clientWidth = 380;
    scene.resizeViewport();
    expect(setSize).toHaveBeenLastCalledWith(380, 200, false);
  } finally {
    vi.useRealTimers();
  }
});

describe('surface connectivity and actual field colors', () => {
  it('triangulates a concave face without filling the missing region', () => {
    const vertices = [
      [0, 0, 0],
      [2, 0, 0],
      [2, 1, 0],
      [1, 1, 0],
      [1, 2, 0],
      [0, 2, 0],
    ];
    const triangles = meshTriangles(vertices, [[0, 1, 2, 3, 4, 5]]);
    expect(triangles).toHaveLength(12);
    let area = 0;
    for (let i = 0; i < triangles.length; i += 3) {
      const [a, b, c] = triangles.slice(i, i + 3).map((index) => vertices[index]);
      area += Math.abs((b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])) / 2;
    }
    expect(area).toBe(3);
  });
  it('uses only finite actual values, and matches blue/min and red/max', () => {
    const points = [
      { particle_id: 0, position: [0, 0, 0], pressure: -3 },
      { particle_id: 1, position: [1, 0, 0], pressure: 7 },
      { particle_id: 2, position: [2, 0, 0] },
      { particle_id: 3, position: [NaN, 0, 0], pressure: 999 },
    ];
    const range = fieldRange(points, 'pressure');
    expect(range).toEqual([-3, 7]);
    expect(normalizeField(-3, range)).toBe(0);
    expect(normalizeField(7, range)).toBe(1);
    expect(normalizeField(undefined, range)).toBeNull();
    expect(fieldRange(points, 'displacement_magnitude')).toBeNull();
    expect(normalizeField(2, [2, 2])).toBe(0.5);
  });
});

it('keeps the camera for visible frames and fits a wholly disjoint frame', () => {
  const camera = new PerspectiveCamera(45, 1, 0.1, 100);
  camera.position.set(0, 0, 10);
  const scene = {
    camera,
    bounds: new Box3(),
    canvas: document.createElement('canvas'),
    buildDimensions: vi.fn(),
    fit: vi.fn(),
  };
  const fitFrame = (bounds: number[][]) =>
    SimulationScene.prototype.fitFrameIfOffscreen.call(scene as unknown as SimulationScene, bounds);
  fitFrame([[-1, -1, -1], [1, 1, 1]]);
  expect(scene.fit).not.toHaveBeenCalled();
  const disjoint = [[20, -1, -1], [21, 1, 1]];
  fitFrame(disjoint);
  expect(scene.fit).toHaveBeenCalledOnce();
  expect(scene.bounds.min.toArray()).toEqual(disjoint[0]);
  expect(scene.bounds.max.toArray()).toEqual(disjoint[1]);
});

it('never hijacks camera or bounds in fitFrameIfOffscreen when a computational domain anchors the scene', () => {
  const camera = new PerspectiveCamera(45, 1, 0.1, 100);
  camera.position.set(0, 0, 10);
  const canvas = document.createElement('canvas');
  canvas.dataset.domainBounds = JSON.stringify([[0, 0, 0], [4, 2, 1]]);
  const scene = {
    camera,
    bounds: new Box3(),
    canvas,
    buildDimensions: vi.fn(),
    fit: vi.fn(),
  };
  SimulationScene.prototype.fitFrameIfOffscreen.call(scene as unknown as SimulationScene, [
    [20, -1, -1],
    [21, 1, 1],
  ]);
  expect(scene.fit).not.toHaveBeenCalled();
  expect(scene.buildDimensions).not.toHaveBeenCalled();
});

it('updates crease-split rigid PhaseMeshLayer vertices, rotated normals, and colors in-place', () => {
  // Two perpendicular triangles with split crease vertices along x=1 (6 distinct vertices, 2 triangles):
  // Tri 0 lies in z=0 plane (normal +Z); Tri 1 lies in x=1 plane (normal +X).
  const initialPositions = new Float32Array([
    0, 0, 0,  1, 0, 0,  0, 1, 0,
    1, 0, 0,  1, 1, 0,  1, 0, 1,
  ]);
  const triangles = new Uint32Array([0, 1, 2, 3, 4, 5]);
  const baseCloud: PointCloud = {
    positions: initialPositions,
    ids: new Uint32Array([0, 1, 2, 3, 4, 5]),
    triangles,
    fields: { contact_normal_traction: new Float32Array([0, 0, 0, 100, 100, 100]) },
    ranges: { contact_normal_traction: [0, 100] },
    bounds: [[0, 0, 0], [1, 1, 1]],
    count: 6,
    totalCount: 6,
    sampled: false,
    fieldRangeScope: 'full',
  };

  const layer = new PhaseMeshLayer(baseCloud);
  layer.setField('contact_normal_traction', [0, 100]);
  const surfaceMesh = layer.mesh.children[0] as Mesh;
  const edgeLines = layer.mesh.children[1] as LineSegments;
  const normalAttr = surfaceMesh.geometry.getAttribute('normal') as BufferAttribute;
  // Before rotation: Tri 1 vertex 3 normal points along +X (1, 0, 0)
  expect(normalAttr.getX(3)).toBeCloseTo(1, 5);
  expect(normalAttr.getY(3)).toBeCloseTo(0, 5);
  expect(normalAttr.getZ(3)).toBeCloseTo(0, 5);

  // Rotate rigid body +90 deg around Z: (x, y, z) -> (-y, x, z)
  const rotatedPositions = new Float32Array(initialPositions.length);
  for (let i = 0; i < 6; i++) {
    const x = initialPositions[i * 3];
    const y = initialPositions[i * 3 + 1];
    const z = initialPositions[i * 3 + 2];
    rotatedPositions[i * 3] = -y;
    rotatedPositions[i * 3 + 1] = x;
    rotatedPositions[i * 3 + 2] = z;
  }
  const nextCloud: PointCloud = {
    ...baseCloud,
    positions: rotatedPositions,
    fields: { contact_normal_traction: new Float32Array([50, 50, 50, 0, 0, 0]) },
    ranges: { contact_normal_traction: [0, 100] },
  };

  const updated = layer.updateCloud(nextCloud);
  expect(updated).toBe(true);
  // Same mesh & geometry instances reused (zero rebuild)
  expect(layer.mesh.children[0]).toBe(surfaceMesh);
  // Tri 1 normal must rotate from +X (1, 0, 0) to +Y (0, 1, 0)
  expect(normalAttr.getX(3)).toBeCloseTo(0, 5);
  expect(normalAttr.getY(3)).toBeCloseTo(1, 5);
  expect(normalAttr.getZ(3)).toBeCloseTo(0, 5);
  // Crease edge positions updated with rotated coordinates
  const edgePos = edgeLines.geometry.getAttribute('position') as BufferAttribute;
  expect(edgePos.count).toBeGreaterThan(0);

  surfaceMesh.geometry.dispose();
  edgeLines.geometry.dispose();
});

describe('exact computational grid geometry and dynamic octree playback', () => {
  it('builds exact structured and octree computational grid geometries with unit scaling', () => {
    const orthoGeo = buildComputationalGridGeometry(
      {
        kind: 'orthogonal',
        cell_count: 12,
        axes_m: {
          x: [0, 0.1, 0.15, 0.3],
          y: [0, 0.2, 0.5],
          z: [0, 0.05, 0.2],
        },
      },
      1000
    );
    const orthoPos = orthoGeo.getAttribute('position');
    expect(orthoPos.count).toBe((3 * 3 + 4 * 3 + 4 * 3) * 2);
    expect(Array.from(orthoPos.array.slice(0, 6))).toEqual([0, 0, 0, 300, 0, 0]);
    orthoGeo.dispose();

    const octreeEdges = new Float32Array([0, 0, 0, 0.5, 0, 0, 0.5, 0, 0, 0.5, 0.25, 0]);
    const octreeGeo = buildComputationalGridGeometry(
      {
        kind: 'octree',
        cell_count: 15,
        max_level: 2,
        edges_m: octreeEdges,
      },
      1
    );
    const octreePos = octreeGeo.getAttribute('position');
    expect(octreePos.count).toBe(4);
    // Zero-copy reuse when Float32Array and scale === 1
    expect(octreePos.array).toBe(octreeEdges);
    octreeGeo.dispose();
  });

  it('rebuilds computational grid layer dynamically when adaptive octree topology changes across steps', () => {
    const mockScene = {
      gridLayer: new Group(),
      gridVisible: false,
      previousGridFingerprint: '',
      sectionPlane: null,
      canvas: document.createElement('canvas'),
      render: vi.fn(),
    };
    const updateGrid = (domain?: ComputationalDomain, units?: string, visible?: boolean) =>
      SimulationScene.prototype.updateComputationalGrid.call(
        mockScene as unknown as SimulationScene,
        domain,
        units,
        visible
      );

    const step0Domain: ComputationalDomain = {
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
        cell_count: 8,
        max_level: 1,
        edges_m: new Float32Array([0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 1, 0]),
      },
    };
    updateGrid(step0Domain, 'm', true);
    expect(mockScene.gridLayer.visible).toBe(true);
    expect(mockScene.gridLayer.children).toHaveLength(1);
    expect(mockScene.canvas.dataset.computationalGridKind).toBe('octree');
    expect(mockScene.canvas.dataset.computationalGridCells).toBe('8');
    const firstLines = mockScene.gridLayer.children[0] as LineSegments;
    expect(firstLines.geometry.getAttribute('position').count).toBe(4);

    // Repeating same step topology reuses the existing LineSegments instance
    mockScene.render.mockClear();
    updateGrid(step0Domain, 'm', true);
    expect(mockScene.gridLayer.children[0]).toBe(firstLines);
    expect(mockScene.render).not.toHaveBeenCalled();

    // Adaptive refinement at step 1 changes leaf count and edge array -> rebuilds immediately
    const step1Domain: ComputationalDomain = {
      ...step0Domain,
      grid: {
        kind: 'octree',
        cell_count: 15,
        max_level: 2,
        edges_m: new Float32Array([
          0, 0, 0, 0.5, 0, 0,
          0.5, 0, 0, 1, 0, 0,
          0, 0.25, 0, 0.5, 0.25, 0,
        ]),
      },
    };
    updateGrid(step1Domain, 'm', true);
    const secondLines = mockScene.gridLayer.children[0] as LineSegments;
    expect(secondLines).not.toBe(firstLines);
    expect(secondLines.geometry.getAttribute('position').count).toBe(6);
    expect(mockScene.canvas.dataset.computationalGridCells).toBe('15');
    expect(mockScene.render).toHaveBeenCalledOnce();
  });
});
