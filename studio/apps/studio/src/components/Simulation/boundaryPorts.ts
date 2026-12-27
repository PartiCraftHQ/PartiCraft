import * as THREE from 'three';

export type BoundaryPortRole = 'inlet' | 'outlet';

export interface BoundaryPortArrow {
  origin_m: readonly number[];
  direction: readonly number[];
  length_m: number;
}

export interface BoundaryPortMesh {
  vertices?: number[][] | number[] | null;
  triangles?: number[][] | number[] | null;
  outline_segments?: number[][][] | number[][] | number[] | null;
  vertices_mm?: number[][] | number[] | null;
  outline_segments_mm?: number[][][] | number[][] | number[] | null;
}

export interface BoundaryPort {
  id: string;
  label?: string | null;
  role: BoundaryPortRole;
  placement?: string | null;
  plane?: string | null;
  shape?: string | null;
  mode?: string | null;
  mode_label?: string | null;
  unidirectional?: boolean | null;
  active_time_s?: ReadonlyArray<number | null> | null;
  center_m: readonly number[];
  normal?: readonly number[] | null;
  bounds_m?: number[] | number[][] | null;
  arrow?: BoundaryPortArrow | null;
  mesh?: BoundaryPortMesh | null;
}

export interface BoundaryPortBuildOptions {
  /** Multiplier converting metre coordinates to scene coordinates (1 for m, 1000 for mm). */
  scale?: number;
  /** Scene coordinate origin subtracted from scaled positions (in scene units). */
  origin?: readonly number[];
  /** Optional root group name. */
  name?: string;
}

export const BOUNDARY_PORT_STYLE = {
  inlet: {
    fillColor: 0x38bdf8,
    fillOpacity: 0.26,
    outlineColor: 0x0ea5e9,
    outlineOpacity: 0.94,
    arrowColor: 0x0ea5e9,
    arrowOpacity: 0.96,
  },
  outlet: {
    fillColor: 0xf59e0b,
    fillOpacity: 0.22,
    outlineColor: 0xd97706,
    outlineOpacity: 0.94,
    arrowColor: 0xd97706,
    arrowOpacity: 0.96,
  },
} as const;

const UP_AXIS = new THREE.Vector3(0, 1, 0);

function isFiniteTriple(value: unknown): value is [number, number, number] {
  return (
    Array.isArray(value) &&
    value.length >= 3 &&
    Number.isFinite(value[0]) &&
    Number.isFinite(value[1]) &&
    Number.isFinite(value[2])
  );
}

function extractVertices(
  raw: number[][] | number[] | undefined | null,
  scale: number,
  origin: readonly number[]
): Float32Array | null {
  if (!Array.isArray(raw) || raw.length === 0) return null;
  const ox = origin[0] ?? 0;
  const oy = origin[1] ?? 0;
  const oz = origin[2] ?? 0;

  if (Array.isArray(raw[0])) {
    const nested = raw as number[][];
    const out = new Float32Array(nested.length * 3);
    for (let i = 0; i < nested.length; i++) {
      const p = nested[i];
      if (!isFiniteTriple(p)) return null;
      out[i * 3] = p[0] * scale - ox;
      out[i * 3 + 1] = p[1] * scale - oy;
      out[i * 3 + 2] = p[2] * scale - oz;
    }
    return out;
  }

  const flat = raw as number[];
  const count = Math.floor(flat.length / 3);
  if (count < 3) return null;
  const out = new Float32Array(count * 3);
  for (let i = 0; i < count; i++) {
    const x = flat[i * 3]!;
    const y = flat[i * 3 + 1]!;
    const z = flat[i * 3 + 2]!;
    if (!Number.isFinite(x) || !Number.isFinite(y) || !Number.isFinite(z)) return null;
    out[i * 3] = x * scale - ox;
    out[i * 3 + 1] = y * scale - oy;
    out[i * 3 + 2] = z * scale - oz;
  }
  return out;
}

