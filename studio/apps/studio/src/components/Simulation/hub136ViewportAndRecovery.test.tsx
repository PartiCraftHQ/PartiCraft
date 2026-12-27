import * as THREE from 'three';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { IntlTestWrapper } from '../../i18n/test-utils';
import type { CadDocument, CadReply, CadRequest } from '../../geometry/precisionCad';
import { resolveDocumentIconKind } from '../Geometry/ModelTreeIcons';
import { PrecisionCadModelTree, formatDocumentName } from '../Geometry/PrecisionCadModelTree';
import { CadScene } from '../Geometry/PrecisionCadViewport';
import { computeEntityInspection } from '../Geometry/cadEntityStats';
import { resolveCadTriangleColors } from '../Geometry/cadViewStyles';
import { buildGridSectionSliceGeometry } from '../Viewport/gridSectionSlice';
import { isOctreeInstancedGrid, OctreeInstancedGrid } from '../Viewport/OctreeInstancedGrid';
import { buildBoundaryPortsGroup, type BoundaryPort } from './boundaryPorts';
import { FieldLegend } from './FieldLegend';
import { FluidSurfaceRenderer } from './FluidSurfaceRenderer';
import { IndependentResultPreview } from './IndependentResultPreview';
import { cloudFromPoints, ParticleCloudLayer } from './ParticleCloudLayer';
import { PhaseMeshLayer } from './PhaseMeshLayer';
import {
  buildComputationalGridGeometry,
  SimulationScene,
} from './SimulationScene';
import type {
  ComputationalDomain,
  ParticleFrame,
  RigidBody,
} from './simulationClient';
import { DEFAULT_VIEW_SETTINGS } from './viewSettings';
import { formatScaleNumber } from './viewerColors';

vi.mock('./renderCapabilities', async (importOriginal) => {
  const actual = await importOriginal<typeof import('./renderCapabilities')>();
  return {
    ...actual,
    createResilientWebGLRenderer: vi.fn((canvas: HTMLCanvasElement) => ({
      domElement: canvas,
      localClippingEnabled: true,
      autoClear: true,
      shadowMap: { enabled: true, type: THREE.PCFShadowMap, autoUpdate: true, needsUpdate: false },
      info: { memory: { geometries: 0, textures: 0 } },
      capabilities: { isWebGL2: true, maxTextureSize: 4096 },
      extensions: { has: () => true },
      getContext: () => ({
        isContextLost: () => false,
        getParameter: () => 4096,
        getExtension: () => null,
        checkFramebufferStatus: () => 0x8cd5,
        FRAMEBUFFER: 0x8d40,
        FRAMEBUFFER_COMPLETE: 0x8cd5,
      }),
      getPixelRatio: () => 1,
      setPixelRatio: vi.fn(),
      setSize: vi.fn(),
      setClearColor: vi.fn(),
      getClearColor: vi.fn((target: THREE.Color) => target.setHex(0xffffff)),
      getClearAlpha: vi.fn(() => 1),
      getRenderTarget: vi.fn(() => null),
      setRenderTarget: vi.fn(),
      getDrawingBufferSize: vi.fn((target: THREE.Vector2) => target.set(800, 600)),
      clearDepth: vi.fn(),
      setViewport: vi.fn(),
      render: vi.fn(),
      dispose: vi.fn(),
      forceContextLoss: vi.fn(),
    })),
    probeWebGLCapabilities: vi.fn(() => ({
      isWebGL2: true,
      supportsFloatColorBuffer: true,
      supportsHalfFloatColorBuffer: true,
      supportsFragDepth: true,
      supportsWater: true,
      fluidDepthType: THREE.FloatType,
      isSoftwareRenderer: false,
      maxTextureSize: 4096,
    })),
  };
});

class MockResizeObserver {
  observe = vi.fn();
  unobserve = vi.fn();
  disconnect = vi.fn();
}

const originalResizeObserver = globalThis.ResizeObserver;
const originalElectron = window.electron;

function createMountedCanvas(width = 800, height = 600): {
  host: HTMLDivElement;
  canvas: HTMLCanvasElement;
} {
  const host = document.createElement('div');
  Object.defineProperty(host, 'clientWidth', { value: width, configurable: true });
  Object.defineProperty(host, 'clientHeight', { value: height, configurable: true });
  const canvas = document.createElement('canvas');
  Object.defineProperty(canvas, 'clientWidth', { value: width, configurable: true });
  Object.defineProperty(canvas, 'clientHeight', { value: height, configurable: true });
  canvas.getBoundingClientRect = () =>
    ({
      left: 0,
      top: 0,
      right: width,
      bottom: height,
      width,
      height,
      x: 0,
      y: 0,
      toJSON: () => ({}),
    }) as DOMRect;
  host.appendChild(canvas);
  document.body.appendChild(host);
  return { host, canvas };
}

