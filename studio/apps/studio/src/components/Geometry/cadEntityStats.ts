import { indexed } from '../../geometry/meshViews';
import type { CadAssemblyInstance, CadDocument, CadFeature } from '../../geometry/precisionCad';
import type { PrecisionCadMesh } from './PrecisionCadViewport';

export type CadEntityInspection = {
  faceId: string;
  faceLabel: string;
  faceAreaMm2: number;
  faceTriangleCount: number;
  faceNormal: [number, number, number];
  bodyKey: string;
  bodyId: string | null;
  bodyLabel: string;
  modelingKind: string | null;
  material: string | null;
  phase: 'solid' | 'fluid' | null;
  bodyDimensionsMm: [number, number, number];
  bodySurfaceAreaMm2: number;
  bodyVolumeMm3: number | null;
  bodyFaceCount: number;
  bodyTriangleCount: number;
};

/**
 * Assigns each triangle to its geometric body key:
 * - Uses explicit CAD assembly `instance_ids[t]` when present.
 * - Falls back to vertex-connected components (Union-Find) so detached solids
 *   can still be hidden or inspected individually even without `instance_ids`.
 */
export function computeBodyKeys(mesh: PrecisionCadMesh): string[] {
  const triCount = mesh.indices ? Math.floor(mesh.indices.length / 3) : mesh.triangles.length;
  const vertexCount = mesh.xyz ? Math.floor(mesh.xyz.length / 3) : mesh.vertices.length;
  if (
    mesh.instances &&
    mesh.instances.keys.length === triCount &&
    mesh.instances.table.every((id) => typeof id === 'string' && id.length > 0)
  ) {
    const { keys, table } = mesh.instances;
    let allValid = true;
    for (let i = 0; i < triCount; i++) {
      if (keys[i] >= table.length) {
        allValid = false;
        break;
      }
    }
    if (allValid) {
      const labels = table.map((id) => 'instance:' + id);
      return indexed(triCount, (i) => labels[keys[i]]);
    }
  }
  const instanceIds = mesh.instance_ids;
  const hasFullInstances =
    Array.isArray(instanceIds) &&
    instanceIds.length === triCount &&
    instanceIds.every((id) => typeof id === 'string' && id.length > 0);

  if (hasFullInstances) {
    return instanceIds!.map((id) => `instance:${id}`);
  }

  const parent = new Int32Array(vertexCount);
  for (let i = 0; i < vertexCount; i++) parent[i] = i;

  const find = (x: number): number => {
    let cur = x;
    while (parent[cur] !== cur) {
      parent[cur] = parent[parent[cur]];
      cur = parent[cur];
    }
    return cur;
  };

  const union = (a: number, b: number) => {
    const ra = find(a);
    const rb = find(b);
    if (ra !== rb) {
      if (ra < rb) parent[rb] = ra;
      else parent[ra] = rb;
    }
  };

  for (let t = 0; t < triCount; t++) {
    if (mesh.indices) {
      const i = t * 3;
      union(mesh.indices[i], mesh.indices[i + 1]);
      union(mesh.indices[i + 1], mesh.indices[i + 2]);
      continue;
    }
    const tri = mesh.triangles[t];
    if (!tri || tri.length < 3) continue;
    const [i0, i1, i2] = tri;
    if (i0 < vertexCount && i1 < vertexCount) union(i0, i1);
    if (i1 < vertexCount && i2 < vertexCount) union(i1, i2);
  }

  const keys = new Uint32Array(triCount);
  const labels: string[] = [];
  const instanceLabels = new Map<string, number>();
  const compIndexByRoot = new Map<number, number>();
  const packedInstances = mesh.instances;
  for (let t = 0; t < triCount; t++) {
    const inst =
      packedInstances && t < packedInstances.keys.length
        ? packedInstances.table[packedInstances.keys[t]]
        : instanceIds?.[t];
    if (typeof inst === 'string' && inst.length > 0) {
      let key = instanceLabels.get(inst);
      if (key === undefined) {
        key = labels.push('instance:' + inst) - 1;
        instanceLabels.set(inst, key);
      }
      keys[t] = key;
      continue;
    }
    const firstVertex = mesh.indices ? mesh.indices[t * 3] : (mesh.triangles[t]?.[0] ?? 0);
    const root = firstVertex < vertexCount ? find(firstVertex) : 0;
    let idx = compIndexByRoot.get(root);
    if (idx === undefined) {
      idx = labels.push('component:' + (compIndexByRoot.size + 1)) - 1;
      compIndexByRoot.set(root, idx);
    }
    keys[t] = idx;
  }
  return indexed(triCount, (i) => labels[keys[i]]);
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

function resolveBodyMetadata(
  bodyKey: string,
  document: CadDocument | null | undefined,
  fallbackBodyLabel: string
): {
  bodyId: string | null;
  bodyLabel: string;
  modelingKind: string | null;
  material: string | null;
  phase: 'solid' | 'fluid' | null;
} {
  const instanceId = bodyKey.startsWith('instance:') ? bodyKey.slice('instance:'.length) : null;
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

  let instance: CadAssemblyInstance | undefined;
  let chain: CadFeature[] = [];

  if (instanceId) {
    instance = instanceById.get(instanceId);
    chain = resolveFeatureChain(instance?.source ?? instanceId, featureById);
  } else if (features.length > 0) {
    chain = resolveFeatureChain(features[features.length - 1].id, featureById);
  }

  const labelCandidate =
    (typeof instance?.label === 'string' && instance.label.trim()) ||
    chain.find((f) => typeof f.label === 'string' && f.label.trim())?.label?.trim() ||
    instanceId ||
    null;

  const rootFeat = chain[0];
  const modelingKind =
    document?.model_type === 'rectangular_through_hole_plate'
      ? 'boolean'
      : (rootFeat?.modeling_kind ?? rootFeat?.kind ?? null);

  const material =
    (typeof instance?.material === 'string' && instance.material.trim()) ||
    chain.find((f) => typeof f.material === 'string' && f.material.trim())?.material?.trim() ||
    null;

  const rawPhase =
    (typeof instance?.phase === 'string' && instance.phase.toLowerCase()) ||
    chain
      .find((f) => typeof f.phase === 'string' && f.phase.trim())
      ?.phase?.toLowerCase() ||
    null;
  const phase: 'solid' | 'fluid' | null =
    rawPhase === 'fluid' || rawPhase === 'water' || rawPhase === 'liquid'
      ? 'fluid'
      : rawPhase === 'solid'
        ? 'solid'
        : null;

  return {
    bodyId: instanceId ?? rootFeat?.id ?? document?.id ?? null,
    bodyLabel: labelCandidate || fallbackBodyLabel,
    modelingKind,
    material,
    phase,
  };
}

export function computeEntityInspection(options: {
  mesh: PrecisionCadMesh;
  bodyKeys: string[];
  rawTriIdx: number;
  document: CadDocument | null | undefined;
  resolveFaceLabel: (faceId: string) => string;
  fallbackBodyLabel: string;
  documentVolumeMm3?: number;
}): CadEntityInspection | null {
  const {
    mesh,
    bodyKeys,
    rawTriIdx,
    document,
    resolveFaceLabel,
    fallbackBodyLabel,
    documentVolumeMm3,
  } = options;

  if (rawTriIdx < 0 || rawTriIdx >= mesh.triangles.length) return null;
  const faceId = mesh.face_ids[rawTriIdx];
  const bodyKey = bodyKeys[rawTriIdx];
  if (!faceId || !bodyKey) return null;

  const vertices = mesh.vertices;
  const triangles = mesh.triangles;
  const triCount = triangles.length;

  let faceAreaMm2 = 0;
  let faceTriangleCount = 0;
  let fnx = 0;
  let fny = 0;
  let fnz = 0;

  let bodySurfaceAreaMm2 = 0;
  let bodyTriangleCount = 0;
  let bodySignedVolume6 = 0;
  const bodyFaceSet = new Set<string>();

  let minX = Infinity;
  let minY = Infinity;
  let minZ = Infinity;
  let maxX = -Infinity;
  let maxY = -Infinity;
  let maxZ = -Infinity;

  // Local origin for high-precision signed tetrahedral volume calculation
  const refVert = vertices[triangles[rawTriIdx][0]] ?? [0, 0, 0];
  const rx = refVert[0];
  const ry = refVert[1];
  const rz = refVert[2];

  for (let t = 0; t < triCount; t++) {
    const isSameFace = mesh.face_ids[t] === faceId;
    const isSameBody = bodyKeys[t] === bodyKey;
    if (!isSameFace && !isSameBody) continue;

    const [i0, i1, i2] = triangles[t];
    const v0 = vertices[i0];
    const v1 = vertices[i1];
    const v2 = vertices[i2];
    if (!v0 || !v1 || !v2) continue;

    const ax = v1[0] - v0[0];
    const ay = v1[1] - v0[1];
    const az = v1[2] - v0[2];
    const bx = v2[0] - v0[0];
    const by = v2[1] - v0[1];
    const bz = v2[2] - v0[2];

    const cx = ay * bz - az * by;
    const cy = az * bx - ax * bz;
    const cz = ax * by - ay * bx;
    const area = 0.5 * Math.hypot(cx, cy, cz);

    if (isSameFace) {
      faceAreaMm2 += area;
      faceTriangleCount += 1;
      fnx += cx;
      fny += cy;
      fnz += cz;
    }

    if (isSameBody) {
      bodySurfaceAreaMm2 += area;
      bodyTriangleCount += 1;
      bodyFaceSet.add(mesh.face_ids[t]);

      // Bounding box
      for (const v of [v0, v1, v2]) {
        if (v[0] < minX) minX = v[0];
        if (v[1] < minY) minY = v[1];
        if (v[2] < minZ) minZ = v[2];
        if (v[0] > maxX) maxX = v[0];
        if (v[1] > maxY) maxY = v[1];
        if (v[2] > maxZ) maxZ = v[2];
      }

      // Signed volume relative to local origin
      const p0x = v0[0] - rx;
      const p0y = v0[1] - ry;
      const p0z = v0[2] - rz;
      const p1x = v1[0] - rx;
      const p1y = v1[1] - ry;
      const p1z = v1[2] - rz;
      const p2x = v2[0] - rx;
      const p2y = v2[1] - ry;
      const p2z = v2[2] - rz;

      bodySignedVolume6 +=
        p0x * (p1y * p2z - p1z * p2y) +
        p0y * (p1z * p2x - p1x * p2z) +
        p0z * (p1x * p2y - p1y * p2x);
    }
  }

  const nLen = Math.hypot(fnx, fny, fnz) || 1;
  const faceNormal: [number, number, number] = [fnx / nLen, fny / nLen, fnz / nLen];

  const bodyDimensionsMm: [number, number, number] = Number.isFinite(minX)
    ? [Math.max(0, maxX - minX), Math.max(0, maxY - minY), Math.max(0, maxZ - minZ)]
    : [0, 0, 0];

  const computedVol = Math.abs(bodySignedVolume6) / 6;
  const isWholeDocument = bodyTriangleCount === triCount;
  const bodyVolumeMm3 =
    isWholeDocument && typeof documentVolumeMm3 === 'number' && Number.isFinite(documentVolumeMm3)
      ? documentVolumeMm3
      : computedVol > 1e-6
        ? computedVol
        : null;

  const meta = resolveBodyMetadata(bodyKey, document, fallbackBodyLabel);

  return {
    faceId,
    faceLabel: resolveFaceLabel(faceId),
    faceAreaMm2,
    faceTriangleCount,
    faceNormal,
    bodyKey,
    bodyId: meta.bodyId,
    bodyLabel: meta.bodyLabel,
    modelingKind: meta.modelingKind,
    material: meta.material,
    phase: meta.phase,
    bodyDimensionsMm,
    bodySurfaceAreaMm2,
    bodyVolumeMm3,
    bodyFaceCount: bodyFaceSet.size,
    bodyTriangleCount,
  };
}

export function formatCadLength(mm: number): string {
  if (!Number.isFinite(mm)) return '—';
  if (Math.abs(mm) >= 10_000) {
    return `${(mm / 1000).toLocaleString(undefined, { maximumFractionDigits: 2 })} m`;
  }
  return `${mm.toLocaleString(undefined, { maximumFractionDigits: 2 })} mm`;
}

export function formatCadArea(mm2: number): string {
  if (!Number.isFinite(mm2)) return '—';
  if (mm2 >= 1_000_000) {
    return `${(mm2 / 1_000_000).toLocaleString(undefined, { maximumFractionDigits: 3 })} m²`;
  }
  if (mm2 >= 10_000) {
    return `${(mm2 / 100).toLocaleString(undefined, { maximumFractionDigits: 2 })} cm²`;
  }
  return `${mm2.toLocaleString(undefined, { maximumFractionDigits: 2 })} mm²`;
}

export function formatCadVolume(mm3: number): string {
  if (!Number.isFinite(mm3)) return '—';
  if (mm3 >= 1_000_000_000) {
    return `${(mm3 / 1_000_000_000).toLocaleString(undefined, { maximumFractionDigits: 3 })} m³`;
  }
  if (mm3 >= 1_000_000) {
    return `${(mm3 / 1_000).toLocaleString(undefined, { maximumFractionDigits: 2 })} cm³`;
  }
  return `${mm3.toLocaleString(undefined, { maximumFractionDigits: 2 })} mm³`;
}
