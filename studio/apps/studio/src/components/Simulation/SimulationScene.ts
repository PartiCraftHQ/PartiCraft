import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import type {
  ComputationalDomain,
  ComputationalGrid,
  ParticleFrame,
  PhaseParticleData,
  RigidBody,
  SimulationGeometry,
} from './simulationClient';
import { RigidBodyLayer } from './RigidBodyLayer';
import {
  domainBounds,
  domainGridScale,
  domainMetersScale,
  hasDomainGrid,
  modelBounds,
} from './computationalDomain';
import {
  boundaryPortsFingerprint,
  buildBoundaryPortsGroup,
  disposeBoundaryPortsGroup,
} from './boundaryPorts';
import {
  ParticleCloudLayer,
  cloudFromPoints,
  estimateParticleRadius,
} from './ParticleCloudLayer';
import { PhaseMeshLayer } from './PhaseMeshLayer';
import type { PointCloud } from './pointCloud';
import { connectedSurface } from './surfaceSelection';
import { FIELD_COLORS, formatScaleNumber, getPalette, normalizeField, type PaletteId } from './viewerColors';
import { PresentationStage } from './PresentationStage';
import { createBackgroundTexture } from './backgroundStyles';
import {
  AdaptiveRenderController,
  createResilientWebGLRenderer,
  probeWebGLCapabilities,
  registerCanvasRender,
  subscribeGpuRenderSettings,
} from './renderCapabilities';
import {
  DEFAULT_VIEW_SETTINGS,
  type BackgroundStyle,
  type ViewSettings,
} from './viewSettings';
import {
  INTERACTIVE_PARTICLE_THRESHOLD,
  allocatePhaseBudgets,
  computeInteractiveParticleBudget,
} from './interactiveLod';
import {
  computeSafeCapturePixelRatio,
  type ScreenshotScale,
  type SvgExportMode,
} from '../../utils/screenshotSettings';
import {
  buildGridSectionSliceGeometry,
  createGridSectionSliceMaterial,
} from '../Viewport/gridSectionSlice';
import {
  SECTION_CAP_RENDER_ORDER_BASE,
  SECTION_GUIDE_RENDER_ORDER,
  SECTION_PHASE_CAP_RENDER_ORDER_BASE,
  SECTION_SLICE_RENDER_ORDER,
  SectionStencilCapController,
  type SectionStencilCapEntry,
} from '../Viewport/sectionStencilCap';
import {
  OctreeInstancedGrid,
  computeOctreeLeafOpacity,
  isOctreeInstancedGrid,
} from '../Viewport/OctreeInstancedGrid';
import {
  exportViewportToSvg,
  type SvgLegendSpec,
  type SvgParticleCloudInput,
} from '../Viewport/viewportSvgExporter';
export type { ViewSettings } from './viewSettings';

export type SurfaceMode = 'wireframe' | 'translucent' | 'solid';
export type PhaseName = 'solid' | 'water';
export type RenderPhaseKey = 'solid' | 'rigid' | 'water';
const RENDER_PHASE_KEYS: readonly RenderPhaseKey[] = ['solid', 'rigid', 'water'];

/**
 * Three r186 shares one DFG_LUT across contexts, but WebGLTextures registers a
 * separate disposal callback per context. Observe only this renderer's first
 * upload. Between get(texture) and get(texture.source), initTexture installs
 * its callback synchronously. Never dispatch dispose to the other viewports.
 */
export function trackRendererDfgLut(renderer: THREE.WebGLRenderer): () => void {
  const properties = renderer.properties;
  if (!properties?.get) return () => {};
  type DisposeListener = (event: { type: 'dispose'; target: THREE.Texture }) => void;
  type Lut = THREE.Texture & { _listeners?: { dispose?: DisposeListener[] } };
  const get = properties.get;
  let lut: Lut | undefined;
  let previous: DisposeListener[] = [];
  let owned: DisposeListener | undefined;
  const observe = (object: unknown) => {
    if (lut && object === lut.source) {
      owned = lut._listeners?.dispose?.find((listener) => !previous.includes(listener));
      previous = [];
      properties.get = get;
    } else if (!lut && (object as THREE.DataTexture)?.isDataTexture &&
        (object as THREE.DataTexture).name === 'DFG_LUT') {
      lut = object as Lut;
      previous = lut._listeners?.dispose?.slice() ?? [];
    }
    return get(object);
  };
  properties.get = observe;
  return () => {
    if (properties.get === observe) properties.get = get;
    if (lut && owned && lut.hasEventListener('dispose', owned)) {
      owned.call(lut, { type: 'dispose', target: lut });
    }
    owned = undefined;
    lut = undefined;
    previous = [];
  };
}

export interface PhaseRenderOptions {
  visible: boolean;
  field?: string;
  palette?: PaletteId | string;
  opacity?: number;
  uniformColor?: boolean;
  range?: [number, number] | null;
}

const FOV = 38;
const AXIS_COLORS = [0xdc2626, 0x16a34a, 0x2563eb];

function textSprite(label: string, color: string, height: number, depthTest = false) {
  const canvas = document.createElement('canvas');
  const context = canvas.getContext('2d')!;
  const pixelRatio = Math.min(Math.max(window.devicePixelRatio || 1, 1), 4);
  const fontSize = 48;
  const font = `${fontSize}px Georgia, "Times New Roman", "Noto Serif SC", serif`;
  context.font = font;
  const logicalWidth = Math.ceil(context.measureText(label).width) + 16;
  const logicalHeight = 64;
  // Dimension labels and the XYZ orientation are part of the scene rather
  // than HTML. Render their source texture at device-pixel resolution so the
  // same sharp glyphs survive water mode and video/GIF compositing.
  canvas.width = Math.ceil(logicalWidth * pixelRatio);
  canvas.height = Math.ceil(logicalHeight * pixelRatio);
  context.setTransform(pixelRatio, 0, 0, pixelRatio, 0, 0);
  context.font = font;
  context.textAlign = 'center';
  context.textBaseline = 'middle';
  context.fillStyle = color;
  context.imageSmoothingEnabled = true;
  context.fillText(label, logicalWidth / 2, logicalHeight / 2);
  const map = new THREE.CanvasTexture(canvas);
  map.colorSpace = THREE.SRGBColorSpace;
  map.minFilter = THREE.LinearFilter;
  map.magFilter = THREE.LinearFilter;
  map.needsUpdate = true;
  const sprite = new THREE.Sprite(new THREE.SpriteMaterial({ map, depthTest, toneMapped: false }));
  sprite.name = label;
  sprite.scale.set((height * logicalWidth) / logicalHeight, height, 1);
  return sprite;
}

export function meshTriangles(vertices: number[][], faces: number[][]): number[] {
  return faces.flatMap((face) => {
    if (face.length < 3 || face.some((index) => !vertices[index])) return [];
    if (face.length === 3) return face;
    // Project the polygon onto its strongest normal plane, then use the native
    // triangulator (a fan would incorrectly fill concave faces).
    const normal = new THREE.Vector3();
    face.forEach((index, i) => {
      const a = vertices[index],
        b = vertices[face[(i + 1) % face.length]];
      normal.x += (a[1] - b[1]) * (a[2] + b[2]);
      normal.y += (a[2] - b[2]) * (a[0] + b[0]);
      normal.z += (a[0] - b[0]) * (a[1] + b[1]);
    });
    const drop = [Math.abs(normal.x), Math.abs(normal.y), Math.abs(normal.z)];
    const axis = drop.indexOf(Math.max(...drop));
    const contour = face.map((index) => {
      const coordinates = vertices[index].filter((_, i) => i !== axis);
      return new THREE.Vector2(coordinates[0], coordinates[1]);
    });
    return THREE.ShapeUtils.triangulateShape(contour, []).flatMap((triangle) =>
      triangle.map((i) => face[i])
    );
  });
}

function disposeGroup(group: THREE.Group) {
  group.traverse((object) => {
    if (isOctreeInstancedGrid(object)) {
      object.dispose();
      return;
    }
    const mesh = object as THREE.Mesh;
    mesh.geometry?.dispose();
    if (mesh.material) {
      const materials = Array.isArray(mesh.material) ? mesh.material : [mesh.material];
      materials.forEach((material) => {
        (material as THREE.SpriteMaterial).map?.dispose();
        material.dispose();
      });
    }
  });
  group.clear();
}

const MAX_SCENE_GRID_SPANNING_LINES = 150_000;

function normalizeOriginTriple(
  raw: readonly number[] | undefined | null
): [number, number, number] | null {
  if (
    Array.isArray(raw) &&
    raw.length >= 3 &&
    Number.isFinite(raw[0]) &&
    Number.isFinite(raw[1]) &&
    Number.isFinite(raw[2])
  ) {
    return [Number(raw[0]), Number(raw[1]), Number(raw[2])];
  }
  return null;
}

function resolveMetersToSceneScale(domain?: ComputationalDomain, units?: string): number {
  return domainMetersScale(domain, units) ?? (units === 'mm' ? 1000 : units === 'cm' ? 100 : 1);
}

function shiftBoundsBox(
  box: number[][] | undefined,
  origin: readonly [number, number, number]
): number[][] | undefined {
  if (!box || box.length < 2 || box[0]!.length < 3 || box[1]!.length < 3) return box;
  if (origin[0] === 0 && origin[1] === 0 && origin[2] === 0) return box;
  return [
    [box[0]![0]! - origin[0], box[0]![1]! - origin[1], box[0]![2]! - origin[2]],
    [box[1]![0]! - origin[0], box[1]![1]! - origin[1], box[1]![2]! - origin[2]],
  ];
}

function localizeCloudBounds(
  cloud: PointCloud,
  origin: readonly [number, number, number]
): number[][] {
  if (origin[0] === 0 && origin[1] === 0 && origin[2] === 0) return cloud.bounds;
  const shifted = shiftBoundsBox(cloud.bounds, origin) ?? cloud.bounds;
  if (
    cloud.count > 0 &&
    cloud.positions.length >= 3 &&
    Number.isFinite(cloud.positions[0]) &&
    Number.isFinite(cloud.positions[1]) &&
    Number.isFinite(cloud.positions[2]) &&
    Array.isArray(cloud.bounds) &&
    cloud.bounds.length >= 2 &&
    cloud.bounds[0]!.every(Number.isFinite) &&
    cloud.bounds[1]!.every(Number.isFinite)
  ) {
    const px = cloud.positions[0]!;
    const py = cloud.positions[1]!;
    const pz = cloud.positions[2]!;
    const rawDist = Math.hypot(
      px - (cloud.bounds[0]![0]! + cloud.bounds[1]![0]!) * 0.5,
      py - (cloud.bounds[0]![1]! + cloud.bounds[1]![1]!) * 0.5,
      pz - (cloud.bounds[0]![2]! + cloud.bounds[1]![2]!) * 0.5
    );
    const shiftedDist = Math.hypot(
      px - (shifted[0]![0]! + shifted[1]![0]!) * 0.5,
      py - (shifted[0]![1]! + shifted[1]![1]!) * 0.5,
      pz - (shifted[0]![2]! + shifted[1]![2]!) * 0.5
    );
    return shiftedDist < rawDist ? shifted : cloud.bounds;
  }
  return shifted;
}

const SVG_NONFINITE_RGB: readonly [number, number, number] = [0.58, 0.64, 0.72];

function buildSvgScalarColors(
  values: Float32Array | undefined,
  count: number,
  range: [number, number] | null | undefined,
  stopsHex: readonly string[]
): Float32Array | undefined {
  if (
    !values ||
    count <= 0 ||
    !range ||
    !Number.isFinite(range[0]) ||
    !Number.isFinite(range[1])
  ) {
    return undefined;
  }
  const stops = stopsHex.map((hex) => new THREE.Color(hex));
  const segments = stops.length - 1;
  const colors = new Float32Array(count * 3);
  const tmp = new THREE.Color();
  for (let i = 0; i < count; i++) {
    const raw = i < values.length ? values[i]! : Number.NaN;
    const t = normalizeField(raw, range);
    const base = i * 3;
    if (t === null) {
      colors[base] = SVG_NONFINITE_RGB[0];
      colors[base + 1] = SVG_NONFINITE_RGB[1];
      colors[base + 2] = SVG_NONFINITE_RGB[2];
    } else {
      if (segments <= 0) {
        tmp.copy(stops[0] ?? new THREE.Color('#38bdf8'));
      } else {
        const scaled = Math.max(0, Math.min(1, t)) * segments;
        const idx = Math.min(segments - 1, Math.floor(scaled));
        tmp.copy(stops[idx]!).lerp(stops[idx + 1]!, scaled - idx);
      }
      colors[base] = tmp.r;
      colors[base + 1] = tmp.g;
      colors[base + 2] = tmp.b;
    }
  }
  return colors;
}