beforeEach(() => {
  localStorage.clear();
  globalThis.ResizeObserver = MockResizeObserver as unknown as typeof ResizeObserver;
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockImplementation(((kind: string) => {
    if (kind === '2d') {
      return {
        font: '',
        fillStyle: '',
        strokeStyle: '',
        textAlign: 'left',
        textBaseline: 'alphabetic',
        imageSmoothingEnabled: true,
        imageSmoothingQuality: 'high',
        measureText: (text: string) => ({ width: text.length * 12 }),
        setTransform: vi.fn(),
        clearRect: vi.fn(),
        fillRect: vi.fn(),
        strokeRect: vi.fn(),
        fillText: vi.fn(),
        drawImage: vi.fn(),
        save: vi.fn(),
        restore: vi.fn(),
        beginPath: vi.fn(),
        closePath: vi.fn(),
        moveTo: vi.fn(),
        lineTo: vi.fn(),
        arc: vi.fn(),
        roundRect: vi.fn(),
        fill: vi.fn(),
        stroke: vi.fn(),
        strokeText: vi.fn(),
        scale: vi.fn(),
        translate: vi.fn(),
        createLinearGradient: () => ({ addColorStop: vi.fn() }),
        createRadialGradient: () => ({ addColorStop: vi.fn() }),
      } as unknown as CanvasRenderingContext2D;
    }
    return null;
  }) as typeof HTMLCanvasElement.prototype.getContext);
});

afterEach(() => {
  cleanup();
  document.body.innerHTML = '';
  window.electron = originalElectron;
  globalThis.ResizeObserver = originalResizeObserver;
  vi.restoreAllMocks();
});