function extractTriangles(
  raw: number[][] | number[] | undefined | null,
  vertexCount: number
): Uint32Array | null {
  if (!Array.isArray(raw) || raw.length === 0 || vertexCount < 3) return null;
  const indices: number[] = [];

  if (Array.isArray(raw[0])) {
    for (const tri of raw as number[][]) {
      if (!Array.isArray(tri) || tri.length < 3) continue;
      const a = tri[0]!;
      const b = tri[1]!;
      const c = tri[2]!;
      if (
        Number.isInteger(a) &&
        Number.isInteger(b) &&
        Number.isInteger(c) &&
        a >= 0 &&
        b >= 0 &&
        c >= 0 &&
        a < vertexCount &&
        b < vertexCount &&
        c < vertexCount
      ) {
        indices.push(a, b, c);
      }
    }
  } else {
    const flat = raw as number[];
    const triCount = Math.floor(flat.length / 3);
    for (let i = 0; i < triCount; i++) {
      const a = flat[i * 3]!;
      const b = flat[i * 3 + 1]!;
      const c = flat[i * 3 + 2]!;
      if (
        Number.isInteger(a) &&
        Number.isInteger(b) &&
        Number.isInteger(c) &&
        a >= 0 &&
        b >= 0 &&
        c >= 0 &&
        a < vertexCount &&
        b < vertexCount &&
        c < vertexCount
      ) {
        indices.push(a, b, c);
      }
    }
  }

  return indices.length >= 3 ? new Uint32Array(indices) : null;
}

function extractOutlineSegments(
  raw: number[][][] | number[][] | number[] | undefined | null,
  scale: number,
  origin: readonly number[]
): Float32Array | null {
  if (!Array.isArray(raw) || raw.length === 0) return null;
  const ox = origin[0] ?? 0;
  const oy = origin[1] ?? 0;
  const oz = origin[2] ?? 0;
  const values: number[] = [];
  const first = raw[0];

  if (Array.isArray(first)) {
    if (Array.isArray(first[0])) {
      // [[[x0,y0,z0],[x1,y1,z1]], ...]
      for (const seg of raw as number[][][]) {
        if (!Array.isArray(seg) || seg.length < 2) continue;
        const p0 = seg[0];
        const p1 = seg[1];
        if (!isFiniteTriple(p0) || !isFiniteTriple(p1)) continue;
        values.push(
          p0[0] * scale - ox,
          p0[1] * scale - oy,
          p0[2] * scale - oz,
          p1[0] * scale - ox,
          p1[1] * scale - oy,
          p1[2] * scale - oz
        );
      }
    } else if (first.length >= 6) {
      // [[x0,y0,z0,x1,y1,z1], ...]
      for (const seg of raw as number[][]) {
        if (!Array.isArray(seg) || seg.length < 6) continue;
        const ok =
          Number.isFinite(seg[0]) &&
          Number.isFinite(seg[1]) &&
          Number.isFinite(seg[2]) &&
          Number.isFinite(seg[3]) &&
          Number.isFinite(seg[4]) &&
          Number.isFinite(seg[5]);
        if (!ok) continue;
        values.push(
          seg[0]! * scale - ox,
          seg[1]! * scale - oy,
          seg[2]! * scale - oz,
          seg[3]! * scale - ox,
          seg[4]! * scale - oy,
          seg[5]! * scale - oz
        );
      }
    } else if (first.length >= 3) {
      // [[x0,y0,z0],[x1,y1,z1], ...]
      const pts = raw as number[][];
      const segCount = Math.floor(pts.length / 2);
      for (let i = 0; i < segCount; i++) {
        const p0 = pts[i * 2];
        const p1 = pts[i * 2 + 1];
        if (!isFiniteTriple(p0) || !isFiniteTriple(p1)) continue;
        values.push(
          p0[0] * scale - ox,
          p0[1] * scale - oy,
          p0[2] * scale - oz,
          p1[0] * scale - ox,
          p1[1] * scale - oy,
          p1[2] * scale - oz
        );
      }
    }
  } else {
    // Flat [x0,y0,z0,x1,y1,z1, ...]
    const flat = raw as number[];
    const segCount = Math.floor(flat.length / 6);
    for (let i = 0; i < segCount; i++) {
      const base = i * 6;
      const x0 = flat[base]!;
      const y0 = flat[base + 1]!;
      const z0 = flat[base + 2]!;
      const x1 = flat[base + 3]!;
      const y1 = flat[base + 4]!;
      const z1 = flat[base + 5]!;
      if (
        !Number.isFinite(x0) ||
        !Number.isFinite(y0) ||
        !Number.isFinite(z0) ||
        !Number.isFinite(x1) ||
        !Number.isFinite(y1) ||
        !Number.isFinite(z1)
      ) {
        continue;
      }
      values.push(
        x0 * scale - ox,
        y0 * scale - oy,
        z0 * scale - oz,
        x1 * scale - ox,
        y1 * scale - oy,
        z1 * scale - oz
      );
    }
  }

  return values.length >= 6 ? new Float32Array(values) : null;
}