export function buildComputationalGridGeometry(
  grid: ComputationalGrid,
  scale = 1,
  axisOrigin: readonly number[] = [0, 0, 0]
): THREE.BufferGeometry {
  const ox = axisOrigin[0] ?? 0;
  const oy = axisOrigin[1] ?? 0;
  const oz = axisOrigin[2] ?? 0;
  if (grid.kind === 'octree' && grid.edges_m && grid.edges_m.length >= 6) {
    const raw = grid.edges_m;
    const usable = raw.length - (raw.length % 6);
    const gox = (grid.origin_offset_m?.[0] ?? 0) * scale;
    const goy = (grid.origin_offset_m?.[1] ?? 0) * scale;
    const goz = (grid.origin_offset_m?.[2] ?? 0) * scale;
    const rOff = [ox - gox, oy - goy, oz - goz];
    const hasResidual = rOff[0] !== 0 || rOff[1] !== 0 || rOff[2] !== 0;
    let positions: Float32Array;
    if (raw instanceof Float32Array && scale === 1 && !hasResidual && usable === raw.length) {
      positions = raw;
    } else {
      positions = new Float32Array(usable);
      for (let i = 0; i < usable; i++) {
        positions[i] = raw[i]! * scale - rOff[i % 3]!;
      }
    }
    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute('position', new THREE.BufferAttribute(positions, 3));
    return geometry;
  }

  const axes = grid.axes_m;
  if (!axes || axes.x.length < 2 || axes.y.length < 2 || axes.z.length < 2) {
    return new THREE.BufferGeometry();
  }
  const xs = axes.x;
  const ys = axes.y;
  const zs = axes.z;
  const nx = xs.length;
  const ny = ys.length;
  const nz = zs.length;
  const x0 = xs[0]! * scale - ox;
  const x1 = xs[nx - 1]! * scale - ox;
  const y0 = ys[0]! * scale - oy;
  const y1 = ys[ny - 1]! * scale - oy;
  const z0 = zs[0]! * scale - oz;
  const z1 = zs[nz - 1]! * scale - oz;

  const totalSpanning = ny * nz + nx * nz + nx * ny;
  if (totalSpanning <= MAX_SCENE_GRID_SPANNING_LINES) {
    const positions = new Float32Array(totalSpanning * 6);
    let ptr = 0;
    for (let j = 0; j < ny; j++) {
      const y = ys[j]! * scale - oy;
      for (let k = 0; k < nz; k++) {
        const z = zs[k]! * scale - oz;
        positions[ptr++] = x0;
        positions[ptr++] = y;
        positions[ptr++] = z;
        positions[ptr++] = x1;
        positions[ptr++] = y;
        positions[ptr++] = z;
      }
    }
    for (let i = 0; i < nx; i++) {
      const x = xs[i]! * scale - ox;
      for (let k = 0; k < nz; k++) {
        const z = zs[k]! * scale - oz;
        positions[ptr++] = x;
        positions[ptr++] = y0;
        positions[ptr++] = z;
        positions[ptr++] = x;
        positions[ptr++] = y1;
        positions[ptr++] = z;
      }
    }
    for (let i = 0; i < nx; i++) {
      const x = xs[i]! * scale - ox;
      for (let j = 0; j < ny; j++) {
        const y = ys[j]! * scale - oy;
        positions[ptr++] = x;
        positions[ptr++] = y;
        positions[ptr++] = z0;
        positions[ptr++] = x;
        positions[ptr++] = y;
        positions[ptr++] = z1;
      }
    }
    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute('position', new THREE.BufferAttribute(positions, 3));
    return geometry;
  }

  const boundaryCount = 2 * (ny + nz) + 2 * (nx + nz) + 2 * (nx + ny);
  const positions = new Float32Array(boundaryCount * 6);
  let ptr = 0;
  const pushSeg = (ax: number, ay: number, az: number, bx: number, by: number, bz: number) => {
    positions[ptr++] = ax;
    positions[ptr++] = ay;
    positions[ptr++] = az;
    positions[ptr++] = bx;
    positions[ptr++] = by;
    positions[ptr++] = bz;
  };
  for (let j = 0; j < ny; j++) {
    const y = ys[j]! * scale - oy;
    pushSeg(x0, y, z0, x1, y, z0);
    pushSeg(x0, y, z1, x1, y, z1);
  }
  for (let k = 0; k < nz; k++) {
    const z = zs[k]! * scale - oz;
    pushSeg(x0, y0, z, x1, y0, z);
    pushSeg(x0, y1, z, x1, y1, z);
  }
  for (let i = 0; i < nx; i++) {
    const x = xs[i]! * scale - ox;
    pushSeg(x, y0, z0, x, y1, z0);
    pushSeg(x, y0, z1, x, y1, z1);
  }
  for (let k = 0; k < nz; k++) {
    const z = zs[k]! * scale - oz;
    pushSeg(x0, y0, z, x0, y1, z);
    pushSeg(x1, y0, z, x1, y1, z);
  }
  for (let i = 0; i < nx; i++) {
    const x = xs[i]! * scale - ox;
    pushSeg(x, y0, z0, x, y0, z1);
    pushSeg(x, y1, z0, x, y1, z1);
  }
  for (let j = 0; j < ny; j++) {
    const y = ys[j]! * scale - oy;
    pushSeg(x0, y, z0, x0, y, z1);
    pushSeg(x1, y, z0, x1, y, z1);
  }
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute('position', new THREE.BufferAttribute(positions.subarray(0, ptr), 3));
  return geometry;
}

export function computeSceneGridFingerprint(
  grid: ComputationalGrid,
  scale: number,
  axisOrigin: readonly number[] = [0, 0, 0]
): string {
  const leafLen = grid.leaf_boxes_m?.length ?? 0;
  const eLen = grid.edges_m?.length ?? 0;
  const ox = axisOrigin[0] ?? 0;
  const oy = axisOrigin[1] ?? 0;
  const oz = axisOrigin[2] ?? 0;
  const usesLocalBuffer = leafLen >= 6 || (grid.kind === 'octree' && eLen >= 6);
  const effOx = usesLocalBuffer ? ox - (grid.origin_offset_m?.[0] ?? 0) * scale : ox;
  const effOy = usesLocalBuffer ? oy - (grid.origin_offset_m?.[1] ?? 0) * scale : oy;
  const effOz = usesLocalBuffer ? oz - (grid.origin_offset_m?.[2] ?? 0) * scale : oz;
  const offTag = `off:${effOx},${effOy},${effOz}`;
  if (grid.topology_digest) {
    return `${grid.kind}|${grid.leaf_count ?? grid.cell_count ?? 0}|${grid.max_level ?? 0}|leaf:${leafLen}|edge:${eLen}|${scale}|${offTag}|digest:${grid.topology_digest}`;
  }
  let sample = '';
  if (leafLen >= 6 && grid.leaf_boxes_m) {
    const sampleCount = Math.min(16, leafLen);
    const parts: number[] = [];
    for (let i = 0; i < sampleCount; i += 1) {
      const idx =
        sampleCount === 1
          ? 0
          : Math.min(leafLen - 1, Math.floor((i * (leafLen - 1)) / (sampleCount - 1)));
      parts.push(grid.leaf_boxes_m[idx]!);
    }
    sample = `leaf:${parts.join(':')}`;
  } else if (eLen >= 6 && grid.edges_m) {
    const sampleCount = Math.min(16, eLen);
    const parts: number[] = [];
    for (let i = 0; i < sampleCount; i += 1) {
      const idx =
        sampleCount === 1 ? 0 : Math.min(eLen - 1, Math.floor((i * (eLen - 1)) / (sampleCount - 1)));
      parts.push(grid.edges_m[idx]!);
    }
    sample = parts.join(':');
  } else if (grid.axes_m) {
    sample = `${grid.axes_m.x.length},${grid.axes_m.y.length},${grid.axes_m.z.length}:${grid.axes_m.x[0]}:${grid.axes_m.x[grid.axes_m.x.length - 1]}`;
  }
  return `${grid.kind}|${grid.leaf_count ?? grid.cell_count ?? 0}|${grid.max_level ?? 0}|leaf:${leafLen}|edge:${eLen}|${scale}|${offTag}|${sample}`;
}

function computeSceneGridOpacity(grid: ComputationalGrid): number {
  if (grid.kind === 'octree') {
    const edgeCount = (grid.edges_m?.length ?? 0) / 6;
    if (edgeCount <= 4000) return 0.44;
    if (edgeCount >= 60_000) return 0.24;
    return 0.44 - 0.2 * ((edgeCount - 4000) / 56_000);
  }
  const nx = grid.axes_m?.x.length ?? 0;
  const ny = grid.axes_m?.y.length ?? 0;
  const nz = grid.axes_m?.z.length ?? 0;
  const spanning = ny * nz + nx * nz + nx * ny;
  if (spanning <= 600) return 0.44;
  if (spanning >= 20_000) return 0.22;
  return 0.44 - 0.22 * ((spanning - 600) / 19_400);
}

/** The rendering layer owns no solver state. All geometry and fields come from the public API. */
export class SimulationScene {
  private renderer: THREE.WebGLRenderer;
  private releaseDfgLut: () => void;
  private scene = new THREE.Scene();
  private camera: THREE.PerspectiveCamera | THREE.OrthographicCamera = new THREE.PerspectiveCamera(
    FOV,
    1,
    0.001,
    10000
  );
  private controls: OrbitControls;
  private content = new THREE.Group();
  private rigidLayer = new RigidBodyLayer();
  private fittedRigids = false;
  private domainLayer = new THREE.Group();
  private domainOutline: THREE.Box3Helper | null = null;
  private boundaryPortsGroup: THREE.Group | null = null;
  private gridLayer = new THREE.Group();
  private sectionSliceLayer = new THREE.Group();
  private sceneOrigin: [number, number, number] = [0, 0, 0];
  private hasExplicitFrameOrigin = false;
  private localMeshVertices: number[][] = [];
  private activeField: string | undefined;
  private lastGrid: {
    grid: ComputationalGrid;
    scale: number;
    axisOrigin: [number, number, number];
    residualOrigin: [number, number, number];
  } | null = null;
  private lastGridDomain: ComputationalDomain | undefined;
  private lastGridUnits: string | undefined;
  private gridVisible = false;
  private previousGridFingerprint = '';
  private previousDomainKey = '';
  private lockedParticleRadius: number | null = null;
  private dimensions = new THREE.Group();
  private dimensionAxes: Array<{ group: THREE.Group; start: THREE.Vector3; end: THREE.Vector3 }> =
    [];
  private orientationScene = new THREE.Scene();
  private orientation = new THREE.Group();
  private orientationCamera = new THREE.OrthographicCamera(-1.65, 1.65, 1.65, -1.65, 0.1, 10);
  private bounds = new THREE.Box3();
  private light = new THREE.DirectionalLight(0xffffff, 2.15);
  private spotLight = new THREE.SpotLight(0xffffff, 2.4, 0, Math.PI / 4.2, 0.56, 0);
  private rimLight = new THREE.DirectionalLight(0xdbeafe, 0.85);
  private ambient = new THREE.HemisphereLight(0xf8fafc, 0x4b5563, 1.35);
  private stage: PresentationStage;
  private settings = { ...DEFAULT_VIEW_SETTINGS };
  private surfaceMode: SurfaceMode = 'solid';
  private activeCloud: PointCloud | null = null;
  private particleLayer: ParticleCloudLayer | null = null;
  private phaseLayers: Partial<Record<RenderPhaseKey, ParticleCloudLayer | PhaseMeshLayer>> = {};
  private phaseClouds: Partial<Record<RenderPhaseKey, PointCloud>> = {};
  private phaseOptions: Record<RenderPhaseKey, PhaseRenderOptions> = {
    solid: { visible: true, palette: 'rainbow', opacity: 1.0, uniformColor: false },
    rigid: { visible: true, palette: 'cividis', opacity: 1.0, uniformColor: true },
    water: { visible: true, palette: 'cool_warm', opacity: 1.0, uniformColor: false },
  };
  private lastShowParticles = true;
  private previousFrame: ParticleFrame | null = null;
  private renderRequest = 0;
  private interactionTimer: ReturnType<typeof setTimeout> | undefined;
  private interacting = false;
  private interactionMoved = false;
  private interactiveSimplified = false;
  private frameTimes: number[] = [];
  private lastDrawTime = 0;
  private initialView: {
    position: THREE.Vector3;
    target: THREE.Vector3;
    halfHeight: number;
  } | null = null;
  private background = '#ffffff';
  private backgroundStyle: BackgroundStyle = 'solid';
  private backgroundTexture: THREE.Texture | null = null;
  private orientationBottomOffset = 8;
  private observer: ResizeObserver;
  private waterResizeTimer?: ReturnType<typeof setTimeout>;
  private initialized = false;
  private width = 1;
  private height = 1;
  private disposed = false;
  onRenderError?: (cause: unknown) => void;
  onContextRestored?: () => void;
  private contextLost = false;
  private motionOutline: THREE.Box3Helper | null = null;
  private surfaceMesh: THREE.Mesh | null = null;
  private contourLines: THREE.LineSegments | null = null;
  private sourceGeometry: SimulationGeometry | undefined;
  private triangleFaces: number[] = [];
  private highlights = new THREE.Group();
  private selection = new THREE.Group();
  private sectionGuide = new THREE.Group();
  private sectionPlane: THREE.Plane | null = null;
  private surfaceSectionCap: SectionStencilCapController | null = null;
  private surfaceSectionCapEntry: SectionStencilCapEntry | null = null;
  private surfaceSectionCapGeometry: THREE.BufferGeometry | null = null;
  private selectedFaces: number[] = [];
  private pointerStart: { x: number; y: number; button: number } | null = null;
  private fitTimer: ReturnType<typeof setTimeout> | undefined;
  private initialFitUntil = 0;
  private adaptiveController: AdaptiveRenderController;
  private unregisterCanvasRender: () => void;
  private unsubscribeGpuSettings: () => void;
  private supportsFragDepth = true;
  private lastAppliedPixelRatio = 0;
  private capturePixelRatioOverride: number | null = null;
  private updatingControls = false;
  private readonly _projA = new THREE.Vector3();
  private readonly _projB = new THREE.Vector3();
  private readonly _camPosBefore = new THREE.Vector3();
  private readonly _camTargetBefore = new THREE.Vector3();
  private readonly _startCamPos = new THREE.Vector3();
  private readonly _startCamTarget = new THREE.Vector3();
  private _startCamZoom = 1;
  private readonly _phaseLayersList: Array<ParticleCloudLayer | PhaseMeshLayer> = [];
  public onSelection?: (faces: number[]) => void;
  public onContextMenu?: (x: number, y: number, faces: number[]) => void;
  public onCameraChange?: () => void;
  public selectionMode: 'surface' | 'triangle' = 'surface';

  constructor(
    private canvas: HTMLCanvasElement,
    options: { preserveDrawingBuffer?: boolean } = {}
  ) {
    this.renderer = createResilientWebGLRenderer(canvas, {
      preserveDrawingBuffer: options.preserveDrawingBuffer === true,
    });
    this.releaseDfgLut = trackRendererDfgLut(this.renderer);
    const caps = probeWebGLCapabilities(this.renderer);
    this.supportsFragDepth = caps.supportsFragDepth;
    this.adaptiveController = new AdaptiveRenderController(caps.isSoftwareRenderer);
    this.renderer.setClearColor(0xffffff);
    this.renderer.localClippingEnabled = true;
    this.applyEffectivePixelRatio(false);
    this.renderer.shadowMap.enabled = true;
    this.renderer.shadowMap.type = THREE.PCFShadowMap;
    this.gridLayer.visible = false;
    this.sectionSliceLayer.visible = false;
    this.scene.add(
      this.content,
      this.rigidLayer.group,
      this.domainLayer,
      this.gridLayer,
      this.sectionSliceLayer,
      this.highlights,
      this.selection,
      this.sectionGuide,
      this.dimensions,
      this.ambient
    );
    this.orientationCamera.position.z = 5;
    this.orientationScene.add(this.orientation);
    this.buildOrientation(AXIS_COLORS);
    this.light.castShadow = true;
    this.light.shadow.mapSize.set(1024, 1024);
    this.light.shadow.normalBias = 0.002;
    this.rimLight.position.set(-2.4, 2.2, 1.6);
    this.scene.add(
      this.light,
      this.light.target,
      this.spotLight,
      this.spotLight.target,
      this.rimLight
    );
    this.stage = new PresentationStage(this.renderer, this.scene, caps);
    this.camera.up.set(0, 0, 1);
    this.controls = new OrbitControls(this.camera, canvas);
    this.controls.enableDamping = true;
    this.controls.dampingFactor = 0.14;
    this.controls.rotateSpeed = 0.88;
    this.controls.zoomSpeed = 1.05;
    this.controls.panSpeed = 0.9;
    this.controls.screenSpacePanning = true;
    this.controls.addEventListener('change', this.handleControlsChange);
    this.controls.addEventListener('start', this.startInteraction);
    this.controls.addEventListener('end', this.endInteraction);
    canvas.addEventListener('dblclick', this.resetView);
    canvas.addEventListener('pointerdown', this.pointerDown);
    canvas.addEventListener('pointerup', this.pointerUp);
    canvas.addEventListener('contextmenu', this.contextMenu);
    canvas.addEventListener('keydown', this.keyDown);
    canvas.addEventListener('webglcontextlost', this.handleContextLost);
    canvas.addEventListener('webglcontextrestored', this.handleContextRestored);
    canvas.addEventListener('pointercancel', this.forceEndInteraction);
    canvas.addEventListener('lostpointercapture', this.forceEndInteraction);
    window.addEventListener('pointerup', this.handleWindowPointerUp);
    window.addEventListener('pointermove', this.handleWindowPointerMove);
    window.addEventListener('blur', this.forceEndInteraction);
    document.addEventListener('visibilitychange', this.handleVisibilityChange);
    this.unregisterCanvasRender = registerCanvasRender(canvas, (scale) => {
      this.flushWaterResize();
      return this.renderNow(scale);
    });
    this.unsubscribeGpuSettings = subscribeGpuRenderSettings((state) => {
      this.adaptiveController.setPreset(state.renderQualityPreset);
      this.applyEffectivePixelRatio(this.interacting);
      this.render();
    });
    this.resizeViewport(true);
    this.observer = new ResizeObserver(() => this.resizeViewport());
    this.observer.observe(canvas.parentElement!);
  }