describe('HUB-136 Task 1: UTM floating-origin [520000, 3100000, 120] m full-layer duality & <=10km zero-regression', () => {
  const UTM_OFFSET: [number, number, number] = [520000, 3100000, 120];

  it('aligns particles, PhaseMeshLayer, RigidBodyLayer, octree leaf_boxes_m, axes_m slice, and boundaryPorts within < 1e-4 m at UTM coordinates', () => {
    const { canvas } = createMountedCanvas();
    const scene = new SimulationScene(canvas);
    try {
      const solidWorld = [
        [520000.1234, 3100000.5678, 120.9012],
        [520002.3456, 3100004.7891, 121.2345],
      ];
      const rigidTriWorld = [
        [520000.25, 3100001.125, 120.5],
        [520001.25, 3100001.125, 120.5],
        [520000.25, 3100002.125, 120.5],
      ];
      // MPB1 <f4 buffers already have UTM_OFFSET subtracted on the host
      const solidLocalF32 = new Float32Array(
        solidWorld.flatMap((p) => [p[0]! - UTM_OFFSET[0], p[1]! - UTM_OFFSET[1], p[2]! - UTM_OFFSET[2]])
      );
      const rigidLocalF32 = new Float32Array(
        rigidTriWorld.flatMap((p) => [p[0]! - UTM_OFFSET[0], p[1]! - UTM_OFFSET[1], p[2]! - UTM_OFFSET[2]])
      );
      const leafBoxesLocalF32 = new Float32Array([
        0.0, 0.0, 0.0, 0.05, 0.05, 0.05,
        0.05, 0.0, 0.0, 0.05, 0.05, 0.05,
      ]);

      const utmInletPort: BoundaryPort = {
        id: 'utm_inlet',
        role: 'inlet',
        center_m: [520000.5, 3100001.5, 121.0],
        bounds_m: [520000.4, 3100001.4, 121.0, 520000.6, 3100001.6, 121.0],
        arrow: {
          origin_m: [520000.5, 3100001.5, 121.0],
          direction: [0, 0, -1],
          length_m: 0.4,
        },
        mesh: {
          vertices: [
            [520000.4, 3100001.4, 121.0],
            [520000.6, 3100001.4, 121.0],
            [520000.6, 3100001.6, 121.0],
            [520000.4, 3100001.6, 121.0],
          ],
          triangles: [
            [0, 1, 2],
            [0, 2, 3],
          ],
        },
      };

      const domain: ComputationalDomain = {
        solver: 'mpm',
        source: 'input',
        units: 'm',
        bounding_box: [
          [520000.0, 3100000.0, 120.0],
          [520003.0, 3100005.0, 122.0],
        ],
        fixed_planes: [],
        outlet_planes: [],
        boundary_ports: [utmInletPort],
        grid: {
          kind: 'octree',
          origin_offset_m: UTM_OFFSET,
          leaf_count: 2,
          cell_count: 2,
          max_level: 1,
          axes_m: {
            x: [520000, 520001, 520002, 520003],
            y: [3100000, 3100002.5, 3100005],
            z: [120, 121, 122],
          },
          leaf_boxes_m: leafBoxesLocalF32,
        },
      };

      const externalRigidBodies: RigidBody[] = [
        {
          body_id: 1,
          name: 'utm_pile',
          local_center_m: [520001.0, 3100002.0, 120.5],
          vertices: [
            [520001.0, 3100002.0, 120.5],
            [520001.5, 3100002.0, 120.5],
            [520001.0, 3100002.5, 120.5],
          ],
          faces: [[0, 1, 2]],
        },
      ];

      const frame: ParticleFrame = {
        origin_offset_m: UTM_OFFSET,
        bounding_box: [
          [520000.1234, 3100000.5678, 120.5],
          [520002.3456, 3100004.7891, 121.2345],
        ],
        computational_domain: domain,
        points: [],
        rigid_poses: [
          {
            body_id: 1,
            name: 'utm_pile',
            center_m: [520001.015, 3100002.025, 120.505],
            rotation: [
              [1, 0, 0],
              [0, 1, 0],
              [0, 0, 1],
            ],
          },
        ],
        phases: {
          solid: {
            origin_offset_m: UTM_OFFSET,
            phase: 'solid',
            label: 'Solid',
            totalCount: 2,
            bounding_box: [solidWorld[0]!, solidWorld[1]!],
            fields: [{ key: 'pressure', label: 'Pressure', unit: 'Pa' }],
            ranges: { pressure: [100, 200] },
            cloud: {
              originOffsetM: UTM_OFFSET,
              positions: solidLocalF32,
              ids: new Uint32Array([0, 1]),
              fields: { pressure: new Float32Array([100, 200]) },
              ranges: { pressure: [100, 200] },
              bounds: [
                [0.1234, 0.5678, 0.9012],
                [2.3456, 4.7891, 1.2345],
              ],
              count: 2,
              totalCount: 2,
            },
          },
          rigid: {
            origin_offset_m: UTM_OFFSET,
            phase: 'rigid',
            label: 'Rigid',
            representation: 'mesh',
            totalCount: 3,
            bounding_box: [
              [520000.25, 3100001.125, 120.5],
              [520001.25, 3100002.125, 120.5],
            ],
            fields: [],
            ranges: {},
            cloud: {
              originOffsetM: UTM_OFFSET,
              positions: rigidLocalF32,
              ids: new Uint32Array([0, 1, 2]),
              triangles: new Uint32Array([0, 1, 2]),
              representation: 'mesh',
              fields: {},
              ranges: {},
              bounds: [
                [0.25, 1.125, 0.5],
                [1.25, 2.125, 0.5],
              ],
              count: 3,
              totalCount: 3,
            },
          },
        },
      };

      scene.setDisplaySettings({
        ...DEFAULT_VIEW_SETTINGS,
        sectionEnabled: true,
        sectionAxis: 'x',
        sectionPosition: 0.01,
      });
      scene.update(undefined, frame, undefined, true, 'solid', domain, 'm', externalRigidBodies, true);
      scene.updateComputationalGrid(domain, 'm', true);

      // 1. Internal Three.js scene bounds localized to [0..3, 0..5, 0..2], while public getSectionBounds() & 3D ruler ticks expose true UTM world coordinates
      expect(scene['bounds'].min.x).toBeCloseTo(0, 5);
      expect(scene['bounds'].min.y).toBeCloseTo(0, 5);
      expect(scene['bounds'].min.z).toBeCloseTo(0, 5);
      expect(scene['bounds'].max.x).toBeCloseTo(3, 5);
      expect(scene['bounds'].max.y).toBeCloseTo(5, 5);
      expect(scene['bounds'].max.z).toBeCloseTo(2, 5);

      const secBounds = scene.getSectionBounds();
      expect(secBounds).not.toBeNull();
      expect(secBounds!.min[0]).toBeCloseTo(520000, 5);
      expect(secBounds!.min[1]).toBeCloseTo(3100000, 5);
      expect(secBounds!.min[2]).toBeCloseTo(120, 5);
      expect(secBounds!.max[0]).toBeCloseTo(520003, 5);
      expect(secBounds!.max[1]).toBeCloseTo(3100005, 5);
      expect(secBounds!.max[2]).toBeCloseTo(122, 5);

      const xRulerSprites = scene['dimensions'].children[0]?.children.filter(
        (obj): obj is THREE.Sprite => obj instanceof THREE.Sprite
      ) ?? [];
      const xTickLabels = xRulerSprites.map((s) => s.name);
      expect(xTickLabels).toEqual(['520000', '520000.75', '520001.5', '520002.25', '520003']);

      // 2. Solid ParticleCloudLayer & Rigid PhaseMeshLayer reconstruct world coords within < 1e-4 m
      const solidLayer = scene['phaseLayers'].solid as ParticleCloudLayer;
      const solidAttr = solidLayer.mesh.geometry.getAttribute('position') as THREE.BufferAttribute;
      expect(Math.abs(solidAttr.getX(0) + UTM_OFFSET[0] - solidWorld[0]![0]!)).toBeLessThan(1e-4);
      expect(Math.abs(solidAttr.getY(0) + UTM_OFFSET[1] - solidWorld[0]![1]!)).toBeLessThan(1e-4);
      expect(Math.abs(solidAttr.getZ(0) + UTM_OFFSET[2] - solidWorld[0]![2]!)).toBeLessThan(1e-4);

      const phaseRigidLayer = scene['phaseLayers'].rigid as PhaseMeshLayer;
      const phaseRigidMesh = phaseRigidLayer.mesh.children[0] as THREE.Mesh;
      const phaseRigidAttr = phaseRigidMesh.geometry.getAttribute('position') as THREE.BufferAttribute;
      expect(Math.abs(phaseRigidAttr.getX(1) + UTM_OFFSET[0] - rigidTriWorld[1]![0]!)).toBeLessThan(1e-4);
      expect(Math.abs(phaseRigidAttr.getY(2) + UTM_OFFSET[1] - rigidTriWorld[2]![1]!)).toBeLessThan(1e-4);

      // 3. External RigidBodyLayer pose shifted in float64 to exact local space (< 1e-4 m)
      const extRigidMesh = scene['rigidLayer'].group.getObjectByName('utm_pile') as THREE.Mesh;
      expect(extRigidMesh).toBeInstanceOf(THREE.Mesh);
      const v0WorldInScene = new THREE.Vector3()
        .fromBufferAttribute(extRigidMesh.geometry.getAttribute('position'), 1)
        .applyMatrix4(extRigidMesh.matrixWorld);
      expect(Math.abs(v0WorldInScene.x + UTM_OFFSET[0] - 520001.515)).toBeLessThan(1e-4);
      expect(Math.abs(v0WorldInScene.y + UTM_OFFSET[1] - 3100002.025)).toBeLessThan(1e-4);
      expect(Math.abs(v0WorldInScene.z + UTM_OFFSET[2] - 120.505)).toBeLessThan(1e-4);

      // 4. OctreeInstancedGrid gets residualOrigin = [0, 0, 0] (zero double-subtraction!)
      const octreeObj = scene['gridLayer'].children[0] as OctreeInstancedGrid;
      expect(isOctreeInstancedGrid(octreeObj)).toBe(true);
      expect(octreeObj.userData.octreeOrigin).toEqual([0, 0, 0]);
      // 2D section slice at x = 0.03 intersects the first 0.05 m leaf -> 4 rectangle segments = 8 vertices
      expect(scene['sectionSliceLayer'].visible).toBe(true);
      const sliceLines = scene['sectionSliceLayer'].children[0] as THREE.LineSegments;
      expect(sliceLines.geometry.getAttribute('position').count).toBe(8);

      // 5. Structured axes_m grid & section slice subtract sceneOrigin without precision loss
      const structuredDomain: ComputationalDomain = {
        ...domain,
        grid: {
          kind: 'uniform',
          cell_count: 12,
          axes_m: {
            x: [520000, 520001, 520002, 520003],
            y: [3100000, 3100002.5, 3100005],
            z: [120, 121, 122],
          },
        },
      };
      scene.updateComputationalGrid(structuredDomain, 'm', true);
      const structGridLines = scene['gridLayer'].children[0] as THREE.LineSegments;
      const structPos = structGridLines.geometry.getAttribute('position') as THREE.BufferAttribute;
      expect(Math.abs(structPos.getX(0) + UTM_OFFSET[0] - 520000)).toBeLessThan(1e-4);
      expect(Math.abs(structPos.getY(0) + UTM_OFFSET[1] - 3100000)).toBeLessThan(1e-4);
      const structSlice = scene['sectionSliceLayer'].children[0] as THREE.LineSegments;
      const structSlicePos = structSlice.geometry.getAttribute('position') as THREE.BufferAttribute;
      expect(Math.abs(structSlicePos.getY(0) + UTM_OFFSET[1] - 3100000)).toBeLessThan(1e-4);

      // 6. BoundaryPorts surface & arrow shaft/cone localized with zero shaft-cone detachment
      const portsGroup = scene['boundaryPortsGroup']!;
      expect(portsGroup).toBeInstanceOf(THREE.Group);
      portsGroup.updateWorldMatrix(true, true);
      const shaft = portsGroup.getObjectByName('boundary-port-arrow-shaft') as THREE.LineSegments;
      const cone = portsGroup.getObjectByName('boundary-port-arrow-head') as THREE.Mesh;
      const shaftStart = new THREE.Vector3()
        .fromBufferAttribute(shaft.geometry.getAttribute('position'), 0)
        .applyMatrix4(shaft.matrixWorld);
      const shaftTip = new THREE.Vector3()
        .fromBufferAttribute(shaft.geometry.getAttribute('position'), 1)
        .applyMatrix4(shaft.matrixWorld);
      const coneCenter = new THREE.Vector3().setFromMatrixPosition(cone.matrixWorld);
      expect(Math.abs(shaftStart.x + UTM_OFFSET[0] - 520000.5)).toBeLessThan(1e-4);
      expect(Math.abs(shaftStart.y + UTM_OFFSET[1] - 3100001.5)).toBeLessThan(1e-4);
      expect(Math.abs(shaftStart.z + UTM_OFFSET[2] - 121.0)).toBeLessThan(1e-4);
      // Cone center lies strictly collinear along -Z from shaftStart with < 1e-6 m lateral error
      expect(Math.abs(coneCenter.x - shaftTip.x)).toBeLessThan(1e-6);
      expect(Math.abs(coneCenter.y - shaftTip.y)).toBeLessThan(1e-6);
      expect(coneCenter.z).toBeLessThan(shaftStart.z);
    } finally {
      scene.dispose();
    }
  });

  it('keeps arrow shaft and cone head locked together even when buildBoundaryPortsGroup is called directly at raw UTM coordinates', () => {
    const group = buildBoundaryPortsGroup(
      [
        {
          id: 'raw_utm_port',
          role: 'inlet',
          center_m: [520000.123, 3100000.456, 120.789],
          bounds_m: [520000.0, 3100000.3, 120.789, 520000.2, 3100000.6, 120.789],
          arrow: {
            origin_m: [520000.123, 3100000.456, 120.789],
            direction: [0, 0, -1],
            length_m: 0.25,
          },
        },
      ],
      { scale: 1 }
    );
    group.updateWorldMatrix(true, true);
    const arrowGroup = group.getObjectByName('boundary-port-arrow') as THREE.Group;
    const shaft = arrowGroup.getObjectByName('boundary-port-arrow-shaft') as THREE.LineSegments;
    const cone = arrowGroup.getObjectByName('boundary-port-arrow-head') as THREE.Mesh;
    const shaftPos = shaft.geometry.getAttribute('position') as THREE.BufferAttribute;
    // Shaft local start is exact (0,0,0) inside arrowGroup, eliminating Float32 vs Object3D drift
    expect([shaftPos.getX(0), shaftPos.getY(0), shaftPos.getZ(0)]).toEqual([0, 0, 0]);
    expect(cone.position.x).toBeCloseTo(0, 7);
    expect(cone.position.y).toBeCloseTo(0, 7);
    expect(cone.position.z).toBeCloseTo(-(0.25 - 0.25 * 0.28 * 0.5), 6);
  });

  it('subtracts origin in gridSectionSlice axes_m and edges branches and preserves <= 10 km zero-offset behavior', () => {
    const axesSlice = buildGridSectionSliceGeometry({
      kind: 'orthogonal',
      axes_m: {
        x: [520000, 520001, 520002],
        y: [3100000, 3100001.5, 3100003],
        z: [120, 121],
      },
      edgeScale: 1,
      origin: UTM_OFFSET,
      axisIndex: 0,
      coord: 0.5,
    });
    expect(axesSlice).not.toBeNull();
    const aPos = axesSlice!.getAttribute('position') as THREE.BufferAttribute;
    for (let i = 0; i < aPos.count; i++) {
      expect(aPos.getX(i)).toBeCloseTo(0.5, 5);
      expect(aPos.getY(i)).toBeGreaterThanOrEqual(-1e-5);
      expect(aPos.getY(i)).toBeLessThanOrEqual(3 + 1e-5);
    }
    axesSlice!.dispose();

    const worldCubeEdges = [
      520000, 3100000, 120, 520001, 3100000, 120,
      520000, 3100001, 120, 520001, 3100001, 120,
      520000, 3100000, 121, 520001, 3100000, 121,
      520000, 3100001, 121, 520001, 3100001, 121,
      520000, 3100000, 120, 520000, 3100001, 120,
      520001, 3100000, 120, 520001, 3100001, 120,
      520000, 3100000, 121, 520000, 3100001, 121,
      520001, 3100000, 121, 520001, 3100001, 121,
      520000, 3100000, 120, 520000, 3100000, 121,
      520001, 3100000, 120, 520001, 3100000, 121,
      520000, 3100001, 120, 520000, 3100001, 121,
      520001, 3100001, 120, 520001, 3100001, 121,
    ];
    const edgesSlice = buildGridSectionSliceGeometry({
      kind: 'octree',
      edges: worldCubeEdges,
      edgeScale: 1,
      origin: UTM_OFFSET,
      axisIndex: 0,
      coord: 0.5,
    });
    expect(edgesSlice).not.toBeNull();
    expect(edgesSlice!.getAttribute('position').count).toBe(8);
    edgesSlice!.dispose();

    // <= 10 km zero-offset bit-exact check
    const rawEdges = new Float32Array([0, 0, 0, 1, 0, 0]);
    const nearOriginGrid = buildComputationalGridGeometry(
      { kind: 'octree', origin_offset_m: [0, 0, 0], edges_m: rawEdges },
      1,
      [0, 0, 0]
    );
    expect(nearOriginGrid.getAttribute('position').array).toBe(rawEdges);
    nearOriginGrid.dispose();
  });

  it('computes FluidSurfaceRenderer blur step from true fluid boundingSphere center instead of (0,0,0)', () => {
    const fluidRenderer = new FluidSurfaceRenderer(THREE.FloatType, true);
    const mockGlRenderer = {
      autoClear: true,
      shadowMap: { autoUpdate: true },
      getRenderTarget: () => null,
      setRenderTarget: vi.fn(),
      getClearColor: (target: THREE.Color) => target.setHex(0x000000),
      getClearAlpha: () => 1,
      setClearColor: vi.fn(),
      render: vi.fn(),
    } as unknown as THREE.WebGLRenderer;
    const bgTarget = new THREE.WebGLRenderTarget(200, 200);

    // Fluid cloud centered around (500, 0, 0) while layer.mesh.position stays (0, 0, 0)
    const offsetCloud = cloudFromPoints([
      { particle_id: 1, position: [499.9, 0, 0] },
      { particle_id: 2, position: [500.1, 0, 0] },
    ]);
    const layer = new ParticleCloudLayer(offsetCloud, 0.05, true);
    // Force computeBoundingSphere path by clearing cached boundingSphere
    layer.mesh.geometry.boundingSphere = null;

    const camera = new THREE.PerspectiveCamera(45, 1, 0.1, 2000);
    // Camera is only 1.2 m away from the fluid cloud at (500, 0, 0), NOT 501.2 m away from (0, 0, 0)!
    camera.position.set(501.2, 0, 0);
    camera.lookAt(500, 0, 0);
    camera.updateProjectionMatrix();
    camera.updateMatrixWorld(true);

    const stepWidths: number[] = [];
    const origPass = fluidRenderer['pass'].bind(fluidRenderer);
    vi.spyOn(fluidRenderer as unknown as { pass: typeof origPass }, 'pass').mockImplementation(
      (r, mat, dest) => {
        if (mat === fluidRenderer['blur']) {
          const sx = (mat.uniforms.stepUV.value as THREE.Vector2).x;
          if (sx > 0) stepWidths.push(sx * 200);
        }
        origPass(r, mat, dest);
      }
    );

    fluidRenderer.render(mockGlRenderer, layer, camera, bgTarget, null, 2.0, true, {
      scale: 1,
      blurPasses: 1,
    });
    // At 1.2 m distance, projectedRadius >> 2.3 px -> step > 1.5 (would have clamped to 1.0 if measured to (0,0,0) at 501.2 m!)
    expect(stepWidths.length).toBeGreaterThan(0);
    expect(stepWidths[0]!).toBeGreaterThan(2.5);

    bgTarget.dispose();
    fluidRenderer.dispose();
  });
});