function normalizeBounds(
  bounds: number[] | number[][] | undefined | null
): [number, number, number, number, number, number] | null {
  if (!Array.isArray(bounds)) return null;
  if (bounds.length === 2 && isFiniteTriple(bounds[0]) && isFiniteTriple(bounds[1])) {
    return [bounds[0][0], bounds[0][1], bounds[0][2], bounds[1][0], bounds[1][1], bounds[1][2]];
  }
  if (bounds.length === 6 && bounds.every((v) => typeof v === 'number' && Number.isFinite(v))) {
    const flat = bounds as number[];
    return [flat[0]!, flat[1]!, flat[2]!, flat[3]!, flat[4]!, flat[5]!];
  }
  return null;
}

function buildBoundsFallbackSegments(
  bounds: number[] | number[][] | undefined | null,
  scale: number,
  origin: readonly number[]
): Float32Array | null {
  const box = normalizeBounds(bounds);
  if (!box) return null;
  const ox = origin[0] ?? 0;
  const oy = origin[1] ?? 0;
  const oz = origin[2] ?? 0;
  const x0 = box[0] * scale - ox;
  const y0 = box[1] * scale - oy;
  const z0 = box[2] * scale - oz;
  const x1 = box[3] * scale - ox;
  const y1 = box[4] * scale - oy;
  const z1 = box[5] * scale - oz;
  const dx = Math.abs(x1 - x0);
  const dy = Math.abs(y1 - y0);
  const dz = Math.abs(z1 - z0);
  const eps = 1e-9 * Math.max(1, scale);
  const flatAxes = [dx <= eps, dy <= eps, dz <= eps];
  if (flatAxes.filter(Boolean).length >= 2) return null;

  if (flatAxes[0]) {
    return new Float32Array([
      x0, y0, z0, x0, y1, z0,
      x0, y1, z0, x0, y1, z1,
      x0, y1, z1, x0, y0, z1,
      x0, y0, z1, x0, y0, z0,
    ]);
  }
  if (flatAxes[1]) {
    return new Float32Array([
      x0, y0, z0, x1, y0, z0,
      x1, y0, z0, x1, y0, z1,
      x1, y0, z1, x0, y0, z1,
      x0, y0, z1, x0, y0, z0,
    ]);
  }
  if (flatAxes[2]) {
    return new Float32Array([
      x0, y0, z0, x1, y0, z0,
      x1, y0, z0, x1, y1, z0,
      x1, y1, z0, x0, y1, z0,
      x0, y1, z0, x0, y0, z0,
    ]);
  }

  return new Float32Array([
    x0, y0, z0, x1, y0, z0,
    x1, y0, z0, x1, y1, z0,
    x1, y1, z0, x0, y1, z0,
    x0, y1, z0, x0, y0, z0,
    x0, y0, z1, x1, y0, z1,
    x1, y0, z1, x1, y1, z1,
    x1, y1, z1, x0, y1, z1,
    x0, y1, z1, x0, y0, z1,
    x0, y0, z0, x0, y0, z1,
    x1, y0, z0, x1, y0, z1,
    x1, y1, z0, x1, y1, z1,
    x0, y1, z0, x0, y1, z1,
  ]);
}

function buildPortArrow(
  arrow: BoundaryPortArrow | undefined | null,
  color: number,
  opacity: number,
  scale: number,
  origin: readonly number[]
): THREE.Group | null {
  if (!arrow || !isFiniteTriple(arrow.origin_m) || !isFiniteTriple(arrow.direction)) return null;
  if (!Number.isFinite(arrow.length_m) || arrow.length_m <= 0) return null;

  const dir = new THREE.Vector3(arrow.direction[0], arrow.direction[1], arrow.direction[2]);
  const dirLen = dir.length();
  if (!Number.isFinite(dirLen) || dirLen <= 1e-12) return null;
  dir.divideScalar(dirLen);

  const length = arrow.length_m * scale;
  if (!Number.isFinite(length) || length <= 0) return null;

  const start = new THREE.Vector3(
    arrow.origin_m[0] * scale - (origin[0] ?? 0),
    arrow.origin_m[1] * scale - (origin[1] ?? 0),
    arrow.origin_m[2] * scale - (origin[2] ?? 0)
  );
  const headLength = Math.max(length * 0.28, 1e-6);
  const headRadius = headLength * 0.36;
  const shaftLen = Math.max(0, length - headLength * 0.85);
  const shaftEndLocal = dir.clone().multiplyScalar(shaftLen);
  const headCenterLocal = dir.clone().multiplyScalar(length - headLength * 0.5);

  const group = new THREE.Group();
  group.name = 'boundary-port-arrow';
  group.position.copy(start);

  const shaftGeo = new THREE.BufferGeometry();
  shaftGeo.setAttribute(
    'position',
    new THREE.Float32BufferAttribute(
      [0, 0, 0, shaftEndLocal.x, shaftEndLocal.y, shaftEndLocal.z],
      3
    )
  );
  const shaftMat = new THREE.LineBasicMaterial({
    color,
    transparent: true,
    opacity,
    depthWrite: false,
  });
  const shaft = new THREE.LineSegments(shaftGeo, shaftMat);
  shaft.name = 'boundary-port-arrow-shaft';
  shaft.renderOrder = 5;
  group.add(shaft);

  const coneGeo = new THREE.ConeGeometry(headRadius, headLength, 12);
  const coneMat = new THREE.MeshBasicMaterial({
    color,
    transparent: true,
    opacity,
    depthWrite: false,
  });
  const cone = new THREE.Mesh(coneGeo, coneMat);
  cone.name = 'boundary-port-arrow-head';
  cone.position.copy(headCenterLocal);
  cone.quaternion.setFromUnitVectors(UP_AXIS, dir);
  cone.renderOrder = 5;
  group.add(cone);

  return group;
}

