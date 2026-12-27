import * as THREE from 'three';

export interface GridSectionSliceInput {
  kind?: string;
  axes_m?: { x: number[]; y: number[]; z: number[] };
  leafBoxes?: Float32Array | ArrayLike<number> | null;
  edges?: ArrayLike<number> | null;
  edgeScale: number;
  origin?: readonly number[];
  axisIndex: 0 | 1 | 2;
  coord: number;
  maxSegments?: number;
}

function quantizeCoord(value: number, invTol: number): number {
  return Math.round(value * invTol);
}

/**
 * Builds a crisp 2D cross-section wireframe LineSegments geometry lying exactly
 * on the section plane `axisIndex = coord`.
 *
 * - For leaf-box representations (`leafBoxes`: packed [lx, ly, lz, sx, sy, sz] * N_leaf),
 *   performs a single-topology O(N_leaf) scan to emit all 4 exact rectangle edges of every
 *   intersected leaf with zero hard truncation.
 * - For structured/rectilinear/uniform grids (`axes_m`), emits the exact 2D grid
 *   on the cut plane directly from `axes_m` (solving hollow outer-shell artifacts).
 * - For legacy unstructured edge wireframes (`edges`), uses pierced-corner projection.
 */
export function buildGridSectionSliceGeometry(
  input: GridSectionSliceInput
): THREE.BufferGeometry | null {
  const { axes_m, leafBoxes, edges, edgeScale, origin, axisIndex, coord, maxSegments } = input;
  const uAxis = ((axisIndex + 1) % 3) as 0 | 1 | 2;
  const vAxis = ((axisIndex + 2) % 3) as 0 | 1 | 2;
  const ox = origin?.[0] ?? 0;
  const oy = origin?.[1] ?? 0;
  const oz = origin?.[2] ?? 0;
  const originArr = [ox, oy, oz];

  // 0. Exact 100% lossless leaf-box slice (octree and zero-level uniform/orthogonal grids)
  if (leafBoxes && leafBoxes.length >= 6) {
    const leafCount = Math.floor(leafBoxes.length / 6);
    const oC = originArr[axisIndex]!;
    const oU = originArr[uAxis]!;
    const oV = originArr[vAxis]!;

    // Pass 1: count intersecting leaves so we allocate an exact-size Float32Array without GC churn.
    let hitCount = 0;
    for (let i = 0; i < leafCount; i += 1) {
      const base = i * 6;
      const cSize = leafBoxes[base + 3 + axisIndex]! * edgeScale;
      if (cSize <= 0) continue;
      const cMin = leafBoxes[base + axisIndex]! * edgeScale - oC;
      const cMax = cMin + cSize;
      const tol = Math.max(cSize * 1e-5, 1e-9);
      if (coord >= cMin - tol && coord <= cMax + tol) {
        hitCount += 1;
      }
    }
    if (hitCount === 0) return null;

    // Pass 2: emit exact 4 rectangle segments (8 vertices = 24 floats) per intersected leaf.
    const positions = new Float32Array(hitCount * 24);
    let ptr = 0;
    for (let i = 0; i < leafCount; i += 1) {
      const base = i * 6;
      const cSize = leafBoxes[base + 3 + axisIndex]! * edgeScale;
      if (cSize <= 0) continue;
      const cMin = leafBoxes[base + axisIndex]! * edgeScale - oC;
      const cMax = cMin + cSize;
      const tol = Math.max(cSize * 1e-5, 1e-9);
      if (coord < cMin - tol || coord > cMax + tol) continue;

      const u0 = leafBoxes[base + uAxis]! * edgeScale - oU;
      const u1 = u0 + leafBoxes[base + 3 + uAxis]! * edgeScale;
      const v0 = leafBoxes[base + vAxis]! * edgeScale - oV;
      const v1 = v0 + leafBoxes[base + 3 + vAxis]! * edgeScale;

      // Edge 1: (u0, v0) -> (u1, v0)
      positions[ptr + axisIndex] = coord;
      positions[ptr + uAxis] = u0;
      positions[ptr + vAxis] = v0;
      positions[ptr + 3 + axisIndex] = coord;
      positions[ptr + 3 + uAxis] = u1;
      positions[ptr + 3 + vAxis] = v0;
      ptr += 6;

      // Edge 2: (u1, v0) -> (u1, v1)
      positions[ptr + axisIndex] = coord;
      positions[ptr + uAxis] = u1;
      positions[ptr + vAxis] = v0;
      positions[ptr + 3 + axisIndex] = coord;
      positions[ptr + 3 + uAxis] = u1;
      positions[ptr + 3 + vAxis] = v1;
      ptr += 6;

      // Edge 3: (u1, v1) -> (u0, v1)
      positions[ptr + axisIndex] = coord;
      positions[ptr + uAxis] = u1;
      positions[ptr + vAxis] = v1;
      positions[ptr + 3 + axisIndex] = coord;
      positions[ptr + 3 + uAxis] = u0;
      positions[ptr + 3 + vAxis] = v1;
      ptr += 6;

      // Edge 4: (u0, v1) -> (u0, v0)
      positions[ptr + axisIndex] = coord;
      positions[ptr + uAxis] = u0;
      positions[ptr + vAxis] = v1;
      positions[ptr + 3 + axisIndex] = coord;
      positions[ptr + 3 + uAxis] = u0;
      positions[ptr + 3 + vAxis] = v0;
      ptr += 6;
    }

    const geom = new THREE.BufferGeometry();
    geom.setAttribute('position', new THREE.BufferAttribute(positions, 3));
    return geom;
  }

  const effectiveMaxSegments = maxSegments ?? Number.POSITIVE_INFINITY;

  // 1. Structured / rectilinear / uniform grid via axes_m
  if (
    axes_m &&
    axes_m.x.length >= 2 &&
    axes_m.y.length >= 2 &&
    axes_m.z.length >= 2 &&
    input.kind !== 'octree'
  ) {
    const oC = originArr[axisIndex]!;
    const oU = originArr[uAxis]!;
    const oV = originArr[vAxis]!;
    const axes = [axes_m.x, axes_m.y, axes_m.z];
    const cAxis = axes[axisIndex];
    const cMin = cAxis[0]! * edgeScale - oC;
    const cMax = cAxis[cAxis.length - 1]! * edgeScale - oC;
    const span = Math.max(Math.abs(cMax - cMin), 1e-9);
    if (coord < Math.min(cMin, cMax) - span * 1e-4 || coord > Math.max(cMin, cMax) + span * 1e-4) {
      return null;
    }

    const uVals = axes[uAxis];
    const vVals = axes[vAxis];
    const u0 = uVals[0]! * edgeScale - oU;
    const u1 = uVals[uVals.length - 1]! * edgeScale - oU;
    const v0 = vVals[0]! * edgeScale - oV;
    const v1 = vVals[vVals.length - 1]! * edgeScale - oV;

    const totalLines = uVals.length + vVals.length;
    const stride =
      Number.isFinite(effectiveMaxSegments) && totalLines > effectiveMaxSegments
        ? Math.ceil(totalLines / effectiveMaxSegments)
        : 1;
    const positions: number[] = [];

    const pushLine = (ua: number, va: number, ub: number, vb: number) => {
      const p0 = [0, 0, 0];
      const p1 = [0, 0, 0];
      p0[axisIndex] = coord;
      p0[uAxis] = ua;
      p0[vAxis] = va;
      p1[axisIndex] = coord;
      p1[uAxis] = ub;
      p1[vAxis] = vb;
      positions.push(p0[0], p0[1], p0[2], p1[0], p1[1], p1[2]);
    };

    for (let i = 0; i < uVals.length; i += stride) {
      const u = uVals[i]! * edgeScale - oU;
      pushLine(u, v0, u, v1);
    }
    if ((uVals.length - 1) % stride !== 0) {
      const u = uVals[uVals.length - 1]! * edgeScale - oU;
      pushLine(u, v0, u, v1);
    }
    for (let j = 0; j < vVals.length; j += stride) {
      const v = vVals[j]! * edgeScale - oV;
      pushLine(u0, v, u1, v);
    }
    if ((vVals.length - 1) % stride !== 0) {
      const v = vVals[vVals.length - 1]! * edgeScale - oV;
      pushLine(u0, v, u1, v);
    }

    if (positions.length === 0) return null;
    const geom = new THREE.BufferGeometry();
    geom.setAttribute('position', new THREE.Float32BufferAttribute(positions, 3));
    return geom;
  }

  // 2. Octree / arbitrary axis-aligned edge wireframe
  if (!edges || edges.length < 6) return null;
  const segCount = Math.floor(edges.length / 6);
  const oC = originArr[axisIndex]!;
  const oU = originArr[uAxis]!;
  const oV = originArr[vAxis]!;

  // Estimate scene span for adaptive tolerance
  let minVal = Infinity;
  let maxVal = -Infinity;
  const sampleStep = Math.max(1, Math.floor(segCount / 512));
  for (let s = 0; s < segCount; s += sampleStep) {
    const base = s * 6;
    const ca = edges[base + axisIndex]! * edgeScale - oC;
    const cb = edges[base + 3 + axisIndex]! * edgeScale - oC;
    if (ca < minVal) minVal = ca;
    if (ca > maxVal) maxVal = ca;
    if (cb < minVal) minVal = cb;
    if (cb > maxVal) maxVal = cb;
  }
  const extent = Number.isFinite(maxVal - minVal) ? Math.max(maxVal - minVal, 1e-6) : 1;
  const tol = extent * 1e-4;
  const invTol = 1 / Math.max(tol, 1e-9);

  // Pass 1: find all axis-parallel edges piercing `coord` and record their (cMin, cMax) intervals per (u, v)
  const piercedIntervals = new Map<string, number[]>();
  const keyUV = (u: number, v: number) => `${quantizeCoord(u, invTol)}:${quantizeCoord(v, invTol)}`;

  for (let s = 0; s < segCount; s += 1) {
    const base = s * 6;
    const ac = edges[base + axisIndex]! * edgeScale - oC;
    const bc = edges[base + 3 + axisIndex]! * edgeScale - oC;
    const dc = Math.abs(bc - ac);
    if (dc <= tol) continue;

    const cLow = ac < bc ? ac : bc;
    const cHigh = ac < bc ? bc : ac;
    if (coord < cLow - tol || coord > cHigh + tol) continue;

    const au = edges[base + uAxis]! * edgeScale - oU;
    const av = edges[base + vAxis]! * edgeScale - oV;
    const bu = edges[base + 3 + uAxis]! * edgeScale - oU;
    const bv = edges[base + 3 + vAxis]! * edgeScale - oV;
    if (Math.abs(bu - au) > tol || Math.abs(bv - av) > tol) continue;

    const k = keyUV(au, av);
    let list = piercedIntervals.get(k);
    if (!list) {
      list = [];
      piercedIntervals.set(k, list);
    }
    list.push(cLow, cHigh);
  }

  // Pass 2: collect in-plane edges on `coord`, plus projected edges connecting pierced corners at matching cLow/cHigh
  const emitted = new Set<string>();
  const positions: number[] = [];

  const matchesPiercedLevel = (list: number[] | undefined, cVal: number): boolean => {
    if (!list) return false;
    for (let i = 0; i < list.length; i += 1) {
      if (Math.abs(list[i]! - cVal) <= tol * 2) return true;
    }
    return false;
  };

  const tryEmit = (ua: number, va: number, ub: number, vb: number) => {
    if (Number.isFinite(effectiveMaxSegments) && positions.length / 6 >= effectiveMaxSegments) return;
    const qa = `${quantizeCoord(ua, invTol)},${quantizeCoord(va, invTol)}`;
    const qb = `${quantizeCoord(ub, invTol)},${quantizeCoord(vb, invTol)}`;
    if (qa === qb) return;
    const edgeKey = qa < qb ? `${qa}|${qb}` : `${qb}|${qa}`;
    if (emitted.has(edgeKey)) return;
    emitted.add(edgeKey);

    const p0 = [0, 0, 0];
    const p1 = [0, 0, 0];
    p0[axisIndex] = coord;
    p0[uAxis] = ua;
    p0[vAxis] = va;
    p1[axisIndex] = coord;
    p1[uAxis] = ub;
    p1[vAxis] = vb;
    positions.push(p0[0], p0[1], p0[2], p1[0], p1[1], p1[2]);
  };

  for (let s = 0; s < segCount; s += 1) {
    const base = s * 6;
    const ac = edges[base + axisIndex]! * edgeScale - oC;
    const bc = edges[base + 3 + axisIndex]! * edgeScale - oC;
    if (Math.abs(bc - ac) > tol) continue; // not parallel to the cut plane

    const au = edges[base + uAxis]! * edgeScale - oU;
    const av = edges[base + vAxis]! * edgeScale - oV;
    const bu = edges[base + 3 + uAxis]! * edgeScale - oU;
    const bv = edges[base + 3 + vAxis]! * edgeScale - oV;

    if (Math.abs(ac - coord) <= tol * 2) {
      tryEmit(au, av, bu, bv);
      continue;
    }

    if (piercedIntervals.size === 0) continue;
    const listA = piercedIntervals.get(keyUV(au, av));
    if (!listA) continue;
    const listB = piercedIntervals.get(keyUV(bu, bv));
    if (!listB) continue;
    if (matchesPiercedLevel(listA, ac) && matchesPiercedLevel(listB, ac)) {
      tryEmit(au, av, bu, bv);
    }
  }

  if (positions.length === 0) return null;
  const geom = new THREE.BufferGeometry();
  geom.setAttribute('position', new THREE.Float32BufferAttribute(positions, 3));
  return geom;
}

export function createGridSectionSliceMaterial(isDark: boolean): THREE.LineBasicMaterial {
  return new THREE.LineBasicMaterial({
    color: isDark ? 0x29ffa4 : 0x008f53,
    transparent: true,
    opacity: isDark ? 0.88 : 0.92,
    depthWrite: false,
  });
}