describe('HUB-136 Task 2: surface_mesh document type & PrecisionCadViewport >10 km origin refresh', () => {
  it('renders surface_mesh in PrecisionCadModelTree, formatDocumentName, resolveDocumentIconKind, and entity inspection', () => {
    const surfaceDoc: CadDocument = {
      id: 'doc-stl-hull',
      revision: 1,
      unit: 'mm',
      name: 'ImpactorHull',
      model_type: 'surface_mesh',
      parameters: {
        role_tag: 'hull_body',
        surface_mode: 'solid_boundary',
        is_closed: true,
        features: [{ id: 'hull_body', kind: 'brep', label: 'ImpactorHull', phase: 'rigid' }],
      },
    };
    const fallbackSurfaceDoc: CadDocument = {
      id: 'doc-obj-slope',
      revision: 1,
      unit: 'mm',
      model_type: 'surface_mesh',
      parameters: {
        features: [{ id: 'slope_mesh', kind: 'brep', label: 'RockSlopeMesh', phase: 'solid' }],
      },
    };

    expect(formatDocumentName(surfaceDoc, 'Feature model', 0)).toBe('ImpactorHull');
    expect(formatDocumentName(fallbackSurfaceDoc, 'Feature model', 1)).toBe('RockSlopeMesh');
    expect(resolveDocumentIconKind(surfaceDoc)).toBe('brep');

    const mesh = {
      vertices: [
        [0, 0, 0],
        [1000, 0, 0],
        [0, 1000, 0],
      ],
      triangles: [[0, 1, 2]],
      face_ids: ['hull_body:face:0'],
    };
    const triColors = resolveCadTriangleColors(mesh, surfaceDoc, 'by_modeling');
    expect(triColors).toHaveLength(1);
    const inspection = computeEntityInspection({
      mesh,
      bodyKeys: ['body:0'],
      rawTriIdx: 0,
      document: surfaceDoc,
      resolveFaceLabel: (id) => id,
      fallbackBodyLabel: 'Body',
    });
    expect(inspection?.bodyLabel).toBe('ImpactorHull');

    render(
      <PrecisionCadModelTree
        documents={[surfaceDoc, fallbackSurfaceDoc]}
        document={surfaceDoc}
        mesh={mesh}
        working={false}
        datasets={[]}
        selectedDatasetPath=""
        layers={null}
        showBody={true}
        onSelectDocument={vi.fn()}
        onToggleBody={vi.fn()}
        onToggleGrid={vi.fn()}
        onToggleSolidParticles={vi.fn()}
        onToggleFluidParticles={vi.fn()}
        onIsolatePhase={vi.fn()}
        onShowAllLayers={vi.fn()}
        onParticlesOnly={vi.fn()}
      />,
      { wrapper: IntlTestWrapper }
    );

    fireEvent.click(screen.getByRole('combobox', { name: 'Model tree' }));
    expect(screen.getAllByText('ImpactorHull').length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText('RockSlopeMesh')).toBeInTheDocument();
  });

  it('keeps CadScene origin & camera stable for <=10 km edits, and refreshes origin + fit(true) when same documentId shifts >10 km', () => {
    const { canvas } = createMountedCanvas();
    const scene = new CadScene(canvas, vi.fn(), vi.fn());
    const fitSpy = vi.spyOn(scene, 'fit');
    try {
      const baseMesh = {
        vertices: [
          [0, 0, 0],
          [100, 0, 0],
          [0, 100, 0],
        ],
        triangles: [[0, 1, 2]],
        face_ids: ['f0'],
      };
      scene.replace(baseMesh, { documentId: 'doc-1', revision: 1 });
      expect(scene['origin']).toEqual([0, 0, 0]);
      expect(fitSpy).toHaveBeenCalledTimes(1);

      // Revision 2: small 500 m (500,000 mm <= 1e7 mm) shift on same documentId -> origin & camera preserved
      const nearShiftMesh = {
        vertices: [
          [500_000, 0, 0],
          [500_100, 0, 0],
          [500_000, 100, 0],
        ],
        triangles: [[0, 1, 2]],
        face_ids: ['f0'],
      };
      scene.replace(nearShiftMesh, { documentId: 'doc-1', revision: 2 });
      expect(scene['origin']).toEqual([0, 0, 0]);
      expect(fitSpy).toHaveBeenCalledTimes(1);

      // Revision 3: UTM shift (520 km = 5.2e8 mm > 1e7 mm) on same documentId -> refreshes origin & calls fit(true)
      const utmShiftMesh = {
        vertices: [
          [520_000_000, 3_100_000_000, 120_000],
          [520_000_125.5, 3_100_000_000, 120_000],
          [520_000_000, 3_100_000_075.25, 120_000],
        ],
        triangles: [[0, 1, 2]],
        face_ids: ['f0'],
      };
      scene.replace(utmShiftMesh, { documentId: 'doc-1', revision: 3 });
      expect(scene['origin']).toEqual([520_000_000, 3_100_000_000, 120_000]);
      expect(fitSpy).toHaveBeenCalledTimes(2);
      expect(fitSpy).toHaveBeenLastCalledWith(true);

      const pos = scene['data']!.geometry.getAttribute('position') as THREE.BufferAttribute;
      expect(pos.getX(1)).toBeCloseTo(125.5, 4);
      expect(pos.getY(2)).toBeCloseTo(75.25, 4);
    } finally {
      scene.dispose();
    }
  });
});

