import * as THREE from 'three';

export const SECTION_CAP_RENDER_ORDER_BASE = 100;
export const SECTION_PHASE_CAP_RENDER_ORDER_BASE = 120;
export const SECTION_RIGID_CAP_RENDER_ORDER_BASE = 200;
export const SECTION_SLICE_RENDER_ORDER = 910;
export const SECTION_GUIDE_RENDER_ORDER = 920;

const UNIT_Z = new THREE.Vector3(0, 0, 1);
const _scratchCenter = new THREE.Vector3();
const _scratchSize = new THREE.Vector3();
const _scratchNegNormal = new THREE.Vector3();

export interface SectionCapAppearance {
  color: number | THREE.Color;
  roughness?: number;
  metalness?: number;
  lighting?: boolean;
}

export interface ColorGroupedIndices {
  colorHex: number;
  indices: Uint32Array;
}

export interface ClosedBodyCapGroupInput {
  rawIndices: ArrayLike<number>;
  positions?: ArrayLike<number>;
  triColors: ArrayLike<number>;
  bodyKeys: ArrayLike<string>;
  faceIds?: ArrayLike<string>;
  hiddenBodyIds?: ReadonlySet<string>;
  hiddenFaceIds?: ReadonlySet<string>;
}

/**
 * Partition closed-body CAD triangles into color-batched index buffers while strictly
 * preserving each closed topological manifold (`bodyKey`) as an indivisible unit:
 * - Never splits a single closed body across multiple stencil entries (preserving
 *   multi-colored face bodies under `by_geometry` and inner through-hole walls such as
 *   `rectangular_through_hole_plate` under `by_modeling` so `IncrementWrap` / `DecrementWrap`
 *   cancel out holes and closed shells accurately).
 * - Skips any `bodyKey` that is hidden (`hiddenBodyIds`) or partially opened by hiding
 *   one or more of its faces (`hiddenFaceIds`), preventing open-manifold stencil leaks.
 * - Extracts each intact body's dominant color (surface-area weighted when `positions`
 *   are provided, otherwise triangle-count weighted) and batches bodies sharing the same
 *   dominant color into a single `ColorGroupedIndices` entry.
 */