  private flushWaterResize() {
    if (this.waterResizeTimer !== undefined) this.resizeViewport(true);
  }

  private resizeViewport(immediate = false) {
    const parent = this.canvas.parentElement;
    if (!parent || this.disposed) return;
    const width = Math.max(1, parent.clientWidth);
    const height = Math.max(1, parent.clientHeight);
    const pending = this.waterResizeTimer !== undefined;
    clearTimeout(this.waterResizeTimer);
    this.waterResizeTimer = undefined;
    if (!pending && this.initialized && width === this.width && height === this.height) return;
    if (this.camera instanceof THREE.PerspectiveCamera) {
      this.camera.aspect = width / height;
    } else {
      this.camera.left = (-this.camera.top * width) / height;
      this.camera.right = -this.camera.left;
    }
    this.camera.updateProjectionMatrix();
    // CSS stretches the existing buffer during layout animation. Update the
    // projection now, but resize the water background and four fluid FBOs once.
    if (!immediate && this.settings.appearance === 'water' && this.particleLayer?.mesh.visible &&
        this.stage.supportsWater && (width !== this.width || height !== this.height)) {
      this.waterResizeTimer = setTimeout(() => this.resizeViewport(true), 100);
      this.render();
      return;
    }
    this.width = width;
    this.height = height;
    this.applyEffectivePixelRatio(this.interacting);
    this.renderer.setSize(width, height, false);
    if (Date.now() < this.initialFitUntil) {
      clearTimeout(this.fitTimer);
      this.fitTimer = setTimeout(() => {
        if (!this.disposed && this.initialFitUntil) {
          this.fit();
          this.initialFitUntil = 0;
        }
      }, 100);
    }
    this.render();
  }

  private applyEffectivePixelRatio(interacting: boolean, heavyScene = false) {
    const target =
      this.capturePixelRatioOverride ??
      this.adaptiveController.getEffectivePixelRatio(interacting, heavyScene);
    if (Math.abs(target - this.lastAppliedPixelRatio) > 0.02) {
      this.lastAppliedPixelRatio = target;
      this.renderer.setPixelRatio(target);
      if (this.width > 0 && this.height > 0) {
        this.renderer.setSize(this.width, this.height, false);
      }
    }
  }

  private hasCameraMovedSinceStart(): boolean {
    const dist = Math.max(this.camera.position.distanceTo(this.controls.target), 1e-4);
    const delta =
      this.camera.position.distanceTo(this._startCamPos) +
      this.controls.target.distanceTo(this._startCamTarget);
    const zoomChanged =
      this.camera instanceof THREE.OrthographicCamera &&
      Math.abs(this.camera.zoom - this._startCamZoom) > 1e-4;
    return delta / dist > 1e-4 || zoomChanged;
  }

  private getVisibleParticleLayers(): ParticleCloudLayer[] {
    const layers: ParticleCloudLayer[] = [];
    if (this.particleLayer?.mesh.visible) {
      layers.push(this.particleLayer);
    }
    for (const key of RENDER_PHASE_KEYS) {
      const layer = this.phaseLayers[key];
      if (layer instanceof ParticleCloudLayer && layer.mesh.visible) {
        layers.push(layer);
      }
    }
    return layers;
  }

  private isHeavyInteractiveScene(totalVisibleParticles: number): boolean {
    return (
      totalVisibleParticles > INTERACTIVE_PARTICLE_THRESHOLD ||
      this.adaptiveController.isSoftware ||
      this.adaptiveController.frameTimeEmaMs > 24 ||
      this.adaptiveController.getPreset() === 'performance'
    );
  }

  private applyInteractiveLod(active: boolean): boolean {
    const visibleLayers = this.getVisibleParticleLayers();
    const totalVisible = visibleLayers.reduce((sum, layer) => sum + layer.count, 0);
    const heavyScene = this.isHeavyInteractiveScene(totalVisible);
    const budget = active
      ? computeInteractiveParticleBudget(
          totalVisible,
          this.adaptiveController.getPreset(),
          this.adaptiveController.isSoftware,
          this.adaptiveController.frameTimeEmaMs
        )
      : totalVisible;
    const shouldSimplifyParticles = active && totalVisible > 0 && budget < totalVisible;
    const shouldSuspendShadows =
      active && this.adaptiveController.shouldSuspendShadowUpdates(true, heavyScene);

    if (shouldSimplifyParticles) {
      const phaseBudgets = allocatePhaseBudgets(
        visibleLayers.map((layer) => layer.count),
        budget
      );
      for (let i = 0; i < visibleLayers.length; i++) {
        visibleLayers[i].setInteractiveDetail(phaseBudgets[i], shouldSuspendShadows);
      }
    } else {
      if (this.particleLayer) {
        this.particleLayer.setInteractiveDetail(null, shouldSuspendShadows);
      }
      for (const key of RENDER_PHASE_KEYS) {
        const layer = this.phaseLayers[key];
        if (layer instanceof ParticleCloudLayer) {
          layer.setInteractiveDetail(null, shouldSuspendShadows);
        }
      }
    }

    if (shouldSuspendShadows) {
      this.renderer.shadowMap.autoUpdate = false;
    } else if (!this.renderer.shadowMap.autoUpdate) {
      this.renderer.shadowMap.autoUpdate = true;
      this.renderer.shadowMap.needsUpdate = true;
    }

    this.interactiveSimplified = shouldSimplifyParticles || shouldSuspendShadows;
    this.canvas.dataset.interactiveSimplified = this.interactiveSimplified ? 'true' : 'false';
    return heavyScene;
  }

  private handleControlsChange = () => {
    if (this.updatingControls) return;
    if (this.interacting && !this.interactionMoved && this.hasCameraMovedSinceStart()) {
      this.interactionMoved = true;
    }
    this.render();
  };

  private updateControlsImmediate() {
    const wasDamping = this.controls.enableDamping;
    this.controls.enableDamping = false;
    this.updatingControls = true;
    try {
      this.controls.update();
    } finally {
      this.updatingControls = false;
      this.controls.enableDamping = wasDamping;
    }
  }

  setPhaseOptions(phase: RenderPhaseKey, options: PhaseRenderOptions) {
    this.phaseOptions[phase] = { ...options };
    const layer = this.phaseLayers[phase];
    const cloud = this.phaseClouds[phase];
    if (layer && cloud) {
      this.applyPhaseLayerOptions(phase, layer, cloud, this.phaseOptions[phase], this.lastShowParticles);
      this.render();
    }
  }

  private applyPhaseLayerOptions(
    phase: RenderPhaseKey,
    layer: ParticleCloudLayer | PhaseMeshLayer,
    cloud: PointCloud,
    options: PhaseRenderOptions,
    showParticles: boolean
  ) {
    layer.mesh.visible = showParticles && options.visible;
    layer.setPalette(
      options.palette ??
        (phase === 'water' ? 'cool_warm' : phase === 'rigid' ? 'cividis' : 'rainbow')
    );
    layer.setUniformColor(Boolean(options.uniformColor));
    const opacity = options.opacity ?? 1.0;
    const isTranslucent = opacity < 0.999;
    layer.setOpacity(opacity);
    // Solid & rigid render before fluid; opaque layers always render before translucent layers
    // so the depth buffer is populated before alpha blending regardless of which phase is transparent.
    // Keep depthBias at 0.0 so opaque fluid competes strictly on true 3D depth without bleeding behind solid.
    layer.setDepthBias(0.0);
    const baseOrder = phase === 'water' ? 2 : phase === 'rigid' ? 1 : 0;
    const renderOrder = isTranslucent ? baseOrder + 3 : baseOrder;
    layer.mesh.renderOrder = renderOrder;
    if (layer.mesh instanceof THREE.Group) {
      layer.mesh.children.forEach((child, idx) => {
        child.renderOrder = renderOrder + idx * 0.1;
      });
    }
    const field = options.field;
    const range = options.range ?? (field ? (cloud.ranges[field] ?? null) : null);
    layer.setField(field, range);
  }

