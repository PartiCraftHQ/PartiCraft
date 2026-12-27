import * as THREE from 'three';
import type { CadAssemblyInstance, CadDocument, CadFeature } from '../../geometry/precisionCad';
import {
  BACKGROUND_STYLES,
  SECTION_AXES,
  themeDefaultDisplay,
  type BackgroundStyle,
  type SectionAxis,
} from '../Simulation/viewSettings';

export type CadColorSchemeId = 'by_material' | 'by_geometry' | 'by_modeling' | 'uniform';
export type CadGeometryStyleId = CadColorSchemeId;
export type CadBackgroundStyleId = BackgroundStyle;

export interface CadGeometryPreset {
  id: CadColorSchemeId;
  swatches: readonly [string, string, string];
  bodyHex: number;
  roughness: number;
  metalness: number;
  edgeDarkHex: number;
  edgeLightHex: number;
  selectedHex: number;
}

export const CAD_GEOMETRY_STYLES: ReadonlyArray<CadGeometryPreset> = [
  {
    id: 'by_material',
    swatches: ['#3b9ae1', '#d08c46', '#7e8b9b'],
    bodyHex: 0x8d95a3,
    roughness: 0.62,
    metalness: 0.14,
    edgeDarkHex: 0x000000,
    edgeLightHex: 0x000000,
    selectedHex: 0xf59e0b,
  },
  {
    id: 'by_geometry',
    swatches: ['#5383c3', '#4f9a8f', '#d08c46'],
    bodyHex: 0x8d95a3,
    roughness: 0.6,
    metalness: 0.16,
    edgeDarkHex: 0x000000,
    edgeLightHex: 0x000000,
    selectedHex: 0xf59e0b,
  },
  {
    id: 'by_modeling',
    swatches: ['#5383c3', '#3f9a88', '#cf8c45'],
    bodyHex: 0x8d95a3,
    roughness: 0.62,
    metalness: 0.14,
    edgeDarkHex: 0x000000,
    edgeLightHex: 0x000000,
    selectedHex: 0xf59e0b,
  },
  {
    id: 'uniform',
    swatches: ['#8d95a3', '#8d95a3', '#8d95a3'],
    bodyHex: 0x8d95a3,
    roughness: 0.68,
    metalness: 0.16,
    edgeDarkHex: 0x000000,
    edgeLightHex: 0x000000,
    selectedHex: 0xf59e0b,
  },
];

export const CAD_BACKGROUND_STYLES: readonly CadBackgroundStyleId[] = BACKGROUND_STYLES;

export interface CadViewportSettings {
  geometryStyle: CadColorSchemeId;
  background: string;
  backgroundStyle: CadBackgroundStyleId;
  showEdges: boolean;
  perspective: boolean;
  particleSizeScale: number;
  bodyOpacity: number;
  sectionEnabled: boolean;
  sectionAxis: SectionAxis;
  sectionPosition: number;
  sectionInverted: boolean;
}

export const DEFAULT_CAD_VIEWPORT_SETTINGS: CadViewportSettings = {
  geometryStyle: 'by_material',
  background: '#f6f8fc',
  backgroundStyle: 'studio',
  showEdges: true,
  perspective: true,
  particleSizeScale: 1,
  bodyOpacity: 1,
  sectionEnabled: false,
  sectionAxis: 'x',
  sectionPosition: 0.5,
  sectionInverted: false,
};

const VALID_SCHEMES = new Set<string>(CAD_GEOMETRY_STYLES.map((item) => item.id));

const GEOMETRY_PALETTE = [
  0x5383c3, // steel blue
  0xd08c46, // warm ochre
  0x4f9a8f, // mineral teal
  0x8b7cc4, // muted violet
  0xc26d61, // terracotta
  0x629bb5, // slate cyan
  0x9aa352, // olive brass
  0xb8749c, // dusty rose
  0x6b8e78, // sage green
  0xc49a52, // antique gold
] as const;

const MATERIAL_PALETTE = [
  0xd08c46, // soil / granular ochre
  0x3b9ae1, // fluid / water blue
  0x7e8b9b, // structural steel / rigid
  0x4f9a8f, // polymer / composite
  0xc98856, // copper / bronze
  0x8a877d, // concrete / rock
  0x629bb5, // anodized alloy
  0x9a7ec9, // ceramic / specialty
] as const;