export function buildClosedBodyColorGroupedIndices(
  input: ClosedBodyCapGroupInput
): ColorGroupedIndices[] {
  const { rawIndices, positions, triColors, bodyKeys, faceIds, hiddenBodyIds, hiddenFaceIds } =
    input;
  const triCount = Math.min(
    Math.floor(rawIndices.length / 3),
    triColors.length,
    bodyKeys.length
  );
  if (triCount <= 0) return [];

  const hasHiddenBodies = Boolean(hiddenBodyIds && hiddenBodyIds.size > 0);
  const hasHiddenFaces = Boolean(hiddenFaceIds && hiddenFaceIds.size > 0 && faceIds);
  const hasPositions = Boolean(positions && positions.length >= 3);

  interface BodyAccum {
    broken: boolean;
    triCount: number;
    firstColor: number;
    firstWeight: number;
    colorWeights: Map<number, number> | null;
  }

  const bodyStats = new Map<string, BodyAccum>();

  for (let t = 0; t < triCount; t += 1) {
    const bodyKey = bodyKeys[t] || 'body:0';
    let stat = bodyStats.get(bodyKey);
    if (!stat) {
      stat = {
        broken: hasHiddenBodies ? hiddenBodyIds!.has(bodyKey) : false,
        triCount: 0,
        firstColor: 0,
        firstWeight: 0,
        colorWeights: null,
      };
      bodyStats.set(bodyKey, stat);
    }
    if (stat.broken) continue;

    if (hasHiddenFaces) {
      const faceId = faceIds![t];
      if (faceId != null && hiddenFaceIds!.has(faceId)) {
        stat.broken = true;
        stat.triCount = 0;
        stat.colorWeights = null;
        continue;
      }
    }

    let weight = 1;
    if (hasPositions) {
      const base = t * 3;
      const i0 = rawIndices[base]! * 3;
      const i1 = rawIndices[base + 1]! * 3;
      const i2 = rawIndices[base + 2]! * 3;
      if (
        i0 + 2 < positions!.length &&
        i1 + 2 < positions!.length &&
        i2 + 2 < positions!.length
      ) {
        const ax = positions![i1]! - positions![i0]!;
        const ay = positions![i1 + 1]! - positions![i0 + 1]!;
        const az = positions![i1 + 2]! - positions![i0 + 2]!;
        const bx = positions![i2]! - positions![i0]!;
        const by = positions![i2 + 1]! - positions![i0 + 1]!;
        const bz = positions![i2 + 2]! - positions![i0 + 2]!;
        const cx = ay * bz - az * by;
        const cy = az * bx - ax * bz;
        const cz = ax * by - ay * bx;
        const doubleArea = Math.sqrt(cx * cx + cy * cy + cz * cz);
        if (doubleArea > 0 && Number.isFinite(doubleArea)) {
          weight = doubleArea;
        }
      }
    }

    const hex = triColors[t]!;
    if (stat.triCount === 0) {
      stat.triCount = 1;
      stat.firstColor = hex;
      stat.firstWeight = weight;
    } else {
      stat.triCount += 1;
      if (stat.colorWeights === null) {
        if (hex === stat.firstColor) {
          stat.firstWeight += weight;
        } else {
          stat.colorWeights = new Map<number, number>([
            [stat.firstColor, stat.firstWeight],
            [hex, weight],
          ]);
        }
      } else {
        stat.colorWeights.set(hex, (stat.colorWeights.get(hex) ?? 0) + weight);
      }
    }
  }

  const intactBodyColor = new Map<string, number>();
  const colorTriCounts = new Map<number, number>();
  for (const [bodyKey, stat] of bodyStats) {
    if (stat.broken || stat.triCount === 0) continue;
    let dominantHex = stat.firstColor;
    if (stat.colorWeights !== null) {
      let bestWeight = -1;
      for (const [hex, w] of stat.colorWeights) {
        if (w > bestWeight) {
          bestWeight = w;
          dominantHex = hex;
        }
      }
    }
    intactBodyColor.set(bodyKey, dominantHex);
    colorTriCounts.set(dominantHex, (colorTriCounts.get(dominantHex) ?? 0) + stat.triCount);
  }

  if (colorTriCounts.size === 0) return [];

  const buckets = new Map<number, { indices: Uint32Array; ptr: number }>();
  const groups: ColorGroupedIndices[] = [];
  for (const [colorHex, count] of colorTriCounts) {
    const indices = new Uint32Array(count * 3);
    buckets.set(colorHex, { indices, ptr: 0 });
    groups.push({ colorHex, indices });
  }

  for (let t = 0; t < triCount; t += 1) {
    const bodyKey = bodyKeys[t] || 'body:0';
    const dominantHex = intactBodyColor.get(bodyKey);
    if (dominantHex === undefined) continue;
    const bucket = buckets.get(dominantHex)!;
    const srcBase = t * 3;
    bucket.indices[bucket.ptr++] = rawIndices[srcBase]!;
    bucket.indices[bucket.ptr++] = rawIndices[srcBase + 1]!;
    bucket.indices[bucket.ptr++] = rawIndices[srcBase + 2]!;
  }

  return groups;
}

/**
 * Partition visible triangle indices by resolved hex color so multi-part CAD
 * assemblies cap each solid component in its own material/part color.
 * Two-pass allocation minimizes GC churn even on 500+ part assemblies.
 */
export function buildColorGroupedTriangleIndices(
  rawIndices: ArrayLike<number>,
  triColors: ArrayLike<number>,
  visibleRawTriangles?: ArrayLike<number>
): ColorGroupedIndices[] {
  const count = visibleRawTriangles ? visibleRawTriangles.length : triColors.length;
  if (count === 0) return [];

  const counts = new Map<number, number>();
  for (let i = 0; i < count; i += 1) {
    const rawTri = visibleRawTriangles ? visibleRawTriangles[i]! : i;
    const hex = triColors[rawTri]!;
    counts.set(hex, (counts.get(hex) ?? 0) + 1);
  }

  const buckets = new Map<number, { indices: Uint32Array; ptr: number }>();
  const groups: ColorGroupedIndices[] = [];
  for (const [colorHex, triCount] of counts) {
    const indices = new Uint32Array(triCount * 3);
    buckets.set(colorHex, { indices, ptr: 0 });
    groups.push({ colorHex, indices });
  }

  for (let i = 0; i < count; i += 1) {
    const rawTri = visibleRawTriangles ? visibleRawTriangles[i]! : i;
    const hex = triColors[rawTri]!;
    const bucket = buckets.get(hex)!;
    const srcBase = rawTri * 3;
    bucket.indices[bucket.ptr++] = rawIndices[srcBase]!;
    bucket.indices[bucket.ptr++] = rawIndices[srcBase + 1]!;
    bucket.indices[bucket.ptr++] = rawIndices[srcBase + 2]!;
  }

  return groups;
}

