import { hasGridTopology } from './PrecisionCadPreprocessing';
import { orientClosedInstances } from './cadWinding';
import { CadEdges, createCadEdgeMaterial } from './cadEdges';
import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type MouseEvent as ReactMouseEvent,
  type PointerEvent as ReactPointerEvent,
  type ReactNode,
  type SetStateAction,
} from 'react';
import {
  ArrowLeftRight,
  Blend,
  Check,
  Compass,
  EyeOff,
  Grid3x3,
  Info,
  Layers,
  Palette,
  RotateCcw,
  Scissors,
  SlidersHorizontal,
  View,
  X,
} from 'lucide-react';
import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { defineMessages, useIntl } from '../../i18n';
import type {
  CadDiscretizationPreview,
  CadDocument,
  CadPreviewRigidMesh,
} from '../../geometry/precisionCad';
import { CadPartIcon } from '../DeliverableFileIcon';
import { Button } from '../ui/button';
import { HintTooltip } from '../ui/Tooltip';
import { hasRunningEllipsis } from '../../utils';
import {
  createBackgroundTexture,
  createFloorGrid,
  isDarkColor,
  updateFloorGridAppearance,
} from '../Simulation/backgroundStyles';
import {
  buildBoundaryPortsGroup,
  disposeBoundaryPortsGroup,
} from '../Simulation/boundaryPorts';
import {
  AdaptiveRenderController,
  createResilientWebGLRenderer,
  probeWebGLCapabilities,
  registerCanvasRender,
  subscribeGpuRenderSettings,
  subscribeViewSettingsUpdate,
} from '../Simulation/renderCapabilities';
import {
  isViewportWhiteLocked,
  themeDefaultDisplay,
  type SectionAxis,
} from '../Simulation/viewSettings';
import {
  INTERACTIVE_PARTICLE_THRESHOLD,
  allocatePhaseBudgets,
  buildStratifiedPointIndex,
  computeInteractiveParticleBudget,
  interactiveRadiusScale,
} from '../Simulation/interactiveLod';
import { viewportStyle } from '../Simulation/viewportTheme';
import { trackRendererDfgLut } from '../Simulation/SimulationScene';
import {
  computeSafeCapturePixelRatio,
  exportCanvasToFormatBlob,
  getScreenshotFormatMeta,
  type ScreenshotScale,
  type SvgExportMode,
  type ViewportCapturePreferences,
} from '../../utils/screenshotSettings';
import { ViewportCapturePopover } from '../Viewport/ViewportCapturePopover';
import {
  buildGridSectionSliceGeometry,
  createGridSectionSliceMaterial,
} from '../Viewport/gridSectionSlice';
import {
  SECTION_CAP_RENDER_ORDER_BASE,
  SECTION_GUIDE_RENDER_ORDER,
  SECTION_SLICE_RENDER_ORDER,
  SectionStencilCapController,
  buildClosedBodyColorGroupedIndices,
} from '../Viewport/sectionStencilCap';
import {
  OctreeInstancedGrid,
  computeOctreeLeafOpacity,
  isOctreeInstancedGrid,
} from '../Viewport/OctreeInstancedGrid';
import {
  exportViewportToSvg,
  type SvgParticleCloudInput,
} from '../Viewport/viewportSvgExporter';
import {
  CAD_BACKGROUND_STYLES,
  CAD_GEOMETRY_STYLES,
  applyCadSchemeVertexColors,
  getCadGeometryPreset,
  normalizeCadViewportSettings,
  readCadViewportSettingsState,
  resolveCadTriangleColors,
  type CadBackgroundStyleId,
  type CadColorSchemeId,
  type CadViewportSettings,
} from './cadViewStyles';
import { rigidPositionsMm } from './rigidPreview';
import {
  computeBodyKeys,
  computeEntityInspection,
  formatCadArea,
  formatCadLength,
  formatCadVolume,
  type CadEntityInspection,
} from './cadEntityStats';
import { CiteQuoteIcon, ModelTreeIcon } from './ModelTreeIcons';
import type { CadDocumentStore } from './cadDocumentStore';

export type PrecisionCadMesh = {
  xyz?: Float64Array;
  indices?: Uint32Array;
  faces?: { keys: Uint32Array; table: string[] };
  instances?: { keys: Uint32Array; table: string[] };
  vertices: number[][];
  triangles: number[][];
  face_ids: string[];
  instance_ids?: string[];
};

export type PrecisionCadFaceSelection = {
  documentId: string;
  revision: number | string;
  faceId: string;
};

export type PrecisionCadLayerControls = {
  showBody: boolean;
  wireframe: boolean;
  showDomain: boolean;
  showGrid: boolean;
  showSolidParticles: boolean;
  showFluidParticles: boolean;
  solidCount: number;
  fluidCount: number;
  hasDiscretization: boolean;
  gridKind?: string;
  onToggleBody: () => void;
  onToggleWireframe: () => void;
  onToggleDomain: () => void;
  onToggleGrid: () => void;
  onToggleSolidParticles: () => void;
  onToggleFluidParticles: () => void;
  onShowAllLayers: () => void;
  onParticlesOnly: () => void;
};

type Props = {
  mesh?: PrecisionCadMesh | null;
  documentStore?: CadDocumentStore | null;
  meshGeneration?: number;
  document?: CadDocument | null;
  documentId: string | null;
  revision: number | string | null;
  documentVolumeMm3?: number;
  selectedFaceId: string | null;
  onFaceSelected: (selection: PrecisionCadFaceSelection | null) => void;
  onCiteEntity?: (entity: CadEntityInspection) => void;
  resolveFaceLabel?: (faceId: string) => string;
  onRendered?: (version: PrecisionCadDocumentVersion | null) => void;
  draftPreview?: boolean;
  discretization?: CadDiscretizationPreview | null;
  gridLeafBoxesM?: Float32Array | null;
  solidPositionsM?: Float32Array | null;
  fluidPositionsM?: Float32Array | null;
  binaryRigids?: CadPreviewRigidMesh[] | null;
  showBody?: boolean;
  wireframe?: boolean;
  sectionRequest?: { enabled: boolean };
  onManualSectionChange?: () => void;
  showDomain?: boolean;
  showGrid?: boolean;
  showParticles?: boolean;
  showSolidParticles?: boolean;
  showFluidParticles?: boolean;
  hiddenBodyIds?: ReadonlySet<string>;
  replacedBodyIds?: ReadonlySet<string>;
  hiddenFaceIds?: ReadonlySet<string>;
  highlightedBodyKeys?: ReadonlySet<string>;
  inspectBodyRequest?: { bodyKey: string; nonce: number } | null;
  onHiddenBodyIdsChange?: (next: Set<string>) => void;
  onHiddenFaceIdsChange?: (next: Set<string>) => void;
  fitSignal?: number;
  loadingMessage?: string;
  topLeftOverlay?: ReactNode;
  layerControls?: PrecisionCadLayerControls;
  viewKey?: string;
  className?: string;
};

const CAD_SETTINGS_PREFIX = 'particraft.cad-view.v2.';

const messages = defineMessages({
  viewport: { id: 'precisionCad.viewport', defaultMessage: '3D model viewport' },
  fit: { id: 'precisionCad.fit', defaultMessage: 'Restore initial view' },
  viewSettings: { id: 'precisionCad.viewSettings', defaultMessage: 'Style & view controls' },
  sectionCamera: { id: 'precisionCad.sectionCamera', defaultMessage: 'Camera & projection' },
  sectionDisplay: { id: 'precisionCad.sectionDisplay', defaultMessage: 'Display & layers' },
  sectionClipHeading: { id: 'precisionCad.sectionClipHeading', defaultMessage: 'Section view' },
  sectionClipToggle: { id: 'precisionCad.sectionClipToggle', defaultMessage: 'Enable section' },
  sectionClipAxis: { id: 'precisionCad.sectionClipAxis', defaultMessage: 'Section plane axis' },
  sectionClipFlip: { id: 'precisionCad.sectionClipFlip', defaultMessage: 'Flip side' },
  sectionClipPosition: { id: 'precisionCad.sectionClipPosition', defaultMessage: 'Plane position' },
  bodyTranslucent: { id: 'precisionCad.bodyTranslucent', defaultMessage: 'Geometry translucency' },
  bodyOpacity: { id: 'precisionCad.bodyOpacity', defaultMessage: 'Opacity' },
  sectionGeometry: { id: 'precisionCad.sectionGeometry', defaultMessage: 'Color scheme' },
  sectionBackground: { id: 'precisionCad.sectionBackground', defaultMessage: 'Background style' },
  followTheme: { id: 'precisionCad.followTheme', defaultMessage: 'Follow theme' },
  isoView: { id: 'precisionCad.isoView', defaultMessage: 'ISO' },
  axisView: { id: 'precisionCad.axisView', defaultMessage: '{axis}' },
  perspective: { id: 'precisionCad.perspective', defaultMessage: 'Perspective' },
  showEdges: { id: 'precisionCad.showEdges', defaultMessage: 'Feature edges' },
  showBodyLabel: { id: 'precisionCad.showBodyLabel', defaultMessage: 'Geometry solid' },
  wireframeLabel: { id: 'precisionCad.wireframeLabel', defaultMessage: 'Surface wireframe' },
  showDomainLabel: { id: 'precisionCad.showDomain', defaultMessage: 'Computational domain' },
  showGridLabel: { id: 'precisionCad.showGrid', defaultMessage: 'Background grid' },
  solidParticlesLabel: { id: 'precisionCad.solidParticlesNode', defaultMessage: 'Solid particles' },
  fluidParticlesLabel: { id: 'precisionCad.fluidParticlesNode', defaultMessage: 'Fluid particles' },
  layerUnavailable: { id: 'precisionCad.layerUnavailable', defaultMessage: 'None' },
  showAllLayers: { id: 'precisionCad.showAllLayers', defaultMessage: 'Show all' },
  particlesOnly: { id: 'precisionCad.particlesOnly', defaultMessage: 'Particles only' },
  cartesianGrid: { id: 'precisionCad.grid', defaultMessage: 'Cartesian grid' },
  rectilinearGrid: { id: 'precisionCad.rectilinearGrid', defaultMessage: 'Rectilinear grid' },
  octreeGrid: { id: 'precisionCad.octreeGrid', defaultMessage: 'Octree grid' },
  tetrahedralMesh: { id: 'precisionCad.tetrahedralMesh', defaultMessage: 'Tetrahedral mesh' },
  revealDataset: { id: 'precisionCad.revealDataset', defaultMessage: 'Show dataset files' },
  particleSize: { id: 'precisionCad.particleSize', defaultMessage: 'Preview point size' },
  screenshot: { id: 'precisionCad.screenshot', defaultMessage: 'Save PNG screenshot' },
  scheme_by_material: { id: 'precisionCad.schemeByMaterial', defaultMessage: 'By material' },
  scheme_by_geometry: { id: 'precisionCad.schemeByGeometry', defaultMessage: 'By geometry' },
  scheme_by_modeling: { id: 'precisionCad.schemeByModeling', defaultMessage: 'By modeling' },
  scheme_uniform: { id: 'precisionCad.schemeUniform', defaultMessage: 'Uniform' },
  bg_solid: { id: 'precisionCad.bgSolid', defaultMessage: 'Solid' },
  bg_gradient: { id: 'precisionCad.bgGradient', defaultMessage: 'Gradient' },
  bg_studio: { id: 'precisionCad.bgStudio', defaultMessage: 'Studio' },
  bg_grid: { id: 'precisionCad.bgGrid', defaultMessage: 'Grid' },
  customBackground: {
    id: 'precisionCad.customBackground',
    defaultMessage: 'Custom background color',
  },
  white: { id: 'precisionCad.backgroundWhite', defaultMessage: 'White background' },
  gray: { id: 'precisionCad.backgroundGray', defaultMessage: 'Gray background' },
  slate: { id: 'precisionCad.backgroundSlate', defaultMessage: 'Slate dark background' },
  dark: { id: 'precisionCad.backgroundDark', defaultMessage: 'Dark background' },
  citePill: { id: 'precisionCad.citePill', defaultMessage: 'Cite' },
  citedFeedback: { id: 'precisionCad.citedFeedback', defaultMessage: 'Cited' },
  contextCite: { id: 'precisionCad.contextCite', defaultMessage: 'Cite to chat' },
  contextProperties: { id: 'precisionCad.contextProperties', defaultMessage: 'Properties' },
  contextHideFace: { id: 'precisionCad.contextHideFace', defaultMessage: 'Hide this face' },
  contextHideBody: { id: 'precisionCad.contextHideBody', defaultMessage: 'Hide this body' },
  contextRestoreAll: {
    id: 'precisionCad.contextRestoreAll',
    defaultMessage: 'Restore all hidden geometry',
  },
  restoreHiddenCompact: {
    id: 'precisionCad.restoreHiddenCompact',
    defaultMessage: 'Restore hidden ({count})',
  },
  propertiesTitle: { id: 'precisionCad.propertiesTitle', defaultMessage: 'Geometry properties' },
  propBodySection: { id: 'precisionCad.propBodySection', defaultMessage: 'Body' },
  propFaceSection: { id: 'precisionCad.propFaceSection', defaultMessage: 'Selected face' },
  propName: { id: 'precisionCad.propName', defaultMessage: 'Component' },
  propModeling: { id: 'precisionCad.propModeling', defaultMessage: 'Modeling' },
  propMaterial: { id: 'precisionCad.propMaterial', defaultMessage: 'Material' },
  propPhase: { id: 'precisionCad.propPhase', defaultMessage: 'Phase' },
  propPhaseSolid: { id: 'precisionCad.solidPhaseTag', defaultMessage: 'Solid' },
  propPhaseFluid: { id: 'precisionCad.fluidPhaseTag', defaultMessage: 'Fluid' },
  propDimensions: { id: 'precisionCad.propDimensions', defaultMessage: 'Dimensions' },
  propVolume: { id: 'precisionCad.propVolume', defaultMessage: 'Volume' },
  propSurfaceArea: { id: 'precisionCad.propSurfaceArea', defaultMessage: 'Surface area' },
  propTopology: { id: 'precisionCad.propTopology', defaultMessage: 'Faces / Tris' },
  propFaceId: { id: 'precisionCad.propFaceId', defaultMessage: 'Face' },
  propFaceArea: { id: 'precisionCad.propFaceArea', defaultMessage: 'Area' },
  propFaceNormal: { id: 'precisionCad.propFaceNormal', defaultMessage: 'Normal' },
  propFaceTriangles: { id: 'precisionCad.propFaceTriangles', defaultMessage: 'Triangles' },
  fallbackBodyLabel: { id: 'precisionCad.fallbackBodyLabel', defaultMessage: 'Geometry body' },
  close: { id: 'precisionCad.closePanel', defaultMessage: 'Close' },
  unavailable: {
    id: 'precisionCad.graphicsUnavailable',
    defaultMessage: 'The 3D view could not start. Check your graphics settings and reopen it.',
  },
  contextLost: {
    id: 'precisionCad.graphicsInterrupted',
    defaultMessage: 'The 3D view is interrupted. It will redraw when graphics are available.',
  },
  invalidMesh: {
    id: 'precisionCad.invalidDisplayMesh',
    defaultMessage: 'The display mesh could not be read. Reopen the model to request it again.',
  },
  empty: {
    id: 'precisionCad.emptyViewport',
    defaultMessage: 'Ask the agent to create or import a model.',
  },
});

const styleLabelMap: Record<CadColorSchemeId, (typeof messages)[keyof typeof messages]> = {
  by_material: messages.scheme_by_material,
  by_geometry: messages.scheme_by_geometry,
  by_modeling: messages.scheme_by_modeling,
  uniform: messages.scheme_uniform,
};

const bgLabelMap: Record<CadBackgroundStyleId, (typeof messages)[keyof typeof messages]> = {
  solid: messages.bg_solid,
  gradient: messages.bg_gradient,
  studio: messages.bg_studio,
  grid: messages.bg_grid,
};

type DisplayState = 'ready' | 'unavailable' | 'contextLost';
export type PrecisionCadDocumentVersion = Omit<PrecisionCadFaceSelection, 'faceId'>;
const viewingDirection = new THREE.Vector3(1.4, -1.7, 1.2).normalize();
const FOV = 38;

const CAD_AXIS_COLORS_LIGHT = [0xdc2626, 0x16a34a, 0x2563eb];
const CAD_AXIS_COLORS_DARK = [0xf87171, 0x4ade80, 0x60a5fa];

function createCadAxisTextSprite(label: string, color: string, height: number): THREE.Sprite {
  const canvas = document.createElement('canvas');
  const context = canvas.getContext('2d');
  const pixelRatio = Math.min(Math.max(window.devicePixelRatio || 1, 1), 4);
  const fontSize = 48;
  const font = `${fontSize}px Georgia, "Times New Roman", "Noto Serif SC", serif`;
  let logicalWidth = 48;
  const logicalHeight = 64;
  if (context) {
    context.font = font;
    logicalWidth = Math.ceil(context.measureText(label).width) + 16;
    canvas.width = Math.ceil(logicalWidth * pixelRatio);
    canvas.height = Math.ceil(logicalHeight * pixelRatio);
    context.setTransform(pixelRatio, 0, 0, pixelRatio, 0, 0);
    context.font = font;
    context.textAlign = 'center';
    context.textBaseline = 'middle';
    context.fillStyle = color;
    context.imageSmoothingEnabled = true;
    context.fillText(label, logicalWidth / 2, logicalHeight / 2);
  }
  const map = new THREE.CanvasTexture(canvas);
  map.colorSpace = THREE.SRGBColorSpace;
  map.minFilter = THREE.LinearFilter;
  map.magFilter = THREE.LinearFilter;
  map.needsUpdate = true;
  const sprite = new THREE.Sprite(
    new THREE.SpriteMaterial({ map, depthTest: false, toneMapped: false })
  );
  sprite.name = label;
  sprite.scale.set((height * logicalWidth) / logicalHeight, height, 1);
  return sprite;
}