const MODELING_COLORS = {
  primitive: 0x5383c3,
  sketchExtrude: 0x3f9a88,
  boolean: 0xcf8c45,
  modify: 0x8878c4,
  imported: 0xc2725b,
  default: 0x8d95a3,
} as const;

const NEUTRAL_SOLID_HEX = 0x8d95a3;

export function getCadGeometryPreset(id: string): CadGeometryPreset {
  return CAD_GEOMETRY_STYLES.find((item) => item.id === id) ?? CAD_GEOMETRY_STYLES[0];
}

export function normalizeCadColorScheme(value: unknown): CadColorSchemeId {
  if (typeof value === 'string' && VALID_SCHEMES.has(value)) {
    return value as CadColorSchemeId;
  }
  return 'by_material';
}

export function normalizeCadViewportSettings(value: unknown): CadViewportSettings {
  const v = value && typeof value === 'object' ? (value as Partial<CadViewportSettings>) : {};
  const result = { ...DEFAULT_CAD_VIEWPORT_SETTINGS };
  if (v.geometryStyle) {
    result.geometryStyle = normalizeCadColorScheme(v.geometryStyle);
  }
  if (typeof v.background === 'string' && /^#[0-9a-f]{6}$/i.test(v.background)) {
    result.background = v.background;
  }
  if (v.backgroundStyle && CAD_BACKGROUND_STYLES.includes(v.backgroundStyle)) {
    result.backgroundStyle = v.backgroundStyle;
  }
  if (typeof v.showEdges === 'boolean') result.showEdges = v.showEdges;
  if (typeof v.perspective === 'boolean') result.perspective = v.perspective;
  if (typeof v.particleSizeScale === 'number' && Number.isFinite(v.particleSizeScale)) {
    result.particleSizeScale = Math.min(2.5, Math.max(0.4, v.particleSizeScale));
  }
  if (typeof v.bodyOpacity === 'number' && Number.isFinite(v.bodyOpacity)) {
    result.bodyOpacity = Math.min(1, Math.max(0.1, v.bodyOpacity));
  }
  if (typeof v.sectionEnabled === 'boolean') result.sectionEnabled = v.sectionEnabled;
  if (v.sectionAxis && SECTION_AXES.includes(v.sectionAxis)) result.sectionAxis = v.sectionAxis;
  if (typeof v.sectionPosition === 'number' && Number.isFinite(v.sectionPosition)) {
    result.sectionPosition = Math.min(1, Math.max(0, v.sectionPosition));
  }
  if (typeof v.sectionInverted === 'boolean') result.sectionInverted = v.sectionInverted;
  return result;
}