/**
 * Creates a lightweight sub-indexed BufferGeometry sharing the parent's GPU
 * position attribute without duplicating vertex buffers.
 */
export function createSharedPositionSubGeometry(
  sourceGeometry: THREE.BufferGeometry,
  indices: Uint32Array
): THREE.BufferGeometry {
  const sub = new THREE.BufferGeometry();
  const posAttr = sourceGeometry.getAttribute('position');
  if (posAttr) {
    sub.setAttribute('position', posAttr);
  }
  sub.setIndex(new THREE.BufferAttribute(indices, 1));
  return sub;
}

/**
 * Safely disposes a sub-indexed geometry without freeing the borrowed parent
 * `position` GPU buffer in WebGLGeometries.
 */
export function disposeSharedPositionSubGeometry(geometry: THREE.BufferGeometry): void {
  geometry.deleteAttribute('position');
  geometry.dispose();
}

function createCapMaterial(
  appearance: SectionCapAppearance
): THREE.MeshStandardMaterial | THREE.MeshBasicMaterial {
  const color =
    appearance.color instanceof THREE.Color
      ? appearance.color.clone()
      : new THREE.Color(appearance.color);
  const common = {
    color,
    side: THREE.DoubleSide,
    polygonOffset: true,
    polygonOffsetFactor: 1,
    polygonOffsetUnits: 1,
    depthTest: true,
    depthWrite: true,
    colorWrite: true,
    stencilWrite: true,
    stencilFunc: THREE.NotEqualStencilFunc,
    stencilRef: 0,
    stencilFail: THREE.ZeroStencilOp,
    stencilZFail: THREE.ZeroStencilOp,
    stencilZPass: THREE.ZeroStencilOp,
  };
  if (appearance.lighting === false) {
    return new THREE.MeshBasicMaterial(common);
  }
  return new THREE.MeshStandardMaterial({
    ...common,
    roughness: appearance.roughness ?? 0.62,
    metalness: appearance.metalness ?? 0.14,
  });
}

function createStencilPassMaterial(
  side: THREE.Side,
  zPassOp: THREE.StencilOp,
  clippingPlanes: THREE.Plane[]
): THREE.MeshBasicMaterial {
  return new THREE.MeshBasicMaterial({
    side,
    depthTest: false,
    depthWrite: false,
    colorWrite: false,
    stencilWrite: true,
    stencilFunc: THREE.AlwaysStencilFunc,
    stencilFail: THREE.KeepStencilOp,
    stencilZFail: THREE.KeepStencilOp,
    stencilZPass: zPassOp,
    clippingPlanes,
  });
}

/**
 * Single closed solid (or single color group) hardware stencil cap triplet:
 *   1. BackSide stencil IncrementWrap (depthTest: false, colorWrite: false)
 *   2. FrontSide stencil DecrementWrap (depthTest: false, colorWrite: false)
 *   3. Cap quad on section plane (stencilFunc: NotEqual 0, all ops -> Zero)
 *
 * Clearing stencil to 0 on every pixel inside pass 3 guarantees zero cross-talk
 * between multiple solid components or color groups rendered back-to-back.
 */
export class SectionStencilCapEntry {
  readonly group = new THREE.Group();
  readonly backMesh: THREE.Mesh;
  readonly frontMesh: THREE.Mesh;
  readonly capMesh: THREE.Mesh;
  readonly backMaterial: THREE.MeshBasicMaterial;
  readonly frontMaterial: THREE.MeshBasicMaterial;
  capMaterial: THREE.MeshStandardMaterial | THREE.MeshBasicMaterial;

  private readonly sourceGeometry: THREE.BufferGeometry;
  private readonly ownsSubGeometry: boolean;
  private lighting: boolean;
  private roughness: number;
  private metalness: number;
  private disposed = false;