function disposeCadOrientationGroup(group: THREE.Group) {
  group.traverse((object) => {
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

function loadStoredCadSettings(storageKey: string | null) {
  if (!storageKey) {
    return { ...readCadViewportSettingsState(null), hasStored: false };
  }
  try {
    const raw = localStorage.getItem(storageKey);
    return { ...readCadViewportSettingsState(raw), hasStored: Boolean(raw) };
  } catch {
    return { ...readCadViewportSettingsState(null), hasStored: false };
  }
}

function buildParticlePoints(pointsMm: number[][], origin: number[]): THREE.BufferGeometry {
  const count = pointsMm.length;
  const points = new Float32Array(count * 3);
  const ox = origin[0] ?? 0;
  const oy = origin[1] ?? 0;
  const oz = origin[2] ?? 0;
  for (let i = 0; i < count; i++) {
    const p = pointsMm[i];
    const base = i * 3;
    points[base] = p[0] - ox;
    points[base + 1] = p[1] - oy;
    points[base + 2] = p[2] - oz;
  }
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute('position', new THREE.BufferAttribute(points, 3));
  geometry.setDrawRange(0, count);
  return geometry;
}

/** Directly converts metre-based Float32Array positions into mm viewport-local BufferGeometry without JS number[][] allocation. */
export function buildParticlePointsFromMeters(
  positionsM: Float32Array,
  origin: number[]
): THREE.BufferGeometry {
  const count = Math.floor(positionsM.length / 3);
  const points = new Float32Array(count * 3);
  const ox = origin[0] ?? 0;
  const oy = origin[1] ?? 0;
  const oz = origin[2] ?? 0;
  for (let i = 0; i < count; i += 1) {
    const base = i * 3;
    points[base] = positionsM[base]! * 1000 - ox;
    points[base + 1] = positionsM[base + 1]! * 1000 - oy;
    points[base + 2] = positionsM[base + 2]! * 1000 - oz;
  }
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute('position', new THREE.BufferAttribute(points, 3));
  geometry.setDrawRange(0, count);
  return geometry;
}

/** Estimate pre-processing particle diameter directly from metre-based Float32Array positions (returns mm). */
export function estimatePreprocessParticleDiameterFromMeters(
  positionsM: Float32Array,
  fallbackBoundingRadius: number
): number {
  const count = Math.floor(positionsM.length / 3);
  const fallback = Math.max(fallbackBoundingRadius, 1) * 0.032;
  if (count < 2) return fallback;
  const sampleCount = Math.min(count, 2048);
  const probes = Math.min(12, count);
  const localHalfWindow = 64;
  const estimates: number[] = [];
  for (let s = 0; s < probes; s += 1) {
    const pIdx = Math.floor(((s + 0.5) * count) / probes);
    const pBase = pIdx * 3;
    const px = positionsM[pBase]! * 1000;
    const py = positionsM[pBase + 1]! * 1000;
    const pz = positionsM[pBase + 2]! * 1000;
    let nearest = Infinity;
    const winStart = Math.max(0, pIdx - localHalfWindow);
    const winEnd = Math.min(count - 1, pIdx + localHalfWindow);
    for (let m = winStart; m <= winEnd; m += 1) {
      if (m === pIdx) continue;
      const qBase = m * 3;
      const dx = px - positionsM[qBase]! * 1000;
      const dy = py - positionsM[qBase + 1]! * 1000;
      const dz = pz - positionsM[qBase + 2]! * 1000;
      const d = dx * dx + dy * dy + dz * dz;
      if (d > 0 && d < nearest) nearest = d;
    }
    for (let j = 0; j < sampleCount; j += 1) {
      const m = Math.floor((j * count) / sampleCount);
      if (m === pIdx) continue;
      const qBase = m * 3;
      const dx = px - positionsM[qBase]! * 1000;
      const dy = py - positionsM[qBase + 1]! * 1000;
      const dz = pz - positionsM[qBase + 2]! * 1000;
      const d = dx * dx + dy * dy + dz * dz;
      if (d > 0 && d < nearest) nearest = d;
    }
    if (Number.isFinite(nearest)) estimates.push(Math.sqrt(nearest));
  }
  if (!estimates.length) return fallback;
  estimates.sort((a, b) => a - b);
  return estimates[Math.floor(estimates.length / 2)]! * 0.8;
}

/** Estimate pre-processing particle diameter as 0.8x the gap-filling center-to-center spacing. */
export function estimatePreprocessParticleDiameter(
  pointsMm: number[][],
  fallbackBoundingRadius: number
): number {
  const count = pointsMm.length;
  const fallback = Math.max(fallbackBoundingRadius, 1) * 0.032;
  if (count < 2) return fallback;
  const sampleCount = Math.min(count, 2048);
  const probes = Math.min(12, count);
  const localHalfWindow = 64;
  const estimates: number[] = [];
  for (let s = 0; s < probes; s++) {
    const pIdx = Math.floor(((s + 0.5) * count) / probes);
    const p = pointsMm[pIdx];
    const px = p[0];
    const py = p[1];
    const pz = p[2];
    let nearest = Infinity;
    const winStart = Math.max(0, pIdx - localHalfWindow);
    const winEnd = Math.min(count - 1, pIdx + localHalfWindow);
    for (let m = winStart; m <= winEnd; m++) {
      if (m === pIdx) continue;
      const q = pointsMm[m];
      const dx = px - q[0];
      const dy = py - q[1];
      const dz = pz - q[2];
      const d = dx * dx + dy * dy + dz * dz;
      if (d > 0 && d < nearest) nearest = d;
    }
    for (let j = 0; j < sampleCount; j++) {
      const m = Math.floor((j * count) / sampleCount);
      if (m === pIdx) continue;
      const q = pointsMm[m];
      const dx = px - q[0];
      const dy = py - q[1];
      const dz = pz - q[2];
      const d = dx * dx + dy * dy + dz * dz;
      if (d > 0 && d < nearest) nearest = d;
    }
    if (Number.isFinite(nearest)) estimates.push(Math.sqrt(nearest));
  }
  if (!estimates.length) return fallback;
  estimates.sort((a, b) => a - b);
  return estimates[Math.floor(estimates.length / 2)] * 0.8;
}

function buildGeometry(mesh: PrecisionCadMesh, origin: number[]) {
  const vertexCount = mesh.vertices.length;
  const triCount = mesh.triangles.length;
  if (!vertexCount || !triCount || mesh.face_ids.length !== triCount) {
    throw new Error('The tessellation has no complete face mapping');
  }

  // Use a document-local origin so nearby vertices remain distinct in the GPU buffer.
  const positions = new Float32Array(vertexCount * 3);
  const ox = origin[0] ?? 0;
  const oy = origin[1] ?? 0;
  const oz = origin[2] ?? 0;
  for (let vIdx = 0; vIdx < vertexCount; vIdx++) {
    const vertex = mesh.xyz ?? mesh.vertices[vIdx];
    if (!vertex || (!mesh.xyz && vertex.length !== 3)) throw new Error('A vertex must have three coordinates');
    const offset = mesh.xyz ? vIdx * 3 : 0;
    const x = Math.fround(vertex[offset] - ox);
    const y = Math.fround(vertex[offset + 1] - oy);
    const z = Math.fround(vertex[offset + 2] - oz);
    if (!Number.isFinite(x) || !Number.isFinite(y) || !Number.isFinite(z)) {
      throw new Error('The tessellation has an invalid coordinate');
    }
    const base = vIdx * 3;
    positions[base] = x;
    positions[base + 1] = y;
    positions[base + 2] = z;
  }

  const indices = new Uint32Array(triCount * 3);
  const faceTriangles = new Map<string, number[]>();
  for (let tIdx = 0; tIdx < triCount; tIdx++) {
    const triangle = mesh.indices ?? mesh.triangles[tIdx];
    const offset = mesh.indices ? tIdx * 3 : 0;
    if (!triangle || (!mesh.indices && triangle.length !== 3)) {
      throw new Error('The tessellation has an invalid triangle');
    }
    const i0 = triangle[offset + 0];
    const i1 = triangle[offset + 1];
    const i2 = triangle[offset + 2];
    if (
      !Number.isInteger(i0) ||
      i0 < 0 ||
      i0 >= vertexCount ||
      !Number.isInteger(i1) ||
      i1 < 0 ||
      i1 >= vertexCount ||
      !Number.isInteger(i2) ||
      i2 < 0 ||
      i2 >= vertexCount
    ) {
      throw new Error('The tessellation has an invalid triangle');
    }
    const faceId = mesh.faces ? mesh.faces.table[mesh.faces.keys[tIdx]] : mesh.face_ids[tIdx];
    if (typeof faceId !== 'string' || !faceId) throw new Error('A triangle has no face reference');
    const base = tIdx * 3;
    indices[base] = i0;
    indices[base + 1] = i1;
    indices[base + 2] = i2;
    let face = faceTriangles.get(faceId);
    if (!face) {
      face = [];
      faceTriangles.set(faceId, face);
    }
    face.push(tIdx);
  }

  orientClosedInstances(mesh, positions, indices);
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute('position', new THREE.BufferAttribute(positions, 3));
  geometry.setIndex(new THREE.BufferAttribute(indices, 1));
  geometry.computeVertexNormals();
  geometry.computeBoundingSphere();
  geometry.computeBoundingBox();
  return { geometry, positions, indices, faceTriangles };
}

const MAX_VOLUME_SPANNING_LINES = 150_000;

export function buildPreviewGridGeometry(
  preview: Pick<CadDiscretizationPreview, 'axes_mm' | 'grid_kind' | 'grid_edges_mm'>,
  origin: number[]
): THREE.BufferGeometry {
  const ox = origin[0] ?? 0;
  const oy = origin[1] ?? 0;
  const oz = origin[2] ?? 0;

  if (
    preview.grid_kind === 'octree' &&
    (Array.isArray(preview.grid_edges_mm) || ArrayBuffer.isView(preview.grid_edges_mm)) &&
    (preview.grid_edges_mm as ArrayLike<number>).length >= 6
  ) {
    const raw = preview.grid_edges_mm as ArrayLike<number>;
    const usable = raw.length - (raw.length % 6);
    const positions = new Float32Array(usable);
    for (let i = 0; i < usable; i += 3) {
      positions[i] = raw[i]! - ox;
      positions[i + 1] = raw[i + 1]! - oy;
      positions[i + 2] = raw[i + 2]! - oz;
    }
    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute('position', new THREE.BufferAttribute(positions, 3));
    return geometry;
  }

  const xs = preview.axes_mm.x;
  const ys = preview.axes_mm.y;
  const zs = preview.axes_mm.z;
  const nx = xs.length;
  const ny = ys.length;
  const nz = zs.length;
  if (nx < 2 || ny < 2 || nz < 2) {
    return new THREE.BufferGeometry();
  }

  const x0 = xs[0]! - ox;
  const x1 = xs[nx - 1]! - ox;
  const y0 = ys[0]! - oy;
  const y1 = ys[ny - 1]! - oy;
  const z0 = zs[0]! - oz;
  const z1 = zs[nz - 1]! - oz;

  const totalSpanningLines = ny * nz + nx * nz + nx * ny;
  if (totalSpanningLines <= MAX_VOLUME_SPANNING_LINES) {
    const positions = new Float32Array(totalSpanningLines * 6);
    let ptr = 0;
    for (let j = 0; j < ny; j++) {
      const y = ys[j]! - oy;
      for (let k = 0; k < nz; k++) {
        const z = zs[k]! - oz;
        positions[ptr++] = x0;
        positions[ptr++] = y;
        positions[ptr++] = z;
        positions[ptr++] = x1;
        positions[ptr++] = y;
        positions[ptr++] = z;
      }
    }
    for (let i = 0; i < nx; i++) {
      const x = xs[i]! - ox;
      for (let k = 0; k < nz; k++) {
        const z = zs[k]! - oz;
        positions[ptr++] = x;
        positions[ptr++] = y0;
        positions[ptr++] = z;
        positions[ptr++] = x;
        positions[ptr++] = y1;
        positions[ptr++] = z;
      }
    }
    for (let i = 0; i < nx; i++) {
      const x = xs[i]! - ox;
      for (let j = 0; j < ny; j++) {
        const y = ys[j]! - oy;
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

  // Ultra-large structured grid (>150k spanning lines, >10M cells): render exact boundary-face grid lines without coordinate distortion.
  const boundaryLineCount = 2 * (ny + nz) + 2 * (nx + nz) + 2 * (nx + ny);
  const positions = new Float32Array(boundaryLineCount * 6);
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
    const y = ys[j]! - oy;
    pushSeg(x0, y, z0, x1, y, z0);
    pushSeg(x0, y, z1, x1, y, z1);
  }
  for (let k = 0; k < nz; k++) {
    const z = zs[k]! - oz;
    pushSeg(x0, y0, z, x1, y0, z);
    pushSeg(x0, y1, z, x1, y1, z);
  }
  for (let i = 0; i < nx; i++) {
    const x = xs[i]! - ox;
    pushSeg(x, y0, z0, x, y1, z0);
    pushSeg(x, y0, z1, x, y1, z1);
  }
  for (let k = 0; k < nz; k++) {
    const z = zs[k]! - oz;
    pushSeg(x0, y0, z, x0, y1, z);
    pushSeg(x1, y0, z, x1, y1, z);
  }
  for (let i = 0; i < nx; i++) {
    const x = xs[i]! - ox;
    pushSeg(x, y0, z0, x, y0, z1);
    pushSeg(x, y1, z0, x, y1, z1);
  }
  for (let j = 0; j < ny; j++) {
    const y = ys[j]! - oy;
    pushSeg(x0, y, z0, x0, y, z1);
    pushSeg(x1, y, z0, x1, y, z1);
  }
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute('position', new THREE.BufferAttribute(positions.subarray(0, ptr), 3));
  return geometry;
}

function computeGridLineOpacity(
  preview: Pick<CadDiscretizationPreview, 'axes_mm' | 'grid_kind' | 'grid_edges_mm'>
): number {
  if (preview.grid_kind === 'octree') {
    const edgeCount = (preview.grid_edges_mm?.length ?? 0) / 6;
    if (edgeCount <= 4000) return 0.46;
    if (edgeCount >= 60_000) return 0.26;
    return 0.46 - 0.2 * ((edgeCount - 4000) / 56_000);
  }
  const nx = preview.axes_mm.x.length;
  const ny = preview.axes_mm.y.length;
  const nz = preview.axes_mm.z.length;
  const spanning = ny * nz + nx * nz + nx * ny;
  if (spanning <= 600) return 0.46;
  if (spanning >= 20_000) return 0.24;
  return 0.46 - 0.22 * ((spanning - 600) / 19_400);
}

/** Build ONLY the 12 outer boundary edges of the computational domain box. */
function previewDomainBox(axes: CadDiscretizationPreview['axes_mm'], origin: number[]) {
  const x0 = axes.x[0] - origin[0];
  const x1 = axes.x[axes.x.length - 1] - origin[0];
  const y0 = axes.y[0] - origin[1];
  const y1 = axes.y[axes.y.length - 1] - origin[1];
  const z0 = axes.z[0] - origin[2];
  const z1 = axes.z[axes.z.length - 1] - origin[2];
  const edges = [
    // Bottom face (z0)
    x0, y0, z0, x1, y0, z0,
    x1, y0, z0, x1, y1, z0,
    x1, y1, z0, x0, y1, z0,
    x0, y1, z0, x0, y0, z0,
    // Top face (z1)
    x0, y0, z1, x1, y0, z1,
    x1, y0, z1, x1, y1, z1,
    x1, y1, z1, x0, y1, z1,
    x0, y1, z1, x0, y0, z1,
    // Vertical edges
    x0, y0, z0, x0, y0, z1,
    x1, y0, z0, x1, y0, z1,
    x1, y1, z0, x1, y1, z1,
    x0, y1, z0, x0, y1, z1,
  ];
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute('position', new THREE.Float32BufferAttribute(edges, 3));
  return geometry;
}

/** Draws published tessellation and preserves its triangle-to-face ordering. */
export class CadScene {
  private readonly scene = new THREE.Scene();
  private camera: THREE.PerspectiveCamera | THREE.OrthographicCamera = new THREE.PerspectiveCamera(
    FOV
  );
  private readonly renderer: THREE.WebGLRenderer;
  private releaseDfgLut: () => void;
  private readonly controls: OrbitControls;
  private readonly observer: ResizeObserver;
  private readonly raycaster = new THREE.Raycaster();
  private readonly content = new THREE.Group();
  private readonly layers = new THREE.Group();
  private readonly sectionGuide = new THREE.Group();
  private readonly floorGrid = createFloorGrid(24);
  private readonly bodyMaterial = new THREE.MeshStandardMaterial({
    color: 0x8d95a3,
    roughness: 0.62,
    metalness: 0.14,
  });
  // Frozen surfaces have no CAD vertex colors.
  private readonly rigidMaterial = this.bodyMaterial.clone();
  private readonly edgeMaterial = createCadEdgeMaterial();
  private readonly selectedMaterial = new THREE.MeshBasicMaterial({
    color: 0xf59e0b,
    polygonOffset: true,
    polygonOffsetFactor: -1,
    polygonOffsetUnits: -1,
  });
  private readonly bodyHighlightMaterial = new THREE.MeshBasicMaterial({
    color: 0xf59e0b,
    transparent: true,
    opacity: 0.42,
    depthWrite: false,
    side: THREE.DoubleSide,
    polygonOffset: true,
    polygonOffsetFactor: -1.5,
    polygonOffsetUnits: -1.5,
  });
  private readonly domainMaterial = new THREE.LineBasicMaterial({
    color: 0x0284c7,
    transparent: true,
    opacity: 0.85,
    depthWrite: false,
  });
  private readonly gridMaterial = new THREE.LineBasicMaterial({
    color: 0x71717a,
    transparent: true,
    opacity: 0.45,
    depthWrite: false,
  });
  private readonly particleMaterial = new THREE.PointsMaterial({ color: 0xf59e0b });
  private readonly solidParticleMaterial = new THREE.PointsMaterial({ color: 0xf59e0b });
  private readonly fluidParticleMaterial = new THREE.PointsMaterial({
    color: 0x38bdf8,
    transparent: true,
    opacity: 0.88,
  });
  private frame = 0;
  private lost = false;
  private interacting = false;
  private interactionMoved = false;
  private interactiveSimplified = false;
  private interactionTimer: ReturnType<typeof setTimeout> | undefined;
  private updatingControls = false;
  private lastAppliedPixelRatio = 0;
  private capturePixelRatioOverride: number | null = null;
  private readonly maxTextureSize: number;
  private readonly adaptiveController: AdaptiveRenderController;
  private readonly unregisterCanvasRender: () => void;
  private readonly unsubscribeGpuSettings: () => void;
  private readonly _pickPointer = new THREE.Vector2();
  private readonly _boxCenter = new THREE.Vector3();
  private readonly _boxSize = new THREE.Vector3();
  private readonly _camPosBefore = new THREE.Vector3();
  private readonly _camTargetBefore = new THREE.Vector3();
  private readonly _startCamPos = new THREE.Vector3();
  private readonly _startCamTarget = new THREE.Vector3();
  private _startCamZoom = 1;
  private body: THREE.Mesh | undefined;
  private readonly cadEdges = new CadEdges(() => this.invalidate());
  private edges: THREE.LineSegments | undefined;
  private highlight: THREE.Mesh | undefined;
  private bodyHighlight: THREE.Mesh | undefined;
  private data: ReturnType<typeof buildGeometry> | undefined;
  private rawMesh: PrecisionCadMesh | null = null;
  private cadDocument: CadDocument | null = null;
  private faceIds: string[] = [];
  private bodyKeys: string[] = [];
  private visibleTriToRawTri: number[] = [];
  private hiddenFaceIds = new Set<string>();
  private hiddenBodyIds = new Set<string>();
  private highlightedBodyKeys = new Set<string>();
  private currentSelectedFaceId: string | null = null;
  private sectionPlane: THREE.Plane | null = null;
  private readonly sectionSlice = new THREE.Group();
  private sectionCaps: SectionStencilCapController | null = null;
  private sectionCapsDirty = true;
  private preprocessingWireframe = false;
  private preprocessingFaded = false;
  private version: PrecisionCadDocumentVersion | undefined;
  private lastRendered: PrecisionCadDocumentVersion | null = null;
  private origin: number[] = [0, 0, 0];
  private framedDocument: string | undefined;
  private preview: CadDiscretizationPreview | null = null;
  private previewSphere: THREE.Sphere | null = null;
  private previewBounds: THREE.Box3 | null = null;
  private domainBox: THREE.LineSegments | undefined;
  private grid: THREE.LineSegments | OctreeInstancedGrid | undefined;
  private gridLeafBoxesRef: Float32Array | null = null;
  private gridBuiltFromLegacy = false;
  private previewRigids: THREE.Group | undefined;
  private binaryRigidsRef: CadPreviewRigidMesh[] | null = null;
  private previewBoundaryPorts: THREE.Group | undefined;
  private particles: THREE.Points | undefined;
  private solidParticles: THREE.Points | undefined;
  private fluidParticles: THREE.Points | undefined;
  private solidPositionsRef: Float32Array | null = null;
  private solidBuiltFromLegacy = false;
  private fluidPositionsRef: Float32Array | null = null;
  private fluidBuiltFromLegacy = false;
  private particleCount = 0;
  private solidParticleCount = 0;
  private fluidParticleCount = 0;
  private baseParticleSize = 1;
  private baseSolidParticleSize = 1;
  private baseFluidParticleSize = 1;
  private bodyVisible = true;
  private backgroundTexture: THREE.Texture | null = null;
  private backgroundCacheKey = '';
  private styleSettings: CadViewportSettings = normalizeCadViewportSettings(themeDefaultDisplay());
  private readonly orientationScene = new THREE.Scene();
  private readonly orientationCamera = new THREE.OrthographicCamera(-2, 2, 2, -2, 0.1, 20);
  private readonly orientation = new THREE.Group();
  private orientationDark: boolean | null = null;

  constructor(
    private readonly canvas: HTMLCanvasElement,
    private readonly setDisplay: (state: DisplayState) => void,
    private readonly onRendered: (version: PrecisionCadDocumentVersion | null) => void
  ) {
    this.renderer = createResilientWebGLRenderer(canvas, { preserveDrawingBuffer: false });
    this.releaseDfgLut = trackRendererDfgLut(this.renderer);
    this.renderer.localClippingEnabled = true;
    const caps = probeWebGLCapabilities(this.renderer);
    this.maxTextureSize = caps.maxTextureSize || 4096;
    this.adaptiveController = new AdaptiveRenderController(caps.isSoftwareRenderer);
    this.applyEffectivePixelRatio(false);
    this.camera.up.set(0, 0, 1);
    this.camera.position.copy(viewingDirection);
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
    this.controls.listenToKeyEvents(canvas);
    this.unregisterCanvasRender = registerCanvasRender(canvas, (scale) => this.renderNow(scale));
    this.unsubscribeGpuSettings = subscribeGpuRenderSettings((state) => {
      this.adaptiveController.setPreset(state.renderQualityPreset);
      this.applyEffectivePixelRatio(this.interacting);
      this.invalidate();
    });
    const keySpotLight = new THREE.SpotLight(0xffffff, 2.8, 0, Math.PI / 4.2, 0.58, 0);
    keySpotLight.position.set(2.2, -3.0, 4.8);
    keySpotLight.target.position.set(0, 0, 0);
    const mainLight = new THREE.DirectionalLight(0xffffff, 1.75);
    mainLight.position.set(1.4, -2.2, 3.2);
    const rimLight = new THREE.DirectionalLight(0xdbeafe, 0.95);
    rimLight.position.set(-2.6, 2.4, 1.9);
    const fillLight = new THREE.DirectionalLight(0xfff7ed, 0.42);
    fillLight.position.set(-1.6, -1.8, -1.2);
    this.scene.add(
      new THREE.HemisphereLight(0xf8fafc, 0x3f4654, 1.15),
      keySpotLight,
      keySpotLight.target,
      mainLight,
      rimLight,
      fillLight,
      this.floorGrid,
      this.content,
      this.layers,
      this.sectionSlice,
      this.sectionGuide
    );
    this.orientationCamera.position.set(0, 0, 5);
    this.orientationScene.add(this.orientation);
    canvas.addEventListener('webglcontextlost', this.onLost);
    canvas.addEventListener('webglcontextrestored', this.onRestored);
    canvas.addEventListener('pointercancel', this.forceEndInteraction);
    canvas.addEventListener('lostpointercapture', this.forceEndInteraction);
    window.addEventListener('pointerup', this.handleWindowPointerUp);
    window.addEventListener('pointermove', this.handleWindowPointerMove);
    window.addEventListener('blur', this.forceEndInteraction);
    document.addEventListener('visibilitychange', this.handleVisibilityChange);
    this.observer = new ResizeObserver(this.resize);
    this.observer.observe(canvas);
    this.syncThemeMaterials();
    this.resize();
  }

  private applyEffectivePixelRatio(interacting: boolean, heavyScene = false) {
    const target =
      this.capturePixelRatioOverride ??
      this.adaptiveController.getEffectivePixelRatio(interacting, heavyScene);
    if (Math.abs(target - this.lastAppliedPixelRatio) > 0.02) {
      this.lastAppliedPixelRatio = target;
      this.renderer.setPixelRatio(target);
      const width = this.canvas.clientWidth;
      const height = this.canvas.clientHeight;
      if (width > 0 && height > 0) {
        this.renderer.setSize(width, height, false);
      }
    }
  }

  private hasCameraMovedSinceStart(): boolean {
    const dist = Math.max(this.camera.position.distanceTo(this.controls.target), 1e-4);
    const delta =
      this.camera.position.distanceTo(this._startCamPos) +
      this.controls.target.distanceTo(this._startCamTarget);
    const height = Math.max(1, this.canvas.clientHeight);
    const zoomDelta = this.camera instanceof THREE.OrthographicCamera
      ? Math.abs(this.camera.zoom / this._startCamZoom - 1) : 0;
    return Math.max(delta / dist, zoomDelta) * height > 1;
  }

  private applyInteractiveSimplification(active: boolean): boolean {
    if (!active && !this.interactiveSimplified) {
      this.canvas.dataset.interactiveSimplified = 'false';
      return false;
    }

    // Creases do not describe a silhouette. Keep the original mesh, material and
    // depth during motion. Adapt resolution and particle work independently.
    if (this.highlight) this.highlight.visible = !active && this.bodyVisible;
    if (this.bodyHighlight) this.bodyHighlight.visible = !active && this.bodyVisible;

    // 2. Pre-processing discretized particles: spatially stratified decimation during motion.
    const visibleParticleLayers: Array<{
      points: THREE.Points;
      material: THREE.PointsMaterial;
      count: number;
      baseSize: number;
    }> = [];
    if (this.particles?.visible && this.particleCount > 0) {
      visibleParticleLayers.push({
        points: this.particles,
        material: this.particleMaterial,
        count: this.particleCount,
        baseSize: this.baseParticleSize,
      });
    }
    if (this.solidParticles?.visible && this.solidParticleCount > 0) {
      visibleParticleLayers.push({
        points: this.solidParticles,
        material: this.solidParticleMaterial,
        count: this.solidParticleCount,
        baseSize: this.baseSolidParticleSize,
      });
    }
    if (this.fluidParticles?.visible && this.fluidParticleCount > 0) {
      visibleParticleLayers.push({
        points: this.fluidParticles,
        material: this.fluidParticleMaterial,
        count: this.fluidParticleCount,
        baseSize: this.baseFluidParticleSize,
      });
    }

    const totalParticles = visibleParticleLayers.reduce((sum, item) => sum + item.count, 0);
    const pointScale = this.styleSettings.particleSizeScale;
    const budget = active
      ? computeInteractiveParticleBudget(
          totalParticles,
          this.adaptiveController.getPreset(),
          this.adaptiveController.isSoftware,
          this.adaptiveController.frameTimeEmaMs
        )
      : totalParticles;

    if (active && totalParticles > 0 && budget < totalParticles) {
      const budgets = allocatePhaseBudgets(
        visibleParticleLayers.map((item) => item.count),
        budget
      );
      for (let i = 0; i < visibleParticleLayers.length; i++) {
        const layer = visibleParticleLayers[i];
        const target = Math.max(1, Math.min(layer.count, budgets[i]));
        let idxAttr = layer.points.geometry.userData.stratifiedIndex as
          | THREE.BufferAttribute
          | undefined;
        if (!idxAttr) {
          idxAttr = new THREE.BufferAttribute(buildStratifiedPointIndex(layer.count), 1);
          layer.points.geometry.userData.stratifiedIndex = idxAttr;
        }
        if (layer.points.geometry.getIndex() !== idxAttr) {
          layer.points.geometry.setIndex(idxAttr);
        }
        layer.points.geometry.setDrawRange(0, target);
        layer.material.size =
          layer.baseSize * pointScale * interactiveRadiusScale(layer.count, target);
      }
    } else {
      if (this.particles) {
        if (this.particles.geometry.getIndex() !== null) this.particles.geometry.setIndex(null);
        this.particles.geometry.setDrawRange(0, this.particleCount);
        this.particleMaterial.size = this.baseParticleSize * pointScale;
      }
      if (this.solidParticles) {
        if (this.solidParticles.geometry.getIndex() !== null) {
          this.solidParticles.geometry.setIndex(null);
        }
        this.solidParticles.geometry.setDrawRange(0, this.solidParticleCount);
        this.solidParticleMaterial.size = this.baseSolidParticleSize * pointScale;
      }
      if (this.fluidParticles) {
        if (this.fluidParticles.geometry.getIndex() !== null) {
          this.fluidParticles.geometry.setIndex(null);
        }
        this.fluidParticles.geometry.setDrawRange(0, this.fluidParticleCount);
        this.fluidParticleMaterial.size = this.baseFluidParticleSize * pointScale;
      }
    }

    if (!active && this.sectionCapsDirty) this.syncSectionCaps();
    this.interactiveSimplified = active;
    this.canvas.dataset.interactiveSimplified = active ? 'true' : 'false';
    return Boolean(
      active && (totalParticles > INTERACTIVE_PARTICLE_THRESHOLD || this.adaptiveController.isSoftware)
    );
  }

  private handleControlsChange = () => {
    if (this.updatingControls) return;
    if (this.interacting && !this.interactionMoved && this.hasCameraMovedSinceStart()) {
      this.interactionMoved = true;
    }
    this.invalidate();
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

  private startInteraction = () => {
    clearTimeout(this.interactionTimer);
    if (!this.interacting) {
      this.interactionMoved = false;
      this._startCamPos.copy(this.camera.position);
      this._startCamTarget.copy(this.controls.target);
      this._startCamZoom = this.camera instanceof THREE.OrthographicCamera ? this.camera.zoom : 1;
    }
    this.interacting = true;
    this.invalidate();
  };

  private endInteraction = () => {
    clearTimeout(this.interactionTimer);
    this.interactionTimer = setTimeout(() => {
      this.interacting = false;
      this.interactionMoved = false;
      this.invalidate();
    }, 130);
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
    if (!this.interacting && !this.interactiveSimplified) return;
    this.interacting = false;
    this.interactionMoved = false;
    this.invalidate();
  };

  private applyColorScheme() {
    const preset = getCadGeometryPreset(this.styleSettings.geometryStyle);
    let useVertexColors = false;
    if (this.data && this.rawMesh) {
      useVertexColors = applyCadSchemeVertexColors(
        this.data.geometry,
        this.rawMesh,
        this.cadDocument,
        this.styleSettings.geometryStyle
      );
    }
    this.bodyMaterial.vertexColors = useVertexColors;
    this.bodyMaterial.color.setHex(useVertexColors ? 0xffffff : preset.bodyHex);
    this.rigidMaterial.color.setHex(preset.bodyHex);
    this.rigidMaterial.roughness = preset.roughness;
    this.rigidMaterial.metalness = preset.metalness;
    this.bodyMaterial.roughness = preset.roughness;
    this.bodyMaterial.metalness = preset.metalness;
    this.bodyMaterial.needsUpdate = true;
    this.sectionCapsDirty = true;
    if (this.sectionPlane) this.syncSectionCaps();
  }

  private syncThemeMaterials() {
    const baseHex = this.styleSettings.background;
    const bgDark = isDarkColor(baseHex);
    const preset = getCadGeometryPreset(this.styleSettings.geometryStyle);

    this.edgeMaterial.color.setHex(bgDark ? preset.edgeDarkHex : preset.edgeLightHex);
    this.selectedMaterial.color.setHex(preset.selectedHex);
    this.domainMaterial.color.setHex(bgDark ? 0x38bdf8 : 0x0284c7);
    this.gridMaterial.color.setHex(bgDark ? 0x64748b : 0x71717a);
    if (this.grid && isOctreeInstancedGrid(this.grid)) {
      this.grid.setColor(this.gridMaterial.color);
    }

    this.renderer.setClearColor(baseHex, 1);
    const nextBgKey = `${baseHex}|${this.styleSettings.backgroundStyle}`;
    if (this.backgroundCacheKey !== nextBgKey || !this.backgroundTexture) {
      this.backgroundCacheKey = nextBgKey;
      this.backgroundTexture?.dispose();
      this.backgroundTexture = createBackgroundTexture(baseHex, this.styleSettings.backgroundStyle);
      this.scene.background = this.backgroundTexture;
    }

    this.buildOrientation(bgDark);
    this.updateFloorGridPosition(baseHex);
    this.invalidate();
  }

  private buildOrientation(dark: boolean) {
    if (this.orientationDark === dark && this.orientation.children.length > 0) return;
    this.orientationDark = dark;
    disposeCadOrientationGroup(this.orientation);
    const colors = dark ? CAD_AXIS_COLORS_DARK : CAD_AXIS_COLORS_LIGHT;
    const axes: Array<[string, THREE.Vector3, number]> = [
      ['X', new THREE.Vector3(1, 0, 0), colors[0]],
      ['Y', new THREE.Vector3(0, 1, 0), colors[1]],
      ['Z', new THREE.Vector3(0, 0, 1), colors[2]],
    ];
    for (const [label, direction, color] of axes) {
      const arrow = new THREE.ArrowHelper(direction, new THREE.Vector3(), 1.25, color, 0.34, 0.22);
      this.orientation.add(arrow);
      const cssColor = `#${color.toString(16).padStart(6, '0')}`;
      const sprite = createCadAxisTextSprite(label, cssColor, 0.56);
      sprite.position.copy(direction).multiplyScalar(1.62);
      this.orientation.add(sprite);
    }
    this.canvas.dataset.hasOrientationTriad = 'true';
  }

  private renderOrientationInset() {
    const width = this.canvas.clientWidth;
    const height = this.canvas.clientHeight;
    if (!width || !height || this.orientation.children.length === 0) return;
    const inset = Math.min(96, width / 4, height / 4);
    this.orientation.quaternion.copy(this.camera.quaternion).invert();
    this.renderer.autoClear = false;
    this.renderer.clearDepth();
    this.renderer.setViewport(8, 8, inset, inset);
    this.renderer.render(this.orientationScene, this.orientationCamera);
    this.renderer.autoClear = true;
    this.renderer.setViewport(0, 0, width, height);
  }

  private updateFloorGridPosition(baseHex = this.styleSettings.background) {
    const activeBounds = this.data?.geometry.boundingBox ?? this.previewBounds;
    const showFloor = this.styleSettings.backgroundStyle === 'grid' && Boolean(activeBounds);
    this.floorGrid.visible = showFloor;
    if (showFloor && activeBounds) {
      const center = activeBounds.getCenter(this._boxCenter);
      const span = Math.max(activeBounds.getSize(this._boxSize).length(), 1);
      this.floorGrid.position.set(center.x, center.y, activeBounds.min.z - span * 0.015);
      this.floorGrid.scale.setScalar(span * 2.2);
      updateFloorGridAppearance(this.floorGrid, baseHex);
    }
  }

  setStyleSettings(next: CadViewportSettings) {
    const prevScheme = this.styleSettings.geometryStyle;
    const prevPerspective = this.styleSettings.perspective;
    const prevPointScale = this.styleSettings.particleSizeScale;
    this.styleSettings = next;
    if (prevScheme !== next.geometryStyle) {
      this.applyColorScheme();
    }
    if (this.edges) {
      this.edges.visible = this.bodyVisible && next.showEdges;
    }
    this.cadEdges.show(this.bodyVisible && next.showEdges);
    this.previewRigids?.children.forEach((child) => {
      if (child.userData.isRigidEdge) child.visible = this.bodyVisible && next.showEdges;
    });
    if (prevPointScale !== next.particleSizeScale) {
      this.particleMaterial.size = this.baseParticleSize * next.particleSizeScale;
      this.solidParticleMaterial.size = this.baseSolidParticleSize * next.particleSizeScale;
      this.fluidParticleMaterial.size = this.baseFluidParticleSize * next.particleSizeScale;
    }
    if (prevPerspective !== next.perspective) {
      this.switchProjection(next.perspective);
    }
    this.applySectionClip();
    this.updateBodyAppearance();
    this.syncThemeMaterials();
  }

  private getActiveSectionBox(): THREE.Box3 | null {
    const union = new THREE.Box3();
    if (this.data?.geometry.boundingBox && !this.data.geometry.boundingBox.isEmpty()) {
      union.union(this.data.geometry.boundingBox);
    }
    if (this.previewBounds && !this.previewBounds.isEmpty()) {
      union.union(this.previewBounds);
    }
    if (this.previewRigids) {
      const rigidBox = new THREE.Box3().setFromObject(this.previewRigids);
      if (!rigidBox.isEmpty()) {
        union.union(rigidBox);
      }
    }
    return union.isEmpty() ? null : union;
  }

  getSectionBounds(): { min: [number, number, number]; max: [number, number, number] } | null {
    const box = this.getActiveSectionBox();
    if (!box || box.isEmpty()) return null;
    return {
      min: [
        box.min.x + this.origin[0],
        box.min.y + this.origin[1],
        box.min.z + this.origin[2],
      ],
      max: [
        box.max.x + this.origin[0],
        box.max.y + this.origin[1],
        box.max.z + this.origin[2],
      ],
    };
  }

  private updateBodyAppearance() {
    const userOpacity = Math.min(1, Math.max(0.1, this.styleSettings.bodyOpacity ?? 1));
    const userTranslucent = userOpacity < 0.999;
    const wireframeActive = this.preprocessingWireframe;
    const faded = wireframeActive || this.preprocessingFaded || userTranslucent;
    const targetOpacity = this.preprocessingWireframe
      ? 0.25
      : this.preprocessingFaded ? Math.min(0.16, userOpacity) : userOpacity;
    const targetSide =
      faded || this.sectionPlane !== null ? THREE.DoubleSide : THREE.FrontSide;
    const targetSelectedSide = this.sectionPlane !== null ? THREE.DoubleSide : THREE.FrontSide;
    if (
      this.bodyMaterial.transparent !== faded ||
      this.bodyMaterial.wireframe !== wireframeActive ||
      this.bodyMaterial.opacity !== targetOpacity ||
      this.bodyMaterial.depthWrite !== !faded ||
      this.bodyMaterial.side !== targetSide
    ) {
      for (const material of [this.bodyMaterial, this.rigidMaterial]) {
        material.transparent = faded;
        material.opacity = targetOpacity;
        material.depthWrite = !faded;
        material.wireframe = wireframeActive;
        material.side = targetSide;
        material.needsUpdate = true;
      }
    }
    if (this.selectedMaterial.side !== targetSelectedSide) {
      this.selectedMaterial.side = targetSelectedSide;
      this.selectedMaterial.needsUpdate = true;
    }
    this.canvas.dataset.bodyOpacity = String(userOpacity);
    this.syncSectionCaps();
  }

  private shouldEnableSolidSectionCaps(): boolean {
    const userOpacity = Math.min(1, Math.max(0.1, this.styleSettings.bodyOpacity ?? 1));
    const wireframeActive = this.preprocessingWireframe;
    return Boolean(
      this.sectionPlane !== null &&
        this.bodyVisible &&
        !wireframeActive &&
        !this.preprocessingFaded &&
        userOpacity >= 0.99
    );
  }

  private disposeSectionCaps() {
    if (this.sectionCaps) {
      this.scene.remove(this.sectionCaps.group);
      this.sectionCaps.dispose();
      this.sectionCaps = null;
    }
    this.sectionCapsDirty = true;
  }

  private syncSectionCaps() {
    if (!this.sectionPlane) {
      this.disposeSectionCaps();
      return;
    }
    const eligible = this.shouldEnableSolidSectionCaps();
    if (!eligible) {
      this.sectionCaps?.setVisible(false);
      return;
    }
    if (!this.sectionCaps) {
      this.sectionCaps = new SectionStencilCapController(SECTION_CAP_RENDER_ORDER_BASE);
      this.scene.add(this.sectionCaps.group);
      this.sectionCapsDirty = true;
    }
    if (this.sectionCapsDirty) {
      this.sectionCaps.clear();
      const preset = getCadGeometryPreset(this.styleSettings.geometryStyle);
      if (this.data && this.rawMesh && this.body) {
        const hasHidden = this.hiddenFaceIds.size > 0 || this.hiddenBodyIds.size > 0;
        const visibleCount = hasHidden
          ? this.visibleTriToRawTri.length
          : this.rawMesh.triangles.length;
        if (visibleCount > 0) {
          if (this.styleSettings.geometryStyle === 'uniform' && !hasHidden) {
            this.sectionCaps.addSolid(this.data.geometry, {
              color: preset.bodyHex,
              roughness: preset.roughness,
              metalness: preset.metalness,
              lighting: true,
            });
          } else {
            const triColors = resolveCadTriangleColors(
              this.rawMesh,
              this.cadDocument,
              this.styleSettings.geometryStyle
            );
            const groups = buildClosedBodyColorGroupedIndices({
              rawIndices: this.data.indices,
              positions: this.data.positions,
              triColors,
              bodyKeys: this.bodyKeys,
              faceIds: this.faceIds,
              hiddenBodyIds: this.hiddenBodyIds,
              hiddenFaceIds: this.hiddenFaceIds,
            });
            this.sectionCaps.addColorGroupedSolid(this.data.geometry, groups, {
              roughness: preset.roughness,
              metalness: preset.metalness,
              lighting: true,
            });
          }
        }
      }
      if (this.previewRigids) {
        for (const child of this.previewRigids.children) {
          if (child instanceof THREE.Mesh && !child.userData?.isRigidEdge) {
            this.sectionCaps.addSolid(child.geometry, {
              color: preset.bodyHex,
              roughness: preset.roughness,
              metalness: preset.metalness,
              lighting: true,
            });
          }
        }
      }
      this.sectionCapsDirty = false;
    }
    this.sectionCaps.updatePlane(this.sectionPlane, this.getActiveSectionBox());
    this.sectionCaps.setVisible(this.sectionCaps.entryCount > 0);
  }

  private applySectionClip() {
    let plane: THREE.Plane | null = null;
    const box = this.getActiveSectionBox();
    if (this.styleSettings.sectionEnabled && box && !box.isEmpty()) {
      const axisIndex =
        this.styleSettings.sectionAxis === 'x'
          ? 0
          : this.styleSettings.sectionAxis === 'y'
            ? 1
            : 2;
      const minVal = box.min.getComponent(axisIndex);
      const maxVal = box.max.getComponent(axisIndex);
      const pos = Math.min(1, Math.max(0, this.styleSettings.sectionPosition));
      const coord = minVal + (maxVal - minVal) * pos;
      const normal = new THREE.Vector3();
      normal.setComponent(axisIndex, this.styleSettings.sectionInverted ? 1 : -1);
      const constant = this.styleSettings.sectionInverted ? -coord : coord;
      plane = new THREE.Plane(normal, constant);
    }
    this.sectionPlane = plane;
    const planes = plane ? [plane] : [];
    const clippedMaterials: THREE.Material[] = [
      this.bodyMaterial,
      this.rigidMaterial,
      this.edgeMaterial,
      this.selectedMaterial,
      this.bodyHighlightMaterial,
      this.domainMaterial,
      this.gridMaterial,
      this.particleMaterial,
      this.solidParticleMaterial,
      this.fluidParticleMaterial,
    ];
    for (const child of this.previewRigids?.children ?? []) {
      if (child.userData.isRigidEdge && child instanceof THREE.LineSegments) {
        clippedMaterials.push(child.material);
      }
    }
    for (const mat of clippedMaterials) {
      const hadClip = Boolean(mat.clippingPlanes && mat.clippingPlanes.length > 0);
      mat.clippingPlanes = planes;
      if (hadClip !== (planes.length > 0)) mat.needsUpdate = true;
    }
    if (this.previewBoundaryPorts) {
      this.previewBoundaryPorts.traverse((obj) => {
        if (!('material' in obj) || !obj.material) return;
        const mats = Array.isArray(obj.material)
          ? (obj.material as THREE.Material[])
          : [obj.material as THREE.Material];
        for (const mat of mats) {
          const hadClip = Boolean(mat.clippingPlanes && mat.clippingPlanes.length > 0);
          mat.clippingPlanes = planes;
          if (hadClip !== (planes.length > 0)) mat.needsUpdate = true;
        }
      });
    }
    if (this.grid && isOctreeInstancedGrid(this.grid)) {
      this.grid.setClippingPlane(plane);
    }
    this.canvas.dataset.sectionEnabled = plane ? 'true' : 'false';
    this.canvas.dataset.sectionAxis = this.styleSettings.sectionAxis;
    this.canvas.dataset.sectionPosition = String(this.styleSettings.sectionPosition);
    this.rebuildSectionGuide();
    this.rebuildSectionSlice();
    this.syncSectionCaps();
  }

  private disposeSectionSlice() {
    for (const child of this.sectionSlice.children) {
      (child as THREE.LineSegments).geometry?.dispose();
      const mat = (child as THREE.LineSegments).material;
      if (Array.isArray(mat)) mat.forEach((m) => m.dispose());
      else mat?.dispose();
    }
    this.sectionSlice.clear();
  }

  private rebuildSectionSlice() {
    this.disposeSectionSlice();
    const box = this.getActiveSectionBox();
    if (
      !this.sectionPlane ||
      !this.styleSettings.sectionEnabled ||
      !this.grid?.visible ||
      !this.preview ||
      !box ||
      box.isEmpty()
    ) {
      this.sectionSlice.visible = false;
      return;
    }
    const axisIndex = (
      this.styleSettings.sectionAxis === 'x'
        ? 0
        : this.styleSettings.sectionAxis === 'y'
          ? 1
          : 2
    ) as 0 | 1 | 2;
    const minVal = box.min.getComponent(axisIndex);
    const maxVal = box.max.getComponent(axisIndex);
    const pos = Math.min(1, Math.max(0, this.styleSettings.sectionPosition));
    const coord = minVal + (maxVal - minVal) * pos;
    const ox = this.origin[0] ?? 0;
    const oy = this.origin[1] ?? 0;
    const oz = this.origin[2] ?? 0;

    const isOctree = this.preview.grid_kind === 'octree';
    const instancedLeafBoxes =
      this.grid && isOctreeInstancedGrid(this.grid) ? this.gridLeafBoxesRef : null;
    const posAttr = !instancedLeafBoxes ? this.grid.geometry.getAttribute('position') : null;
    const geom = buildGridSectionSliceGeometry(
      instancedLeafBoxes
        ? {
            kind: this.preview.grid_kind,
            leafBoxes: instancedLeafBoxes,
            edgeScale: 1000,
            origin: this.grid.userData.octreeOrigin,
            axisIndex,
            coord,
          }
        : {
            kind: this.preview.grid_kind,
            axes_m: isOctree
              ? undefined
              : {
                  x: this.preview.axes_mm.x.map((v) => v - ox),
                  y: this.preview.axes_mm.y.map((v) => v - oy),
                  z: this.preview.axes_mm.z.map((v) => v - oz),
                },
            edges: posAttr ? (posAttr.array as ArrayLike<number>) : null,
            edgeScale: 1,
            axisIndex,
            coord,
          }
    );
    if (!geom) {
      this.sectionSlice.visible = false;
      return;
    }
    const mat = createGridSectionSliceMaterial(isDarkColor(this.styleSettings.background));
    const lines = new THREE.LineSegments(geom, mat);
    lines.name = 'cad-section-slice-grid';
    lines.renderOrder = SECTION_SLICE_RENDER_ORDER;
    this.sectionSlice.add(lines);
    this.sectionSlice.visible = true;
  }

  private rebuildSectionGuide() {
    for (const child of this.sectionGuide.children) {
      (child as THREE.LineSegments).geometry?.dispose();
      const mat = (child as THREE.LineSegments).material;
      if (Array.isArray(mat)) mat.forEach((m) => m.dispose());
      else mat?.dispose();
    }
    this.sectionGuide.clear();
    const box = this.getActiveSectionBox();
    if (!this.sectionPlane || !this.styleSettings.sectionEnabled || !box || box.isEmpty()) return;
    const axisIndex =
      this.styleSettings.sectionAxis === 'x'
        ? 0
        : this.styleSettings.sectionAxis === 'y'
          ? 1
          : 2;
    const minVal = box.min.getComponent(axisIndex);
    const maxVal = box.max.getComponent(axisIndex);
    const pos = Math.min(1, Math.max(0, this.styleSettings.sectionPosition));
    const coord = minVal + (maxVal - minVal) * pos;
    const size = box.getSize(new THREE.Vector3());
    const pad = Math.max(size.length() * 0.025, 1e-3);
    const uAxis = (axisIndex + 1) % 3;
    const vAxis = (axisIndex + 2) % 3;
    const u0 = box.min.getComponent(uAxis) - pad;
    const u1 = box.max.getComponent(uAxis) + pad;
    const v0 = box.min.getComponent(vAxis) - pad;
    const v1 = box.max.getComponent(vAxis) + pad;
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
    const border = new THREE.LineSegments(
      borderGeo,
      new THREE.LineBasicMaterial({
        color: axisColors[axisIndex],
        transparent: true,
        opacity: 0.75,
        depthTest: true,
      })
    );
    border.name = 'cad-section-plane-frame';
    border.renderOrder = SECTION_GUIDE_RENDER_ORDER;
    this.sectionGuide.add(border);
  }

  private switchProjection(perspective: boolean) {
    if (perspective === (this.camera instanceof THREE.PerspectiveCamera)) return;
    const previous = this.camera;
    const direction = previous.position.clone().sub(this.controls.target);
    const halfHeight =
      previous instanceof THREE.PerspectiveCamera
        ? direction.length() * Math.tan(THREE.MathUtils.degToRad(FOV / 2))
        : previous.top / previous.zoom;
    const width = Math.max(1, this.canvas.clientWidth);
    const height = Math.max(1, this.canvas.clientHeight);
    const aspect = width / height;
    const nextCamera = perspective
      ? new THREE.PerspectiveCamera(FOV, aspect, previous.near, previous.far)
      : new THREE.OrthographicCamera(
          -halfHeight * aspect,
          halfHeight * aspect,
          halfHeight,
          -halfHeight,
          previous.near,
          previous.far
        );
    nextCamera.position
      .copy(this.controls.target)
      .add(direction.setLength(halfHeight / Math.tan(THREE.MathUtils.degToRad(FOV / 2))));
    nextCamera.up.set(0, 0, 1);
    nextCamera.quaternion.copy(previous.quaternion);
    this.camera = nextCamera;
    this.controls.object = this.camera;
    this.updateControlsImmediate();
    this.invalidate();
  }

  setAxisView(axis: 'iso' | 'x' | 'y' | 'z') {
    if (axis === 'iso') {
      this.fit(true);
      return;
    }
    const distance = Math.max(this.camera.position.distanceTo(this.controls.target), 0.001);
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
    this.invalidate();
  }

  replace(
    mesh: PrecisionCadMesh | null,
    version: PrecisionCadDocumentVersion | undefined,
    document: CadDocument | null = null
  ) {
    if (mesh && mesh === this.rawMesh && version && this.version?.documentId === version.documentId &&
        this.version.revision === version.revision) {
      this.cadDocument = document;
      this.applyColorScheme();
      this.invalidate();
      return;
    }
    this.clear();
    if (mesh && version) {
      const hasFirstVertex =
        Boolean(mesh.xyz && mesh.xyz.length >= 3) ||
        (mesh.vertices.length > 0 && (mesh.vertices[0]?.length ?? 0) >= 3);
      const firstVertex: [number, number, number] =
        mesh.xyz && mesh.xyz.length >= 3
          ? [mesh.xyz[0]!, mesh.xyz[1]!, mesh.xyz[2]!]
          : [
              mesh.vertices[0]?.[0] ?? 0,
              mesh.vertices[0]?.[1] ?? 0,
              mesh.vertices[0]?.[2] ?? 0,
            ];
      const isNewDocument = this.framedDocument !== version.documentId;
      const originShiftMm = hasFirstVertex
        ? Math.hypot(
            firstVertex[0] - (this.origin[0] ?? 0),
            firstVertex[1] - (this.origin[1] ?? 0),
            firstVertex[2] - (this.origin[2] ?? 0)
          )
        : 0;
      const needsLargeShiftReframe = !isNewDocument && hasFirstVertex && originShiftMm > 1e7;
      if (isNewDocument || needsLargeShiftReframe) {
        this.origin = firstVertex;
      }
      this.rawMesh = mesh;
      this.cadDocument = document;
      this.data = buildGeometry(mesh, this.origin);
      this.bodyKeys = computeBodyKeys(mesh);
      this.faceIds = mesh.face_ids;
      this.applyColorScheme();
      this.body = new THREE.Mesh(this.data.geometry, this.bodyMaterial);
      this.body.visible = this.bodyVisible;
      this.edges = new THREE.LineSegments(
        new THREE.BufferGeometry(),
        this.edgeMaterial
      );
      this.edges.visible = this.bodyVisible && this.styleSettings.showEdges;
      this.version = version;
      this.content.add(this.body, this.edges);
      this.applyVisibilityFilter();
      this.applySectionClip();
      this.updateBodyAppearance();
      this.rebuildBodyHighlight();
      this.updateFloorGridPosition();
      if (isNewDocument || needsLargeShiftReframe) {
        this.fit(true);
        this.framedDocument = version.documentId;
      }
    }
    if (!this.lost && this.canvas.clientWidth > 0 && this.canvas.clientHeight > 0) {
      this.renderNow();
    } else {
      this.invalidate();
    }
  }

  setHiddenEntities(hiddenFaces: ReadonlySet<string>, hiddenBodies: ReadonlySet<string>) {
    const same = (a: ReadonlySet<string>, b: ReadonlySet<string>) =>
      a.size === b.size && [...a].every((id) => b.has(id));
    if (same(hiddenFaces, this.hiddenFaceIds) && same(hiddenBodies, this.hiddenBodyIds)) return;
    this.hiddenFaceIds = new Set(hiddenFaces);
    this.hiddenBodyIds = new Set(hiddenBodies);
    this.applyVisibilityFilter();
    this.select(this.currentSelectedFaceId);
    this.rebuildBodyHighlight();
    this.invalidate();
  }

  highlightBodies(keys: ReadonlySet<string>) {
    this.highlightedBodyKeys = new Set(keys);
    this.rebuildBodyHighlight();
    this.invalidate();
  }

  private rebuildBodyHighlight() {
    if (this.bodyHighlight) {
      this.content.remove(this.bodyHighlight);
      this.bodyHighlight.geometry.dispose();
      this.bodyHighlight = undefined;
    }
    const data = this.data;
    if (!data || this.highlightedBodyKeys.size === 0 || !this.bodyKeys.length) {
      this.canvas.dataset.highlightedBodies = '';
      return;
    }
    const triangles: number[] = [];
    for (let t = 0; t < this.bodyKeys.length; t++) {
      if (this.highlightedBodyKeys.has(this.bodyKeys[t]) && !this.isTriangleHidden(t)) {
        triangles.push(t);
      }
    }
    this.canvas.dataset.highlightedBodies = Array.from(this.highlightedBodyKeys).join(',');
    if (triangles.length === 0) return;
    const positions = new Float32Array(triangles.length * 9);
    for (let i = 0; i < triangles.length; i++) {
      const triangleIndex = triangles[i];
      for (let vertex = 0; vertex < 3; vertex++) {
        const source = data.indices[triangleIndex * 3 + vertex] * 3;
        positions.set(data.positions.subarray(source, source + 3), i * 9 + vertex * 3);
      }
    }
    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute('position', new THREE.BufferAttribute(positions, 3));
    this.bodyHighlight = new THREE.Mesh(geometry, this.bodyHighlightMaterial);
    this.bodyHighlight.visible = this.bodyVisible;
    this.bodyHighlight.renderOrder = 2;
    this.content.add(this.bodyHighlight);
  }

  private isTriangleHidden(rawTriIdx: number): boolean {
    const faceId = this.faceIds[rawTriIdx];
    const bodyKey = this.bodyKeys[rawTriIdx];
    return (
      (faceId != null && this.hiddenFaceIds.has(faceId)) ||
      (bodyKey != null && this.hiddenBodyIds.has(bodyKey))
    );
  }

  private applyVisibilityFilter() {
    if (!this.data || !this.rawMesh) {
      this.visibleTriToRawTri = [];
      return;
    }
    const triCount = this.rawMesh.triangles.length;
    const hasHidden = this.hiddenFaceIds.size > 0 || this.hiddenBodyIds.size > 0;
    if (!hasHidden) {
      this.visibleTriToRawTri = [];
      this.data.geometry.setIndex(new THREE.BufferAttribute(this.data.indices, 1));
    } else {
      const mapping: number[] = [];
      for (let t = 0; t < triCount; t++) {
        if (!this.isTriangleHidden(t)) mapping.push(t);
      }
      this.visibleTriToRawTri = mapping;
      const filtered = new Uint32Array(mapping.length * 3);
      for (let i = 0; i < mapping.length; i++) {
        const rawBase = mapping[i] * 3;
        const dstBase = i * 3;
        filtered[dstBase] = this.data.indices[rawBase];
        filtered[dstBase + 1] = this.data.indices[rawBase + 1];
        filtered[dstBase + 2] = this.data.indices[rawBase + 2];
      }
      this.data.geometry.setIndex(new THREE.BufferAttribute(filtered, 1));
    }
    if (this.edges) {
      this.cadEdges.show(this.bodyVisible && this.styleSettings.showEdges);
      const key = JSON.stringify([[...this.hiddenFaceIds].sort(), [...this.hiddenBodyIds].sort()]);
      this.cadEdges.add(this.data.geometry, this.edges, key);
    }
    this.sectionCapsDirty = true;
    if (this.sectionPlane) this.syncSectionCaps();
  }

  fit(resetOrbit = false) {
    const sphere = this.previewRigids
      ? this.getActiveSectionBox()?.getBoundingSphere(new THREE.Sphere())
      : this.data?.geometry.boundingSphere ?? this.previewSphere;
    if (!sphere) return;
    const radius = Math.max(sphere.radius, 0.001);
    const width = Math.max(1, this.canvas.clientWidth);
    const height = Math.max(1, this.canvas.clientHeight);
    const aspect = width / height;
    const verticalHalfFov = THREE.MathUtils.degToRad(FOV / 2);
    const horizontalHalfFov = Math.atan(aspect * Math.tan(verticalHalfFov));
    const distance = (radius * 1.12) / Math.sin(Math.min(verticalHalfFov, horizontalHalfFov));
    const direction = this.camera.position.clone().sub(this.controls.target);
    this.controls.target.copy(sphere.center);
    this.camera.position
      .copy(sphere.center)
      .addScaledVector(
        resetOrbit || direction.lengthSq() === 0 ? viewingDirection : direction.normalize(),
        distance
      );
    this.camera.near = radius * 0.001;
    this.camera.far = Math.max(distance * 10, radius * 1000);
    if (this.camera instanceof THREE.OrthographicCamera) {
      this.camera.zoom = 1;
      const halfHeight = distance * Math.tan(verticalHalfFov);
      this.camera.top = halfHeight;
      this.camera.bottom = -halfHeight;
      this.camera.left = -halfHeight * aspect;
      this.camera.right = halfHeight * aspect;
    }
    this.controls.minDistance = radius * 0.01;
    this.controls.maxDistance = this.camera.far * 0.75;
    this.camera.updateProjectionMatrix();
    this.updateControlsImmediate();
    this.invalidate();
  }

  select(faceId: string | null) {
    this.currentSelectedFaceId = faceId;
    if (this.highlight) {
      this.content.remove(this.highlight);
      this.highlight.geometry.dispose();
      this.highlight = undefined;
    }
    const data = this.data;
    const rawTriangles = faceId ? data?.faceTriangles.get(faceId) : undefined;
    const triangles = rawTriangles?.filter((tIdx) => !this.isTriangleHidden(tIdx));
    if (data && triangles?.length) {
      const positions = new Float32Array(triangles.length * 9);
      triangles.forEach((triangleIndex, index) => {
        for (let vertex = 0; vertex < 3; vertex++) {
          const source = data.indices[triangleIndex * 3 + vertex] * 3;
          positions.set(data.positions.subarray(source, source + 3), index * 9 + vertex * 3);
        }
      });
      const geometry = new THREE.BufferGeometry();
      geometry.setAttribute('position', new THREE.BufferAttribute(positions, 3));
      this.highlight = new THREE.Mesh(geometry, this.selectedMaterial);
      this.highlight.visible = this.bodyVisible;
      this.content.add(this.highlight);
    }
    this.invalidate();
  }

  private disposeGrid() {
    if (this.grid) {
      this.layers.remove(this.grid);
      if (isOctreeInstancedGrid(this.grid)) {
        this.grid.dispose();
      } else {
        this.grid.geometry.dispose();
      }
      this.grid = undefined;
    }
    this.gridLeafBoxesRef = null;
    this.gridBuiltFromLegacy = false;
    this.disposeSectionSlice();
  }

  private disposeSolidParticles() {
    if (this.solidParticles) {
      this.layers.remove(this.solidParticles);
      this.solidParticles.geometry.dispose();
      this.solidParticles = undefined;
    }
    if (this.particles) {
      this.layers.remove(this.particles);
      this.particles.geometry.dispose();
      this.particles = undefined;
    }
    this.solidPositionsRef = null;
    this.solidBuiltFromLegacy = false;
    this.solidParticleCount = 0;
    this.particleCount = 0;
  }

  private disposeFluidParticles() {
    if (this.fluidParticles) {
      this.layers.remove(this.fluidParticles);
      this.fluidParticles.geometry.dispose();
      this.fluidParticles = undefined;
    }
    this.fluidPositionsRef = null;
    this.fluidBuiltFromLegacy = false;
    this.fluidParticleCount = 0;
  }

  private disposePreviewRigids() {
    if (this.previewRigids) {
      this.layers.remove(this.previewRigids);
      this.previewRigids.traverse((object) => {
        if (object.userData.isRigidEdge && object instanceof THREE.LineSegments) {
          this.cadEdges.remove(object);
          object.material.dispose();
        }
        (object as THREE.Mesh).geometry?.dispose();
      });
      this.previewRigids = undefined;
    }
    this.binaryRigidsRef = null;
    this.sectionCapsDirty = true;
  }

  showPreprocessing(options: {
    preview: CadDiscretizationPreview | null;
    gridLeafBoxesM?: Float32Array | null;
    solidPositionsM?: Float32Array | null;
    fluidPositionsM?: Float32Array | null;
    binaryRigids?: CadPreviewRigidMesh[] | null;
    showBody: boolean;
    wireframe: boolean;
    showDomain?: boolean;
    showGrid: boolean;
    showParticles: boolean;
    showSolidParticles?: boolean;
    showFluidParticles?: boolean;
  }) {
    const {
      preview,
      gridLeafBoxesM = null,
      solidPositionsM = null,
      fluidPositionsM = null,
      binaryRigids = null,
      showBody,
      wireframe,
      showDomain = false,
      showGrid,
      showParticles,
      showSolidParticles,
      showFluidParticles,
    } = options;
    let shouldFitPreview = false;
    if (preview !== this.preview) {
      this.clearPreprocessing();
      this.preview = preview;
      if (preview) {
        const axes = preview.axes_mm ?? { x: [], y: [], z: [] };
        const hasValidAxes =
          Array.isArray(axes.x) &&
          Array.isArray(axes.y) &&
          Array.isArray(axes.z) &&
          axes.x.length >= 2 &&
          axes.y.length >= 2 &&
          axes.z.length >= 2;
        const boundsMm =
          Array.isArray(preview.bounds_mm) &&
          preview.bounds_mm.length === 2 &&
          preview.bounds_mm[0]?.length === 3 &&
          preview.bounds_mm[1]?.length === 3
            ? preview.bounds_mm
            : null;
        const domainAxes = hasValidAxes
          ? axes
          : boundsMm
            ? {
                x: [boundsMm[0]![0]!, boundsMm[1]![0]!],
                y: [boundsMm[0]![1]!, boundsMm[1]![1]!],
                z: [boundsMm[0]![2]!, boundsMm[1]![2]!],
              }
            : null;
        if (domainAxes && !this.data) {
          const xMin = domainAxes.x[0]!,
            xMax = domainAxes.x[domainAxes.x.length - 1]!;
          const yMin = domainAxes.y[0]!,
            yMax = domainAxes.y[domainAxes.y.length - 1]!;
          const zMin = domainAxes.z[0]!,
            zMax = domainAxes.z[domainAxes.z.length - 1]!;
          this.origin = [(xMin + xMax) / 2, (yMin + yMax) / 2, (zMin + zMax) / 2];
          const radius = Math.max(
            0.5 * Math.hypot(xMax - xMin, yMax - yMin, zMax - zMin),
            0.001
          );
          this.previewSphere = new THREE.Sphere(new THREE.Vector3(0, 0, 0), radius);
          shouldFitPreview = true;
        }
        if (domainAxes) {
          this.previewBounds = new THREE.Box3(
            new THREE.Vector3(
              domainAxes.x[0]! - this.origin[0]!,
              domainAxes.y[0]! - this.origin[1]!,
              domainAxes.z[0]! - this.origin[2]!
            ),
            new THREE.Vector3(
              domainAxes.x[domainAxes.x.length - 1]! - this.origin[0]!,
              domainAxes.y[domainAxes.y.length - 1]! - this.origin[1]!,
              domainAxes.z[domainAxes.z.length - 1]! - this.origin[2]!
            )
          );
          this.domainBox = new THREE.LineSegments(
            previewDomainBox(domainAxes, this.origin),
            this.domainMaterial
          );
          this.layers.add(this.domainBox);
        }
        this.updateFloorGridPosition();
        if (preview.boundary_ports?.length) {
          const portsGroup = buildBoundaryPortsGroup(preview.boundary_ports, {
            scale: 1000,
            origin: this.origin,
          });
          if (portsGroup.children.length > 0) {
            this.previewBoundaryPorts = portsGroup;
            this.layers.add(portsGroup);
            if (!this.previewSphere) {
              const portBox = new THREE.Box3().setFromObject(portsGroup);
              if (!portBox.isEmpty()) {
                const sphere = new THREE.Sphere();
                portBox.getBoundingSphere(sphere);
                sphere.radius = Math.max(sphere.radius, 0.001);
                this.previewSphere = sphere;
                shouldFitPreview = true;
              }
            }
          } else {
            disposeBoundaryPortsGroup(portsGroup);
          }
        }
        this.canvas.dataset.boundaryPorts = String(preview.boundary_ports?.length ?? 0);
      }
    }

    const fallbackRadius =
      this.data?.geometry.boundingSphere?.radius ?? this.previewSphere?.radius ?? 1;
    const scale = this.styleSettings.particleSizeScale;
    const solidVisible = Boolean(showParticles && (showSolidParticles ?? false));
    const fluidVisible = Boolean(showParticles && (showFluidParticles ?? false));

    // Particles, grid leaves and preview rigid vertices already have origin_offset_m
    // subtracted. Keep axes and OCCT CAD in world coordinates.
    const offset = preview?.origin_offset_m;
    const localOrigin = offset
      ? this.origin.map((value, axis) => value - offset[axis]! * 1000)
      : this.origin;

    // On-demand GPU instanced grid: allocate only when visible; dispose immediately when hidden.
    if (!showGrid || !preview) {
      this.disposeGrid();
    } else if (gridLeafBoxesM && gridLeafBoxesM.length >= 6) {
      if (this.gridLeafBoxesRef !== gridLeafBoxesM || !this.grid || !isOctreeInstancedGrid(this.grid)) {
        this.disposeGrid();
        const leafCount = Math.floor(gridLeafBoxesM.length / 6);
        const instanced = new OctreeInstancedGrid(gridLeafBoxesM, {
          scale: 1000.0,
          origin: localOrigin,
          color: this.gridMaterial.color,
          opacity: computeOctreeLeafOpacity(leafCount),
          clippingPlane: this.sectionPlane,
        });
        this.grid = instanced;
        this.gridLeafBoxesRef = gridLeafBoxesM;
        this.gridBuiltFromLegacy = false;
        this.layers.add(instanced);
      } else {
        this.grid.setOrigin(localOrigin);
      }
    } else if (!preview.metadata_only) {
      const axes = preview.axes_mm ?? { x: [], y: [], z: [] };
      const hasValidAxes = axes.x.length >= 2 && axes.y.length >= 2 && axes.z.length >= 2;
      const hasOctreeEdges =
        preview.grid_kind === 'octree' &&
        (Array.isArray(preview.grid_edges_mm) || ArrayBuffer.isView(preview.grid_edges_mm)) &&
        (preview.grid_edges_mm as ArrayLike<number>).length >= 6;
      if ((hasValidAxes || hasOctreeEdges) && (!this.grid || !this.gridBuiltFromLegacy)) {
        this.disposeGrid();
        this.gridMaterial.opacity = computeGridLineOpacity(preview);
        this.grid = new THREE.LineSegments(
          buildPreviewGridGeometry(preview, hasOctreeEdges ? localOrigin : this.origin),
          this.gridMaterial
        );
        this.gridBuiltFromLegacy = true;
        this.layers.add(this.grid);
      }
    } else {
      this.disposeGrid();
    }

    // On-demand full-fidelity solid particles: allocate only when visible; dispose immediately when hidden.
    if (!solidVisible || !preview) {
      this.disposeSolidParticles();
    } else if (solidPositionsM && solidPositionsM.length >= 3) {
      if (this.solidPositionsRef !== solidPositionsM || !this.solidParticles) {
        this.disposeSolidParticles();
        this.solidParticleCount = Math.floor(solidPositionsM.length / 3);
        this.baseSolidParticleSize = estimatePreprocessParticleDiameterFromMeters(
          solidPositionsM,
          fallbackRadius
        );
        this.solidParticleMaterial.size = this.baseSolidParticleSize * scale;
        this.solidParticles = new THREE.Points(
          buildParticlePointsFromMeters(solidPositionsM, localOrigin),
          this.solidParticleMaterial
        );
        this.solidPositionsRef = solidPositionsM;
        this.solidBuiltFromLegacy = false;
        this.layers.add(this.solidParticles);
      }
    } else if (!preview.metadata_only) {
      const solidPts = preview.phases?.solid?.particles_mm ?? [];
      const fallbackPts = preview.particles_mm ?? [];
      if (solidPts.length > 0 && (!this.solidParticles || !this.solidBuiltFromLegacy)) {
        this.disposeSolidParticles();
        this.solidParticleCount = solidPts.length;
        this.baseSolidParticleSize = estimatePreprocessParticleDiameter(solidPts, fallbackRadius);
        this.solidParticleMaterial.size = this.baseSolidParticleSize * scale;
        this.solidParticles = new THREE.Points(
          buildParticlePoints(solidPts, localOrigin),
          this.solidParticleMaterial
        );
        this.solidBuiltFromLegacy = true;
        this.layers.add(this.solidParticles);
      } else if (
        solidPts.length === 0 &&
        fallbackPts.length > 0 &&
        (!this.particles || !this.solidBuiltFromLegacy)
      ) {
        this.disposeSolidParticles();
        this.particleCount = fallbackPts.length;
        this.baseParticleSize = estimatePreprocessParticleDiameter(fallbackPts, fallbackRadius);
        this.particleMaterial.size = this.baseParticleSize * scale;
        this.particles = new THREE.Points(
          buildParticlePoints(fallbackPts, localOrigin),
          this.particleMaterial
        );
        this.solidBuiltFromLegacy = true;
        this.layers.add(this.particles);
      }
    } else {
      this.disposeSolidParticles();
    }

    // On-demand full-fidelity fluid particles: allocate only when visible; dispose immediately when hidden.
    if (!fluidVisible || !preview) {
      this.disposeFluidParticles();
    } else if (fluidPositionsM && fluidPositionsM.length >= 3) {
      if (this.fluidPositionsRef !== fluidPositionsM || !this.fluidParticles) {
        this.disposeFluidParticles();
        this.fluidParticleCount = Math.floor(fluidPositionsM.length / 3);
        this.baseFluidParticleSize = estimatePreprocessParticleDiameterFromMeters(
          fluidPositionsM,
          fallbackRadius
        );
        this.fluidParticleMaterial.size = this.baseFluidParticleSize * scale;
        this.fluidParticles = new THREE.Points(
          buildParticlePointsFromMeters(fluidPositionsM, localOrigin),
          this.fluidParticleMaterial
        );
        this.fluidPositionsRef = fluidPositionsM;
        this.fluidBuiltFromLegacy = false;
        this.layers.add(this.fluidParticles);
      }
    } else if (!preview.metadata_only) {
      const fluidPts = preview.phases?.fluid?.particles_mm ?? [];
      if (fluidPts.length > 0 && (!this.fluidParticles || !this.fluidBuiltFromLegacy)) {
        this.disposeFluidParticles();
        this.fluidParticleCount = fluidPts.length;
        this.baseFluidParticleSize = estimatePreprocessParticleDiameter(fluidPts, fallbackRadius);
        this.fluidParticleMaterial.size = this.baseFluidParticleSize * scale;
        this.fluidParticles = new THREE.Points(
          buildParticlePoints(fluidPts, localOrigin),
          this.fluidParticleMaterial
        );
        this.fluidBuiltFromLegacy = true;
        this.layers.add(this.fluidParticles);
      }
    } else {
      this.disposeFluidParticles();
    }

    // On-demand rigids layer (binary Float32Array metres or legacy vertices_mm)
    const activeRigids = showBody && preview ? binaryRigids ?? preview.rigids : null;
    if (!activeRigids?.length) {
      this.disposePreviewRigids();
    } else {
      if (this.binaryRigidsRef !== activeRigids || !this.previewRigids) {
        this.disposePreviewRigids();
        const rigidsGroup = new THREE.Group();
        const rigidBox = new THREE.Box3();
        for (const rigid of activeRigids) {
          const positions = rigidPositionsMm(rigid, localOrigin);
          if (!positions || !rigid.triangles?.length) continue;
          const indices = new Uint32Array(rigid.triangles);
          const geometry = new THREE.BufferGeometry();
          geometry.setAttribute('position', new THREE.BufferAttribute(positions, 3));
          geometry.setIndex(new THREE.BufferAttribute(indices, 1));
          geometry.computeVertexNormals();
          geometry.computeBoundingBox();
          rigidBox.union(geometry.boundingBox!);
          const mesh = new THREE.Mesh(geometry, this.rigidMaterial);
          mesh.name = rigid.id || 'rigid';
          rigidsGroup.add(mesh);
          const edgeGeo = new THREE.BufferGeometry();
          const material = createCadEdgeMaterial();
          material.color = this.edgeMaterial.color;
          material.clippingPlanes = this.edgeMaterial.clippingPlanes;
          const edgeLines = new THREE.LineSegments(edgeGeo, material);
          edgeLines.userData = { isRigidEdge: true };
          rigidsGroup.add(edgeLines);
          this.cadEdges.add(geometry, edgeLines);
        }
        if (rigidsGroup.children.length > 0) {
          this.previewRigids = rigidsGroup;
          this.binaryRigidsRef = activeRigids;
          this.layers.add(rigidsGroup);
          this.sectionCapsDirty = true;
          if (!rigidBox.isEmpty() && !this.previewSphere) {
            const sphere = new THREE.Sphere();
            rigidBox.getBoundingSphere(sphere);
            sphere.radius = Math.max(sphere.radius, 0.001);
            this.previewSphere = sphere;
            shouldFitPreview = true;
          }
        }
      }
    }

    if (this.domainBox) this.domainBox.visible = Boolean(showDomain);
    if (this.previewBoundaryPorts) this.previewBoundaryPorts.visible = Boolean(showDomain);
    if (this.grid) this.grid.visible = Boolean(showGrid);
    if (this.solidParticles) this.solidParticles.visible = solidVisible;
    if (this.fluidParticles) this.fluidParticles.visible = fluidVisible;
    if (this.particles) this.particles.visible = solidVisible;
    this.canvas.dataset.showGrid = String(Boolean(this.grid?.visible));
    this.canvas.dataset.showSolidParticles = String(
      Boolean(this.solidParticles?.visible || this.particles?.visible)
    );
    this.canvas.dataset.showFluidParticles = String(Boolean(this.fluidParticles?.visible));

    this.bodyVisible = showBody;
    this.cadEdges.show(showBody && this.styleSettings.showEdges);
    if (this.body) this.body.visible = showBody;
    if (this.edges) this.edges.visible = showBody && this.styleSettings.showEdges;
    if (this.highlight) this.highlight.visible = showBody;
    if (this.bodyHighlight) this.bodyHighlight.visible = showBody;
    if (this.previewRigids) {
      this.previewRigids.visible = showBody;
      for (const child of this.previewRigids.children) {
        if (child.userData?.isRigidEdge) {
          child.visible = showBody && this.styleSettings.showEdges;
        }
      }
    }

    const anyParticlesOrGrid = Boolean(
      this.grid?.visible ||
        this.particles?.visible ||
        this.solidParticles?.visible ||
        this.fluidParticles?.visible
    );
    this.preprocessingWireframe = wireframe;
    this.preprocessingFaded = anyParticlesOrGrid;
    this.updateBodyAppearance();
    this.applySectionClip();
    if (shouldFitPreview) {
      this.fit(true);
    } else {
      this.invalidate();
    }
  }

  exportSvg(options: { mode: SvgExportMode; scale?: ScreenshotScale }): string {
    const width = Math.max(1, this.canvas.clientWidth || this.canvas.width);
    const height = Math.max(1, this.canvas.clientHeight || this.canvas.height);
    let rasterBackdropDataUrl: string | null = null;
    if (options.mode === 'hybrid') {
      const prevGrid = this.grid?.visible ?? false;
      const prevSlice = this.sectionSlice.visible;
      const prevDomain = this.domainBox?.visible ?? false;
      const prevEdges = this.edges?.visible ?? false;
      const prevPorts = this.previewBoundaryPorts?.visible ?? false;
      if (this.grid) this.grid.visible = false;
      this.sectionSlice.visible = false;
      if (this.domainBox) this.domainBox.visible = false;
      if (this.edges) this.edges.visible = false;
      if (this.previewBoundaryPorts) this.previewBoundaryPorts.visible = false;
      const restore = this.renderNow(options.scale ?? 2);
      try {
        rasterBackdropDataUrl = this.canvas.toDataURL('image/png');
      } finally {
        if (this.grid) this.grid.visible = prevGrid;
        this.sectionSlice.visible = prevSlice;
        if (this.domainBox) this.domainBox.visible = prevDomain;
        if (this.edges) this.edges.visible = prevEdges;
        if (this.previewBoundaryPorts) this.previewBoundaryPorts.visible = prevPorts;
        restore?.();
        this.renderNow();
      }
    }

    const surfaceObjects: THREE.Object3D[] = [];
    if (this.body?.visible) surfaceObjects.push(this.body);
    if (this.previewRigids?.visible) surfaceObjects.push(this.previewRigids);

    const particleClouds: SvgParticleCloudInput[] = [];
    if (options.mode === 'vector') {
      const addPoints = (pts: THREE.Points | undefined, color: string, size: number) => {
        if (!pts?.visible) return;
        const attr = pts.geometry.getAttribute('position');
        if (!attr || attr.count === 0) return;
        particleClouds.push({
          positions: attr.array as Float32Array,
          count: attr.count,
          radiusWorld: Math.max(1e-3, size * 0.5),
          defaultColor: color,
        });
      };
      addPoints(this.solidParticles, '#f59e0b', this.solidParticleMaterial.size);
      addPoints(this.fluidParticles, '#38bdf8', this.fluidParticleMaterial.size);
      addPoints(this.particles, '#38bdf8', this.particleMaterial.size);
    }

    return exportViewportToSvg({
      width,
      height,
      camera: this.camera,
      backgroundColor: this.styleSettings.background,
      mode: options.mode,
      rasterBackdropDataUrl,
      sectionPlane: this.sectionPlane,
      surfaceObjects,
      octreeGridObjects: this.grid?.visible ? [this.grid] : [],
      sectionSliceObjects: this.sectionSlice.visible ? [this.sectionSlice] : [],
      domainBoxObjects: this.domainBox?.visible ? [this.domainBox] : [],
      cadEdgeObjects: this.edges?.visible ? [this.edges] : [],
      boundaryPortObjects: this.previewBoundaryPorts?.visible ? [this.previewBoundaryPorts] : [],
      particleClouds,
      showAxesTriad: true,
    });
  }

  pickDetailed(
    clientX: number,
    clientY: number
  ): {
    version: PrecisionCadDocumentVersion;
    faceId: string;
    bodyKey: string;
    rawTriIdx: number;
  } | null {
    if (this.lost || !this.body || !this.bodyVisible || !this.version) return null;
    const rect = this.canvas.getBoundingClientRect();
    const x = (clientX - rect.left) / rect.width;
    const y = (clientY - rect.top) / rect.height;
    if (!Number.isFinite(x) || !Number.isFinite(y) || x < 0 || x > 1 || y < 0 || y > 1) return null;
    this.camera.updateMatrixWorld();
    this._pickPointer.set(x * 2 - 1, 1 - y * 2);
    this.raycaster.setFromCamera(this._pickPointer, this.camera);
    const hits = this.raycaster.intersectObject(this.body, false);
    const hit = this.sectionPlane
      ? hits.find((item) => this.sectionPlane!.distanceToPoint(item.point) >= -1e-4)
      : hits[0];
    if (hit?.faceIndex == null) return null;
    const hasFilter = this.hiddenFaceIds.size > 0 || this.hiddenBodyIds.size > 0;
    const rawTriIdx = hasFilter ? this.visibleTriToRawTri[hit.faceIndex] : hit.faceIndex;
    if (rawTriIdx == null) return null;
    const faceId = this.faceIds[rawTriIdx];
    const bodyKey = this.bodyKeys[rawTriIdx];
    if (!faceId || !bodyKey) return null;
    return { version: this.version, faceId, bodyKey, rawTriIdx };
  }

  pick(clientX: number, clientY: number): PrecisionCadFaceSelection | null {
    const detailed = this.pickDetailed(clientX, clientY);
    return detailed ? { ...detailed.version, faceId: detailed.faceId } : null;
  }

  inspectRawTriangle(
    rawTriIdx: number,
    resolveFaceLabel: (faceId: string) => string,
    fallbackBodyLabel: string,
    documentVolumeMm3?: number
  ): CadEntityInspection | null {
    if (!this.rawMesh) return null;
    return computeEntityInspection({
      mesh: this.rawMesh,
      bodyKeys: this.bodyKeys,
      rawTriIdx,
      document: this.cadDocument,
      resolveFaceLabel,
      fallbackBodyLabel,
      documentVolumeMm3,
    });
  }

  inspectBodyKey(
    bodyKey: string,
    resolveFaceLabel: (faceId: string) => string,
    fallbackBodyLabel: string,
    documentVolumeMm3?: number
  ): CadEntityInspection | null {
    if (!this.rawMesh || !this.bodyKeys.length) return null;
    const rawTriIdx = this.bodyKeys.findIndex((key) => key === bodyKey);
    if (rawTriIdx < 0) return null;
    return this.inspectRawTriangle(
      rawTriIdx,
      resolveFaceLabel,
      fallbackBodyLabel,
      documentVolumeMm3
    );
  }

  renderNow(scaleOverride?: number): (() => void) | void {
    if (this.lost || !this.canvas.clientWidth || !this.canvas.clientHeight) return undefined;
    if (this.frame) {
      cancelAnimationFrame(this.frame);
      this.frame = 0;
    }
    const useOverride = Boolean(scaleOverride && scaleOverride > 0);
    if (useOverride) {
      this.capturePixelRatioOverride = computeSafeCapturePixelRatio(
        this.canvas.clientWidth,
        this.canvas.clientHeight,
        scaleOverride!,
        Math.min(6144, this.maxTextureSize)
      );
    }
    this.applyInteractiveSimplification(false);
    this.applyEffectivePixelRatio(false, false);
    this.renderer.render(this.scene, this.camera);
    this.renderOrientationInset();
    this.publishRendered(this.version ?? null);
    if (!useOverride) return undefined;
    return () => {
      this.capturePixelRatioOverride = null;
      if (this.lost || !this.canvas.clientWidth || !this.canvas.clientHeight) return;
      this.applyEffectivePixelRatio(false, false);
      this.renderer.render(this.scene, this.camera);
      this.renderOrientationInset();
    };
  }

  dispose() {
    this.unregisterCanvasRender();
    this.unsubscribeGpuSettings();
    clearTimeout(this.interactionTimer);
    this.observer.disconnect();
    this.controls.dispose();
    this.canvas.removeEventListener('webglcontextlost', this.onLost);
    this.canvas.removeEventListener('webglcontextrestored', this.onRestored);
    this.canvas.removeEventListener('pointercancel', this.forceEndInteraction);
    this.canvas.removeEventListener('lostpointercapture', this.forceEndInteraction);
    window.removeEventListener('pointerup', this.handleWindowPointerUp);
    window.removeEventListener('pointermove', this.handleWindowPointerMove);
    window.removeEventListener('blur', this.forceEndInteraction);
    document.removeEventListener('visibilitychange', this.handleVisibilityChange);
    cancelAnimationFrame(this.frame);
    this.clear();
    disposeCadOrientationGroup(this.orientation);
    this.backgroundTexture?.dispose();
    this.backgroundTexture = null;
    this.scene.background = null;
    this.floorGrid.geometry.dispose();
    const floorMats = Array.isArray(this.floorGrid.material)
      ? this.floorGrid.material
      : [this.floorGrid.material];
    floorMats.forEach((m) => m.dispose());
    this.bodyMaterial.dispose();
    this.rigidMaterial.dispose();
    this.edgeMaterial.dispose();
    this.selectedMaterial.dispose();
    this.bodyHighlightMaterial.dispose();
    this.domainMaterial.dispose();
    this.gridMaterial.dispose();
    this.particleMaterial.dispose();
    this.solidParticleMaterial.dispose();
    this.fluidParticleMaterial.dispose();
    this.releaseDfgLut();
    this.renderer.dispose();
    this.publishRendered(null);
    window.setTimeout(() => {
      if (!this.canvas.isConnected) this.renderer.forceContextLoss();
    }, 0);
  }

  private clear() {
    this.cadEdges.clear();
    clearTimeout(this.interactionTimer);
    this.interacting = false;
    this.interactionMoved = false;
    this.interactiveSimplified = false;
    for (const child of this.content.children) {
      (child as THREE.Mesh | THREE.LineSegments).geometry.dispose();
    }
    this.content.clear();
    for (const child of this.sectionGuide.children) {
      (child as THREE.LineSegments).geometry?.dispose();
      const mat = (child as THREE.LineSegments).material;
      if (Array.isArray(mat)) mat.forEach((m) => m.dispose());
      else mat?.dispose();
    }
    this.sectionGuide.clear();
    this.disposeSectionSlice();
    this.disposeSectionCaps();
    this.body = undefined;
    this.edges = undefined;
    this.data = undefined;
    this.rawMesh = null;
    this.cadDocument = null;
    this.highlight = undefined;
    this.bodyHighlight = undefined;
    this.faceIds = [];
    this.bodyKeys = [];
    this.visibleTriToRawTri = [];
    this.version = undefined;
    this.floorGrid.visible = false;
    this.clearPreprocessing();
    this.publishRendered(null);
  }

  private clearPreprocessing() {
    this.domainBox?.geometry.dispose();
    this.disposeGrid();
    this.disposePreviewRigids();
    if (this.previewBoundaryPorts) {
      disposeBoundaryPortsGroup(this.previewBoundaryPorts);
      this.previewBoundaryPorts = undefined;
    }
    this.disposeSolidParticles();
    this.disposeFluidParticles();
    this.disposeSectionSlice();
    this.layers.clear();
    this.preview = null;
    this.previewSphere = null;
    this.previewBounds = null;
    this.gridMaterial.opacity = 0.45;
    this.domainBox = undefined;
    this.canvas.dataset.boundaryPorts = '0';
  }

  private resize = () => {
    const width = this.canvas.clientWidth;
    const height = this.canvas.clientHeight;
    if (!width || !height) return;
    const aspect = width / height;
    if (this.camera instanceof THREE.PerspectiveCamera) {
      this.camera.aspect = aspect;
    } else {
      const halfHeight = this.camera.top;
      this.camera.left = -halfHeight * aspect;
      this.camera.right = halfHeight * aspect;
    }
    this.camera.updateProjectionMatrix();
    this.applyEffectivePixelRatio(this.interacting);
    this.renderer.setSize(width, height, false);
    this.invalidate();
  };

  private invalidate = () => {
    if (this.lost || this.frame) return;
    this.frame = requestAnimationFrame(() => {
      this.frame = 0;
      if (!this.canvas.clientWidth || !this.canvas.clientHeight) return;
      let dampingSettling = false;
      let dampingVisualMotion = false;
      if (this.controls.enableDamping) {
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
      const activeInteraction = (this.interacting && this.interactionMoved) || dampingVisualMotion;
      const heavyScene = this.applyInteractiveSimplification(activeInteraction);
      this.applyEffectivePixelRatio(activeInteraction, activeInteraction && heavyScene);
      const start = window.performance.now();
      this.renderer.render(this.scene, this.camera);
      this.renderOrientationInset();
      this.adaptiveController.recordFrameDuration(window.performance.now() - start);
      this.publishRendered(this.version ?? null);
      if (dampingSettling) this.invalidate();
    });
  };

  private publishRendered(version: PrecisionCadDocumentVersion | null) {
    if (this.lastRendered === version) return;
    this.lastRendered = version;
    this.onRendered(version);
  }

  private onLost = (event: Event) => {
    event.preventDefault();
    this.releaseDfgLut();
    this.lost = true;
    cancelAnimationFrame(this.frame);
    this.frame = 0;
    this.setDisplay('contextLost');
    this.publishRendered(null);
  };

  private onRestored = () => {
    this.releaseDfgLut = trackRendererDfgLut(this.renderer);
    this.lost = false;
    this.setDisplay('ready');
    this.invalidate();
  };
}

export { CiteQuoteIcon };

const MODELING_KIND_ZH: Record<string, string> = {
  box: '长方体',
  cylinder: '圆柱',
  sphere: '球体',
  cone: '圆锥',
  wedge: '楔形',
  prism: '棱柱',
  torus: '圆环',
  ellipsoid: '椭球',
  sketch: '草图',
  extrude: '拉伸',
  revolve: '旋转成形',
  loft: '放样',
  sweep: '扫掠',
  boolean: '布尔运算',
  transform: '平移变换',
  pattern: '阵列',
  shell: '抽壳',
  fillet: '圆角',
  chamfer: '倒角',
  assembly: '装配体',
  brep: '导入实体',
  offset_face: '面偏置',
};

export function PrecisionCadViewport({
  mesh = null,
  documentStore = null,
  meshGeneration,
  document: cadDocument = null,
  documentId,
  viewKey,
  revision,
  documentVolumeMm3,
  selectedFaceId,
  onFaceSelected,
  onCiteEntity,
  resolveFaceLabel,
  onRendered,
  discretization = null,
  gridLeafBoxesM = null,
  solidPositionsM = null,
  fluidPositionsM = null,
  binaryRigids = null,
  showBody = true,
  wireframe = false,
  sectionRequest,
  onManualSectionChange,
  showDomain = false,
  showGrid = false,
  showParticles = false,
  showSolidParticles,
  showFluidParticles,
  hiddenBodyIds: controlledHiddenBodyIds,
  replacedBodyIds,
  hiddenFaceIds: controlledHiddenFaceIds,
  highlightedBodyKeys,
  inspectBodyRequest,
  onHiddenBodyIdsChange,
  onHiddenFaceIdsChange,
  fitSignal = 0,
  loadingMessage,
  topLeftOverlay,
  layerControls,
  className,
}: Props) {
  const intl = useIntl();
  const isZh = intl.locale.toLowerCase().startsWith('zh');
  const viewportRef = useRef<HTMLDivElement>(null);
  const canvas = useRef<HTMLCanvasElement>(null);
  const scene = useRef<CadScene | null>(null);
  const rendered = useRef(onRendered);
  const pointer = useRef<{ x: number; y: number; id: number } | null>(null);
  const rightPointer = useRef<{ x: number; y: number; id: number; moved: boolean } | null>(null);
  const controlsContainerRef = useRef<HTMLDivElement>(null);
  const contextMenuRef = useRef<HTMLDivElement>(null);
  const citeTimerRef = useRef<number | null>(null);

  const [display, setDisplay] = useState<DisplayState>('ready');
  const [invalidMesh, setInvalidMesh] = useState(false);
  const [controlsOpen, setControlsOpen] = useState(false);
  const [sectionBounds, setSectionBounds] = useState<{
    min: [number, number, number];
    max: [number, number, number];
  } | null>(null);
  const [internalHiddenFaceIds, setInternalHiddenFaceIds] = useState<Set<string>>(() => new Set());
  const [internalHiddenBodyIds, setInternalHiddenBodyIds] = useState<Set<string>>(() => new Set());
  const hiddenFaceIds = controlledHiddenFaceIds ?? internalHiddenFaceIds;
  const hiddenBodyIds = controlledHiddenBodyIds ?? internalHiddenBodyIds;
  const hiddenFaceIdsRef = useRef(hiddenFaceIds);
  hiddenFaceIdsRef.current = hiddenFaceIds;
  const hiddenBodyIdsRef = useRef(hiddenBodyIds);
  hiddenBodyIdsRef.current = hiddenBodyIds;

  const commitHiddenFaceIds = useCallback(
    (updater: Set<string> | ((prev: ReadonlySet<string>) => Set<string>)) => {
      const next =
        typeof updater === 'function' ? updater(hiddenFaceIdsRef.current) : updater;
      if (onHiddenFaceIdsChange) {
        onHiddenFaceIdsChange(next);
      } else {
        setInternalHiddenFaceIds(next);
      }
    },
    [onHiddenFaceIdsChange]
  );

  const commitHiddenBodyIds = useCallback(
    (updater: Set<string> | ((prev: ReadonlySet<string>) => Set<string>)) => {
      const next =
        typeof updater === 'function' ? updater(hiddenBodyIdsRef.current) : updater;
      if (onHiddenBodyIdsChange) {
        onHiddenBodyIdsChange(next);
      } else {
        setInternalHiddenBodyIds(next);
      }
    },
    [onHiddenBodyIdsChange]
  );

  const [floatingCite, setFloatingCite] = useState<{
    x: number;
    y: number;
    inspection: CadEntityInspection;
    cited?: boolean;
  } | null>(null);
  const [contextMenu, setContextMenu] = useState<{
    x: number;
    y: number;
    inspection: CadEntityInspection | null;
  } | null>(null);
  const [inspectedEntity, setInspectedEntity] = useState<CadEntityInspection | null>(null);

  const storageKey = viewKey
    ? `${viewKey}.settings`
    : documentId
      ? `${CAD_SETTINGS_PREFIX}${documentId}.settings`
      : null;
  const initialRef = useRef<ReturnType<typeof loadStoredCadSettings> | null>(null);
  if (!initialRef.current) initialRef.current = loadStoredCadSettings(storageKey);
  const loadedStorageKeyRef = useRef<string | null>(storageKey);
  const hasCustomizedRef = useRef<boolean>(false);
  const explicitBackgroundRef = useRef(initialRef.current.explicitBackground);
  const explicitBackgroundStyleRef = useRef(initialRef.current.explicitBackgroundStyle);
  const [followingTheme, setFollowingTheme] = useState(
    () => !initialRef.current!.explicitBackground && !initialRef.current!.explicitBackgroundStyle
  );
  const [cadSettings, setCadSettingsInternal] = useState<CadViewportSettings>(
    () => initialRef.current!.settings
  );
  const setCadSettings = useCallback((updater: SetStateAction<CadViewportSettings>) => {
    hasCustomizedRef.current = true;
    setCadSettingsInternal(updater);
  }, []);
  const fitLabel = intl.formatMessage(messages.fit);
  const fallbackBodyLabel = intl.formatMessage(messages.fallbackBodyLabel);
  const hiddenCount = hiddenFaceIds.size + hiddenBodyIds.size;

  const formatFaceLabel = useCallback(
    (faceId: string) => (resolveFaceLabel ? resolveFaceLabel(faceId) : faceId),
    [resolveFaceLabel]
  );

  useEffect(() => {
    return () => {
      if (citeTimerRef.current !== null) window.clearTimeout(citeTimerRef.current);
    };
  }, []);

  useLayoutEffect(() => {
    rendered.current = onRendered;
  }, [onRendered]);

  useLayoutEffect(() => {
    if (!canvas.current) return undefined;
    let instance: CadScene;
    try {
      instance = new CadScene(canvas.current, setDisplay, (version) => rendered.current?.(version));
    } catch {
      setDisplay('unavailable');
      return undefined;
    }
    scene.current = instance;
    return () => {
      instance.dispose();
      scene.current = null;
    };
  }, []);

  // Reset hidden entities & popups when switching to another document
  useEffect(() => {
    commitHiddenFaceIds(new Set());
    commitHiddenBodyIds(new Set());
    setFloatingCite(null);
    setContextMenu(null);
    setInspectedEntity(null);
  }, [commitHiddenBodyIds, commitHiddenFaceIds, documentId]);

  useEffect(() => {
    if (!selectedFaceId) {
      setFloatingCite(null);
    }
  }, [selectedFaceId]);

  useEffect(() => {
    if (!contextMenu) return undefined;
    const closeOnOutside = (event: MouseEvent) => {
      if (contextMenuRef.current && !contextMenuRef.current.contains(event.target as Node)) {
        setContextMenu(null);
      }
    };
    const closeOnEscape = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setContextMenu(null);
    };
    window.addEventListener('mousedown', closeOnOutside);
    window.addEventListener('keydown', closeOnEscape);
    return () => {
      window.removeEventListener('mousedown', closeOnOutside);
      window.removeEventListener('keydown', closeOnEscape);
    };
  }, [contextMenu]);

  const [whiteLocked, setWhiteLocked] = useState(isViewportWhiteLocked);
  const effectiveCadSettings = useMemo(
    () =>
      whiteLocked
        ? { ...cadSettings, background: '#ffffff', backgroundStyle: 'solid' as const }
        : cadSettings,
    [cadSettings, whiteLocked]
  );

  useEffect(() => {
    if (typeof document === 'undefined') return;
    const root = document.documentElement;
    const syncThemeDefaults = () => {
      setWhiteLocked(isViewportWhiteLocked());
      if (explicitBackgroundRef.current && explicitBackgroundStyleRef.current) return;
      const defaults = themeDefaultDisplay();
      setCadSettingsInternal((current) => {
        const nextBg = explicitBackgroundRef.current ? current.background : defaults.background;
        const nextStyle = explicitBackgroundStyleRef.current
          ? current.backgroundStyle
          : defaults.backgroundStyle;
        if (current.background === nextBg && current.backgroundStyle === nextStyle) return current;
        return { ...current, background: nextBg, backgroundStyle: nextStyle };
      });
    };
    syncThemeDefaults();
    if (typeof MutationObserver === 'undefined') return;
    const observer = new MutationObserver(syncThemeDefaults);
    observer.observe(root, {
      attributes: true,
      attributeFilter: ['class', 'data-theme', 'data-viewport-backdrop'],
    });
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    return subscribeViewSettingsUpdate((patch) => {
      if (patch.followTheme === true) {
        explicitBackgroundRef.current = false;
        explicitBackgroundStyleRef.current = false;
      } else {
        if (typeof patch.background === 'string') {
          explicitBackgroundRef.current = true;
        }
        if (patch.cadBackgroundStyle) {
          explicitBackgroundStyleRef.current = true;
        }
      }
      setFollowingTheme(!explicitBackgroundRef.current && !explicitBackgroundStyleRef.current);
      setCadSettings((current) =>
        normalizeCadViewportSettings({
          ...current,
          ...(patch.geometryStyle ? { geometryStyle: patch.geometryStyle } : {}),
          ...(patch.followTheme === true
            ? themeDefaultDisplay()
            : {
                ...(typeof patch.background === 'string' ? { background: patch.background } : {}),
                ...(patch.cadBackgroundStyle
                  ? { backgroundStyle: patch.cadBackgroundStyle }
                  : {}),
              }),
          ...(patch.perspective !== undefined ? { perspective: patch.perspective } : {}),
          ...(patch.showEdges !== undefined ? { showEdges: patch.showEdges } : {}),
          ...(patch.particleSizeScale !== undefined
            ? { particleSizeScale: patch.particleSizeScale }
            : {}),
        })
      );
    });
  }, [setCadSettings]);

  useEffect(() => {
    if (loadedStorageKeyRef.current !== storageKey) return;
    scene.current?.setStyleSettings(effectiveCadSettings);
    if (!storageKey || !hasCustomizedRef.current) return;
    try {
      localStorage.setItem(
        storageKey,
        JSON.stringify({
          ...cadSettings,
          explicitBackground: explicitBackgroundRef.current,
          explicitBackgroundStyle: explicitBackgroundStyleRef.current,
        })
      );
    } catch {
      /* ignore storage errors */
    }
  }, [cadSettings, effectiveCadSettings, storageKey]);

  useEffect(() => {
    if (loadedStorageKeyRef.current === storageKey) return;
    const loaded = loadStoredCadSettings(storageKey);
    loadedStorageKeyRef.current = storageKey;
    hasCustomizedRef.current = false;
    explicitBackgroundRef.current = loaded.explicitBackground;
    explicitBackgroundStyleRef.current = loaded.explicitBackgroundStyle;
    setFollowingTheme(!loaded.explicitBackground && !loaded.explicitBackgroundStyle);
    setCadSettingsInternal(loaded.settings);
    scene.current?.setStyleSettings(
      isViewportWhiteLocked()
        ? { ...loaded.settings, background: '#ffffff', backgroundStyle: 'solid' }
        : loaded.settings
    );
  }, [storageKey]);

  // Apply a click once, after restoring this document's settings. Later user
  // edits and ordinary scene refreshes must not reapply the section command.
  useEffect(() => {
    if (!sectionRequest) return;
    setCadSettingsInternal((prev) => ({
      ...prev,
      sectionEnabled: sectionRequest.enabled,
      sectionPosition: sectionRequest.enabled ? 0.5 : prev.sectionPosition,
    }));
  }, [sectionRequest]);

  const resolvedMesh = documentStore
    ? documentStore.getMesh(documentId, revision, meshGeneration)
    : mesh;

  useLayoutEffect(() => {
    pointer.current = null;
    if (!scene.current) return;
    try {
      scene.current.replace(
        resolvedMesh,
        documentId && revision != null ? { documentId, revision } : undefined,
        cadDocument
      );
      setSectionBounds(scene.current.getSectionBounds());
      setInvalidMesh(false);
    } catch {
      scene.current.replace(null, undefined, null);
      setSectionBounds(null);
      setInvalidMesh(true);
    }
  }, [documentId, revision, resolvedMesh, meshGeneration, cadDocument]);

  useLayoutEffect(() => {
    // Keep preview suppression out of user visibility, selection and undo state.
    const hidden = replacedBodyIds?.size ? new Set([...hiddenBodyIds, ...replacedBodyIds]) : hiddenBodyIds;
    scene.current?.setHiddenEntities(hiddenFaceIds, hidden);
  }, [documentId, revision, resolvedMesh, meshGeneration, hiddenFaceIds, hiddenBodyIds, replacedBodyIds]);

  useLayoutEffect(() => {
    scene.current?.highlightBodies(highlightedBodyKeys ?? new Set());
  }, [documentId, revision, resolvedMesh, meshGeneration, highlightedBodyKeys]);

  useEffect(() => {
    if (!inspectBodyRequest) return;
    const inspection = scene.current?.inspectBodyKey(
      inspectBodyRequest.bodyKey,
      formatFaceLabel,
      fallbackBodyLabel,
      documentVolumeMm3
    );
    if (inspection) {
      setInspectedEntity(inspection);
    }
  }, [inspectBodyRequest, formatFaceLabel, fallbackBodyLabel, documentVolumeMm3]);

  useLayoutEffect(() => {
    scene.current?.select(selectedFaceId);
  }, [documentId, revision, resolvedMesh, meshGeneration, selectedFaceId]);

  useLayoutEffect(() => {
    const instance = scene.current;
    if (!instance) return;
    instance.showPreprocessing({
      preview: discretization,
      gridLeafBoxesM,
      solidPositionsM,
      fluidPositionsM,
      binaryRigids,
      showBody,
      wireframe,
      showDomain,
      showGrid,
      showParticles,
      showSolidParticles,
      showFluidParticles,
    });
    setSectionBounds(instance.getSectionBounds() ?? null);
  }, [
    documentId,
    revision,
    resolvedMesh,
    meshGeneration,
    discretization,
    gridLeafBoxesM,
    solidPositionsM,
    fluidPositionsM,
    binaryRigids,
    showBody,
    wireframe,
    showDomain,
    showGrid,
    showParticles,
    showSolidParticles,
    showFluidParticles,
  ]);

  useLayoutEffect(() => {
    if (fitSignal > 0) scene.current?.fit();
  }, [fitSignal]);

  const saveCadScreenshot = useCallback(
    async (prefs: ViewportCapturePreferences) => {
      const srcCanvas = canvas.current;
      if (!srcCanvas || !scene.current) return;
      const meta = getScreenshotFormatMeta(prefs.format);
      const rawDocLabel = (cadDocument?.name || cadDocument?.label || '').trim();
      const safeDocStem = Array.from(rawDocLabel)
        .filter((ch) => ch.charCodeAt(0) >= 32)
        .join('')
        .replace(/[<>:"/\\|?*]+/g, '-')
        .replace(/\s+/g, '_')
        .replace(/^-+|-+$/g, '');
      const stem = safeDocStem || `particraft-cad-${documentId?.slice(0, 8) ?? 'model'}`;
      if (prefs.format === 'svg') {
        const svg = scene.current.exportSvg({ mode: prefs.svgMode, scale: prefs.scale });
        const dialog = await window.electron?.showSaveDialog?.({
          title: intl.formatMessage(messages.screenshot),
          defaultPath: `${stem}.${meta.extension}`,
          filters: [{ name: meta.filterName, extensions: [meta.extension] }],
        });
        if (!dialog || dialog.canceled || !dialog.filePath) return;
        await window.electron?.writeBinaryFile?.(
          dialog.filePath,
          new TextEncoder().encode(svg)
        );
        return;
      }
      const restore = scene.current.renderNow(prefs.scale);
      let blob: Blob | null = null;
      try {
        blob = await exportCanvasToFormatBlob(
          srcCanvas,
          prefs.format,
          effectiveCadSettings.background
        );
      } finally {
        restore?.();
      }
      if (!blob) return;
      const dialog = await window.electron?.showSaveDialog?.({
        title: intl.formatMessage(messages.screenshot),
        defaultPath: `${stem}.${meta.extension}`,
        filters: [{ name: meta.filterName, extensions: [meta.extension] }],
      });
      if (!dialog || dialog.canceled || !dialog.filePath) return;
      const bytes = new Uint8Array(await blob.arrayBuffer());
      await window.electron?.writeBinaryFile?.(dialog.filePath, bytes);
    },
    [cadDocument?.label, cadDocument?.name, documentId, effectiveCadSettings.background, intl]
  );

  const moved = (event: ReactPointerEvent<HTMLCanvasElement>) => {
    const start = pointer.current;
    return !start || Math.hypot(event.clientX - start.x, event.clientY - start.y) > 4;
  };

  const clampInViewport = useCallback(
    (clientX: number, clientY: number, boxW: number, boxH: number, offsetX = 0, offsetY = 0) => {
      const rect = viewportRef.current?.getBoundingClientRect();
      if (!rect) return { x: 12, y: 48 };
      const rawX = clientX - rect.left + offsetX;
      const rawY = clientY - rect.top + offsetY;
      const x = Math.max(10, Math.min(rawX, Math.max(10, rect.width - boxW - 10)));
      const y = Math.max(46, Math.min(rawY, Math.max(46, rect.height - boxH - 10)));
      return { x, y };
    },
    []
  );

  const handleCite = useCallback(
    (entity: CadEntityInspection, fromFloatingPill = false) => {
      onCiteEntity?.(entity);
      if (fromFloatingPill) {
        setFloatingCite((prev) => (prev ? { ...prev, cited: true } : null));
        if (citeTimerRef.current !== null) window.clearTimeout(citeTimerRef.current);
        citeTimerRef.current = window.setTimeout(() => {
          setFloatingCite(null);
          citeTimerRef.current = null;
        }, 780);
      }
    },
    [onCiteEntity]
  );

  const handleHideFace = useCallback(
    (faceId: string) => {
      commitHiddenFaceIds((prev) => {
        const next = new Set(prev);
        next.add(faceId);
        return next;
      });
      if (selectedFaceId === faceId) {
        onFaceSelected(null);
      }
      setFloatingCite(null);
      setContextMenu(null);
    },
    [commitHiddenFaceIds, onFaceSelected, selectedFaceId]
  );

  const handleHideBody = useCallback(
    (bodyKey: string) => {
      commitHiddenBodyIds((prev) => {
        const next = new Set(prev);
        next.add(bodyKey);
        return next;
      });
      onFaceSelected(null);
      setFloatingCite(null);
      setContextMenu(null);
    },
    [commitHiddenBodyIds, onFaceSelected]
  );

  const handleRestoreAllHidden = useCallback(() => {
    commitHiddenFaceIds(new Set());
    commitHiddenBodyIds(new Set());
    setContextMenu(null);
  }, [commitHiddenBodyIds, commitHiddenFaceIds]);

  const hasSceneContent = Boolean(
    resolvedMesh ||
      discretization ||
      (gridLeafBoxesM && gridLeafBoxesM.length > 0) ||
      (solidPositionsM && solidPositionsM.length > 0) ||
      (fluidPositionsM && fluidPositionsM.length > 0) ||
      (binaryRigids && binaryRigids.length > 0)
  );
  const statusText =
    display !== 'ready'
      ? intl.formatMessage(messages[display])
      : invalidMesh
        ? intl.formatMessage(messages.invalidMesh)
        : !hasSceneContent
          ? loadingMessage || intl.formatMessage(messages.empty)
          : null;

  const handleContextMenu = useCallback(
    (event: ReactMouseEvent<HTMLCanvasElement>) => {
      event.preventDefault();
      if (statusText) return;
      const draggedRight = rightPointer.current?.moved === true;
      rightPointer.current = null;
      if (draggedRight) return;

      setFloatingCite(null);
      const hit = scene.current?.pickDetailed(event.clientX, event.clientY) ?? null;
      const inspection = hit
        ? (scene.current?.inspectRawTriangle(
            hit.rawTriIdx,
            formatFaceLabel,
            fallbackBodyLabel,
            documentVolumeMm3
          ) ?? null)
        : null;

      if (hit) {
        onFaceSelected({ ...hit.version, faceId: hit.faceId });
      }
      const pos = clampInViewport(event.clientX, event.clientY, 204, 196, 4, 4);
      setContextMenu({ x: pos.x, y: pos.y, inspection });
    },
    [
      clampInViewport,
      documentVolumeMm3,
      fallbackBodyLabel,
      formatFaceLabel,
      onFaceSelected,
      statusText,
    ]
  );

  const formatModelingKind = (kind: string | null) => {
    if (!kind) return null;
    if (isZh) return MODELING_KIND_ZH[kind] ?? kind;
    return kind.replace(/_/g, ' ');
  };

  return (
    <div
      ref={viewportRef}
      className={`particle-viewport relative min-h-44 min-w-0 grow overflow-hidden rounded-xl border border-border-primary ${className ?? ''}`}
      style={viewportStyle(effectiveCadSettings.background)}
    >
      <canvas
        ref={canvas}
        className="absolute inset-0 block size-full touch-none focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-accent"
        aria-label={intl.formatMessage(messages.viewport)}
        tabIndex={statusText ? -1 : 0}
        onPointerDown={(event) => {
          setContextMenu(null);
          if (event.button === 2) {
            rightPointer.current = {
              x: event.clientX,
              y: event.clientY,
              id: event.pointerId,
              moved: false,
            };
            pointer.current = null;
            return;
          }
          if (
            !event.isPrimary ||
            event.button !== 0 ||
            event.ctrlKey ||
            event.metaKey ||
            event.shiftKey
          ) {
            pointer.current = null;
            return;
          }
          pointer.current = { x: event.clientX, y: event.clientY, id: event.pointerId };
        }}
        onPointerMove={(event) => {
          if (pointer.current?.id === event.pointerId && moved(event)) {
            pointer.current = null;
            setFloatingCite(null);
          }
          if (
            rightPointer.current?.id === event.pointerId &&
            !rightPointer.current.moved &&
            Math.hypot(
              event.clientX - rightPointer.current.x,
              event.clientY - rightPointer.current.y
            ) > 5
          ) {
            rightPointer.current.moved = true;
          }
        }}
        onPointerCancel={() => {
          pointer.current = null;
          rightPointer.current = null;
        }}
        onPointerUp={(event) => {
          if (event.button === 2) return;
          const click = pointer.current?.id === event.pointerId && !moved(event);
          pointer.current = null;
          if (!click || statusText) return;
          const hit = scene.current?.pickDetailed(event.clientX, event.clientY) ?? null;
          if (!hit) {
            setFloatingCite(null);
            onFaceSelected(null);
            return;
          }
          onFaceSelected({ ...hit.version, faceId: hit.faceId });
          const inspection = scene.current?.inspectRawTriangle(
            hit.rawTriIdx,
            formatFaceLabel,
            fallbackBodyLabel,
            documentVolumeMm3
          );
          if (inspection) {
            const pos = clampInViewport(event.clientX, event.clientY, 92, 34, 12, -38);
            setFloatingCite({ x: pos.x, y: pos.y, inspection, cited: false });
          } else {
            setFloatingCite(null);
          }
        }}
        onContextMenu={handleContextMenu}
        onKeyDown={(event) => {
          if (event.key === 'Escape' && !statusText) {
            setFloatingCite(null);
            setContextMenu(null);
            onFaceSelected(null);
          }
        }}
      />

      {/* Top-Left Floating Overlay (Model Tree Trigger — aligned with top-right viewport controls) */}
      {topLeftOverlay && !statusText && (
        <div className="no-drag pointer-events-none absolute left-2.5 top-2.5 z-20 flex items-start gap-1.5">
          {topLeftOverlay}
        </div>
      )}

      {/* Floating Left-Click Cite Pill (anchored near clicked face) */}
      {floatingCite && !statusText && (
        <button
          type="button"
          data-testid="cad-floating-cite"
          onPointerDown={(e) => e.stopPropagation()}
          onClick={(e) => {
            e.stopPropagation();
            handleCite(floatingCite.inspection, true);
          }}
          style={{ left: floatingCite.x, top: floatingCite.y }}
          className="no-drag pointer-events-auto absolute z-30 inline-flex items-center gap-1.5 rounded-full border border-border-secondary/90 bg-background-primary/95 px-3 py-1.5 text-xs font-medium text-text-primary shadow-lg backdrop-blur-md transition-all hover:bg-background-secondary active:scale-[0.98]"
        >
          {floatingCite.cited ? (
            <>
              <Check className="h-3.5 w-3.5 text-emerald-600 dark:text-emerald-400" />
              <span>{intl.formatMessage(messages.citedFeedback)}</span>
            </>
          ) : (
            <>
              <CiteQuoteIcon className="h-3.5 w-3.5 text-text-secondary" />
              <span>{intl.formatMessage(messages.citePill)}</span>
            </>
          )}
        </button>
      )}

      {/* Right-Click Context Menu */}
      {contextMenu && !statusText && (
        <div
          ref={contextMenuRef}
          role="menu"
          data-testid="cad-context-menu"
          onPointerDown={(e) => e.stopPropagation()}
          onContextMenu={(e) => e.preventDefault()}
          style={{ left: contextMenu.x, top: contextMenu.y }}
          className="no-drag pointer-events-auto absolute z-40 w-[200px] overflow-hidden rounded-xl border border-border-secondary bg-background-primary/96 p-1 text-xs text-text-primary shadow-2xl backdrop-blur-xl"
        >
          <button
            type="button"
            role="menuitem"
            disabled={!contextMenu.inspection}
            onClick={() => {
              if (!contextMenu.inspection) return;
              handleCite(contextMenu.inspection, false);
              setContextMenu(null);
            }}
            className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left transition-colors hover:bg-background-hover disabled:pointer-events-none disabled:opacity-40"
          >
            <CiteQuoteIcon className="h-3.5 w-3.5 shrink-0 text-text-secondary" />
            <span className="truncate">{intl.formatMessage(messages.contextCite)}</span>
          </button>
          <button
            type="button"
            role="menuitem"
            disabled={!contextMenu.inspection}
            onClick={() => {
              if (!contextMenu.inspection) return;
              setInspectedEntity(contextMenu.inspection);
              setContextMenu(null);
            }}
            className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left transition-colors hover:bg-background-hover disabled:pointer-events-none disabled:opacity-40"
          >
            <Info className="h-3.5 w-3.5 shrink-0 text-text-secondary" />
            <span className="truncate">{intl.formatMessage(messages.contextProperties)}</span>
          </button>
          <div className="my-1 border-t border-border-primary/80" />
          <button
            type="button"
            role="menuitem"
            disabled={!contextMenu.inspection}
            onClick={() => {
              if (!contextMenu.inspection) return;
              handleHideFace(contextMenu.inspection.faceId);
            }}
            className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left transition-colors hover:bg-background-hover disabled:pointer-events-none disabled:opacity-40"
          >
            <EyeOff className="h-3.5 w-3.5 shrink-0 text-text-secondary" />
            <span className="truncate">{intl.formatMessage(messages.contextHideFace)}</span>
          </button>
          <button
            type="button"
            role="menuitem"
            disabled={!contextMenu.inspection}
            onClick={() => {
              if (!contextMenu.inspection) return;
              handleHideBody(contextMenu.inspection.bodyKey);
            }}
            className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left transition-colors hover:bg-background-hover disabled:pointer-events-none disabled:opacity-40"
          >
            <CadPartIcon className="h-3.5 w-3.5 shrink-0 text-text-secondary" />
            <span className="truncate">{intl.formatMessage(messages.contextHideBody)}</span>
          </button>
          <div className="my-1 border-t border-border-primary/80" />
          <button
            type="button"
            role="menuitem"
            disabled={hiddenCount === 0}
            onClick={handleRestoreAllHidden}
            className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left transition-colors hover:bg-background-hover disabled:pointer-events-none disabled:opacity-40"
          >
            <RotateCcw className="h-3.5 w-3.5 shrink-0 text-text-secondary" />
            <span className="min-w-0 flex-1 truncate">
              {intl.formatMessage(messages.contextRestoreAll)}
            </span>
            {hiddenCount > 0 && (
              <span className="rounded bg-background-tertiary px-1.5 py-0.25 font-mono text-xs text-text-secondary tabular-nums">
                {hiddenCount}
              </span>
            )}
          </button>
        </div>
      )}

      {/* Geometry Properties Floating Inspector Card */}
      {inspectedEntity && !statusText && (
        <div
          data-testid="cad-properties-panel"
          onPointerDown={(e) => e.stopPropagation()}
          className="viewport-panel viewport-border viewport-text no-drag pointer-events-auto absolute bottom-2.5 left-2.5 z-30 w-[272px] max-w-[calc(100%-20px)] overflow-hidden rounded-2xl border text-xs shadow-xl backdrop-blur-xl"
        >
          <div className="viewport-border flex items-center justify-between gap-2 border-b px-3 py-2">
            <div className="flex min-w-0 items-center gap-1.5 font-medium">
              <CadPartIcon className="h-3.5 w-3.5 shrink-0 opacity-80" />
              <span className="truncate">{intl.formatMessage(messages.propertiesTitle)}</span>
            </div>
            <button
              type="button"
              aria-label={intl.formatMessage(messages.close)}
              onClick={() => setInspectedEntity(null)}
              className="viewport-button rounded-md p-0.5 opacity-70 hover:opacity-100"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
          <div className="max-h-[min(46vh,320px)] space-y-2.5 overflow-y-auto px-3 py-2.5">
            {/* Body Properties */}
            <div className="space-y-1">
              <div className="viewport-muted text-xs font-semibold uppercase tracking-wider">
                {intl.formatMessage(messages.propBodySection)}
              </div>
              <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-xs">
                <dt className="viewport-muted">{intl.formatMessage(messages.propName)}</dt>
                <HintTooltip content={inspectedEntity.bodyLabel} side="top">
                  <dd className="truncate text-right font-medium">
                    {inspectedEntity.bodyLabel}
                  </dd>
                </HintTooltip>
                {inspectedEntity.modelingKind && (
                  <>
                    <dt className="viewport-muted">{intl.formatMessage(messages.propModeling)}</dt>
                    <dd className="truncate text-right">
                      {formatModelingKind(inspectedEntity.modelingKind)}
                    </dd>
                  </>
                )}
                {inspectedEntity.material && (
                  <>
                    <dt className="viewport-muted">{intl.formatMessage(messages.propMaterial)}</dt>
                    <dd className="truncate text-right">{inspectedEntity.material}</dd>
                  </>
                )}
                {inspectedEntity.phase && (
                  <>
                    <dt className="viewport-muted">{intl.formatMessage(messages.propPhase)}</dt>
                    <dd className="text-right">
                      {intl.formatMessage(
                        inspectedEntity.phase === 'fluid'
                          ? messages.propPhaseFluid
                          : messages.propPhaseSolid
                      )}
                    </dd>
                  </>
                )}
                <dt className="viewport-muted">{intl.formatMessage(messages.propDimensions)}</dt>
                <dd className="text-right font-mono tabular-nums">
                  {inspectedEntity.bodyDimensionsMm.map((v) => formatCadLength(v)).join(' × ')}
                </dd>
                {inspectedEntity.bodyVolumeMm3 != null && (
                  <>
                    <dt className="viewport-muted">{intl.formatMessage(messages.propVolume)}</dt>
                    <dd className="text-right font-mono tabular-nums">
                      {formatCadVolume(inspectedEntity.bodyVolumeMm3)}
                    </dd>
                  </>
                )}
                <dt className="viewport-muted">{intl.formatMessage(messages.propSurfaceArea)}</dt>
                <dd className="text-right font-mono tabular-nums">
                  {formatCadArea(inspectedEntity.bodySurfaceAreaMm2)}
                </dd>
                <dt className="viewport-muted">{intl.formatMessage(messages.propTopology)}</dt>
                <dd className="text-right font-mono tabular-nums">
                  {intl.formatNumber(inspectedEntity.bodyFaceCount)} /{' '}
                  {intl.formatNumber(inspectedEntity.bodyTriangleCount)}
                </dd>
              </dl>
            </div>

            {/* Selected Face Properties */}
            <div className="viewport-border space-y-1 border-t pt-2">
              <div className="viewport-muted text-xs font-semibold uppercase tracking-wider">
                {intl.formatMessage(messages.propFaceSection)}
              </div>
              <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-xs">
                <dt className="viewport-muted">{intl.formatMessage(messages.propFaceId)}</dt>
                <HintTooltip content={inspectedEntity.faceId} side="top">
                  <dd className="truncate text-right font-medium">
                    {inspectedEntity.faceLabel}
                  </dd>
                </HintTooltip>
                <dt className="viewport-muted">{intl.formatMessage(messages.propFaceArea)}</dt>
                <dd className="text-right font-mono tabular-nums">
                  {formatCadArea(inspectedEntity.faceAreaMm2)}
                </dd>
                <dt className="viewport-muted">{intl.formatMessage(messages.propFaceNormal)}</dt>
                <dd className="text-right font-mono tabular-nums">
                  (
                  {inspectedEntity.faceNormal
                    .map((n) => (Math.abs(n) < 0.005 ? '0' : n.toFixed(2)))
                    .join(', ')}
                  )
                </dd>
                <dt className="viewport-muted">
                  {intl.formatMessage(messages.propFaceTriangles)}
                </dt>
                <dd className="text-right font-mono tabular-nums">
                  {intl.formatNumber(inspectedEntity.faceTriangleCount)}
                </dd>
              </dl>
            </div>
          </div>
          {onCiteEntity && (
            <div className="viewport-border flex items-center justify-end border-t px-3 py-1.5">
              <button
                type="button"
                onClick={() => handleCite(inspectedEntity, false)}
                className="viewport-soft viewport-border viewport-button inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1 text-xs font-medium transition-colors"
              >
                <CiteQuoteIcon className="h-3 w-3 opacity-80" />
                <span>{intl.formatMessage(messages.contextCite)}</span>
              </button>
            </div>
          )}
        </div>
      )}

      {statusText ? (
        <div className="viewport-muted pointer-events-none absolute inset-0 grid place-items-center px-6 text-center text-sm">
          <span
            role="status"
            className={hasRunningEllipsis(statusText) ? 'pc-text-shimmer max-w-full' : undefined}
          >
            {statusText}
          </span>
        </div>
      ) : (
        <div
          data-testid="viewport-topright-actions"
          className="no-drag pointer-events-none absolute right-2.5 top-2.5 z-20 flex items-start gap-1.5"
        >
          <ViewportCapturePopover
            onCapture={(prefs) => void saveCadScreenshot(prefs)}
            canvasSize={
              canvas.current
                ? {
                    width: canvas.current.clientWidth || canvas.current.width,
                    height: canvas.current.clientHeight || canvas.current.height,
                  }
                : null
            }
            ariaLabel={intl.formatMessage(messages.screenshot)}
          />
          <div
            ref={controlsContainerRef}
            className="pointer-events-auto relative"
            onMouseEnter={() => setControlsOpen(true)}
            onMouseLeave={() => {
              const active = document.activeElement as HTMLElement;
              if (controlsContainerRef.current?.contains(active) && active.matches(':focus-visible'))
                return;
              if (controlsContainerRef.current?.contains(active)) active.blur();
              setControlsOpen(false);
            }}
            onFocus={() => setControlsOpen(true)}
            onBlur={(event) => {
              if (
                !event.currentTarget.contains(event.relatedTarget) &&
                !event.currentTarget.matches(':hover')
              ) {
                setControlsOpen(false);
              }
            }}
            onKeyDown={(event) => {
              if (event.key === 'Escape') {
                (document.activeElement as HTMLElement)?.blur();
                setControlsOpen(false);
              }
            }}
          >
            <HintTooltip
              content={intl.formatMessage(messages.viewSettings)}
              open={controlsOpen ? false : undefined}
              side="left"
            >
              <Button
                type="button"
                variant="outline"
                size="sm"
                shape="round"
                className="viewport-panel viewport-button viewport-border pointer-events-auto backdrop-blur-lg"
                data-tooltip={intl.formatMessage(messages.viewSettings)}
                aria-label={intl.formatMessage(messages.viewSettings)}
                aria-expanded={controlsOpen}
                onClick={() => setControlsOpen((prev) => !prev)}
              >
                <SlidersHorizontal />
              </Button>
            </HintTooltip>

            {controlsOpen && (
              <div className="pointer-events-auto absolute right-0 top-full z-30 pt-1.5">
                <div
                  role="group"
                  aria-label={intl.formatMessage(messages.viewSettings)}
                  className="viewport-panel viewport-border viewport-text max-h-[calc(100dvh-210px)] w-[264px] space-y-2.5 overflow-auto rounded-2xl border p-3 text-xs shadow-xl backdrop-blur-xl"
                >
                  {/* Category 1: Camera & Projection */}
                  <section className="space-y-1.5">
                    <div className="viewport-muted flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wider">
                      <Compass className="h-3 w-3 opacity-75" aria-hidden="true" />
                      <span>{intl.formatMessage(messages.sectionCamera)}</span>
                    </div>
                    <button
                      type="button"
                      onClick={() => scene.current?.fit()}
                      className="viewport-button viewport-text no-drag flex min-h-7 w-full items-center gap-2 rounded-lg px-1.5 text-left text-xs font-medium transition-colors"
                    >
                      <RotateCcw className="h-3.5 w-3.5 opacity-80" aria-hidden="true" />
                      <span>{fitLabel}</span>
                    </button>
                    <div className="viewport-soft viewport-border grid grid-cols-4 gap-1 rounded-lg border p-0.5">
                      {(
                        [
                          ['iso', intl.formatMessage(messages.isoView)],
                          ['x', intl.formatMessage(messages.axisView, { axis: 'X' })],
                          ['y', intl.formatMessage(messages.axisView, { axis: 'Y' })],
                          ['z', intl.formatMessage(messages.axisView, { axis: 'Z' })],
                        ] as const
                      ).map(([axis, label]) => (
                        <button
                          key={axis}
                          type="button"
                          onClick={() => scene.current?.setAxisView(axis)}
                          className="viewport-button no-drag rounded-md py-1 text-xs font-medium transition-colors"
                        >
                          {label}
                        </button>
                      ))}
                    </div>
                    <button
                      type="button"
                      role="switch"
                      aria-checked={cadSettings.perspective}
                      onClick={() =>
                        setCadSettings((prev) => ({ ...prev, perspective: !prev.perspective }))
                      }
                      className="viewport-button viewport-text no-drag flex min-h-7 w-full items-center justify-between rounded-lg px-1.5 text-left transition-colors"
                    >
                      <span className="flex items-center gap-1.5">
                        <View className="h-3.5 w-3.5 opacity-80" aria-hidden="true" />
                        <span>{intl.formatMessage(messages.perspective)}</span>
                      </span>
                      <span
                        className={`flex h-4 w-7 items-center rounded-full p-0.5 transition-colors ${
                          cadSettings.perspective
                            ? 'bg-[var(--viewport-accent,#2563eb)]'
                            : 'bg-[var(--viewport-bar-stroke,rgba(128,128,128,0.35))]'
                        }`}
                      >
                        <span
                          className={`h-3 w-3 rounded-full shadow-sm transition-transform ${
                            cadSettings.perspective
                              ? 'translate-x-3 bg-[var(--viewport-accent-fg,#ffffff)]'
                              : 'translate-x-0 bg-white'
                          }`}
                        />
                      </span>
                    </button>
                  </section>

                  {/* Category 2: Display & Layers (Geometry, Solid/Fluid Particles, Grid & Mesh) */}
                  {layerControls && (
                    <section
                      data-testid="cad-layer-controls"
                      className="viewport-border space-y-1 border-t pt-2"
                    >
                      <div className="viewport-muted flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wider">
                        <Layers className="h-3 w-3 opacity-75" aria-hidden="true" />
                        <span>{intl.formatMessage(messages.sectionDisplay)}</span>
                      </div>

                      {/* 1. Geometry solid */}
                      <button
                        type="button"
                        role="switch"
                        data-testid="cad-layer-toggle-body"
                        aria-checked={layerControls.showBody}
                        onClick={layerControls.onToggleBody}
                        className="viewport-button viewport-text no-drag flex min-h-7 w-full items-center justify-between gap-2 rounded-lg px-1.5 text-left transition-colors"
                      >
                        <span className="flex min-w-0 items-center gap-1.5">
                          <CadPartIcon className="h-3.5 w-3.5 shrink-0 opacity-85" />
                          <span className="truncate">{intl.formatMessage(messages.showBodyLabel)}</span>
                        </span>
                        <span
                          className={`flex h-4 w-7 shrink-0 items-center rounded-full p-0.5 transition-colors ${
                            layerControls.showBody
                              ? 'bg-[var(--viewport-accent,#2563eb)]'
                              : 'bg-[var(--viewport-bar-stroke,rgba(128,128,128,0.35))]'
                          }`}
                        >
                          <span
                            className={`h-3 w-3 rounded-full shadow-sm transition-transform ${
                              layerControls.showBody
                                ? 'translate-x-3 bg-[var(--viewport-accent-fg,#ffffff)]'
                                : 'translate-x-0 bg-white'
                            }`}
                          />
                        </span>
                      </button>

                      {/* 2. Solid particles */}
                      <button
                        type="button"
                        role="switch"
                        data-testid="cad-layer-toggle-solid-particles"
                        aria-checked={layerControls.solidCount > 0 && layerControls.showSolidParticles}
                        disabled={layerControls.solidCount === 0}
                        onClick={layerControls.onToggleSolidParticles}
                        className="viewport-button viewport-text no-drag flex min-h-7 w-full items-center justify-between gap-2 rounded-lg px-1.5 text-left transition-colors disabled:pointer-events-none disabled:opacity-45"
                      >
                        <span className="flex min-w-0 items-center gap-1.5">
                          <ModelTreeIcon kind="solid_particles" className="h-3.5 w-3.5 shrink-0" />
                          <span className="truncate">
                            {intl.formatMessage(messages.solidParticlesLabel)}
                          </span>
                        </span>
                        <span className="flex shrink-0 items-center gap-1.5">
                          <span className="viewport-muted font-mono text-xs tabular-nums">
                            {layerControls.solidCount > 0
                              ? intl.formatNumber(layerControls.solidCount)
                              : intl.formatMessage(messages.layerUnavailable)}
                          </span>
                          <span
                            className={`flex h-4 w-7 items-center rounded-full p-0.5 transition-colors ${
                              layerControls.solidCount > 0 && layerControls.showSolidParticles
                                ? 'bg-amber-500'
                                : 'bg-[var(--viewport-bar-stroke,rgba(128,128,128,0.35))]'
                            }`}
                          >
                            <span
                              className={`h-3 w-3 rounded-full shadow-sm transition-transform ${
                                layerControls.solidCount > 0 && layerControls.showSolidParticles
                                  ? 'translate-x-3 bg-white'
                                  : 'translate-x-0 bg-white'
                              }`}
                            />
                          </span>
                        </span>
                      </button>

                      {/* 3. Fluid particles */}
                      <button
                        type="button"
                        role="switch"
                        data-testid="cad-layer-toggle-fluid-particles"
                        aria-checked={layerControls.fluidCount > 0 && layerControls.showFluidParticles}
                        disabled={layerControls.fluidCount === 0}
                        onClick={layerControls.onToggleFluidParticles}
                        className="viewport-button viewport-text no-drag flex min-h-7 w-full items-center justify-between gap-2 rounded-lg px-1.5 text-left transition-colors disabled:pointer-events-none disabled:opacity-45"
                      >
                        <span className="flex min-w-0 items-center gap-1.5">
                          <ModelTreeIcon kind="fluid_particles" className="h-3.5 w-3.5 shrink-0" />
                          <span className="truncate">
                            {intl.formatMessage(messages.fluidParticlesLabel)}
                          </span>
                        </span>
                        <span className="flex shrink-0 items-center gap-1.5">
                          <span className="viewport-muted font-mono text-xs tabular-nums">
                            {layerControls.fluidCount > 0
                              ? intl.formatNumber(layerControls.fluidCount)
                              : intl.formatMessage(messages.layerUnavailable)}
                          </span>
                          <span
                            className={`flex h-4 w-7 items-center rounded-full p-0.5 transition-colors ${
                              layerControls.fluidCount > 0 && layerControls.showFluidParticles
                                ? 'bg-sky-500'
                                : 'bg-[var(--viewport-bar-stroke,rgba(128,128,128,0.35))]'
                            }`}
                          >
                            <span
                              className={`h-3 w-3 rounded-full shadow-sm transition-transform ${
                                layerControls.fluidCount > 0 && layerControls.showFluidParticles
                                  ? 'translate-x-3 bg-white'
                                  : 'translate-x-0 bg-white'
                              }`}
                            />
                          </span>
                        </span>
                      </button>

                      {/* 4. Computational Domain Bounding Wireframe */}
                      <button
                        type="button"
                        role="switch"
                        data-testid="cad-layer-toggle-domain"
                        aria-checked={layerControls.hasDiscretization && layerControls.showDomain}
                        disabled={!layerControls.hasDiscretization}
                        onClick={layerControls.onToggleDomain}
                        className="viewport-button viewport-text no-drag flex min-h-7 w-full items-center justify-between gap-2 rounded-lg px-1.5 text-left transition-colors disabled:pointer-events-none disabled:opacity-45"
                      >
                        <span className="flex min-w-0 items-center gap-1.5">
                          <ModelTreeIcon kind="domain" className="h-3.5 w-3.5 shrink-0" />
                          <span className="truncate">
                            {intl.formatMessage(messages.showDomainLabel)}
                          </span>
                        </span>
                        <span className="flex shrink-0 items-center gap-1.5">
                          {!layerControls.hasDiscretization && (
                            <span className="viewport-muted text-xs">
                              {intl.formatMessage(messages.layerUnavailable)}
                            </span>
                          )}
                          <span
                            className={`flex h-4 w-7 items-center rounded-full p-0.5 transition-colors ${
                              layerControls.hasDiscretization && layerControls.showDomain
                                ? 'bg-[var(--viewport-accent,#2563eb)]'
                                : 'bg-[var(--viewport-bar-stroke,rgba(128,128,128,0.35))]'
                            }`}
                          >
                            <span
                              className={`h-3 w-3 rounded-full shadow-sm transition-transform ${
                                layerControls.hasDiscretization && layerControls.showDomain
                                  ? 'translate-x-3 bg-[var(--viewport-accent-fg,#ffffff)]'
                                  : 'translate-x-0 bg-white'
                              }`}
                            />
                          </span>
                        </span>
                      </button>

                      {/* 5. Background Cartesian Grid */}
                      <button
                        type="button"
                        role="switch"
                        data-testid="cad-layer-toggle-grid"
                        aria-checked={layerControls.hasDiscretization && layerControls.showGrid}
                        disabled={!discretization || !hasGridTopology(discretization)}
                        onClick={layerControls.onToggleGrid}
                        className="viewport-button viewport-text no-drag flex min-h-7 w-full items-center justify-between gap-2 rounded-lg px-1.5 text-left transition-colors disabled:pointer-events-none disabled:opacity-45"
                      >
                        <span className="flex min-w-0 items-center gap-1.5">
                          <ModelTreeIcon kind="grid" className="h-3.5 w-3.5 shrink-0" />
                          <span className="truncate">
                            {intl.formatMessage(
                              (layerControls.gridKind ?? discretization?.grid_kind) === 'octree'
                                ? messages.octreeGrid
                                : messages.showGridLabel
                            )}
                          </span>
                        </span>
                        <span className="flex shrink-0 items-center gap-1.5">
                          {!layerControls.hasDiscretization && (
                            <span className="viewport-muted text-xs">
                              {intl.formatMessage(messages.layerUnavailable)}
                            </span>
                          )}
                          <span
                            className={`flex h-4 w-7 items-center rounded-full p-0.5 transition-colors ${
                              layerControls.hasDiscretization && layerControls.showGrid
                                ? 'bg-[var(--viewport-accent,#2563eb)]'
                                : 'bg-[var(--viewport-bar-stroke,rgba(128,128,128,0.35))]'
                            }`}
                          >
                            <span
                              className={`h-3 w-3 rounded-full shadow-sm transition-transform ${
                                layerControls.hasDiscretization && layerControls.showGrid
                                  ? 'translate-x-3 bg-[var(--viewport-accent-fg,#ffffff)]'
                                  : 'translate-x-0 bg-white'
                              }`}
                            />
                          </span>
                        </span>
                      </button>

                      {/* 5. Surface Mesh Wireframe */}
                      <button
                        type="button"
                        role="switch"
                        data-testid="cad-layer-toggle-wireframe"
                        aria-checked={layerControls.wireframe}
                        onClick={layerControls.onToggleWireframe}
                        className="viewport-button viewport-text no-drag flex min-h-7 w-full items-center justify-between gap-2 rounded-lg px-1.5 text-left transition-colors"
                      >
                        <span className="flex min-w-0 items-center gap-1.5">
                          <ModelTreeIcon kind="mesh" className="h-3.5 w-3.5 shrink-0" />
                          <span className="truncate">{intl.formatMessage(messages.wireframeLabel)}</span>
                        </span>
                        <span
                          className={`flex h-4 w-7 shrink-0 items-center rounded-full p-0.5 transition-colors ${
                            layerControls.wireframe
                              ? 'bg-[var(--viewport-accent,#2563eb)]'
                              : 'bg-[var(--viewport-bar-stroke,rgba(128,128,128,0.35))]'
                          }`}
                        >
                          <span
                            className={`h-3 w-3 rounded-full shadow-sm transition-transform ${
                              layerControls.wireframe
                                ? 'translate-x-3 bg-[var(--viewport-accent-fg,#ffffff)]'
                                : 'translate-x-0 bg-white'
                            }`}
                          />
                        </span>
                      </button>

                      {hiddenCount > 0 && (
                        <button
                          type="button"
                          onClick={handleRestoreAllHidden}
                          className="viewport-soft viewport-border viewport-button no-drag flex w-full items-center justify-center gap-1.5 rounded-lg border px-2 py-1 text-xs font-medium transition-colors"
                        >
                          <RotateCcw className="h-3 w-3 opacity-80" aria-hidden="true" />
                          <span>
                            {intl.formatMessage(messages.restoreHiddenCompact, {
                              count: hiddenCount,
                            })}
                          </span>
                        </button>
                      )}

                      {(layerControls.solidCount > 0 || layerControls.fluidCount > 0) && (
                        <div className="grid grid-cols-2 gap-1 pt-0.5">
                          <button
                            type="button"
                            onClick={layerControls.onShowAllLayers}
                            className="viewport-soft viewport-border viewport-button no-drag rounded-md border px-1.5 py-1 text-xs transition-colors"
                          >
                            {intl.formatMessage(messages.showAllLayers)}
                          </button>
                          <button
                            type="button"
                            onClick={layerControls.onParticlesOnly}
                            className="viewport-soft viewport-border viewport-button no-drag rounded-md border px-1.5 py-1 text-xs transition-colors"
                          >
                            {intl.formatMessage(messages.particlesOnly)}
                          </button>
                        </div>
                      )}
                    </section>
                  )}

                  {/* Category 2b: Geometry Translucency & Section View */}
                  <section className="viewport-border space-y-1.5 border-t pt-2">
                    <div className="viewport-muted flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wider">
                      <Scissors className="h-3 w-3 opacity-75" aria-hidden="true" />
                      <span>{intl.formatMessage(messages.sectionClipHeading)}</span>
                    </div>

                    {/* Geometry Translucency */}
                    <button
                      type="button"
                      role="switch"
                      data-testid="cad-translucent-toggle"
                      aria-checked={cadSettings.bodyOpacity < 0.999}
                      onClick={() =>
                        setCadSettings((prev) => ({
                          ...prev,
                          bodyOpacity: prev.bodyOpacity < 0.999 ? 1 : 0.45,
                        }))
                      }
                      className="viewport-button viewport-text no-drag flex min-h-7 w-full items-center justify-between gap-2 rounded-lg px-1.5 text-left transition-colors"
                    >
                      <span className="flex min-w-0 items-center gap-1.5">
                        <Blend className="h-3.5 w-3.5 shrink-0 opacity-80" aria-hidden="true" />
                        <span className="truncate">
                          {intl.formatMessage(messages.bodyTranslucent)}
                        </span>
                      </span>
                      <span
                        className={`flex h-4 w-7 shrink-0 items-center rounded-full p-0.5 transition-colors ${
                          cadSettings.bodyOpacity < 0.999
                            ? 'bg-[var(--viewport-accent,#2563eb)]'
                            : 'bg-[var(--viewport-bar-stroke,rgba(128,128,128,0.35))]'
                        }`}
                      >
                        <span
                          className={`h-3 w-3 rounded-full shadow-sm transition-transform ${
                            cadSettings.bodyOpacity < 0.999
                              ? 'translate-x-3 bg-[var(--viewport-accent-fg,#ffffff)]'
                              : 'translate-x-0 bg-white'
                          }`}
                        />
                      </span>
                    </button>
                    {cadSettings.bodyOpacity < 0.999 && (
                      <label className="block space-y-1 px-1.5 pb-1">
                        <span className="viewport-muted flex items-center justify-between text-xs">
                          <span>{intl.formatMessage(messages.bodyOpacity)}</span>
                          <span className="font-mono font-medium tabular-nums">
                            {Math.round(cadSettings.bodyOpacity * 100)}%
                          </span>
                        </span>
                        <input
                          type="range"
                          min={0.1}
                          max={0.95}
                          step={0.05}
                          value={cadSettings.bodyOpacity}
                          data-testid="cad-opacity-slider"
                          aria-label={intl.formatMessage(messages.bodyOpacity)}
                          onChange={(e) =>
                            setCadSettings((prev) => ({
                              ...prev,
                              bodyOpacity: Number(e.target.value),
                            }))
                          }
                          className="no-drag h-1.5 w-full cursor-pointer accent-[var(--viewport-accent,#2563eb)]"
                        />
                      </label>
                    )}

                    {/* Section Clipping Plane */}
                    <button
                      type="button"
                      role="switch"
                      data-testid="cad-section-toggle"
                      aria-checked={cadSettings.sectionEnabled}
                      onClick={() => {
                        onManualSectionChange?.();
                        setCadSettings((prev) => ({
                          ...prev,
                          sectionEnabled: !prev.sectionEnabled,
                        }));
                      }}
                      className="viewport-button viewport-text no-drag flex min-h-7 w-full items-center justify-between gap-2 rounded-lg px-1.5 text-left transition-colors"
                    >
                      <span className="flex min-w-0 items-center gap-1.5">
                        <Scissors className="h-3.5 w-3.5 shrink-0 opacity-80" aria-hidden="true" />
                        <span className="truncate">
                          {intl.formatMessage(messages.sectionClipToggle)}
                        </span>
                      </span>
                      <span
                        className={`flex h-4 w-7 shrink-0 items-center rounded-full p-0.5 transition-colors ${
                          cadSettings.sectionEnabled
                            ? 'bg-[var(--viewport-accent,#2563eb)]'
                            : 'bg-[var(--viewport-bar-stroke,rgba(128,128,128,0.35))]'
                        }`}
                      >
                        <span
                          className={`h-3 w-3 rounded-full shadow-sm transition-transform ${
                            cadSettings.sectionEnabled
                              ? 'translate-x-3 bg-[var(--viewport-accent-fg,#ffffff)]'
                              : 'translate-x-0 bg-white'
                          }`}
                        />
                      </span>
                    </button>
                    {cadSettings.sectionEnabled && (
                      <div className="space-y-1.5 px-1.5 pt-0.5">
                        <div className="flex items-center gap-1">
                          <div
                            className="viewport-soft viewport-border grid flex-1 grid-cols-3 gap-0.5 rounded-lg border p-0.5"
                            role="group"
                            aria-label={intl.formatMessage(messages.sectionClipAxis)}
                          >
                            {(['x', 'y', 'z'] as SectionAxis[]).map((axis) => {
                              const active = cadSettings.sectionAxis === axis;
                              return (
                                <button
                                  key={axis}
                                  type="button"
                                  aria-pressed={active}
                                  onClick={() =>
                                    setCadSettings((prev) => ({ ...prev, sectionAxis: axis }))
                                  }
                                  className={`no-drag flex h-6 items-center justify-center rounded-md text-xs font-medium transition-colors ${
                                    active
                                      ? 'bg-[var(--viewport-accent,#2563eb)] text-[var(--viewport-accent-fg,#ffffff)] shadow-sm'
                                      : 'viewport-button opacity-80'
                                  }`}
                                >
                                  {axis.toUpperCase()}
                                </button>
                              );
                            })}
                          </div>
                          <HintTooltip content={intl.formatMessage(messages.sectionClipFlip)} side="top">
                            <button
                              type="button"
                              aria-pressed={cadSettings.sectionInverted}
                              aria-label={intl.formatMessage(messages.sectionClipFlip)}
                              onClick={() =>
                                setCadSettings((prev) => ({
                                  ...prev,
                                  sectionInverted: !prev.sectionInverted,
                                }))
                              }
                              className={`no-drag flex h-7 w-7 shrink-0 items-center justify-center rounded-lg border transition-colors ${
                                cadSettings.sectionInverted
                                  ? 'border-[var(--viewport-accent,#2563eb)] bg-[var(--viewport-accent,#2563eb)] text-[var(--viewport-accent-fg,#ffffff)]'
                                  : 'viewport-soft viewport-border viewport-button opacity-85'
                              }`}
                            >
                              <ArrowLeftRight className="h-3.5 w-3.5" />
                            </button>
                          </HintTooltip>
                        </div>
                        <label className="block space-y-1">
                          <span className="viewport-muted flex items-center justify-between text-xs">
                            <span>{intl.formatMessage(messages.sectionClipPosition)}</span>
                            <span className="font-mono font-medium tabular-nums">
                              {(() => {
                                if (!sectionBounds) {
                                  return `${Math.round(cadSettings.sectionPosition * 100)}%`;
                                }
                                const idx =
                                  cadSettings.sectionAxis === 'x'
                                    ? 0
                                    : cadSettings.sectionAxis === 'y'
                                      ? 1
                                      : 2;
                                const coord =
                                  sectionBounds.min[idx] +
                                  (sectionBounds.max[idx] - sectionBounds.min[idx]) *
                                    cadSettings.sectionPosition;
                                return formatCadLength(coord);
                              })()}
                            </span>
                          </span>
                          <input
                            type="range"
                            min={0}
                            max={1}
                            step={0.01}
                            value={cadSettings.sectionPosition}
                            data-testid="cad-section-slider"
                            aria-label={intl.formatMessage(messages.sectionClipPosition)}
                            onChange={(e) =>
                              setCadSettings((prev) => ({
                                ...prev,
                                sectionPosition: Number(e.target.value),
                              }))
                            }
                            className="no-drag h-1.5 w-full cursor-pointer accent-[var(--viewport-accent,#2563eb)]"
                          />
                        </label>
                      </div>
                    )}
                  </section>

                  {/* Category 3: Color Scheme */}
                  <section className="viewport-border space-y-2 border-t pt-2">
                    <div className="viewport-muted flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wider">
                      <Palette className="h-3 w-3 opacity-75" aria-hidden="true" />
                      <span>{intl.formatMessage(messages.sectionGeometry)}</span>
                    </div>
                    <div
                      className="grid grid-cols-2 gap-1"
                      role="group"
                      aria-label={intl.formatMessage(messages.sectionGeometry)}
                    >
                      {CAD_GEOMETRY_STYLES.map((preset) => {
                        const active = cadSettings.geometryStyle === preset.id;
                        return (
                          <button
                            key={preset.id}
                            type="button"
                            aria-pressed={active}
                            onClick={() =>
                              setCadSettings((prev) => ({ ...prev, geometryStyle: preset.id }))
                            }
                            className={`no-drag flex items-center gap-1.5 rounded-lg border px-2 py-1.5 text-left text-xs transition-colors ${
                              active
                                ? 'border-[var(--viewport-accent,#2563eb)] bg-[var(--viewport-soft)] font-medium viewport-text ring-1 ring-[var(--viewport-accent,#2563eb)]'
                                : 'viewport-soft viewport-border viewport-button opacity-85'
                            }`}
                          >
                            <span className="flex shrink-0 items-center -space-x-1" aria-hidden="true">
                              {preset.swatches.map((hex, index) => (
                                <span
                                  key={`${preset.id}-${index}`}
                                  className="h-2.5 w-2.5 rounded-full border border-black/20 dark:border-white/25"
                                  style={{ backgroundColor: hex }}
                                />
                              ))}
                            </span>
                            <span className="truncate">
                              {intl.formatMessage(styleLabelMap[preset.id])}
                            </span>
                          </button>
                        );
                      })}
                    </div>

                    <button
                      type="button"
                      role="switch"
                      aria-checked={cadSettings.showEdges}
                      onClick={() =>
                        setCadSettings((prev) => ({ ...prev, showEdges: !prev.showEdges }))
                      }
                      className="viewport-button viewport-text no-drag flex min-h-7 w-full items-center justify-between rounded-lg px-1.5 text-left transition-colors"
                    >
                      <span>{intl.formatMessage(messages.showEdges)}</span>
                      <span
                        className={`flex h-4 w-7 items-center rounded-full p-0.5 transition-colors ${
                          cadSettings.showEdges
                            ? 'bg-[var(--viewport-accent,#2563eb)]'
                            : 'bg-[var(--viewport-bar-stroke,rgba(128,128,128,0.35))]'
                        }`}
                      >
                        <span
                          className={`h-3 w-3 rounded-full shadow-sm transition-transform ${
                            cadSettings.showEdges
                              ? 'translate-x-3 bg-[var(--viewport-accent-fg,#ffffff)]'
                              : 'translate-x-0 bg-white'
                          }`}
                        />
                      </span>
                    </button>

                    {discretization && (
                      <div className="space-y-1 px-1">
                        <div className="viewport-muted flex items-center justify-between text-xs">
                          <span>{intl.formatMessage(messages.particleSize)}</span>
                          <span className="font-mono tabular-nums">
                            {cadSettings.particleSizeScale.toFixed(1)}×
                          </span>
                        </div>
                        <input
                          type="range"
                          min={0.4}
                          max={2.5}
                          step={0.1}
                          value={cadSettings.particleSizeScale}
                          aria-label={intl.formatMessage(messages.particleSize)}
                          onChange={(e) =>
                            setCadSettings((prev) => ({
                              ...prev,
                              particleSizeScale: Number(e.target.value),
                            }))
                          }
                          className="square-range block h-4 w-full"
                        />
                      </div>
                    )}
                  </section>

                  {/* Category 4: Background Style & Palette */}
                  <section className="viewport-border space-y-2 border-t pt-2">
                    <div className="flex items-center justify-between gap-1.5">
                      <div className="viewport-muted flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wider">
                        <Grid3x3 className="h-3 w-3 opacity-75" aria-hidden="true" />
                        <span>{intl.formatMessage(messages.sectionBackground)}</span>
                      </div>
                      <button
                        type="button"
                        aria-pressed={followingTheme}
                        onClick={() => {
                          explicitBackgroundRef.current = false;
                          explicitBackgroundStyleRef.current = false;
                          setFollowingTheme(true);
                          setCadSettings((prev) => ({ ...prev, ...themeDefaultDisplay() }));
                        }}
                        className={`no-drag rounded-full border px-1.5 py-0.5 text-xs font-medium transition-colors ${
                          followingTheme
                            ? 'border-[var(--viewport-accent,#2563eb)] bg-[var(--viewport-accent,#2563eb)] text-[var(--viewport-accent-fg,#ffffff)]'
                            : 'viewport-soft viewport-border viewport-button opacity-85'
                        }`}
                      >
                        {intl.formatMessage(messages.followTheme)}
                      </button>
                    </div>
                    <div
                      className="grid grid-cols-2 gap-1"
                      role="group"
                      aria-label={intl.formatMessage(messages.sectionBackground)}
                    >
                      {CAD_BACKGROUND_STYLES.map((bgId) => {
                        const active = cadSettings.backgroundStyle === bgId;
                        return (
                          <button
                            key={bgId}
                            type="button"
                            aria-pressed={active}
                            onClick={() => {
                              explicitBackgroundStyleRef.current = true;
                              setFollowingTheme(false);
                              setCadSettings((prev) => ({ ...prev, backgroundStyle: bgId }));
                            }}
                            className={`no-drag rounded-md border px-1.5 py-1 text-xs font-medium transition-colors ${
                              active
                                ? 'border-[var(--viewport-accent,#2563eb)] bg-[var(--viewport-accent,#2563eb)] text-[var(--viewport-accent-fg,#ffffff)] shadow-sm'
                                : 'viewport-soft viewport-border viewport-button opacity-85'
                            }`}
                          >
                            {intl.formatMessage(bgLabelMap[bgId])}
                          </button>
                        );
                      })}
                    </div>
                    <div className="flex items-center gap-1.5 pt-0.5">
                      {(
                        [
                          ['#ffffff', messages.white],
                          ['#e4e4e7', messages.gray],
                          ['#181a20', messages.slate],
                          ['#0d0d0f', messages.dark],
                        ] as const
                      ).map(([color, label]) => (
                        <button
                          key={color}
                          type="button"
                          aria-label={intl.formatMessage(label)}
                          aria-pressed={cadSettings.background === color}
                          onClick={() => {
                            explicitBackgroundRef.current = true;
                            setFollowingTheme(false);
                            setCadSettings((prev) => ({ ...prev, background: color }));
                          }}
                          className={`viewport-border no-drag h-5 w-5 rounded-full border transition-transform hover:scale-105 ${
                            cadSettings.background === color
                              ? 'ring-2 ring-[var(--viewport-accent,#2563eb)] ring-offset-1 ring-offset-[var(--viewport-background,#ffffff)]'
                              : ''
                          }`}
                          style={{ background: color }}
                        />
                      ))}
                      <HintTooltip content={intl.formatMessage(messages.customBackground)} side="top">
                        <div
                          className="no-drag relative ml-auto flex h-5 w-5 items-center justify-center rounded-full p-[1.5px] transition-transform hover:scale-105"
                          style={{
                            background:
                              'conic-gradient(from 0deg, #ef4444, #f59e0b, #10b981, #3b82f6, hsl(270 70% 60%), #ef4444)',
                          }}
                        >
                          <input
                            type="color"
                            value={cadSettings.background}
                            aria-label={intl.formatMessage(messages.customBackground)}
                            className="no-drag h-full w-full cursor-pointer overflow-hidden rounded-full border-0 bg-transparent p-0 [&::-webkit-color-swatch-wrapper]:p-0 [&::-webkit-color-swatch]:rounded-full [&::-webkit-color-swatch]:border-0"
                            onChange={(event) => {
                              const value = event.target.value;
                              explicitBackgroundRef.current = true;
                              setFollowingTheme(false);
                              setCadSettings((prev) => ({ ...prev, background: value }));
                            }}
                          />
                          <Palette
                            className="pointer-events-none absolute h-2.5 w-2.5 text-white drop-shadow-[0_1px_2px_rgba(0,0,0,0.85)]"
                            aria-hidden="true"
                          />
                        </div>
                      </HintTooltip>
                    </div>
                  </section>
                </div>
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