  update(
    geometry: SimulationGeometry | undefined,
    frame: ParticleFrame | null,
    field: string | undefined,
    showParticles: boolean,
    mode: SurfaceMode,
    domain?: ComputationalDomain,
    units?: string,
    rigidBodies?: RigidBody[],
    showRigids = true
  ) {
    this.lastShowParticles = showParticles;
    this.activeField = field;
    const metersScale = resolveMetersToSceneScale(domain, units);
    const explicitFrameOriginM =
      normalizeOriginTriple(frame?.origin_offset_m) ??
      normalizeOriginTriple(frame?.phases?.solid?.origin_offset_m) ??
      normalizeOriginTriple(frame?.phases?.rigid?.origin_offset_m) ??
      normalizeOriginTriple(frame?.phases?.water?.origin_offset_m);
    const resolvedOriginM =
      explicitFrameOriginM ?? normalizeOriginTriple(domain?.grid?.origin_offset_m) ?? [0, 0, 0];
    const nextSceneOrigin: [number, number, number] = [
      resolvedOriginM[0] * metersScale,
      resolvedOriginM[1] * metersScale,
      resolvedOriginM[2] * metersScale,
    ];
    const prevSceneOrigin = this.sceneOrigin ?? [0, 0, 0];
    const originChanged =
      nextSceneOrigin[0] !== prevSceneOrigin[0] ||
      nextSceneOrigin[1] !== prevSceneOrigin[1] ||
      nextSceneOrigin[2] !== prevSceneOrigin[2];
    this.sceneOrigin = nextSceneOrigin;
    this.hasExplicitFrameOrigin = explicitFrameOriginM !== null;
    const hasSceneOrigin =
      nextSceneOrigin[0] !== 0 || nextSceneOrigin[1] !== 0 || nextSceneOrigin[2] !== 0;

    this.rigidLayer.update(rigidBodies, frame?.rigid_poses, showRigids, nextSceneOrigin);
    const rigidBounds = this.rigidLayer.bounds();
    const firstRigidFrame = !this.fittedRigids && !rigidBounds.isEmpty();
    this.surfaceMode = mode;
    const domainBox = shiftBoundsBox(domainBounds(domain, units), nextSceneOrigin);
    const portScale = domainMetersScale(domain, units);
    const boundaryPorts = domain?.boundary_ports ?? [];
    const domainKey = JSON.stringify({
      origin: nextSceneOrigin,
      box: domainBox ?? null,
      ports: boundaryPortsFingerprint(boundaryPorts, portScale),
    });
    const domainChanged = domainKey !== this.previousDomainKey;
    const geometryChanged = geometry?.geometry_id !== this.sourceGeometry?.geometry_id;
    const geometryMatches =
      geometry === this.sourceGeometry ||
      (Boolean(geometry?.geometry_id) &&
        geometry?.geometry_id === this.sourceGeometry?.geometry_id);
    const phaseEntries = RENDER_PHASE_KEYS.map(
      (name) => [name, frame?.phases?.[name]] as [RenderPhaseKey, PhaseParticleData | undefined]
    ).filter((entry): entry is [RenderPhaseKey, PhaseParticleData] => Boolean(entry[1]?.cloud.count));
    const isDualPhase = phaseEntries.length > 0;
    const existingPhases = (Object.keys(this.phaseLayers) as RenderPhaseKey[]).filter(
      (name) => !!this.phaseLayers[name]
    );

    if (
      this.initialized &&
      geometryMatches &&
      frame !== this.previousFrame &&
      frame &&
      !domainChanged
    ) {
      if (
        isDualPhase &&
        !this.particleLayer &&
        existingPhases.length === phaseEntries.length &&
        phaseEntries.every(([name, data]) => {
          const layer = this.phaseLayers[name];
          if (!layer) return false;
          const wantsMesh = Boolean(data.cloud.triangles?.length);
          if ((layer instanceof PhaseMeshLayer) !== wantsMesh) return false;
          return layer.updateCloud(data.cloud);
        })
      ) {
        this.previousFrame = frame;
        let totalSource = 0;
        let totalPreview = 0;
        for (const [name, data] of phaseEntries) {
          this.phaseClouds[name] = data.cloud;
          this.applyPhaseLayerOptions(
            name,
            this.phaseLayers[name]!,
            data.cloud,
            this.phaseOptions[name],
            showParticles
          );
          totalSource += data.totalCount ?? data.cloud.totalCount ?? data.cloud.count;
          totalPreview += data.cloud.count;
        }
        this.canvas.dataset.sourceParticles = String(totalSource);
        this.canvas.dataset.previewParticles = String(totalPreview);
        const expandedBounds = this.syncDynamicBounds(
          domainBox,
          phaseEntries.map(([, data]) =>
            data.bounding_box
              ? shiftBoundsBox(data.bounding_box, nextSceneOrigin)
              : localizeCloudBounds(data.cloud, nextSceneOrigin)
          ),
          rigidBounds
        );
        if (!rigidBounds.isEmpty() && !this.fittedRigids) {
          this.fittedRigids = true;
          this.fit();
        }
        if (expandedBounds || !rigidBounds.isEmpty()) {
          if (this.settings.sectionEnabled) {
            this.applySectionClip();
          }
        }
        this.render();
        return;
      }
      if (!isDualPhase && this.particleLayer && existingPhases.length === 0) {
        const cloud =
          frame.cloud ??
          cloudFromPoints(
            frame.points ?? [],
            frame.bounding_box ?? geometry?.bounding_box,
            nextSceneOrigin
          );
        if (this.particleLayer.updateCloud(cloud)) {
          this.previousFrame = frame;
          this.activeCloud = cloud;
          this.particleLayer.mesh.visible = showParticles;
          this.particleLayer.setField(field, cloud.ranges[field ?? ''] ?? null);
          this.colorSurface(frame, field);
          this.canvas.dataset.sourceParticles = String(cloud.totalCount);
          this.canvas.dataset.previewParticles = String(cloud.count);
          const expandedBounds = this.syncDynamicBounds(
            domainBox,
            cloud.count
              ? [
                  frame.bounding_box
                    ? shiftBoundsBox(frame.bounding_box, nextSceneOrigin)
                    : localizeCloudBounds(cloud, nextSceneOrigin),
                ]
              : [],
            rigidBounds
          );
          if (!rigidBounds.isEmpty() && !this.fittedRigids) {
            this.fittedRigids = true;
            this.fit();
          }
          if (expandedBounds || !rigidBounds.isEmpty()) {
            if (this.settings.sectionEnabled) {
              this.applySectionClip();
            }
          }
          this.render();
          return;
        }
      }
    }
    if (
      this.initialized &&
      geometry === this.sourceGeometry &&
      frame === this.previousFrame &&
      !domainChanged
    ) {
      if (this.surfaceMesh) {
        const material = this.surfaceMesh.material as THREE.MeshStandardMaterial;
        const nextTransparent = mode === 'translucent';
        const nextOpacity = nextTransparent ? 0.38 : 1;
        const nextDepthWrite = !nextTransparent;
        if (
          material.wireframe ||
          material.transparent !== nextTransparent ||
          material.depthWrite !== nextDepthWrite
        ) {
          material.wireframe = false;
          material.transparent = nextTransparent;
          material.depthWrite = nextDepthWrite;
          material.needsUpdate = true;
        }
        material.opacity = nextOpacity;
        this.surfaceMesh.visible = mode !== 'wireframe';
        this.applySurfaceSettings();
        this.colorSurface(frame, field);
      }
      if (this.contourLines) this.contourLines.visible = true;
      if (this.particleLayer) {
        this.particleLayer.mesh.visible = showParticles;
        const cloud = this.activeCloud;
        this.particleLayer.setField(field, cloud?.ranges[field ?? ''] ?? null);
      }
      for (const name of existingPhases) {
        const layer = this.phaseLayers[name];
        const cloud = this.phaseClouds[name];
        if (layer && cloud) {
          this.applyPhaseLayerOptions(name, layer, cloud, this.phaseOptions[name], showParticles);
        }
      }
      if (firstRigidFrame) {
        this.bounds.union(rigidBounds);
        this.fittedRigids = true;
        this.fit();
      }
      this.render();
      return;
    }
    this.previousFrame = frame;
    this.previousDomainKey = domainKey;
    if (geometry?.geometry_id !== this.sourceGeometry?.geometry_id) {
      this.clearSelection();
      disposeGroup(this.highlights);
      this.lockedParticleRadius = null;
    }
    this.sourceGeometry = geometry;
    this.disposeSurfaceSectionCap();
    this.surfaceMesh = null;
    this.contourLines = null;
    this.motionOutline = null;
    this.domainOutline = null;
    this.boundaryPortsGroup = null;
    this.triangleFaces = [];
    for (const layer of Object.values(this.phaseLayers)) {
      if (layer instanceof PhaseMeshLayer) {
        layer.dispose();
      }
    }
    disposeGroup(this.content);
    disposeGroup(this.domainLayer);
    this.particleLayer = null;
    this.phaseLayers = {};
    this.phaseClouds = {};
    const rawVertices = geometry?.mesh_vertices ?? [];
    const vertices =
      hasSceneOrigin && rawVertices.length > 0
        ? rawVertices.map((v) => [
            v[0]! - nextSceneOrigin[0],
            v[1]! - nextSceneOrigin[1],
            v[2]! - nextSceneOrigin[2],
          ])
        : rawVertices;
    this.localMeshVertices = vertices;
    const faces = geometry?.mesh_faces ?? [];
    const cloud = isDualPhase
      ? cloudFromPoints([])
      : (frame?.cloud ??
        geometry?.particle_cloud ??
        cloudFromPoints(
          frame?.points ?? geometry?.particle_points ?? [],
          frame?.bounding_box ?? geometry?.bounding_box,
          nextSceneOrigin
        ));
    this.activeCloud = cloud;
    let combinedPhaseBounds: number[][] | undefined;
    if (isDualPhase) {
      const min = [Infinity, Infinity, Infinity];
      const max = [-Infinity, -Infinity, -Infinity];
      for (const [, data] of phaseEntries) {
        const b =
          (data.bounding_box ? shiftBoundsBox(data.bounding_box, nextSceneOrigin) : undefined) ??
          localizeCloudBounds(data.cloud, nextSceneOrigin);
        for (let i = 0; i < 3; i++) {
          if (Number.isFinite(b[0]![i])) min[i] = Math.min(min[i]!, b[0]![i]!);
          if (Number.isFinite(b[1]![i])) max[i] = Math.max(max[i]!, b[1]![i]!);
        }
      }
      if (min.every(Number.isFinite) && max.every(Number.isFinite)) {
        combinedPhaseBounds = [min, max];
      } else if (frame?.bounding_box) {
        combinedPhaseBounds = shiftBoundsBox(frame.bounding_box, nextSceneOrigin);
      }
    }
    const localGeometry =
      hasSceneOrigin && geometry?.bounding_box
        ? { ...geometry, bounding_box: shiftBoundsBox(geometry.bounding_box, nextSceneOrigin) }
        : geometry;
    const materialBounds = modelBounds(
      localGeometry,
      isDualPhase
        ? combinedPhaseBounds
        : cloud.count
          ? localizeCloudBounds(cloud, nextSceneOrigin)
          : shiftBoundsBox(frame?.bounding_box, nextSceneOrigin)
    );
    const prevDimensionBounds = this.canvas.dataset.dimensionBounds ?? '';
    let bound = domainBox ?? materialBounds;
    if (!domainBox && this.initialized && !domainChanged && !geometryChanged && !this.bounds.isEmpty()) {
      // During same-series playback without an explicit computational domain,
      // monotonically expand bounds so splashing particles never shrink or jitter the ruler.
      const nextMaterialBox = new THREE.Box3(
        new THREE.Vector3(...materialBounds[0]),
        new THREE.Vector3(...materialBounds[1])
      );
      this.bounds.union(nextMaterialBox);
      bound = [
        [this.bounds.min.x, this.bounds.min.y, this.bounds.min.z],
        [this.bounds.max.x, this.bounds.max.y, this.bounds.max.z],
      ];
    } else {
      this.bounds.set(new THREE.Vector3(...bound[0]), new THREE.Vector3(...bound[1]));
    }
    this.bounds.union(rigidBounds);
    if (!rigidBounds.isEmpty()) this.fittedRigids = true;
    const nextDimensionBounds = JSON.stringify(bound);
    const dimensionBoundsChanged = nextDimensionBounds !== prevDimensionBounds;
    this.canvas.dataset.dimensionBounds = nextDimensionBounds;
    this.canvas.dataset.domainBounds = domainBox ? JSON.stringify(domainBox) : '';
    if (domainBox) {
      // Only the 12 outer edges of the true computational domain: never inflated by rigid bodies outside the domain.
      const domainBox3 = new THREE.Box3(
        new THREE.Vector3(...domainBox[0]),
        new THREE.Vector3(...domainBox[1])
      );
      const outline = new THREE.Box3Helper(domainBox3, 0x71717a);
      outline.name = 'computational-domain';
      this.domainOutline = outline;
      this.domainLayer.add(outline);
    }
    if (boundaryPorts.length > 0 && portScale !== undefined) {
      const portsGroup = buildBoundaryPortsGroup(boundaryPorts, {
        scale: portScale,
        origin: nextSceneOrigin,
      });
      if (portsGroup.children.length > 0) {
        this.boundaryPortsGroup = portsGroup;
        this.domainLayer.add(portsGroup);
      } else {
        disposeBoundaryPortsGroup(portsGroup);
      }
    }
    this.canvas.dataset.boundaryPorts = String(boundaryPorts.length);
    if (originChanged && this.gridVisible && this.lastGridDomain) {
      this.updateComputationalGrid(this.lastGridDomain, this.lastGridUnits, this.gridVisible);
    }
    const center = this.bounds.getCenter(new THREE.Vector3());
    const span = Math.max(this.bounds.getSize(new THREE.Vector3()).length(), 0.001);
    if (vertices.length) {
      const mesh = new THREE.BufferGeometry();
      mesh.setAttribute('position', new THREE.Float32BufferAttribute(vertices.flat(), 3));
      if (faces.length) {
        const triangles = faces.flatMap((face, index) => {
          const result = meshTriangles(vertices, [face]);
          this.triangleFaces.push(...Array(result.length / 3).fill(index));
          return result;
        });
        mesh.setIndex(triangles);
        mesh.computeVertexNormals();
        const material = this.settings.lighting
          ? new THREE.MeshStandardMaterial({
              color: 0x9ca3af,
              roughness: 0.65,
              metalness: 0.05,
              side: THREE.DoubleSide,
              wireframe: false,
              transparent: mode === 'translucent',
              opacity: mode === 'translucent' ? 0.38 : 1,
              depthWrite: mode !== 'translucent',
            })
          : new THREE.MeshBasicMaterial({ color: 0x9ca3af, side: THREE.DoubleSide });
        const surface = new THREE.Mesh(frame?.mesh_fields ? mesh.toNonIndexed() : mesh, material);
        if (frame?.mesh_fields) mesh.dispose();
        this.content.add(surface);
        this.surfaceMesh = surface;
        const edges = new Map<string, { a: number; b: number; normals: THREE.Vector3[] }>();
        faces.forEach((face) => {
          if (face.length < 3 || face.some((index) => !vertices[index])) return;
          const va = new THREE.Vector3(...vertices[face[0]]);
          const vb = new THREE.Vector3(...vertices[face[1]]);
          const vc = new THREE.Vector3(...vertices[face[2]]);
          const normal = new THREE.Vector3()
            .subVectors(vb, va)
            .cross(new THREE.Vector3().subVectors(vc, va))
            .normalize();
          face.forEach((a, i) => {
            const b = face[(i + 1) % face.length];
            if (a == null || b == null || a === b || !vertices[a] || !vertices[b]) return;
            const key = a < b ? `${a}:${b}` : `${b}:${a}`;
            const edge = edges.get(key) ?? { a, b, normals: [] };
            if (normal.lengthSq() > 0) edge.normals.push(normal);
            edges.set(key, edge);
          });
        });
        const outlinePoints = [...edges.values()]
          .filter(
            (edge) =>
              edge.normals.length < 2 ||
              edge.normals.some((normal, index) =>
                edge.normals.slice(index + 1).some((other) => normal.dot(other) < 0.995)
              )
          )
          .flatMap((edge) => [
            new THREE.Vector3(...vertices[edge.a]),
            new THREE.Vector3(...vertices[edge.b]),
          ]);
        if (outlinePoints.length) {
          this.contourLines = new THREE.LineSegments(
            new THREE.BufferGeometry().setFromPoints(outlinePoints),
            new THREE.LineBasicMaterial({
              color: 0x000000,
              transparent: true,
              opacity: 0.88,
            })
          );
          this.contourLines.name = 'outer-contours';
          this.contourLines.renderOrder = 3;
          this.content.add(this.contourLines);
        }
        this.applySurfaceSettings();
        this.colorSurface(frame, field);
        if (triangles.length > 300000) {
          this.motionOutline = new THREE.Box3Helper(
            new THREE.Box3(
              new THREE.Vector3(...materialBounds[0]),
              new THREE.Vector3(...materialBounds[1])
            ),
            0x9ca3af
          );
          this.motionOutline.visible = false;
          this.content.add(this.motionOutline);
        }
      } else if (geometry?.mesh_edges?.length) {
        mesh.setIndex(geometry.mesh_edges.flat());
        this.content.add(
          new THREE.LineSegments(mesh, new THREE.LineBasicMaterial({ color: 0x000000 }))
        );
      } else {
        this.content.add(
          new THREE.Points(
            mesh,
            new THREE.PointsMaterial({ color: 0x71717a, size: 2, sizeAttenuation: false })
          )
        );
      }
    }
    if (isDualPhase) {
      const firstParticleEntry = phaseEntries.find(([, data]) => !data.cloud.triangles?.length);
      let sharedRadius: number;
      if (frame?.particle_radius != null) {
        sharedRadius = frame.particle_radius;
        this.lockedParticleRadius = sharedRadius;
      } else if (this.initialized && !geometryChanged && this.lockedParticleRadius !== null) {
        sharedRadius = this.lockedParticleRadius;
      } else {
        sharedRadius = firstParticleEntry ? estimateParticleRadius(firstParticleEntry[1].cloud) : 0.01;
        if (firstParticleEntry) this.lockedParticleRadius = sharedRadius;
      }
      let totalSource = 0;
      let totalPreview = 0;
      for (const [name, data] of phaseEntries) {
        const layer = data.cloud.triangles?.length
          ? new PhaseMeshLayer(data.cloud)
          : new ParticleCloudLayer(data.cloud, sharedRadius, this.supportsFragDepth);
        layer.setDisplaySettings(this.settings);
        this.applyPhaseLayerOptions(name, layer, data.cloud, this.phaseOptions[name], showParticles);
        this.content.add(layer.mesh);
        this.phaseLayers[name] = layer;
        this.phaseClouds[name] = data.cloud;
        totalSource += data.totalCount ?? data.cloud.totalCount ?? data.cloud.count;
        totalPreview += data.cloud.count;
      }
      this.canvas.dataset.sourceParticles = String(totalSource);
      this.canvas.dataset.previewParticles = String(totalPreview);
      this.canvas.dataset.particleRadius = String(sharedRadius * this.settings.particleScale);
    } else if (cloud.count) {
      this.particleLayer = new ParticleCloudLayer(
        cloud,
        frame?.particle_radius,
        this.supportsFragDepth
      );
      this.particleLayer.setDisplaySettings(this.settings);
      this.particleLayer.setField(field, cloud.ranges[field ?? ''] ?? null);
      this.particleLayer.mesh.visible = showParticles;
      this.content.add(this.particleLayer.mesh);
      this.canvas.dataset.sourceParticles = String(cloud.totalCount);
      this.canvas.dataset.previewParticles = String(cloud.count);
      this.canvas.dataset.particleRadius = String(
        (this.particleLayer.mesh.material as THREE.ShaderMaterial).uniforms.radius.value
      );
    }
    if (!this.initialized || dimensionBoundsChanged || this.dimensions.children.length === 0) {
      this.buildDimensions();
    }
    this.applySectionClip();
    this.syncLightingAndShadowFrustum(center, span);
    if (
      (!this.initialized || domainChanged || geometryChanged || firstRigidFrame) &&
      (vertices.length > 0 ||
        cloud.count > 0 ||
        isDualPhase ||
        geometry?.bounding_box ||
        frame?.bounding_box ||
        domainBox)
    ) {
      this.initialized = true;
      this.initialFitUntil = Date.now() + 700;
      this.fit();
    }
    this.render();
  }
  private syncLightingAndShadowFrustum(center: THREE.Vector3, span: number) {
    this.light.position.copy(center).add(new THREE.Vector3(span, -span, span * 2));
    this.light.target.position.copy(center);
    this.spotLight.position.copy(center).add(new THREE.Vector3(span * 0.9, -span * 1.4, span * 2.5));
    this.spotLight.target.position.copy(center);
    this.rimLight.position.copy(center).add(new THREE.Vector3(-span * 1.6, span * 1.5, span * 1.2));
    Object.assign(this.light.shadow.camera, {
      left: -span,
      right: span,
      top: span,
      bottom: -span,
      near: span * 0.01,
      far: span * 5,
    });
    this.light.shadow.camera.updateProjectionMatrix();
    this.light.shadow.normalBias = span * 0.001;
  }
  /**
   * Guardrail 4: Expand scene bounds and directional shadow frustum when variable-count
   * inflow/outflow particles or rigid bodies grow spatially during in-place cloud updates.
   */
  private syncDynamicBounds(
    domainBox: number[][] | undefined,
    cloudBoxes: Array<number[][] | undefined>,
    rigidBounds: THREE.Box3
  ): boolean {
    const prevMin = this.bounds.min.clone();
    const prevMax = this.bounds.max.clone();
    const wasEmpty = this.bounds.isEmpty();

    for (const box of cloudBoxes) {
      if (!box || box.length < 2) continue;
      const [lo, hi] = box;
      if (
        lo.length < 3 ||
        hi.length < 3 ||
        !lo.every(Number.isFinite) ||
        !hi.every(Number.isFinite)
      ) {
        continue;
      }
      this.bounds.expandByPoint(new THREE.Vector3(lo[0], lo[1], lo[2]));
      this.bounds.expandByPoint(new THREE.Vector3(hi[0], hi[1], hi[2]));
    }
    if (!rigidBounds.isEmpty()) {
      this.bounds.union(rigidBounds);
    }

    const changed =
      !this.bounds.isEmpty() &&
      (wasEmpty || !this.bounds.min.equals(prevMin) || !this.bounds.max.equals(prevMax));
    if (!changed) return false;

    const center = this.bounds.getCenter(new THREE.Vector3());
    const span = Math.max(this.bounds.getSize(new THREE.Vector3()).length(), 0.001);
    this.syncLightingAndShadowFrustum(center, span);

    if (!domainBox) {
      const nextDimensionBounds = JSON.stringify([
        [this.bounds.min.x, this.bounds.min.y, this.bounds.min.z],
        [this.bounds.max.x, this.bounds.max.y, this.bounds.max.z],
      ]);
      if (nextDimensionBounds !== this.canvas.dataset.dimensionBounds) {
        this.canvas.dataset.dimensionBounds = nextDimensionBounds;
        this.buildDimensions();
      }
    }
    return true;
  }
  private colorSurface(frame: ParticleFrame | null, field?: string) {
    const surface = this.surfaceMesh;
    const geometry = this.sourceGeometry;
    if (!surface || !geometry || !frame?.mesh_fields) return;
    const data = frame.mesh_fields[field ?? ''];
    const range = frame.ranges?.[field ?? ''] ?? null;
    const material = surface.material as THREE.MeshStandardMaterial;
    material.vertexColors = !!data && !!range;
    material.color.set(material.vertexColors ? 0xffffff : 0x719cbb);
    if (data && range) {
      const colors: number[] = [];
      const stops = FIELD_COLORS.map((value) => new THREE.Color(value));
      const color = new THREE.Color();
      geometry.mesh_faces?.forEach((face, faceIndex) => {
        for (const vertex of meshTriangles(geometry.mesh_vertices!, [face])) {
          const scalar =
            data.values[
              data.association === 'node' ? vertex : (geometry.mesh_face_cells?.[faceIndex] ?? -1)
            ];
          const value = normalizeField(scalar, range);
          if (value === null) color.set(0x94a3b8);
          else if (value <= 0.5) color.copy(stops[0]).lerp(stops[1], value * 2);
          else color.copy(stops[1]).lerp(stops[2], (value - 0.5) * 2);
          colors.push(color.r, color.g, color.b);
        }
      });
      surface.geometry.setAttribute('color', new THREE.Float32BufferAttribute(colors, 3));
    }
    material.needsUpdate = true;
    this.canvas.dataset.resultField = field ?? '';
    this.syncSurfaceSectionCap();
  }