describe('HUB-136 Task 3: webglcontextlost -> webglcontextrestored full-chain self-healing', () => {
  it('clears "WebGL 上下文已丢失。" alert and restores drawn state automatically when context is restored', async () => {
    const framePath = 'results/imported-recover/frames/step-000000.json';
    const requestMock = vi.fn(async (_dir: string, _sid: string, req: CadRequest): Promise<CadReply> => {
      if (req.action === 'get_result_frame') {
        return {
          ok: true,
          result: {
            result_frame: {
              source_path: framePath,
              step: 0,
              time: 0.0,
              time_unit: 's',
              total_points: 2,
              points: [],
              ranges: { pressure: [10, 20] },
              fields: [{ key: 'pressure', label: 'Pressure', unit: 'Pa' }],
              bounding_box: [
                [0, 0, 0],
                [1, 1, 1],
              ],
              phases: {
                solid: {
                  phase: 'solid',
                  label: 'Solid',
                  total_points: 2,
                  bounding_box: [
                    [0, 0, 0],
                    [1, 1, 1],
                  ],
                  positions: [0.1, 0.2, 0.3, 0.4, 0.5, 0.6],
                  particle_ids: [0, 1],
                  scalars: { pressure: [10, 20] },
                  ranges: { pressure: [10, 20] },
                  fields: [{ key: 'pressure', label: 'Pressure', unit: 'Pa' }],
                },
              },
            },
          },
        };
      }
      throw new Error(`Unexpected action: ${req.action}`);
    });

    window.electron = {
      ...originalElectron,
      precisionCad: {
        available: async () => true,
        independent: async () => true,
        importResults: async () => null,
        request: requestMock,
      },
    } as unknown as typeof originalElectron;

    const { container } = render(
      <IndependentResultPreview
        directory="/workspace"
        sessionId="sess-recover"
        series={{
          kind: 'unified-dual-phase',
          frames: [{ path: framePath, name: 'step-000000', step: 0, time: 0 }],
        }}
        onSeries={vi.fn()}
      >
        <span />
      </IndependentResultPreview>,
      { wrapper: IntlTestWrapper }
    );

    const section = await screen.findByTestId('independent-vtu-result');
    await waitFor(() => {
      expect(section.getAttribute('data-rendered-path')).toBe(framePath);
    });
    expect(screen.queryByRole('alert')).toBeNull();

    const canvas = container.querySelector('canvas')!;
    expect(canvas).toBeInstanceOf(HTMLCanvasElement);

    // 1. Trigger WebGL context loss -> alert appears & rendered-path clears
    act(() => {
      const lostEvt = new Event('webglcontextlost', { cancelable: true });
      canvas.dispatchEvent(lostEvt);
    });
    await waitFor(() => {
      expect(screen.getByRole('alert')).toHaveTextContent('WebGL 上下文已丢失。');
    });
    expect(section.getAttribute('data-rendered-path')).toBeNull();

    // 2. Trigger WebGL context restore -> alert automatically clears & rendered-path self-heals!
    act(() => {
      canvas.dispatchEvent(new Event('webglcontextrestored'));
    });
    await waitFor(() => {
      expect(screen.queryByRole('alert')).toBeNull();
      expect(section.getAttribute('data-rendered-path')).toBe(framePath);
    });
  });
});