export function readCadViewportSettingsState(raw: string | null): {
  settings: CadViewportSettings;
  explicitBackground: boolean;
  explicitBackgroundStyle: boolean;
} {
  const themeDefaults = themeDefaultDisplay();
  if (!raw) {
    return {
      settings: normalizeCadViewportSettings(themeDefaults),
      explicitBackground: false,
      explicitBackgroundStyle: false,
    };
  }
  try {
    const parsed = JSON.parse(raw) as
      | (Omit<Partial<CadViewportSettings>, 'backgroundStyle'> & {
          backgroundStyle?: string;
          explicitBackground?: boolean;
          explicitBackgroundStyle?: boolean;
        })
      | null;
    if (!parsed || typeof parsed !== 'object') {
      return {
        settings: normalizeCadViewportSettings(themeDefaults),
        explicitBackground: false,
        explicitBackgroundStyle: false,
      };
    }

    // Migrate legacy v1 background styles ('theme' | 'paper' | 'studio' | 'grid').
    const legacyBgStyle = parsed.backgroundStyle;
    if (legacyBgStyle === 'paper') {
      return {
        settings: normalizeCadViewportSettings({
          ...parsed,
          background: '#ffffff',
          backgroundStyle: 'solid',
        }),
        explicitBackground: true,
        explicitBackgroundStyle: true,
      };
    }
    if (legacyBgStyle === 'theme') {
      return {
        settings: normalizeCadViewportSettings({
          ...parsed,
          ...themeDefaults,
        }),
        explicitBackground: false,
        explicitBackgroundStyle: false,
      };
    }

    const hasBg =
      typeof parsed.background === 'string' && /^#[0-9a-f]{6}$/i.test(parsed.background);
    const hasStyle =
      typeof legacyBgStyle === 'string' &&
      CAD_BACKGROUND_STYLES.includes(legacyBgStyle as CadBackgroundStyleId);

    const explicitBackground = Boolean(hasBg && parsed.explicitBackground === true);
    // Old records with 'studio' or 'grid' (and no explicitBackgroundStyle flag) were explicit picks.
    const explicitBackgroundStyle = Boolean(
      hasStyle &&
        (parsed.explicitBackgroundStyle === true ||
          (parsed.explicitBackgroundStyle === undefined &&
            (legacyBgStyle === 'studio' || legacyBgStyle === 'grid')))
    );

    return {
      settings: normalizeCadViewportSettings({
        ...parsed,
        ...(explicitBackground ? {} : { background: themeDefaults.background }),
        ...(explicitBackgroundStyle ? {} : { backgroundStyle: themeDefaults.backgroundStyle }),
      }),
      explicitBackground,
      explicitBackgroundStyle,
    };
  } catch {
    return {
      settings: normalizeCadViewportSettings(themeDefaults),
      explicitBackground: false,
      explicitBackgroundStyle: false,
    };
  }
}

function stableHash(value: string): number {
  let hash = 2166136261;
  for (let i = 0; i < value.length; i++) {
    hash ^= value.charCodeAt(i);
    hash = Math.imul(hash, 16777619);
  }
  return hash >>> 0;
}

function classifyModelingKind(kind: string | undefined): keyof typeof MODELING_COLORS {
  const k = (kind ?? '').toLowerCase();
  if (
    k === 'box' ||
    k === 'cylinder' ||
    k === 'sphere' ||
    k === 'cone' ||
    k === 'wedge' ||
    k === 'prism' ||
    k === 'torus' ||
    k === 'ellipsoid'
  ) {
    return 'primitive';
  }
  if (k === 'sketch' || k === 'extrude' || k === 'revolve' || k === 'loft' || k === 'sweep') {
    return 'sketchExtrude';
  }
  if (k === 'boolean') return 'boolean';
  if (
    k === 'fillet' ||
    k === 'chamfer' ||
    k === 'offset_face' ||
    k === 'shell' ||
    k === 'transform' ||
    k === 'pattern'
  ) {
    return 'modify';
  }
  if (k === 'brep') return 'imported';
  return 'default';
}

function resolveFeatureChain(
  startId: string | undefined,
  featureById: Map<string, CadFeature>
): CadFeature[] {
  const chain: CadFeature[] = [];
  const visited = new Set<string>();
  let currentId = startId;
  while (currentId && !visited.has(currentId)) {
    visited.add(currentId);
    const feat = featureById.get(currentId);
    if (!feat) break;
    chain.push(feat);
    currentId =
      typeof feat.source === 'string'
        ? feat.source
        : typeof feat.left === 'string'
          ? feat.left
          : undefined;
  }
  return chain;
}

function materialHexForKeywords(raw: string): number | null {
  const text = raw.toLowerCase();
  if (/(water|fluid|liquid|coolant|ocean|river|dam_water|水|液|流)/.test(text)) return 0x3b9ae1;
  if (/(soil|sand|clay|mud|earth|silt|grain|granular|landslide|土|砂|沙|泥)/.test(text))
    return 0xd08c46;
  if (/(concrete|rock|stone|cement|mortar|masonry|岩|石|混凝土)/.test(text)) return 0x8a877d;
  if (/(steel|iron|metal|aluminum|aluminium|alloy|rigid|wall|gate|plate|baffle|base|钢|铁|铝|刚|墙|闸|板)/.test(text))
    return 0x7e8b9b;
  if (/(copper|brass|bronze|铜)/.test(text)) return 0xc98856;
  if (/(polymer|plastic|rubber|elastomer|wood|timber|塑|胶|木)/.test(text)) return 0x4f9a8f;
  return null;
}