  constructor(params: {
    geometry: THREE.BufferGeometry;
    capPlaneGeometry: THREE.PlaneGeometry;
    clippingPlanes: THREE.Plane[];
    appearance: SectionCapAppearance;
    renderOrderBase: number;
    ownsSubGeometry?: boolean;
  }) {
    this.sourceGeometry = params.geometry;
    this.ownsSubGeometry = Boolean(params.ownsSubGeometry);
    this.lighting = params.appearance.lighting !== false;
    this.roughness = params.appearance.roughness ?? 0.62;
    this.metalness = params.appearance.metalness ?? 0.14;

    this.backMaterial = createStencilPassMaterial(
      THREE.BackSide,
      THREE.IncrementWrapStencilOp,
      params.clippingPlanes
    );
    this.frontMaterial = createStencilPassMaterial(
      THREE.FrontSide,
      THREE.DecrementWrapStencilOp,
      params.clippingPlanes
    );
    this.capMaterial = createCapMaterial(params.appearance);

    this.backMesh = new THREE.Mesh(this.sourceGeometry, this.backMaterial);
    this.frontMesh = new THREE.Mesh(this.sourceGeometry, this.frontMaterial);
    this.capMesh = new THREE.Mesh(params.capPlaneGeometry, this.capMaterial);

    this.backMesh.name = 'section-stencil-back';
    this.frontMesh.name = 'section-stencil-front';
    this.capMesh.name = 'section-stencil-cap';

    this.backMesh.frustumCulled = false;
    this.frontMesh.frustumCulled = false;
    this.capMesh.frustumCulled = false;

    this.backMesh.userData = { isSectionStencilCap: true };
    this.frontMesh.userData = { isSectionStencilCap: true };
    this.capMesh.userData = { isSectionStencilCap: true };

    this.group.name = 'section-stencil-entry';
    this.group.userData = { isSectionStencilCap: true };
    this.setRenderOrderBase(params.renderOrderBase);
    this.group.add(this.backMesh, this.frontMesh, this.capMesh);
  }

  setRenderOrderBase(base: number): void {
    this.backMesh.renderOrder = base;
    this.frontMesh.renderOrder = base + 1;
    this.capMesh.renderOrder = base + 2;
  }

  setVisible(visible: boolean): void {
    this.group.visible = visible;
  }

  /** Synchronize stencil meshes with a moving rigid body's transform matrix. */
  syncTransformMatrix(matrix: THREE.Matrix4): void {
    this.backMesh.matrixAutoUpdate = false;
    this.frontMesh.matrixAutoUpdate = false;
    this.backMesh.matrix.copy(matrix);
    this.frontMesh.matrix.copy(matrix);
    this.backMesh.matrixWorldNeedsUpdate = true;
    this.frontMesh.matrixWorldNeedsUpdate = true;
  }

  /** Zero-allocation update of cap quad pose to lie flush on `plane`. */
  updateCapPose(plane: THREE.Plane, center: THREE.Vector3, extent: number): void {
    plane.projectPoint(center, this.capMesh.position);
    _scratchNegNormal.copy(plane.normal).negate();
    const lenSq = _scratchNegNormal.lengthSq();
    if (lenSq > 1e-12) {
      _scratchNegNormal.multiplyScalar(1 / Math.sqrt(lenSq));
      this.capMesh.quaternion.setFromUnitVectors(UNIT_Z, _scratchNegNormal);
    }
    this.capMesh.scale.set(extent, extent, 1);
    this.capMesh.updateMatrix();
    this.capMesh.matrixWorldNeedsUpdate = true;
  }

  updateAppearance(patch: Partial<SectionCapAppearance>): void {
    if (this.disposed) return;
    const nextLighting = patch.lighting !== undefined ? patch.lighting : this.lighting;
    if (patch.roughness !== undefined) this.roughness = patch.roughness;
    if (patch.metalness !== undefined) this.metalness = patch.metalness;

    if (nextLighting !== this.lighting) {
      this.lighting = nextLighting;
      const nextColor =
        patch.color !== undefined ? patch.color : this.capMaterial.color.clone();
      const prev = this.capMaterial;
      this.capMaterial = createCapMaterial({
        color: nextColor,
        roughness: this.roughness,
        metalness: this.metalness,
        lighting: this.lighting,
      });
      this.capMesh.material = this.capMaterial;
      prev.dispose();
      return;
    }

    if (patch.color !== undefined) {
      if (patch.color instanceof THREE.Color) {
        this.capMaterial.color.copy(patch.color);
      } else {
        this.capMaterial.color.setHex(patch.color);
      }
    }
    if (this.capMaterial instanceof THREE.MeshStandardMaterial) {
      this.capMaterial.roughness = this.roughness;
      this.capMaterial.metalness = this.metalness;
    }
  }

  dispose(): void {
    if (this.disposed) return;
    this.disposed = true;
    if (this.ownsSubGeometry) {
      disposeSharedPositionSubGeometry(this.sourceGeometry);
    }
    this.backMaterial.dispose();
    this.frontMaterial.dispose();
    this.capMaterial.dispose();
    this.group.clear();
  }
}