  private pointerDown = (event: globalThis.PointerEvent) => {
    this.initialFitUntil = 0;
    clearTimeout(this.fitTimer);
    this.pointerStart = { x: event.clientX, y: event.clientY, button: event.button };
  };
  private pointerUp = (event: globalThis.PointerEvent) => {
    const start = this.pointerStart;
    if (!start || Math.hypot(event.clientX - start.x, event.clientY - start.y) > 5) {
      this.pointerStart = null;
      return;
    }
    if (start.button === 0 && !event.shiftKey) {
      const face = this.pick(event.clientX, event.clientY);
      if (face === null) this.clearSelection();
      else {
        const geometry = this.sourceGeometry!;
        const patch =
          this.selectionMode === 'triangle'
            ? [face]
            : connectedSurface(geometry.mesh_vertices!, geometry.mesh_faces!, face);
        const faces = event.ctrlKey ? new Set(this.selectedFaces) : new Set<number>();
        const remove = event.ctrlKey && patch.every((id) => faces.has(id));
        patch.forEach((id) => (remove ? faces.delete(id) : faces.add(id)));
        this.selectedFaces = [...faces];
        this.drawOverlay(this.selection, this.selectedFaces, 0x38bdf8);
        this.onSelection?.(this.selectedFaces);
      }
    }
    if (start.button === 2 && this.selectedFaces.length)
      this.onContextMenu?.(event.clientX, event.clientY, this.selectedFaces);
    this.pointerStart = null;
  };
  private contextMenu = (event: MouseEvent) => event.preventDefault();
  private keyDown = (event: KeyboardEvent) => {
    if (event.key === 'Escape') this.clearSelection();
  };
  private pick(x: number, y: number): number | null {
    if (!this.surfaceMesh) return null;
    const box = this.canvas.getBoundingClientRect();
    const ray = new THREE.Raycaster();
    ray.setFromCamera(
      new THREE.Vector2(((x - box.left) / box.width) * 2 - 1, 1 - ((y - box.top) / box.height) * 2),
      this.camera
    );
    const hit = ray.intersectObject(this.surfaceMesh, false)[0];
    return hit?.faceIndex == null ? null : this.triangleFaces[hit.faceIndex];
  }
  private drawOverlay(group: THREE.Group, faceIds: number[], color: number) {
    disposeGroup(group);
    const vertices = this.localMeshVertices?.length
      ? this.localMeshVertices
      : this.sourceGeometry?.mesh_vertices;
    const faces = this.sourceGeometry?.mesh_faces;
    if (!vertices || !faces || !faceIds.length) {
      this.render();
      return;
    }
    const chosen = faceIds.map((id) => faces[id]).filter(Boolean);
    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute('position', new THREE.Float32BufferAttribute(vertices.flat(), 3));
    geometry.setIndex(meshTriangles(vertices, chosen));
    const overlay = new THREE.Mesh(
      geometry,
      new THREE.MeshBasicMaterial({
        color,
        side: THREE.DoubleSide,
        polygonOffset: true,
        polygonOffsetFactor: -2,
        polygonOffsetUnits: -2,
      })
    );
    overlay.renderOrder = 2;
    group.add(overlay);
    const edges = new Map<string, { count: number; a: number; b: number }>();
    chosen.forEach((face) =>
      face.forEach((a, i) => {
        const b = face[(i + 1) % face.length],
          key = a < b ? `${a}:${b}` : `${b}:${a}`;
        const edge = edges.get(key) ?? { count: 0, a, b };
        edge.count++;
        edges.set(key, edge);
      })
    );
    const lines = [...edges.values()]
      .filter((edge) => edge.count === 1)
      .flatMap((edge) => [
        new THREE.Vector3(...vertices[edge.a]),
        new THREE.Vector3(...vertices[edge.b]),
      ]);
    group.add(
      new THREE.LineSegments(
        new THREE.BufferGeometry().setFromPoints(lines),
        new THREE.LineBasicMaterial({ color: color === 0x38bdf8 ? 0x0369a1 : 0xb77900 })
      )
    );
    this.render();
  }
  setHighlightedFaces(faces: number[]) {
    this.drawOverlay(this.highlights, faces, 0xfacc15);
  }
  clearSelection() {
    this.selectedFaces = [];
    disposeGroup(this.selection);
    this.onSelection?.([]);
    this.render();
  }
  focusSelection() {
    const verts = this.localMeshVertices?.length
      ? this.localMeshVertices
      : this.sourceGeometry?.mesh_vertices;
    if (!verts) return;
    const points = this.selectedFaces
      .flatMap((id) => this.sourceGeometry?.mesh_faces?.[id] ?? [])
      .map((id) => new THREE.Vector3(...verts[id]!));
    if (!points.length) return;
    const center = new THREE.Box3().setFromPoints(points).getCenter(new THREE.Vector3());
    this.camera.position.add(center.clone().sub(this.controls.target));
    this.controls.target.copy(center);
    this.updateControlsImmediate();
  }

  /** Explicit fitting only: ordinary camera movement never changes the model or sphere size. */
  cameraState() {
    return {
      position: this.camera.position.toArray(),
      target: this.controls.target.toArray(),
      zoom: this.camera.zoom,
      halfHeight: this.camera instanceof THREE.OrthographicCamera ? this.camera.top : undefined,
    };
  }
  restoreCamera(state: ReturnType<SimulationScene['cameraState']>) {
    const vector = (value: unknown): value is number[] =>
      Array.isArray(value) && value.length === 3 && value.every(Number.isFinite);
    if (
      !state ||
      !vector(state.position) ||
      !vector(state.target) ||
      !Number.isFinite(state.zoom) ||
      state.zoom <= 0 ||
      state.position.every((v, i) => v === state.target[i]) ||
      (state.halfHeight != null && (!Number.isFinite(state.halfHeight) || state.halfHeight <= 0))
    )
      return;
    clearTimeout(this.fitTimer);
    this.initialFitUntil = 0;
    this.camera.position.fromArray(state.position);
    this.controls.target.fromArray(state.target);
    this.camera.zoom = state.zoom;
    if (
      this.camera instanceof THREE.OrthographicCamera &&
      state.halfHeight &&
      Number.isFinite(state.halfHeight)
    ) {
      this.camera.top = state.halfHeight;
      this.camera.bottom = -state.halfHeight;
      this.camera.left = (-state.halfHeight * this.width) / this.height;
      this.camera.right = -this.camera.left;
    }
    this.camera.updateProjectionMatrix();
    this.updateControlsImmediate();
    this.camera.updateMatrixWorld();
    this.render();
  }
  fitFrameIfOffscreen(bounds: number[][]) {
    // When a computational domain anchors the viewport, never jump camera or bounds mid-playback.
    if (this.canvas?.dataset?.domainBounds) return;
    if (!bounds || bounds.length < 2 || bounds[0]!.length < 3 || bounds[1]!.length < 3) return;
    let localBounds = bounds;
    const activeOrigin = this.sceneOrigin ?? [0, 0, 0];
    if (activeOrigin[0] !== 0 || activeOrigin[1] !== 0 || activeOrigin[2] !== 0) {
      const shifted = shiftBoundsBox(bounds, activeOrigin) ?? bounds;
      if (this.bounds.isEmpty()) {
        localBounds = shifted;
      } else {
        const curCenter = this.bounds.getCenter(new THREE.Vector3());
        const rawDist = Math.hypot(
          (bounds[0]![0]! + bounds[1]![0]!) * 0.5 - curCenter.x,
          (bounds[0]![1]! + bounds[1]![1]!) * 0.5 - curCenter.y,
          (bounds[0]![2]! + bounds[1]![2]!) * 0.5 - curCenter.z
        );
        const shiftedDist = Math.hypot(
          (shifted[0]![0]! + shifted[1]![0]!) * 0.5 - curCenter.x,
          (shifted[0]![1]! + shifted[1]![1]!) * 0.5 - curCenter.y,
          (shifted[0]![2]! + shifted[1]![2]!) * 0.5 - curCenter.z
        );
        localBounds = shiftedDist < rawDist ? shifted : bounds;
      }
    }
    const frame = new THREE.Box3(
      new THREE.Vector3(...localBounds[0]!),
      new THREE.Vector3(...localBounds[1]!)
    );
    if (frame.isEmpty()) return;
    this.camera.updateMatrixWorld();
    const projection = new THREE.Matrix4().multiplyMatrices(
      this.camera.projectionMatrix,
      this.camera.matrixWorldInverse
    );
    if (new THREE.Frustum().setFromProjectionMatrix(projection).intersectsBox(frame)) return;
    this.bounds.copy(frame);
    this.canvas.dataset.dimensionBounds = JSON.stringify(localBounds);
    this.buildDimensions();
    this.fit();
  }
  fit = () => {
    const center = this.bounds.getCenter(new THREE.Vector3());
    const radius = Math.max(this.bounds.getBoundingSphere(new THREE.Sphere()).radius, 0.0001);
    const halfFov = Math.atan(
      Math.tan(THREE.MathUtils.degToRad(FOV / 2)) * Math.min(1, this.width / this.height)
    );
    const distance = (radius / Math.sin(halfFov)) * 1.22;
    this.initialView = {
      position: center
        .clone()
        .add(new THREE.Vector3(1.15, -1.5, 1).normalize().multiplyScalar(distance)),
      target: center.clone(),
      halfHeight: distance * Math.tan(THREE.MathUtils.degToRad(FOV / 2)),
    };
    this.controls.minDistance = radius * 0.05;
    this.controls.maxDistance = distance * 30;
    this.controls.minZoom = 0.03;
    this.controls.maxZoom = 50;
    this.applyInitialView(false);
  };

  private applyInitialView(notify: boolean) {
    if (!this.initialView) return;
    const { position, target, halfHeight } = this.initialView;
    const distance = position.distanceTo(target);
    this.camera.position.copy(position);
    this.camera.near = distance / 10000;
    this.camera.far = distance * 1000;
    this.camera.zoom = 1;
    if (this.camera instanceof THREE.OrthographicCamera) {
      this.camera.top = halfHeight;
      this.camera.bottom = -halfHeight;
      this.camera.left = (-halfHeight * this.width) / this.height;
      this.camera.right = -this.camera.left;
    }
    this.camera.updateProjectionMatrix();
    this.controls.target.copy(target);
    this.updateControlsImmediate();
    this.render();
    if (notify) this.onCameraChange?.();
  }

  resetView = () => {
    this.applyInitialView(true);
  };