function rgbTupleToHex(rgb: unknown): number | null {
  if (!Array.isArray(rgb) || rgb.length < 3) return null;
  const [r, g, b] = rgb;
  if (
    typeof r !== 'number' ||
    typeof g !== 'number' ||
    typeof b !== 'number' ||
    !Number.isFinite(r) ||
    !Number.isFinite(g) ||
    !Number.isFinite(b)
  ) {
    return null;
  }
  const scale = r > 1 || g > 1 || b > 1 ? 1 : 255;
  const clampByte = (v: number) => Math.min(255, Math.max(0, Math.round(v * scale)));
  return (clampByte(r) << 16) | (clampByte(g) << 8) | clampByte(b);
}

function resolveInstanceMaterialHex(
  instance: CadAssemblyInstance | undefined,
  chain: CadFeature[],
  sourceIndex: Map<string, number>
): number {
  const rgbCandidates: unknown[] = [instance?.color_rgb, ...chain.map((f) => f.color_rgb)];
  for (const rgb of rgbCandidates) {
    const hex = rgbTupleToHex(rgb);
    if (hex !== null) return hex;
  }

  const candidates: Array<string | undefined> = [
    instance?.material,
    ...chain.map((f) => f.material),
  ];
  for (const mat of candidates) {
    if (typeof mat === 'string' && mat.trim()) {
      const matched = materialHexForKeywords(mat);
      if (matched !== null) return matched;
      return MATERIAL_PALETTE[stableHash(mat.trim().toLowerCase()) % MATERIAL_PALETTE.length];
    }
  }

  const phases: Array<string | undefined> = [
    instance?.phase,
    ...chain.map((f) => f.phase),
  ];
  for (const phase of phases) {
    const p = typeof phase === 'string' ? phase.toLowerCase() : '';
    if (p === 'fluid' || p === 'water' || p === 'liquid') return 0x3b9ae1;
    if (p === 'solid') return 0xd08c46;
  }

  const hintText = [instance?.id, instance?.source, ...chain.map((f) => `${f.id} ${f.label ?? ''}`)]
    .filter(Boolean)
    .join(' ');
  const keywordMatch = materialHexForKeywords(hintText);
  if (keywordMatch !== null) return keywordMatch;

  const sourceKey = instance?.source ?? chain[0]?.id;
  if (sourceKey) {
    let idx = sourceIndex.get(sourceKey);
    if (idx === undefined) {
      idx = sourceIndex.size;
      sourceIndex.set(sourceKey, idx);
    }
    return MATERIAL_PALETTE[idx % MATERIAL_PALETTE.length];
  }
  return NEUTRAL_SOLID_HEX;
}