describe('HUB-136 Task 4: Vector SVG scalar colors, boundaryPorts separation, micro/high-baseline ticks & cloudFromPoints NaN guard', () => {
  it('exports vector SVG with scalar-colored particle circles, #94a3b8 NaN fallback, and dedicated boundary-ports layer', () => {
    const { canvas } = createMountedCanvas(640, 480);
    const scene = new SimulationScene(canvas);
    try {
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
        boundary_ports: [
          {
            id: 'inlet_1',
            role: 'inlet',
            center_m: [0.5, 0.5, 1.0],
            bounds_m: [0.4, 0.4, 1.0, 0.6, 0.6, 1.0],
            arrow: {
              origin_m: [0.5, 0.5, 1.0],
              direction: [0, 0, -1],
              length_m: 0.2,
            },
          },
        ],
      };

      const frame: ParticleFrame = {
        bounding_box: [
          [0, 0, 0],
          [1, 1, 1],
        ],
        computational_domain: domain,
        points: [],
        phases: {
          solid: {
            phase: 'solid',
            label: 'Solid',
            totalCount: 3,
            fields: [{ key: 'pressure', label: 'Pressure', unit: 'Pa' }],
            ranges: { pressure: [0, 100] },
            cloud: {
              positions: new Float32Array([0.2, 0.5, 0.5, 0.5, 0.5, 0.5, 0.8, 0.5, 0.5]),
              ids: new Uint32Array([0, 1, 2]),
              fields: { pressure: new Float32Array([0, Number.NaN, 100]) },
              ranges: { pressure: [0, 100] },
              bounds: [
                [0, 0, 0],
                [1, 1, 1],
              ],
              count: 3,
              totalCount: 3,
            },
          },
        },
      };

      scene.setPhaseOptions('solid', {
        visible: true,
        field: 'pressure',
        palette: 'rainbow',
        opacity: 1,
        uniformColor: false,
        range: [0, 100],
      });
      scene.update(undefined, frame, undefined, true, 'solid', domain, 'm');

      const svg = scene.exportSvg({ mode: 'vector' });
      expect(svg).toContain('id="particles"');
      expect(svg).toContain('id="domain-box"');
      expect(svg).toContain('id="boundary-ports"');

      // Rainbow min (0 -> #0000ff -> quantized #0000f8), max (100 -> #ff0000 -> quantized #f80000),
      // and NaN ([0.58, 0.64, 0.72] -> quantized #90a0b8) must all appear as distinct particle fills!
      const particlesMatch = /<g id="particles">([\s\S]*?)<\/g>\s*<g id="domain-box">/.exec(svg);
      expect(particlesMatch).not.toBeNull();
      const particlesBlock = particlesMatch![1]!;
      expect(particlesBlock).toContain('fill="#0000f8"');
      expect(particlesBlock).toContain('fill="#f80000"');
      expect(particlesBlock).toContain('fill="#90a0b8"');
      expect(particlesBlock).not.toContain('fill="#f59e0b"');

      // Domain box must NOT contain cyan boundary-port strokes (#0ea5e9), which belong solely in boundary-ports
      const domainMatch = /<g id="domain-box">([\s\S]*?)<\/g>/.exec(svg);
      const portMatch = /<g id="boundary-ports">([\s\S]*?)<\/g>/.exec(svg);
      expect(domainMatch![1]).not.toContain('#0ea5e9');
      expect(portMatch![1]).toContain('#0ea5e9');
    } finally {
      scene.dispose();
    }
  });

  it('formats micro-span [0, 5e-7] and high-baseline [101325.0, 101325.4] scale ticks distinctly without collapsing', () => {
    // 1. Micro-strain [0, 5e-7]
    const microSpan = 5e-7;
    expect(formatScaleNumber(0, microSpan)).toBe('0');
    expect(formatScaleNumber(2.5e-7, microSpan)).toBe('2.5e-7');
    expect(formatScaleNumber(5e-7, microSpan)).toBe('5e-7');

    // 2. High-baseline hydrostatic / atmospheric pressure [101325.0, 101325.4]
    const atmSpan = 0.4;
    const tMin = formatScaleNumber(101325.0, atmSpan);
    const tMid = formatScaleNumber(101325.2, atmSpan);
    const tMax = formatScaleNumber(101325.4, atmSpan);
    expect(tMin).toBe('101325');
    expect(tMid).toBe('101325.2');
    expect(tMax).toBe('101325.4');
    expect(new Set([tMin, tMid, tMax]).size).toBe(3);

    // 3. FieldLegend component renders distinct ticks for [101325.0, 101325.4]
    const atmFrame: ParticleFrame = {
      points: [],
      ranges: { pressure: [101325.0, 101325.4] },
    };
    render(
      <FieldLegend frame={atmFrame} field="pressure" label="Pressure" unit="Pa" />,
      { wrapper: IntlTestWrapper }
    );
    expect(screen.getByText('101325')).toBeInTheDocument();
    expect(screen.getByText('101325.2')).toBeInTheDocument();
    expect(screen.getByText('101325.4')).toBeInTheDocument();
  });

  it('guards cloudFromPoints against NaN, ±Infinity, and null values without polluting ranges or bounds', () => {
    const mixed = cloudFromPoints([
      { particle_id: 1, position: [0, 0, 0], pressure: 300, velocity_magnitude: Number.NaN },
      { particle_id: 2, position: [1, 2, 3], pressure: Number.NaN, velocity_magnitude: Number.POSITIVE_INFINITY },
      { particle_id: 3, position: [2, 4, 6], pressure: Number.POSITIVE_INFINITY, velocity_magnitude: Number.NEGATIVE_INFINITY },
      {
        particle_id: 4,
        position: [3, 6, 9],
        pressure: null as unknown as number,
        velocity_magnitude: Number.NaN,
      },
      { particle_id: 5, position: [4, 8, 12], pressure: 350, velocity_magnitude: Number.NaN },
    ]);

    expect(mixed.ranges.pressure).toEqual([300, 350]);
    expect(Number.isNaN(mixed.fields.pressure![1]!)).toBe(true);
    expect(Number.isNaN(mixed.fields.pressure![3]!)).toBe(true);
    // All non-finite field falls back to [0, 0] instead of [Infinity, -Infinity]
    expect(mixed.ranges.velocity_magnitude).toEqual([0, 0]);
    expect(mixed.bounds).toEqual([
      [0, 0, 0],
      [4, 8, 12],
    ]);
  });
});