  setAxisView(axis: 'x' | 'y' | 'z') {
    const distance = this.camera.position.distanceTo(this.controls.target);
    // The tiny Y offset at the Z pole keeps OrbitControls' Z-up convention well-defined.
    const direction =
      axis === 'x'
        ? new THREE.Vector3(1, 0, 0)
        : axis === 'y'
          ? new THREE.Vector3(0, 1, 0)
          : new THREE.Vector3(0, -0.000001, 1);
    this.camera.position
      .copy(this.controls.target)
      .add(direction.normalize().multiplyScalar(distance));
    this.updateControlsImmediate();
    this.render();
    this.onCameraChange?.();
  }

  setDisplaySettings(settings: ViewSettings) {
    this.settings = settings;
    this.particleLayer?.setDisplaySettings(settings);
    Object.values(this.phaseLayers).forEach((layer) => layer?.setDisplaySettings(settings));
    this.rigidLayer.setLighting(settings.lighting);
    this.applySurfaceSettings();
    this.applySectionClip();
    this.ambient.visible =
      this.light.visible =
      this.spotLight.visible =
      this.rimLight.visible =
        settings.lighting;
    this.renderer.shadowMap.enabled = settings.shadows && settings.lighting;
    this.dimensions.visible = settings.dimensions;
    const nextStyle = settings.backgroundStyle ?? 'solid';
    if (this.background !== settings.background || this.backgroundStyle !== nextStyle) {
      this.background = settings.background;
      this.backgroundStyle = nextStyle;
      this.renderer.setClearColor(settings.background);
      this.backgroundTexture?.dispose();
      this.backgroundTexture = createBackgroundTexture(settings.background, nextStyle);
      this.scene.background = this.backgroundTexture;
      const color = new THREE.Color(settings.background);
      const dark = color.r * 0.2126 + color.g * 0.7152 + color.b * 0.0722 < 0.35;
      this.buildOrientation(dark ? [0xf87171, 0x4ade80, 0x60a5fa] : AXIS_COLORS);
      if (this.contourLines) {
        (this.contourLines.material as THREE.LineBasicMaterial).color.setHex(0x000000);
      }
      this.buildDimensions();
      this.rebuildSectionGuide();
      this.rebuildSectionSlice();
    }
    if (settings.perspective !== this.camera instanceof THREE.PerspectiveCamera) {
      const previous = this.camera;
      const direction = previous.position.clone().sub(this.controls.target);
      const halfHeight =
        previous instanceof THREE.PerspectiveCamera
          ? direction.length() * Math.tan(THREE.MathUtils.degToRad(FOV / 2))
          : previous.top / previous.zoom;
      const aspect = this.width / this.height;
      this.camera = settings.perspective
        ? new THREE.PerspectiveCamera(FOV, aspect, previous.near, previous.far)
        : new THREE.OrthographicCamera(
            -halfHeight * aspect,
            halfHeight * aspect,
            halfHeight,
            -halfHeight,
            previous.near,
            previous.far
          );
      this.camera.position
        .copy(this.controls.target)
        .add(direction.setLength(halfHeight / Math.tan(THREE.MathUtils.degToRad(FOV / 2))));
      this.camera.up.set(0, 0, 1);
      this.camera.quaternion.copy(previous.quaternion);
      this.controls.object = this.camera;
      this.updateControlsImmediate();
    }
    this.render();
  }

  getSectionBounds(): { min: [number, number, number]; max: [number, number, number] } | null {
    if (this.bounds.isEmpty()) return null;
    const ox = this.sceneOrigin[0] ?? 0;
    const oy = this.sceneOrigin[1] ?? 0;
    const oz = this.sceneOrigin[2] ?? 0;
    return {
      min: [this.bounds.min.x + ox, this.bounds.min.y + oy, this.bounds.min.z + oz],
      max: [this.bounds.max.x + ox, this.bounds.max.y + oy, this.bounds.max.z + oz],
    };
  }

  private disposeSurfaceSectionCap() {
    if (this.surfaceSectionCap) {
      this.scene.remove(this.surfaceSectionCap.group);
      this.surfaceSectionCap.dispose();
      this.surfaceSectionCap = null;
      this.surfaceSectionCapEntry = null;
      this.surfaceSectionCapGeometry = null;
    }
  }

  private syncSurfaceSectionCap() {
    if (!this.sectionPlane || !this.surfaceMesh) {
      this.disposeSurfaceSectionCap();
      return;
    }
    const eligible =
      this.surfaceMode === 'solid' && this.surfaceMesh.visible && !this.motionOutline?.visible;
    if (!eligible) {
      this.surfaceSectionCap?.setVisible(false);
      return;
    }
    const mat = this.surfaceMesh.material as THREE.MeshStandardMaterial | THREE.MeshBasicMaterial;
    const capColor = mat.vertexColors ? 0x719cbb : mat.color.getHex();
    if (!this.surfaceSectionCap || this.surfaceSectionCapGeometry !== this.surfaceMesh.geometry) {
      this.disposeSurfaceSectionCap();
      this.surfaceSectionCap = new SectionStencilCapController(SECTION_CAP_RENDER_ORDER_BASE);
      this.surfaceSectionCapEntry = this.surfaceSectionCap.addSolid(this.surfaceMesh.geometry, {
        color: capColor,
        roughness: 0.65,
        metalness: 0.05,
        lighting: this.settings.lighting,
      });
      this.surfaceSectionCapGeometry = this.surfaceMesh.geometry;
      this.scene.add(this.surfaceSectionCap.group);
    } else {
      this.surfaceSectionCapEntry?.updateAppearance({
        color: capColor,
        lighting: this.settings.lighting,
      });
    }
    this.surfaceSectionCap.updatePlane(this.sectionPlane, this.bounds);
    this.surfaceSectionCap.setVisible(true);
  }

  private applySectionClip() {
    let plane: THREE.Plane | null = null;
    if (this.settings.sectionEnabled && !this.bounds.isEmpty()) {
      const axisIndex =
        this.settings.sectionAxis === 'x' ? 0 : this.settings.sectionAxis === 'y' ? 1 : 2;
      const minVal = this.bounds.min.getComponent(axisIndex);
      const maxVal = this.bounds.max.getComponent(axisIndex);
      const pos = Math.min(1, Math.max(0, this.settings.sectionPosition));
      const coord = minVal + (maxVal - minVal) * pos;
      const normal = new THREE.Vector3();
      normal.setComponent(axisIndex, this.settings.sectionInverted ? 1 : -1);
      const constant = this.settings.sectionInverted ? -coord : coord;
      plane = new THREE.Plane(normal, constant);
    }
    this.sectionPlane = plane;
    const planes = plane ? [plane] : [];
    this.particleLayer?.setClippingPlane(plane);
    let phaseMeshIndex = 0;
    Object.values(this.phaseLayers).forEach((layer) => {
      if (!layer) return;
      if (layer instanceof PhaseMeshLayer) {
        layer.setClippingPlane(
          plane,
          SECTION_PHASE_CAP_RENDER_ORDER_BASE + phaseMeshIndex * 3,
          this.bounds
        );
        phaseMeshIndex += 1;
      } else {
        layer.setClippingPlane(plane);
      }
    });
    this.rigidLayer.setClippingPlane(plane, this.bounds);
    this.stage.setClippingPlane(plane);
    if (this.surfaceMesh) {
      const mat = this.surfaceMesh.material as THREE.Material;
      const hadClip = Boolean(mat.clippingPlanes && mat.clippingPlanes.length > 0);
      mat.clippingPlanes = planes;
      if (hadClip !== (planes.length > 0)) mat.needsUpdate = true;
    }
    this.syncSurfaceSectionCap?.();
    if (this.contourLines) {
      const mat = this.contourLines.material as THREE.Material;
      const hadClip = Boolean(mat.clippingPlanes && mat.clippingPlanes.length > 0);
      mat.clippingPlanes = planes;
      if (hadClip !== (planes.length > 0)) mat.needsUpdate = true;
    }
    const applyPlanesToObject = (obj: THREE.Object3D) => {
      if (isOctreeInstancedGrid(obj)) {
        obj.setClippingPlane(plane);
        return;
      }
      if (!('material' in obj) || !obj.material) return;
      const mats = Array.isArray(obj.material)
        ? (obj.material as THREE.Material[])
        : [obj.material as THREE.Material];
      for (const mat of mats) {
        const hadClip = Boolean(mat.clippingPlanes && mat.clippingPlanes.length > 0);
        mat.clippingPlanes = planes;
        if (hadClip !== (planes.length > 0)) mat.needsUpdate = true;
      }
    };
    this.gridLayer.traverse(applyPlanesToObject);
    this.domainLayer.traverse(applyPlanesToObject);
    this.canvas.dataset.sectionEnabled = plane ? 'true' : 'false';
    this.canvas.dataset.sectionAxis = this.settings.sectionAxis;
    this.canvas.dataset.sectionPosition = String(this.settings.sectionPosition);
    this.rebuildSectionGuide();
    this.rebuildSectionSlice();
  }

  private rebuildSectionSlice() {
    disposeGroup(this.sectionSliceLayer);
    if (!this.sectionPlane || !this.settings.sectionEnabled || !this.gridVisible || !this.lastGrid || this.bounds.isEmpty()) {
      this.sectionSliceLayer.visible = false;
      return;
    }
    const axisIndex = (
      this.settings.sectionAxis === 'x' ? 0 : this.settings.sectionAxis === 'y' ? 1 : 2
    ) as 0 | 1 | 2;
    const minVal = this.bounds.min.getComponent(axisIndex);
    const maxVal = this.bounds.max.getComponent(axisIndex);
    const pos = Math.min(1, Math.max(0, this.settings.sectionPosition));
    const coord = minVal + (maxVal - minVal) * pos;
    const hasLeafBoxes = Boolean(
      this.lastGrid.grid.leaf_boxes_m && this.lastGrid.grid.leaf_boxes_m.length >= 6
    );
    const usesAxesBranch =
      !hasLeafBoxes &&
      this.lastGrid.grid.kind !== 'octree' &&
      Boolean(
        this.lastGrid.grid.axes_m &&
          this.lastGrid.grid.axes_m.x.length >= 2 &&
          this.lastGrid.grid.axes_m.y.length >= 2 &&
          this.lastGrid.grid.axes_m.z.length >= 2
      );
    const sliceAxisOrigin = this.lastGrid.axisOrigin ?? this.sceneOrigin ?? [0, 0, 0];
    const sliceResidualOrigin = this.lastGrid.residualOrigin ?? [0, 0, 0];
    const geom = buildGridSectionSliceGeometry({
      kind: this.lastGrid.grid.kind,
      leafBoxes: this.lastGrid.grid.leaf_boxes_m,
      axes_m: this.lastGrid.grid.axes_m,
      edges: this.lastGrid.grid.edges_m,
      edgeScale: this.lastGrid.scale,
      origin: usesAxesBranch ? sliceAxisOrigin : sliceResidualOrigin,
      axisIndex,
      coord,
    });
    if (!geom) {
      this.sectionSliceLayer.visible = false;
      return;
    }
    const bgHex = this.background.replace('#', '');
    const r = Number.parseInt(bgHex.slice(0, 2), 16) || 0;
    const g = Number.parseInt(bgHex.slice(2, 4), 16) || 0;
    const b = Number.parseInt(bgHex.slice(4, 6), 16) || 0;
    const isDark = 0.2126 * r + 0.7152 * g + 0.0722 * b < 140;
    const mat = createGridSectionSliceMaterial(isDark);
    const lines = new THREE.LineSegments(geom, mat);
    lines.name = 'section-slice-grid';
    lines.renderOrder = SECTION_SLICE_RENDER_ORDER;
    this.sectionSliceLayer.add(lines);
    this.sectionSliceLayer.visible = true;
  }

  updateComputationalGrid(
    domain?: ComputationalDomain,
    units?: string,
    visible = this.gridVisible
  ) {
    const prevVisible = this.gridVisible;
    this.gridVisible = Boolean(visible);
    if (!this.gridVisible || !hasDomainGrid(domain, units) || !domain?.grid) {
      const hadChildren =
        this.gridLayer.children.length > 0 || (this.sectionSliceLayer?.children.length ?? 0) > 0;
      disposeGroup(this.gridLayer);
      if (this.sectionSliceLayer) disposeGroup(this.sectionSliceLayer);
      this.lastGrid = null;
      this.lastGridDomain = undefined;
      this.lastGridUnits = undefined;
      this.previousGridFingerprint = '';
      this.gridLayer.visible = false;
      if (this.sectionSliceLayer) this.sectionSliceLayer.visible = false;
      if (!domain?.grid) {
        this.canvas.dataset.computationalGridKind = '';
        this.canvas.dataset.computationalGridCells = '';
      } else {
        this.canvas.dataset.computationalGridKind = domain.grid.kind;
        const count = domain.grid.leaf_count ?? domain.grid.cell_count;
        this.canvas.dataset.computationalGridCells = typeof count === 'number' ? String(count) : '';
      }
      if (hadChildren || prevVisible !== this.gridVisible) this.render();
      return;
    }

    this.lastGridDomain = domain;
    this.lastGridUnits = units;
    const scale = domainGridScale(domain, units) ?? 1;
    const metersScale = resolveMetersToSceneScale(domain, units);
    const grid = domain.grid;
    const baseOrigin = this.sceneOrigin ?? [0, 0, 0];
    const gridOffM = normalizeOriginTriple(grid.origin_offset_m);
    const axisOrigin: [number, number, number] = this.hasExplicitFrameOrigin
      ? [baseOrigin[0], baseOrigin[1], baseOrigin[2]]
      : gridOffM
        ? [gridOffM[0] * metersScale, gridOffM[1] * metersScale, gridOffM[2] * metersScale]
        : [baseOrigin[0], baseOrigin[1], baseOrigin[2]];
    const gOff = gridOffM ?? [0, 0, 0];
    const residualOrigin: [number, number, number] = [
      axisOrigin[0] - gOff[0] * scale,
      axisOrigin[1] - gOff[1] * scale,
      axisOrigin[2] - gOff[2] * scale,
    ];
    this.canvas.dataset.computationalGridKind = grid.kind;
    const count = grid.leaf_count ?? grid.cell_count;
    this.canvas.dataset.computationalGridCells = typeof count === 'number' ? String(count) : '';

    const hasLeafBoxes = Boolean(grid.leaf_boxes_m && grid.leaf_boxes_m.length >= 6);
    const hasLegacyGeometry = Boolean(
      (grid.kind === 'octree' && grid.edges_m && grid.edges_m.length >= 6) ||
        (grid.kind !== 'octree' &&
          grid.axes_m &&
          grid.axes_m.x?.length >= 2 &&
          grid.axes_m.y?.length >= 2 &&
          grid.axes_m.z?.length >= 2)
    );
    if (!hasLeafBoxes && !hasLegacyGeometry) {
      // Metadata-only grid while on-demand leaf_boxes_m binary payload is loading.
      // Never draw coarse root axes_m for octree, and keep the previous octree visible
      // across frame transitions without flickering until the new frame's leaves arrive.
      if (
        grid.kind === 'octree' &&
        this.lastGrid?.grid.kind === 'octree' &&
        this.gridLayer.children.length > 0
      ) {
        return;
      }
      this.lastGrid = null;
      disposeGroup(this.gridLayer);
      if (this.sectionSliceLayer) {
        disposeGroup(this.sectionSliceLayer);
        this.sectionSliceLayer.visible = false;
      }
      this.gridLayer.visible = false;
      this.previousGridFingerprint = '';
      return;
    }

    this.lastGrid = { grid, scale, axisOrigin, residualOrigin };

    const fp = computeSceneGridFingerprint(grid, scale, axisOrigin);
    let rebuilt = false;
    if (fp !== this.previousGridFingerprint || this.gridLayer.children.length === 0) {
      disposeGroup(this.gridLayer);
      if (hasLeafBoxes && grid.leaf_boxes_m) {
        const leafCount = Math.floor(grid.leaf_boxes_m.length / 6);
        const instanced = new OctreeInstancedGrid(grid.leaf_boxes_m, {
          scale,
          origin: residualOrigin,
          color: 0x64748b,
          opacity: computeOctreeLeafOpacity(leafCount),
          clippingPlane: this.sectionPlane,
        });
        instanced.name = 'computational-grid';
        this.gridLayer.add(instanced);
      } else {
        const geometry = buildComputationalGridGeometry(grid, scale, axisOrigin);
        const material = new THREE.LineBasicMaterial({
          color: 0x64748b,
          transparent: true,
          opacity: computeSceneGridOpacity(grid),
          depthWrite: false,
          clippingPlanes: this.sectionPlane ? [this.sectionPlane] : [],
        });
        const lines = new THREE.LineSegments(geometry, material);
        lines.name = 'computational-grid';
        this.gridLayer.add(lines);
      }
      this.previousGridFingerprint = fp;
      rebuilt = true;
    }

    if (rebuilt || prevVisible !== this.gridVisible) {
      this.rebuildSectionSlice?.();
    }

    if (!this.gridLayer.visible || rebuilt || prevVisible !== this.gridVisible) {
      this.gridLayer.visible = true;
      this.render();
    }
  }