export function resolveCadTriangleColors(
  mesh: { triangles: number[][]; face_ids: string[]; instance_ids?: string[] },
  document: CadDocument | null | undefined,
  scheme: CadColorSchemeId
): Uint32Array {
  const triCount = mesh.triangles.length;
  const result = new Uint32Array(triCount);
  if (triCount === 0) return result;

  if (scheme === 'uniform') {
    result.fill(NEUTRAL_SOLID_HEX);
    return result;
  }

  const features =
    document?.model_type === 'feature_model' || document?.model_type === 'surface_mesh'
      ? (document.parameters.features ?? [])
      : [];
  const featureById = new Map<string, CadFeature>(features.map((f) => [f.id, f]));
  const instanceById = new Map<string, CadAssemblyInstance>();
  for (const feat of features) {
    if (feat.kind === 'assembly' && Array.isArray(feat.instances)) {
      for (const inst of feat.instances) {
        instanceById.set(inst.id, inst);
      }
    }
  }

  const instanceIds = mesh.instance_ids;
  const distinctInstances = new Set<string>();
  if (instanceIds && instanceIds.length === triCount) {
    for (let i = 0; i < triCount; i++) {
      if (instanceIds[i]) distinctInstances.add(instanceIds[i]);
    }
  }

  if (scheme === 'by_geometry') {
    const useInstance = distinctInstances.size >= 2 && instanceIds?.length === triCount;
    const keyIndex = new Map<string, number>();
    for (let i = 0; i < triCount; i++) {
      const key = useInstance ? (instanceIds![i] || mesh.face_ids[i]) : mesh.face_ids[i];
      let idx = keyIndex.get(key);
      if (idx === undefined) {
        idx = keyIndex.size;
        keyIndex.set(key, idx);
      }
      result[i] = GEOMETRY_PALETTE[idx % GEOMETRY_PALETTE.length];
    }
    return result;
  }

  if (scheme === 'by_modeling') {
    if (document?.model_type === 'rectangular_through_hole_plate') {
      for (let i = 0; i < triCount; i++) {
        result[i] =
          mesh.face_ids[i] === 'hole' ? MODELING_COLORS.boolean : MODELING_COLORS.primitive;
      }
      return result;
    }

    if (instanceIds && instanceIds.length === triCount) {
      const cache = new Map<string, number>();
      for (let i = 0; i < triCount; i++) {
        const instId = instanceIds[i];
        let hex = cache.get(instId);
        if (hex === undefined) {
          const inst = instanceById.get(instId);
          const chain = resolveFeatureChain(inst?.source, featureById);
          const rootFeat = chain[0];
          const method = classifyModelingKind(rootFeat?.modeling_kind ?? rootFeat?.kind);
          hex = MODELING_COLORS[method];
          cache.set(instId, hex);
        }
        result[i] = hex;
      }
      return result;
    }

    const terminalFeature = features[features.length - 1];
    const solidHex =
      MODELING_COLORS[classifyModelingKind(terminalFeature?.modeling_kind ?? terminalFeature?.kind)];
    result.fill(solidHex === MODELING_COLORS.default ? MODELING_COLORS.primitive : solidHex);
    return result;
  }

  // 'by_material'
  if (document?.model_type === 'rectangular_through_hole_plate') {
    result.fill(NEUTRAL_SOLID_HEX);
    return result;
  }

  const sourceIndex = new Map<string, number>();
  if (instanceIds && instanceIds.length === triCount && distinctInstances.size > 0) {
    const cache = new Map<string, number>();
    for (let i = 0; i < triCount; i++) {
      const instId = instanceIds[i];
      let hex = cache.get(instId);
      if (hex === undefined) {
        const inst = instanceById.get(instId);
        const chain = resolveFeatureChain(inst?.source, featureById);
        hex = resolveInstanceMaterialHex(inst, chain, sourceIndex);
        cache.set(instId, hex);
      }
      result[i] = hex;
    }
    return result;
  }

  // Single-body feature_model: inspect terminal feature chain for phase/material hints.
  const terminal = features[features.length - 1];
  const chain = terminal ? resolveFeatureChain(terminal.id, featureById) : [];
  const hex =
    chain.length > 0 ? resolveInstanceMaterialHex(undefined, chain, sourceIndex) : NEUTRAL_SOLID_HEX;
  result.fill(hex);
  return result;
}

export function applyCadSchemeVertexColors(
  geometry: THREE.BufferGeometry,
  mesh: { vertices: number[][]; triangles: number[][]; face_ids: string[]; instance_ids?: string[] },
  document: CadDocument | null | undefined,
  scheme: CadColorSchemeId
): boolean {
  if (scheme === 'uniform') {
    geometry.deleteAttribute('color');
    return false;
  }
  const triColors = resolveCadTriangleColors(mesh, document, scheme);
  const vertexCount = mesh.vertices.length;
  const colors = new Float32Array(vertexCount * 3);
  const tmpColor = new THREE.Color();
  for (let tIdx = 0; tIdx < mesh.triangles.length; tIdx++) {
    const tri = mesh.triangles[tIdx];
    tmpColor.setHex(triColors[tIdx]);
    for (let v = 0; v < 3; v++) {
      const base = tri[v] * 3;
      colors[base] = tmpColor.r;
      colors[base + 1] = tmpColor.g;
      colors[base + 2] = tmpColor.b;
    }
  }
  geometry.setAttribute('color', new THREE.BufferAttribute(colors, 3));
  return true;
}