/**
 * Build an industrial drafting Three.js group for `boundary_ports[]`:
 * - `inlet`: translucent industrial cyan-blue surface + 1px crisp outline + flow vector arrow
 * - `outlet`: translucent amber-orange surface + 1px crisp outline + optional discharge arrow
 */
export function buildBoundaryPortsGroup(
  ports: readonly BoundaryPort[] | undefined | null,
  options: BoundaryPortBuildOptions = {}
): THREE.Group {
  const scale = options.scale ?? 1;
  const origin = options.origin ?? [0, 0, 0];
  const root = new THREE.Group();
  root.name = options.name ?? 'boundary-ports';

  if (!ports || !Array.isArray(ports) || ports.length === 0 || !Number.isFinite(scale) || scale <= 0) {
    return root;
  }

  const portList: readonly BoundaryPort[] = ports;
  for (const port of portList) {
    if (!port || (port.role !== 'inlet' && port.role !== 'outlet')) continue;
    const style =
      port.role === 'inlet' ? BOUNDARY_PORT_STYLE.inlet : BOUNDARY_PORT_STYLE.outlet;
    const portGroup = new THREE.Group();
    portGroup.name = `boundary-port:${port.role}:${port.id}`;
    portGroup.userData = {
      boundaryPort: true,
      portId: port.id,
      role: port.role,
      label: port.label ?? port.id,
      placement: port.placement,
      plane: port.plane,
      shape: port.shape,
      mode: port.mode,
      modeLabel: port.mode_label,
      unidirectional: port.unidirectional,
      activeTimeS: port.active_time_s,
    };

    const usesMmMesh = Array.isArray(port.mesh?.vertices_mm) && port.mesh.vertices_mm.length > 0;
    const meshScale = usesMmMesh ? scale / 1000 : scale;
    const vertices = extractVertices(
      usesMmMesh ? port.mesh?.vertices_mm : port.mesh?.vertices,
      meshScale,
      origin
    );
    const vertexCount = vertices ? vertices.length / 3 : 0;
    const triangles = extractTriangles(port.mesh?.triangles, vertexCount);

    let meshGeo: THREE.BufferGeometry | null = null;
    if (vertices && triangles) {
      meshGeo = new THREE.BufferGeometry();
      meshGeo.setAttribute('position', new THREE.BufferAttribute(vertices, 3));
      meshGeo.setIndex(new THREE.BufferAttribute(triangles, 1));
      meshGeo.computeVertexNormals();
      const fillMat = new THREE.MeshBasicMaterial({
        color: style.fillColor,
        transparent: true,
        opacity: style.fillOpacity,
        side: THREE.DoubleSide,
        depthWrite: false,
        polygonOffset: true,
        polygonOffsetFactor: -2,
        polygonOffsetUnits: -2,
      });
      const fillMesh = new THREE.Mesh(meshGeo, fillMat);
      fillMesh.name = 'boundary-port-surface';
      fillMesh.renderOrder = 4;
      portGroup.add(fillMesh);
    }

    const usesMmOutline =
      Array.isArray(port.mesh?.outline_segments_mm) &&
      port.mesh.outline_segments_mm.length > 0;
    const outlineScale = usesMmOutline ? scale / 1000 : scale;
    const outlineSegments =
      extractOutlineSegments(
        usesMmOutline ? port.mesh?.outline_segments_mm : port.mesh?.outline_segments,
        outlineScale,
        origin
      ) ?? buildBoundsFallbackSegments(port.bounds_m, scale, origin);

    if (outlineSegments) {
      const outlineGeo = new THREE.BufferGeometry();
      outlineGeo.setAttribute('position', new THREE.BufferAttribute(outlineSegments, 3));
      const outlineMat = new THREE.LineBasicMaterial({
        color: style.outlineColor,
        transparent: true,
        opacity: style.outlineOpacity,
        depthWrite: false,
      });
      const outline = new THREE.LineSegments(outlineGeo, outlineMat);
      outline.name = 'boundary-port-outline';
      outline.renderOrder = 5;
      portGroup.add(outline);
    } else if (meshGeo) {
      const edgeGeo = new THREE.EdgesGeometry(meshGeo, 18);
      if ((edgeGeo.getAttribute('position')?.count ?? 0) > 0) {
        const outlineMat = new THREE.LineBasicMaterial({
          color: style.outlineColor,
          transparent: true,
          opacity: style.outlineOpacity,
          depthWrite: false,
        });
        const outline = new THREE.LineSegments(edgeGeo, outlineMat);
        outline.name = 'boundary-port-outline';
        outline.renderOrder = 5;
        portGroup.add(outline);
      } else {
        edgeGeo.dispose();
      }
    }

    const arrowGroup = buildPortArrow(
      port.arrow,
      style.arrowColor,
      style.arrowOpacity,
      scale,
      origin
    );
    if (arrowGroup) {
      portGroup.add(arrowGroup);
    }

    if (portGroup.children.length > 0) {
      root.add(portGroup);
    }
  }

  return root;
}