  exportSvg(options: {
    mode: SvgExportMode;
    scale?: ScreenshotScale;
    legends?: SvgLegendSpec[];
    timeHudText?: string;
  }): string {
    this.flushWaterResize();
    const mode = options.mode;
    let rasterBackdropDataUrl: string | null = null;
    if (mode === 'hybrid') {
      const prevGrid = this.gridLayer.visible;
      const prevSlice = this.sectionSliceLayer.visible;
      const prevDomain = this.domainLayer.visible;
      const prevContour = this.contourLines?.visible ?? false;
      this.gridLayer.visible = false;
      this.sectionSliceLayer.visible = false;
      this.domainLayer.visible = false;
      if (this.contourLines) this.contourLines.visible = false;
      const restore = this.renderNow(options.scale ?? 2);
      try {
        rasterBackdropDataUrl = this.canvas.toDataURL('image/png');
      } finally {
        this.gridLayer.visible = prevGrid;
        this.sectionSliceLayer.visible = prevSlice;
        this.domainLayer.visible = prevDomain;
        if (this.contourLines) this.contourLines.visible = prevContour;
        restore?.();
        this.renderNow();
      }
    }

    const surfaceObjects: THREE.Object3D[] = [];
    if (this.surfaceMesh && this.surfaceMesh.visible) surfaceObjects.push(this.surfaceMesh);
    if (this.rigidLayer.group.visible) surfaceObjects.push(this.rigidLayer.group);
    for (const layer of Object.values(this.phaseLayers)) {
      if (layer instanceof PhaseMeshLayer && layer.mesh.visible) {
        surfaceObjects.push(layer.mesh);
      }
    }

    const particleClouds: SvgParticleCloudInput[] = [];
    if (mode === 'vector') {
      if (this.particleLayer && this.particleLayer.mesh.visible && this.activeCloud) {
        const fieldKey = this.activeField ?? '';
        const values = fieldKey ? this.activeCloud.fields[fieldKey] : undefined;
        const range = fieldKey
          ? (this.previousFrame?.ranges?.[fieldKey] ?? this.activeCloud.ranges[fieldKey] ?? null)
          : null;
        const colors = buildSvgScalarColors(
          values,
          this.activeCloud.count,
          range,
          FIELD_COLORS
        );
        particleClouds.push({
          positions: this.activeCloud.positions,
          ...(colors ? { colors } : {}),
          count: this.activeCloud.count,
          radiusWorld: Math.max(1e-4, this.particleLayer.displayRadius),
          defaultColor: '#38bdf8',
        });
      }
      for (const name of RENDER_PHASE_KEYS) {
        const layer = this.phaseLayers[name];
        const cloud = this.phaseClouds[name];
        if (layer instanceof ParticleCloudLayer && layer.mesh.visible && cloud) {
          const opts = this.phaseOptions[name];
          const pal = getPalette(
            opts.palette ??
              (name === 'water' ? 'cool_warm' : name === 'rigid' ? 'cividis' : 'rainbow')
          );
          const fieldKey = !opts.uniformColor && opts.field ? opts.field : '';
          const values = fieldKey ? cloud.fields[fieldKey] : undefined;
          const range = fieldKey
            ? (opts.range ??
              this.previousFrame?.phases?.[name]?.ranges?.[fieldKey] ??
              cloud.ranges[fieldKey] ??
              null)
            : null;
          const colors = buildSvgScalarColors(values, cloud.count, range, pal.stops);
          particleClouds.push({
            positions: cloud.positions,
            ...(colors ? { colors } : {}),
            count: cloud.count,
            radiusWorld: Math.max(1e-4, layer.displayRadius),
            defaultColor: opts.uniformColor
              ? pal.uniformHex
              : name === 'water'
                ? '#38bdf8'
                : name === 'rigid'
                  ? '#94a3b8'
                  : '#f59e0b',
          });
        }
      }
    }

    const domainBoxObjects = this.domainLayer?.visible
      ? this.domainOutline
        ? this.domainOutline.visible
          ? [this.domainOutline]
          : []
        : this.boundaryPortsGroup
          ? this.domainLayer.children.filter((child) => child !== this.boundaryPortsGroup)
          : [this.domainLayer]
      : [];
    const boundaryPortObjects =
      this.domainLayer?.visible && this.boundaryPortsGroup?.visible
        ? [this.boundaryPortsGroup]
        : [];

    return exportViewportToSvg({
      width: Math.max(1, this.width),
      height: Math.max(1, this.height),
      camera: this.camera,
      backgroundColor: this.background,
      mode,
      rasterBackdropDataUrl,
      sectionPlane: this.sectionPlane,
      surfaceObjects,
      octreeGridObjects: this.gridLayer.visible ? [this.gridLayer] : [],
      sectionSliceObjects: this.sectionSliceLayer.visible ? [this.sectionSliceLayer] : [],
      domainBoxObjects,
      cadEdgeObjects: this.contourLines?.visible ? [this.contourLines] : [],
      boundaryPortObjects,
      particleClouds,
      legends: options.legends,
      timeHudText: options.timeHudText,
      showAxesTriad: true,
    });
  }

  private rebuildSectionGuide() {
    disposeGroup(this.sectionGuide);
    if (!this.sectionPlane || !this.settings.sectionEnabled || this.bounds.isEmpty()) return;
    const axisIndex =
      this.settings.sectionAxis === 'x' ? 0 : this.settings.sectionAxis === 'y' ? 1 : 2;
    const minVal = this.bounds.min.getComponent(axisIndex);
    const maxVal = this.bounds.max.getComponent(axisIndex);
    const pos = Math.min(1, Math.max(0, this.settings.sectionPosition));
    const coord = minVal + (maxVal - minVal) * pos;
    const size = this.bounds.getSize(new THREE.Vector3());
    const pad = Math.max(size.length() * 0.02, 1e-4);
    const uAxis = (axisIndex + 1) % 3;
    const vAxis = (axisIndex + 2) % 3;
    const u0 = this.bounds.min.getComponent(uAxis) - pad;
    const u1 = this.bounds.max.getComponent(uAxis) + pad;
    const v0 = this.bounds.min.getComponent(vAxis) - pad;
    const v1 = this.bounds.max.getComponent(vAxis) + pad;
    const pt = (u: number, v: number) => {
      const vec = new THREE.Vector3();
      vec.setComponent(axisIndex, coord);
      vec.setComponent(uAxis, u);
      vec.setComponent(vAxis, v);
      return vec;
    };
    const p00 = pt(u0, v0);
    const p10 = pt(u1, v0);
    const p11 = pt(u1, v1);
    const p01 = pt(u0, v1);
    const borderGeo = new THREE.BufferGeometry().setFromPoints([
      p00, p10,
      p10, p11,
      p11, p01,
      p01, p00,
    ]);
    const axisColors = [0xef4444, 0x22c55e, 0x3b82f6];
    const color = axisColors[axisIndex];
    const border = new THREE.LineSegments(
      borderGeo,
      new THREE.LineBasicMaterial({ color, transparent: true, opacity: 0.72, depthTest: true })
    );
    border.name = 'section-plane-frame';
    border.renderOrder = SECTION_GUIDE_RENDER_ORDER;
    this.sectionGuide.add(border);
  }

  get supportsWater() {
    return this.stage.supportsWater;
  }

  setOrientationBottomOffset(px: number) {
    const next = Math.max(8, Math.round(px));
    if (this.orientationBottomOffset === next) return;
    this.orientationBottomOffset = next;
    this.render();
  }

  private applySurfaceSettings() {
    if (!this.surfaceMesh) return;
    let material = this.surfaceMesh.material as
      THREE.MeshBasicMaterial | THREE.MeshStandardMaterial;
    let recreated = false;
    if (material instanceof THREE.MeshStandardMaterial !== this.settings.lighting) {
      const old = material;
      const options = { color: old.color, vertexColors: old.vertexColors, side: THREE.DoubleSide };
      material = this.settings.lighting
        ? new THREE.MeshStandardMaterial({ ...options, roughness: 0.65, metalness: 0.05 })
        : new THREE.MeshBasicMaterial(options);
      material.clippingPlanes = this.sectionPlane ? [this.sectionPlane] : [];
      this.surfaceMesh.material = material;
      old.dispose();
      recreated = true;
    }
    const nextTransparent = this.surfaceMode === 'translucent';
    const nextOpacity = nextTransparent ? 0.38 : 1;
    const nextDepthWrite = !nextTransparent;
    if (
      recreated ||
      material.wireframe ||
      material.transparent !== nextTransparent ||
      material.depthWrite !== nextDepthWrite
    ) {
      material.wireframe = false;
      material.transparent = nextTransparent;
      material.depthWrite = nextDepthWrite;
      material.needsUpdate = true;
    }
    material.opacity = nextOpacity;
    // Wireframe is represented by the same filtered outer/crease contour
    // geometry used for solid and translucent views. Hiding the fill here
    // keeps coplanar triangulation lines out of the view without losing the
    // actual model silhouette.
    this.surfaceMesh.visible = this.surfaceMode !== 'wireframe' && !this.motionOutline?.visible;
    this.surfaceMesh.castShadow = this.settings.shadows && this.surfaceMode === 'solid';
    // Avoid shadow acne obscuring a quantitative mesh field; its ground shadow remains available.
    this.surfaceMesh.receiveShadow =
      this.surfaceMesh.castShadow && !this.previousFrame?.mesh_fields;
    this.syncSurfaceSectionCap();
  }

  private buildOrientation(colors: number[]) {
    disposeGroup(this.orientation);
    ['X', 'Y', 'Z'].forEach((label, axis) => {
      const direction = new THREE.Vector3().setComponent(axis, 1);
      this.orientation.add(
        new THREE.ArrowHelper(direction, new THREE.Vector3(), 1, colors[axis], 0.16, 0.09)
      );
      const sprite = textSprite(label, `#${colors[axis].toString(16)}`, 0.52);
      sprite.position.copy(direction).multiplyScalar(1.3);
      this.orientation.add(sprite);
    });
  }

  private buildDimensions() {
    disposeGroup(this.dimensions);
    this.dimensionAxes = [];
    if (this.bounds.isEmpty()) return;
    const size = this.bounds.getSize(new THREE.Vector3());
    const span = Math.max(size.length(), 0.001);
    const origin = this.bounds.min.clone().add(new THREE.Vector3(-span * 0.025, -span * 0.025, 0));
    const bgColor = new THREE.Color(this.background);
    const dark = bgColor.r * 0.2126 + bgColor.g * 0.7152 + bgColor.b * 0.0722 < 0.35;
    const ink = dark ? '#a1a1aa' : '#52525b';
    [0, 1, 2].forEach((axis) => {
      if (size.getComponent(axis) <= span * 1e-9) return;
      const group = new THREE.Group();
      const start = origin.clone().setComponent(axis, this.bounds.min.getComponent(axis));
      const end = start.clone().setComponent(axis, this.bounds.max.getComponent(axis));
      const lines: THREE.Vector3[] = [start, end];
      for (let tick = 0; tick <= 4; tick++) {
        const axisSpan = size.getComponent(axis);
        const value = this.bounds.min.getComponent(axis) + (axisSpan * tick) / 4;
        const point = start.clone().setComponent(axis, value);
        const offsetAxis = axis === 0 ? 1 : 0;
        const offset = new THREE.Vector3().setComponent(offsetAxis, -span * 0.012);
        lines.push(point, point.clone().add(offset));
        if (tick === 0 && axis !== 0) continue;
        const worldValue = value + (this.sceneOrigin[axis] ?? 0);
        const number =
          axisSpan > 0 && Math.abs(worldValue) / axisSpan > 500
            ? formatScaleNumber(worldValue, axisSpan)
            : Number(worldValue.toPrecision(4)).toString();
        const sprite = textSprite(number, ink, span * 0.03125, true);
        const labelOffset = offset.clone();
        sprite.position.copy(point).add(labelOffset.multiplyScalar(3));
        group.add(sprite);
      }
      group.add(
        new THREE.LineSegments(
          new THREE.BufferGeometry().setFromPoints(lines),
          new THREE.LineBasicMaterial({ color: ink, transparent: true, opacity: 0.6 })
        )
      );
      this.dimensions.add(group);
      this.dimensionAxes.push({ group, start, end });
    });
  }

  private applyHeavySurfaceMotionSimplified(active: boolean) {
    if (!this.motionOutline || !this.surfaceMesh) return;
    if (active) {
      this.surfaceMesh.visible = false;
      this.surfaceSectionCap?.setVisible(false);
      this.motionOutline.visible = true;
      this.highlights.visible = false;
      this.selection.visible = false;
    } else {
      this.motionOutline.visible = false;
      this.surfaceMesh.visible = this.surfaceMode !== 'wireframe';
      this.highlights.visible = true;
      this.selection.visible = true;
      this.syncSurfaceSectionCap();
    }
  }