/**
 * Reusable zero-leak manager for one or more hardware stencil cross-section caps.
 * Mutates an internal `THREE.Plane` in place so dragging a section slider runs
 * at 60 FPS with zero allocations and zero shader recompilations.
 */
export class SectionStencilCapController {
  readonly group = new THREE.Group();
  readonly plane = new THREE.Plane();
  private readonly clippingPlanes: THREE.Plane[];
  private capPlaneGeometry: THREE.PlaneGeometry | null = new THREE.PlaneGeometry(1, 1);
  private readonly entries: SectionStencilCapEntry[] = [];
  private renderOrderBase: number;
  private disposed = false;

  constructor(renderOrderBase = SECTION_CAP_RENDER_ORDER_BASE) {
    this.renderOrderBase = renderOrderBase;
    this.clippingPlanes = [this.plane];
    this.group.name = 'section-stencil-caps';
    this.group.userData = { isSectionStencilCap: true };
  }

  get entryCount(): number {
    return this.entries.length;
  }

  getEntries(): readonly SectionStencilCapEntry[] {
    return this.entries;
  }

  private ensureCapPlaneGeometry(): THREE.PlaneGeometry {
    if (!this.capPlaneGeometry) {
      this.capPlaneGeometry = new THREE.PlaneGeometry(1, 1);
    }
    return this.capPlaneGeometry;
  }

  addSolid(
    geometry: THREE.BufferGeometry,
    appearance: SectionCapAppearance,
    options: { ownsSubGeometry?: boolean; matrix?: THREE.Matrix4 } = {}
  ): SectionStencilCapEntry {
    const base = this.renderOrderBase + this.entries.length * 3;
    const entry = new SectionStencilCapEntry({
      geometry,
      capPlaneGeometry: this.ensureCapPlaneGeometry(),
      clippingPlanes: this.clippingPlanes,
      appearance,
      renderOrderBase: base,
      ownsSubGeometry: options.ownsSubGeometry,
    });
    if (options.matrix) {
      entry.syncTransformMatrix(options.matrix);
    }
    this.entries.push(entry);
    this.group.add(entry.group);
    return entry;
  }

  addColorGroupedSolid(
    sourceGeometry: THREE.BufferGeometry,
    groups: readonly ColorGroupedIndices[],
    appearanceBase: Omit<SectionCapAppearance, 'color'> = {}
  ): SectionStencilCapEntry[] {
    const added: SectionStencilCapEntry[] = [];
    for (const grp of groups) {
      if (grp.indices.length === 0) continue;
      const subGeo = createSharedPositionSubGeometry(sourceGeometry, grp.indices);
      added.push(
        this.addSolid(
          subGeo,
          { ...appearanceBase, color: grp.colorHex },
          { ownsSubGeometry: true }
        )
      );
    }
    return added;
  }

  /** Zero-allocation plane + cap-quad pose sync during interactive section drags. */
  updatePlane(plane: THREE.Plane, bounds?: THREE.Box3 | null): void {
    this.plane.copy(plane);
    if (bounds && !bounds.isEmpty()) {
      bounds.getCenter(_scratchCenter);
      bounds.getSize(_scratchSize);
      const extent = Math.max(_scratchSize.length() * 2.5, 1);
      for (let i = 0; i < this.entries.length; i += 1) {
        this.entries[i]!.updateCapPose(this.plane, _scratchCenter, extent);
      }
    } else {
      _scratchCenter.set(0, 0, 0);
      for (let i = 0; i < this.entries.length; i += 1) {
        this.entries[i]!.updateCapPose(this.plane, _scratchCenter, 100);
      }
    }
  }

  setRenderOrderBase(base: number): void {
    this.renderOrderBase = base;
    for (let i = 0; i < this.entries.length; i += 1) {
      this.entries[i]!.setRenderOrderBase(base + i * 3);
    }
  }

  setLighting(lighting: boolean): void {
    for (let i = 0; i < this.entries.length; i += 1) {
      this.entries[i]!.updateAppearance({ lighting });
    }
  }

  setVisible(visible: boolean): void {
    this.group.visible = visible;
  }

  clear(): void {
    for (let i = 0; i < this.entries.length; i += 1) {
      this.entries[i]!.dispose();
    }
    this.entries.length = 0;
    this.group.clear();
  }

  dispose(): void {
    if (this.disposed) return;
    this.disposed = true;
    this.clear();
    this.capPlaneGeometry?.dispose();
    this.capPlaneGeometry = null;
  }
}