/** Dispose every BufferGeometry, Material, and Texture owned by a boundary-ports group. */
export function disposeBoundaryPortsGroup(group: THREE.Group): void {
  group.traverse((object) => {
    const renderable = object as THREE.Mesh | THREE.LineSegments;
    renderable.geometry?.dispose();
    if (renderable.material) {
      const materials = Array.isArray(renderable.material)
        ? renderable.material
        : [renderable.material];
      for (const material of materials) {
        (material as THREE.SpriteMaterial).map?.dispose();
        material.dispose();
      }
    }
  });
  group.clear();
}

const immutableMeshHashes = new WeakMap<readonly unknown[], number>();
const coordinate = new Float64Array(1);
const words = new Uint32Array(coordinate.buffer);

// Hash both words, including fractional metres. Only memoize deeply frozen
// payloads: editable arrays can change in place without changing their length.
function meshHash(values?: readonly unknown[] | null): number | undefined {
  if (!values) return undefined;
  const cached = immutableMeshHashes.get(values);
  if (cached !== undefined) return cached;
  let immutable = Object.isFrozen(values);
  let hash = Math.imul(0x811c9dc5 ^ values.length, 0x01000193);
  for (const value of values) {
    if (Array.isArray(value)) {
      hash = Math.imul(hash ^ meshHash(value)!, 0x01000193);
      immutable &&= immutableMeshHashes.has(value);
    } else {
      coordinate[0] = Number(value);
      hash = Math.imul(hash ^ words[0], 0x01000193);
      hash = Math.imul(hash ^ words[1], 0x01000193);
    }
  }
  if (immutable) immutableMeshHashes.set(values, hash);
  return hash;
}

/** Compact deterministic fingerprint for change detection across simulation frames. */
export function boundaryPortsFingerprint(
  ports: readonly BoundaryPort[] | undefined | null,
  scale: number | undefined
): string {
  if (!ports || !Array.isArray(ports) || ports.length === 0 || scale === undefined) return '';
  const portList: readonly BoundaryPort[] = ports;
  return JSON.stringify({
    scale,
    ports: portList.map((p) => ({
      id: p.id,
      role: p.role,
      placement: p.placement,
      plane: p.plane,
      shape: p.shape,
      mode: p.mode,
      center: p.center_m,
      bounds: p.bounds_m,
      arrow: p.arrow,
      normal: p.normal,
      vertices: meshHash(p.mesh?.vertices),
      verticesMm: meshHash(p.mesh?.vertices_mm),
      triangles: meshHash(p.mesh?.triangles),
      outline: meshHash(p.mesh?.outline_segments),
      outlineMm: meshHash(p.mesh?.outline_segments_mm),
    })),
  });
}