  private startInteraction = () => {
    clearTimeout(this.interactionTimer);
    if (!this.interacting) {
      this.interactionMoved = false;
      this._startCamPos.copy(this.camera.position);
      this._startCamTarget.copy(this.controls.target);
      this._startCamZoom = this.camera instanceof THREE.OrthographicCamera ? this.camera.zoom : 1;
    }
    this.interacting = true;
    this.canvas.dataset.interacting = 'true';
    this.applyHeavySurfaceMotionSimplified(true);
    this.render();
  };
  private endInteraction = () => {
    clearTimeout(this.interactionTimer);
    this.interactionTimer = setTimeout(() => {
      this.interacting = false;
      this.interactionMoved = false;
      this.canvas.dataset.interacting = 'false';
      this.applyHeavySurfaceMotionSimplified(false);
      this.render();
      this.onCameraChange?.();
    }, 140);
  };

  private handleWindowPointerUp = () => {
    if (this.interacting) this.endInteraction();
  };

  private handleWindowPointerMove = (event: PointerEvent) => {
    if (this.interacting && event.buttons === 0) {
      this.endInteraction();
    }
  };

  private handleVisibilityChange = () => {
    if (document.hidden) this.forceEndInteraction();
  };

  private forceEndInteraction = () => {
    clearTimeout(this.interactionTimer);
    if (!this.interacting && !this.interactiveSimplified && !this.motionOutline?.visible) return;
    this.interacting = false;
    this.interactionMoved = false;
    this.canvas.dataset.interacting = 'false';
    this.applyHeavySurfaceMotionSimplified(false);
    this.render();
    this.onCameraChange?.();
  };
  /** Read-only diagnostics for repeatable local performance checks. */
  diagnostics() {
    const phasePoints = Object.values(this.phaseLayers).reduce(
      (sum, layer) => sum + (layer?.count ?? 0),
      0
    );
    return {
      times: [...this.frameTimes],
      geometries: this.renderer.info.memory.geometries,
      textures: this.renderer.info.memory.textures,
      previewPoints: (this.particleLayer?.count ?? 0) + phasePoints,
      frameTimeEmaMs: this.adaptiveController.frameTimeEmaMs,
      pixelRatio: this.renderer.getPixelRatio(),
    };
  }

  private handleContextLost = (event: Event) => {
    event.preventDefault();
    this.releaseDfgLut();
    this.contextLost = true;
    this.onRenderError?.(new Error('WebGL 上下文已丢失。'));
    if (this.renderRequest) {
      cancelAnimationFrame(this.renderRequest);
      this.renderRequest = 0;
    }
  };

  private handleContextRestored = () => {
    if (this.disposed) return;
    this.releaseDfgLut = trackRendererDfgLut(this.renderer);
    this.contextLost = false;
    this.stage.handleContextRestored();
    if (this.backgroundTexture) {
      this.backgroundTexture.needsUpdate = true;
    }
    this.lastAppliedPixelRatio = 0;
    this.applyEffectivePixelRatio(this.interacting);
    this.renderer.shadowMap.needsUpdate = true;
    this.previousFrame = null;
    this.previousDomainKey = '';
    this.previousGridFingerprint = '';
    this.onContextRestored?.();
    this.render();
  };

  /** Synchronously flush a full-resolution frame into the back buffer before readback/export. */
  renderNow(scaleOverride?: number): (() => void) | void {
    if (this.disposed || this.contextLost) return undefined;
    if (scaleOverride) this.flushWaterResize();
    if (this.renderRequest) {
      cancelAnimationFrame(this.renderRequest);
      this.renderRequest = 0;
    }
    const useOverride = Boolean(scaleOverride && scaleOverride > 0 && this.width > 0 && this.height > 0);
    if (useOverride) {
      const maxDim = Math.min(6144, this.stage.capabilities.maxTextureSize || 6144);
      this.capturePixelRatioOverride = computeSafeCapturePixelRatio(
        this.width,
        this.height,
        scaleOverride!,
        maxDim
      );
    }
    this.drawFrame(true);
    if (!useOverride) return undefined;
    return () => {
      this.capturePixelRatioOverride = null;
      if (!this.disposed && !this.contextLost) {
        this.drawFrame(true);
      }
    };
  }

  private render = () => {
    if (this.disposed || this.contextLost || this.renderRequest) return;
    this.renderRequest = requestAnimationFrame(this.draw);
  };

  private draw = () => {
    this.renderRequest = 0;
    try {
      this.drawFrame(false);
    } catch (cause) {
      if (!this.onRenderError) throw cause;
      this.onRenderError(cause);
    }
  };

  private drawFrame(synchronous: boolean) {
    if (this.disposed || this.contextLost) return;
    const now = window.performance.now();
    if (!synchronous && this.interacting && this.lastDrawTime && now - this.lastDrawTime < 200) {
      const elapsed = now - this.lastDrawTime;
      this.frameTimes.push(elapsed);
      if (this.frameTimes.length > 600) this.frameTimes.shift();
    }
    this.lastDrawTime = now;

    // Advance OrbitControls damping safely without triggering a duplicate render request.
    let dampingSettling = false;
    let dampingVisualMotion = false;
    if (!synchronous && this.controls.enableDamping) {
      this._camPosBefore.copy(this.camera.position);
      this._camTargetBefore.copy(this.controls.target);
      this.updatingControls = true;
      try {
        this.controls.update();
      } finally {
        this.updatingControls = false;
      }
      const dist = Math.max(this.camera.position.distanceTo(this.controls.target), 1e-4);
      const delta =
        this.camera.position.distanceTo(this._camPosBefore) +
        this.controls.target.distanceTo(this._camTargetBefore);
      const rel = delta / dist;
      dampingSettling = rel > 2e-5;
      dampingVisualMotion = rel > 5e-4;
    }

    const activeInteraction =
      ((this.interacting && this.interactionMoved) || dampingVisualMotion) && !synchronous;
    const heavyScene = this.applyInteractiveLod(activeInteraction);
    this.applyEffectivePixelRatio(activeInteraction, activeInteraction && heavyScene);
    const pixelRatio = this.renderer.getPixelRatio();
    this.particleLayer?.setView(this.camera, this.height, pixelRatio);

    this._phaseLayersList.length = 0;
    let phaseDrawCount = 0;
    let activePhaseDisplayRadius = 0;
    for (const key of RENDER_PHASE_KEYS) {
      const layer = this.phaseLayers[key];
      if (!layer) continue;
      this._phaseLayersList.push(layer);
      layer.setView(this.camera, this.height, pixelRatio);
      if (layer.mesh.visible) {
        phaseDrawCount +=
          layer instanceof ParticleCloudLayer ? layer.mesh.geometry.drawRange.count : layer.count;
      }
      if (!activePhaseDisplayRadius && layer instanceof ParticleCloudLayer) {
        activePhaseDisplayRadius = layer.displayRadius;
      }
    }

    const drawCount =
      (this.particleLayer?.mesh.geometry.drawRange.count ?? 0) + phaseDrawCount;
    this.canvas.dataset.drawParticles = String(drawCount);
    this.camera.updateMatrixWorld();

    for (let i = 0; i < this.dimensionAxes.length; i++) {
      const { group, start, end } = this.dimensionAxes[i];
      this._projA.copy(start).project(this.camera);
      this._projB.copy(end).project(this.camera);
      // A ruler facing directly into the camera has no readable screen length.
      // Hide that ruler in aligned views instead of stacking all of its numbers.
      group.visible =
        Math.hypot(
          (this._projA.x - this._projB.x) * this.width,
          (this._projA.y - this._projB.y) * this.height
        ) /
          2 >
        65;
    }

    this.renderer.setViewport(0, 0, this.width, this.height);
    const hasPhaseLayers = this._phaseLayersList.length > 0;
    const water =
      !hasPhaseLayers &&
      this.settings.appearance === 'water' &&
      !!this.particleLayer?.mesh.visible &&
      this.stage.supportsWater;
    const waterHasStencil = water
      ? this.stage.prepareWaterTarget
        ? this.stage.prepareWaterTarget()
        : Boolean(this.stage.hasStencilBuffer)
      : true;
    const surfaceVisible = this.surfaceMesh?.visible;
    const surfaceCapVisible = this.surfaceSectionCap?.group.visible;
    const rigidCapVisible = this.rigidLayer.getSectionCapVisible?.();
    let savedPhaseCapStates: Array<[PhaseMeshLayer, boolean]> | null = null;
    // A reconstructed particle surface replaces the initial shell while water is shown;
    // its matching `surfaceSectionCap` hides whenever `surfaceMesh` is hidden or when the
    // offscreen water FBO lacks a stencil attachment. Visible `rigidLayer` and `phaseLayers`
    // retain solid section caps in the refractive background FBO when `hasStencilBuffer` is true,
    // and are uniformly suppressed & restored whenever `!hasStencilBuffer`.
    if (water && this.surfaceMesh) this.surfaceMesh.visible = false;
    if (water && this.surfaceSectionCap && (!waterHasStencil || !this.surfaceMesh?.visible)) {
      this.surfaceSectionCap.setVisible(false);
    }
    if (water && !waterHasStencil) {
      this.rigidLayer.setSectionCapVisible?.(false);
      for (const layer of Object.values(this.phaseLayers)) {
        if (layer instanceof PhaseMeshLayer) {
          if (!savedPhaseCapStates) savedPhaseCapStates = [];
          savedPhaseCapStates.push([layer, layer.getSectionCapVisible()]);
          layer.setSectionCapVisible(false);
        }
      }
    }
    this.canvas.dataset.appearance = water ? 'water' : 'field';
    this.canvas.dataset.particleShape = this.settings.particleShape;
    this.canvas.dataset.particleRadius = String(
      this.particleLayer?.displayRadius ?? activePhaseDisplayRadius
    );
    const renderStart = window.performance.now();
    try {
      this.stage.render(
        this.camera,
        hasPhaseLayers ? null : this.particleLayer,
        this.bounds,
        this.settings,
        this.adaptiveController.getFluidQuality(activeInteraction, activeInteraction && heavyScene)
      );
    } finally {
      if (this.surfaceMesh && surfaceVisible !== undefined) {
        this.surfaceMesh.visible = surfaceVisible;
      }
      if (this.surfaceSectionCap && surfaceCapVisible !== undefined) {
        this.surfaceSectionCap.setVisible(surfaceCapVisible);
      }
      if (water && !waterHasStencil) {
        if (rigidCapVisible !== undefined) {
          this.rigidLayer.setSectionCapVisible?.(rigidCapVisible);
        }
        if (savedPhaseCapStates) {
          for (let i = 0; i < savedPhaseCapStates.length; i += 1) {
            const [layer, wasVisible] = savedPhaseCapStates[i]!;
            layer.setSectionCapVisible(wasVisible);
          }
        }
      }
    }
    // A separate viewport keeps the direction axes outside the model at every zoom level.
    const inset = Math.min(96, this.width / 4, this.height / 4);
    const bottomY = Math.min(this.orientationBottomOffset, Math.max(8, this.height - inset - 8));
    this.orientation.quaternion.copy(this.camera.quaternion).invert();
    this.renderer.autoClear = false;
    this.renderer.clearDepth();
    this.renderer.setViewport(8, bottomY, inset, inset);
    this.renderer.render(this.orientationScene, this.orientationCamera);
    this.renderer.autoClear = true;
    this.renderer.setViewport(0, 0, this.width, this.height);

    if (!synchronous) {
      this.adaptiveController.recordFrameDuration(window.performance.now() - renderStart);
      if (dampingSettling) {
        this.render();
      }
    }
  }

  dispose() {
    if (this.disposed) return;
    this.disposed = true;
    this.onCameraChange =
      this.onContextMenu =
      this.onSelection =
      this.onRenderError =
      this.onContextRestored =
        undefined;
    this.controls.removeEventListener('change', this.handleControlsChange);
    this.controls.removeEventListener('start', this.startInteraction);
    this.controls.removeEventListener('end', this.endInteraction);
    this.unregisterCanvasRender();
    this.unsubscribeGpuSettings();
    cancelAnimationFrame(this.renderRequest);
    clearTimeout(this.interactionTimer);
    clearTimeout(this.waterResizeTimer);
    this.observer.disconnect();
    this.controls.dispose();
    this.canvas.removeEventListener('dblclick', this.resetView);
    clearTimeout(this.fitTimer);
    this.canvas.removeEventListener('pointerdown', this.pointerDown);
    this.canvas.removeEventListener('pointerup', this.pointerUp);
    this.canvas.removeEventListener('contextmenu', this.contextMenu);
    this.canvas.removeEventListener('keydown', this.keyDown);
    this.canvas.removeEventListener('webglcontextlost', this.handleContextLost);
    this.canvas.removeEventListener('webglcontextrestored', this.handleContextRestored);
    this.canvas.removeEventListener('pointercancel', this.forceEndInteraction);
    this.canvas.removeEventListener('lostpointercapture', this.forceEndInteraction);
    window.removeEventListener('pointerup', this.handleWindowPointerUp);
    window.removeEventListener('pointermove', this.handleWindowPointerMove);
    window.removeEventListener('blur', this.forceEndInteraction);
    document.removeEventListener('visibilitychange', this.handleVisibilityChange);
    disposeGroup(this.highlights);
    disposeGroup(this.selection);
    disposeGroup(this.sectionGuide);
    this.disposeSurfaceSectionCap();
    for (const layer of Object.values(this.phaseLayers)) {
      if (layer instanceof PhaseMeshLayer) {
        layer.dispose();
      }
    }
    disposeGroup(this.content);
    this.rigidLayer.dispose();
    disposeGroup(this.domainLayer);
    disposeGroup(this.gridLayer);
    disposeGroup(this.sectionSliceLayer);
    disposeGroup(this.dimensions);
    disposeGroup(this.orientation);
    this.light.shadow.dispose();
    this.backgroundTexture?.dispose();
    this.backgroundTexture = null;
    this.scene.background = null;
    this.previousFrame = this.activeCloud = this.particleLayer = this.lastGrid = null;
    this.previousGridFingerprint = '';
    this.phaseClouds = {};
    this.phaseLayers = {};
    this._phaseLayersList.length = 0;
    this.sourceGeometry = undefined;
    this.surfaceMesh = this.contourLines = this.motionOutline = null;
    this.triangleFaces = [];
    this.dimensionAxes = [];
    this.stage.dispose();
    this.scene.clear();
    this.orientationScene.clear();
    this.releaseDfgLut();
    this.renderer.dispose();
    // React StrictMode reuses the same canvas after an effect cleanup. Lose the
    // context only for an actual DOM removal, after React finishes that commit.
    window.setTimeout(() => {
      if (!this.canvas.isConnected) this.renderer.forceContextLoss();
    }, 0);
  }
}
