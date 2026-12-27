import * as THREE from 'three';
import type { PointCloud } from './pointCloud';
import type { ParticlePoint } from './simulationClient';
import { FIELD_COLORS, getPalette, type PaletteId } from './viewerColors';
import type { ViewSettings } from './viewSettings';
import { particleVertex, particleSurface } from './particleShaders';
import {
  buildStratifiedPointIndex,
  DEFAULT_MAX_STRATIFIED_INDEX_COUNT,
  interactiveRadiusScale,
} from './interactiveLod';
import { computeFieldValidity, type PointCloudFieldValidity } from './particleMask';
import { sharedResultMemoryBudget } from './resultMemoryBudget';

/** Default value for variable-count GPU particle buffer reuse (calibrated by 5-pair A/B benchmark). */
export const DEFAULT_REUSE_VAR_PARTICLE_BUFFER = true;
const CAPACITY_GROWTH_FACTOR = 1.25;
const CAPACITY_SHRINK_WATERMARK = 0.4;
const CAPACITY_SHRINK_DELAY_FRAMES = 8;

// Reuse the canonical bit-reversed order. Only the ranks within each stratum
// depend on the current particle count, so no per-frame index array is needed.
const STRATA = buildStratifiedPointIndex(64);
class InteractiveIndex extends THREE.BufferAttribute {
  override count = 0; // Logical prefix length, independent of the allocated EBO.
  private sourceCount = 0;

  constructor() {
    super(new Uint32Array(DEFAULT_MAX_STRATIFIED_INDEX_COUNT), 1);
    this.setUsage(THREE.DynamicDrawUsage);
  }

  update(sourceCount: number) {
    if (sourceCount === this.sourceCount) return;
    this.sourceCount = sourceCount;
    const capacity = this.array.length;
    const stride = STRATA.length;
    const perStratum = Math.floor(capacity / stride);
    let cursor = 0;
    for (let s = 0; s < stride; s++) {
      const start = STRATA[s];
      const available = Math.ceil((sourceCount - start) / stride);
      const take = Math.min(available, perStratum + Number(s < capacity % stride));
      for (let i = 0; i < take; i++) {
        const rank = take === available ? i : Math.floor(i * (available - 1) / Math.max(1, take - 1));
        this.array[cursor++] = start + rank * stride;
      }
    }
    this.count = cursor;
    this.clearUpdateRanges();
    this.addUpdateRange(0, cursor);
    this.needsUpdate = true;
  }
}

/**
 * Resolve runtime switch `PARTICRAFT_REUSE_VAR_PARTICLE_BUFFER`.
 * Setting `0` / `false` immediately falls back to equal-length fast path + full rebuild on count change.
 */
export function isVariableParticleBufferReuseEnabled(): boolean {
  let raw: unknown;
  if (
    typeof process !== 'undefined' &&
    process?.env &&
    'PARTICRAFT_REUSE_VAR_PARTICLE_BUFFER' in process.env
  ) {
    raw = process.env.PARTICRAFT_REUSE_VAR_PARTICLE_BUFFER;
  }
  if (raw === undefined && typeof window !== 'undefined' && window.appConfig?.get) {
    raw = window.appConfig.get('PARTICRAFT_REUSE_VAR_PARTICLE_BUFFER');
  }
  if (raw === undefined && typeof globalThis !== 'undefined') {
    raw = (globalThis as Record<string, unknown>).__PARTICRAFT_REUSE_VAR_PARTICLE_BUFFER__;
  }
  if (raw === undefined || raw === null || raw === '') {
    return DEFAULT_REUSE_VAR_PARTICLE_BUFFER;
  }
  if (typeof raw === 'boolean') return raw;
  const normalized = String(raw).trim().toLowerCase();
  if (normalized === '0' || normalized === 'false' || normalized === 'off' || normalized === 'no') {
    return false;
  }
  if (normalized === '1' || normalized === 'true' || normalized === 'on' || normalized === 'yes') {
    return true;
  }
  return DEFAULT_REUSE_VAR_PARTICLE_BUFFER;
}

function createAttribute(
  array: Float32Array | Uint8Array,
  itemSize: number,
  dynamic: boolean
): THREE.BufferAttribute {
  const attr = new THREE.BufferAttribute(array, itemSize);
  if (dynamic) {
    attr.setUsage(THREE.DynamicDrawUsage);
  }
  return attr;
}

function updateGeometryBounds(
  geometry: THREE.BufferGeometry,
  cloud: PointCloud,
  activeCount: number
): void {
  const b = cloud.bounds;
  const hasFiniteBounds =
    activeCount > 0 &&
    Array.isArray(b) &&
    b.length >= 2 &&
    b[0].length >= 3 &&
    b[1].length >= 3 &&
    b[0].every(Number.isFinite) &&
    b[1].every(Number.isFinite) &&
    b[0][0] <= b[1][0] &&
    b[0][1] <= b[1][1] &&
    b[0][2] <= b[1][2];

  if (!geometry.boundingBox) {
    geometry.boundingBox = new THREE.Box3();
  }
  if (!geometry.boundingSphere) {
    geometry.boundingSphere = new THREE.Sphere();
  }
  if (hasFiniteBounds) {
    // Guard against world-space `cloud.bounds` paired with origin-shifted local `cloud.positions`.
    let boundsMatchPositions = true;
    if (cloud.positions.length >= 3) {
      const px = cloud.positions[0]!;
      const py = cloud.positions[1]!;
      const pz = cloud.positions[2]!;
      if (Number.isFinite(px) && Number.isFinite(py) && Number.isFinite(pz)) {
        const span = Math.max(
          b[1][0] - b[0][0],
          b[1][1] - b[0][1],
          b[1][2] - b[0][2],
          1
        );
        const margin = span * 2 + 10;
        if (
          px < b[0][0] - margin ||
          px > b[1][0] + margin ||
          py < b[0][1] - margin ||
          py > b[1][1] + margin ||
          pz < b[0][2] - margin ||
          pz > b[1][2] + margin
        ) {
          boundsMatchPositions = false;
        }
      }
    }
    if (boundsMatchPositions) {
      geometry.boundingBox.min.set(b[0][0], b[0][1], b[0][2]);
      geometry.boundingBox.max.set(b[1][0], b[1][1], b[1][2]);
      geometry.boundingBox.getBoundingSphere(geometry.boundingSphere);
      return;
    }
  }
  geometry.boundingBox.makeEmpty();
  const limit = Math.min(activeCount, Math.floor(cloud.positions.length / 3));
  const pos = cloud.positions;
  for (let i = 0; i < limit; i++) {
    const o = i * 3;
    const x = pos[o];
    const y = pos[o + 1];
    const z = pos[o + 2];
    if (Number.isFinite(x) && Number.isFinite(y) && Number.isFinite(z)) {
      if (x < geometry.boundingBox.min.x) geometry.boundingBox.min.x = x;
      if (y < geometry.boundingBox.min.y) geometry.boundingBox.min.y = y;
      if (z < geometry.boundingBox.min.z) geometry.boundingBox.min.z = z;
      if (x > geometry.boundingBox.max.x) geometry.boundingBox.max.x = x;
      if (y > geometry.boundingBox.max.y) geometry.boundingBox.max.y = y;
      if (z > geometry.boundingBox.max.z) geometry.boundingBox.max.z = z;
    }
  }
  if (geometry.boundingBox.isEmpty()) {
    geometry.boundingSphere.set(new THREE.Vector3(0, 0, 0), 0);
  } else {
    geometry.boundingBox.getBoundingSphere(geometry.boundingSphere);
  }
}

/** Sphere impostors: one GPU point per particle, depth-tested shading with multi-stop palettes. */
export class ParticleCloudLayer {
  readonly mesh: THREE.Points;
  private _count: number;
  private _capacity: number;
  private lowWatermarkStreak = 0;
  private validTailHighWater = 0;
  private pendingTailClearEnd = 0;
  private material: THREE.ShaderMaterial;
  private shadowMaterial: THREE.ShaderMaterial;
  private fields: Record<string, Float32Array>;
  private fieldValidity: Record<string, PointCloudFieldValidity>;
  private readonly _drawSize = new THREE.Vector2();
  private positionScratch: Float32Array | null = null;
  private scalarScratch: Float32Array;
  private presentScratch: Uint8Array;
  private mask: 'empty' | 'full' | 'mixed' = 'empty';
  private cloudVersion = 0;
  private uploadedCloudVersion = -1;
  private uploadedFieldKey: string | null = null;
  private baseDisplayRadius: number;
  private baseCastShadow = false;
  private baseOutline = false;
  private interactiveDrawCount: number | null = null;
  private interactiveSuspendEffects = false;
  private stratifiedIndex: InteractiveIndex | null = null;
  readonly radius: number;

  get count(): number {
    return this._count;
  }

  get allocatedCapacity(): number {
    return this._capacity;
  }

  constructor(cloud: PointCloud, fixedRadius?: number, supportsFragDepth = true) {
    const activeCount = Math.max(0, Math.min(cloud.count, Math.floor(cloud.positions.length / 3)));
    this._count = activeCount;
    this._capacity = activeCount;
    this.fields = cloud.fields;
    if (!cloud.fieldValidity) {
      cloud.fieldValidity = Object.create(null) as Record<string, PointCloudFieldValidity>;
    }
    this.fieldValidity = cloud.fieldValidity;
    this.radius = fixedRadius ?? estimateParticleRadius(cloud);
    this.baseDisplayRadius = this.radius;
    const geometry = new THREE.BufferGeometry();
    this.trackIndexDisposal(geometry);
    const initialPositions =
      cloud.positions.length === activeCount * 3
        ? cloud.positions
        : cloud.positions.subarray(0, activeCount * 3);
    geometry.setAttribute('position', createAttribute(initialPositions, 3, true));
    this.scalarScratch = new Float32Array(activeCount);
    this.presentScratch = new Uint8Array(activeCount);
    geometry.setAttribute('value', createAttribute(this.scalarScratch, 1, true));
    geometry.setAttribute('fieldPresent', createAttribute(this.presentScratch, 1, true));
    geometry.setDrawRange(0, activeCount);
    updateGeometryBounds(geometry, cloud, activeCount);
    const defaultStops = getPalette('cool_warm').stops.map((hex) => new THREE.Color(hex));
    const fragDepthExt = supportsFragDepth
      ? 'void writeFragDepth(float d) { gl_FragDepth = d; }'
      : 'void writeFragDepth(float d) { /* fallback without EXT_frag_depth */ }';
    this.material = new THREE.ShaderMaterial({
      uniforms: {
        radius: { value: this.radius },
        depthBias: { value: 0.0 },
        pixels: { value: 600 },
        perspective: { value: true },
        clipEnabled: { value: false },
        clipPlane: { value: new THREE.Vector4(1, 0, 0, 0) },
        hasField: { value: false },
        useUniformColor: { value: false },
        limits: { value: new THREE.Vector2(0, 1) },
        paletteStops: { value: defaultStops },
        low: { value: new THREE.Color(FIELD_COLORS[0]) },
        middle: { value: new THREE.Color(FIELD_COLORS[1]) },
        high: { value: new THREE.Color(FIELD_COLORS[2]) },
        neutral: { value: new THREE.Color(0x64748b) },
        uniformColor: { value: new THREE.Color(0x64748b) },
        opacity: { value: 1.0 },
        shape: { value: 0 },
        lighting: { value: true },
        outline: { value: false },
        lightDirection: { value: new THREE.Vector3(-0.4, 0.6, 1).normalize() },
      },
      vertexShader: particleVertex,
      fragmentShader: `
        ${particleSurface}
        ${fragDepthExt}
        uniform bool hasField;
        uniform bool useUniformColor;
        uniform bool lighting;
        uniform bool outline;
        uniform vec2 limits;
        uniform vec3 paletteStops[5];
        uniform vec3 neutral, uniformColor, lightDirection;
        uniform float opacity;
        vec3 samplePalette(float t) {
          float s = clamp(t, 0., 1.) * 4.;
          if (s <= 1.) return mix(paletteStops[0], paletteStops[1], s);
          if (s <= 2.) return mix(paletteStops[1], paletteStops[2], s - 1.);
          if (s <= 3.) return mix(paletteStops[2], paletteStops[3], s - 2.);
          return mix(paletteStops[3], paletteStops[4], s - 3.);
        }
        void main() {
          vec3 normal=particleNormal();
          float t=limits.y==limits.x ? 0.5 : clamp((scalar-limits.x)/(limits.y-limits.x),0.,1.);
          vec3 c = useUniformColor ? uniformColor : (hasField && present > 0.5 ? samplePalette(t) : neutral);
          float light=lighting ? 0.48+0.52*max(0.,dot(normal,lightDirection)) : 1.;
          vec3 shaded = c * light;
          if (outline) {
            float edge = particleEdgeFactor();
            shaded = mix(shaded, shaded * 0.22, edge * 0.85);
          }
          gl_FragColor=vec4(shaded,opacity);
          writeFragDepth(particleDepth(normal));
          #include <tonemapping_fragment>
          #include <colorspace_fragment>
        }`,
    });
    this.mesh = new THREE.Points(geometry, this.material);
    this.mesh.frustumCulled = false;
    // Guardrail 5: Raycasting must never pick inactive tail slots at index >= activeCount.
    const defaultRaycast = THREE.Points.prototype.raycast;
    this.mesh.raycast = (raycaster: THREE.Raycaster, intersects: THREE.Intersection[]) => {
      if (this._count <= 0) return;
      const startLen = intersects.length;
      defaultRaycast.call(this.mesh, raycaster, intersects);
      let write = startLen;
      for (let i = startLen; i < intersects.length; i++) {
        const hit = intersects[i];
        if (hit.index !== undefined && hit.index >= 0 && hit.index < this._count) {
          intersects[write++] = hit;
        }
      }
      intersects.length = write;
    };
    this.shadowMaterial = new THREE.ShaderMaterial({
      uniforms: this.material.uniforms,
      vertexShader: particleVertex,
      fragmentShader: `${particleSurface}\n${fragDepthExt}\n#include <packing>\nvoid main() {
        float d=particleDepth(particleNormal()); writeFragDepth(d); gl_FragColor=packDepthToRGBA(d);
      }`,
    });
    this.mesh.customDepthMaterial = this.shadowMaterial;
    this.mesh.onBeforeShadow = (renderer, _scene, _camera, camera) =>
      this.prepareCamera(renderer, camera);
    this.mesh.onBeforeRender = (renderer, _scene, camera) => this.prepareCamera(renderer, camera);
    this.material.addEventListener('dispose', () => {
      this.shadowMaterial.dispose();
      this.fields = {};
      this.fieldValidity = Object.create(null) as Record<string, PointCloudFieldValidity>;
      this.positionScratch = null;
      this.stratifiedIndex = null;
      this.mesh.raycast = THREE.Points.prototype.raycast;
      this.mesh.onBeforeRender = THREE.Points.prototype.onBeforeRender;
      this.mesh.onBeforeShadow = THREE.Points.prototype.onBeforeShadow;
    });
  }
  private prepareCamera(renderer: THREE.WebGLRenderer, camera: THREE.Camera) {
    const height =
      renderer.getRenderTarget()?.height ?? renderer.getDrawingBufferSize(this._drawSize).y;
    this.setView(camera, height, 1);
    (this.material.uniforms.lightDirection.value as THREE.Vector3)
      .set(1, -1, 2)
      .normalize()
      .transformDirection(camera.matrixWorldInverse);
  }
  setDisplaySettings(settings: ViewSettings) {
    this.baseDisplayRadius = this.radius * settings.particleScale;
    this.material.uniforms.shape.value =
      { sphere: 0, disc: 1, square: 2, cube: 3, diamond: 4, ring: 5 }[settings.particleShape] ?? 0;
    this.material.uniforms.lighting.value = settings.lighting;
    this.baseOutline = settings.particleOutline;
    this.baseCastShadow = settings.shadows && settings.lighting;
    this.syncInteractiveDetail();
  }
  /**
   * Temporarily simplify particle rendering during active orbit/pan/zoom.
   * Pass `targetCount = null` to immediately restore 100% full fidelity.
   */
  setInteractiveDetail(targetCount: number | null, suspendHeavyEffects = false) {
    if (targetCount === null || targetCount >= this._count || this._count <= 0) {
      this.interactiveDrawCount = null;
    } else {
      this.interactiveDrawCount = Math.max(1, Math.round(targetCount));
    }
    this.interactiveSuspendEffects = suspendHeavyEffects;
    this.syncInteractiveDetail();
  }
  private trackIndexDisposal(geometry: THREE.BufferGeometry) {
    // WebGLGeometries only deletes the currently attached EBO. Reattach it
    // before Three's dispose handler even if the last draw was full detail.
    geometry.addEventListener('dispose', () => {
      if (geometry === this.mesh.geometry && this.stratifiedIndex) {
        geometry.setIndex(this.stratifiedIndex);
      }
    });
  }
  private syncInteractiveDetail() {
    if (this.interactiveDrawCount !== null && this.interactiveDrawCount < this._count) {
      this.stratifiedIndex ??= new InteractiveIndex();
      this.stratifiedIndex.update(this._count);
      const drawCount = Math.min(this.interactiveDrawCount, this.stratifiedIndex.count);
      if (this.mesh.geometry.getIndex() !== this.stratifiedIndex) {
        this.mesh.geometry.setIndex(this.stratifiedIndex);
      }
      this.mesh.geometry.setDrawRange(0, drawCount);
      this.material.uniforms.radius.value =
        this.baseDisplayRadius * interactiveRadiusScale(this._count, drawCount);
    } else {
      if (this.mesh.geometry.getIndex() !== null) {
        this.mesh.geometry.setIndex(null);
      }
      this.mesh.geometry.setDrawRange(0, this._count);
      this.material.uniforms.radius.value = this.baseDisplayRadius;
    }
    this.material.uniforms.outline.value = this.interactiveSuspendEffects ? false : this.baseOutline;
    this.mesh.castShadow = this.interactiveSuspendEffects ? false : this.baseCastShadow;
  }
  setPalette(paletteId: PaletteId | string) {
    const palette = getPalette(paletteId);
    const stops = this.material.uniforms.paletteStops.value as THREE.Color[];
    palette.stops.forEach((hex, index) => {
      stops[index].set(hex);
    });
    this.material.uniforms.uniformColor.value.set(palette.uniformHex);
  }
  setOpacity(opacity: number) {
    const clamped = Math.min(1, Math.max(0.05, opacity));
    this.material.uniforms.opacity.value = clamped;
    const isTranslucent = clamped < 0.999;
    const nextDepthWrite = !isTranslucent;
    if (this.material.transparent !== isTranslucent || this.material.depthWrite !== nextDepthWrite) {
      this.material.transparent = isTranslucent;
      this.material.depthWrite = nextDepthWrite;
      this.material.needsUpdate = true;
    }
  }
  setUniformColor(enabled: boolean, hex?: string) {
    this.material.uniforms.useUniformColor.value = enabled;
    if (hex) this.material.uniforms.uniformColor.value.set(hex);
  }
  setDepthBias(bias: number) {
    this.material.uniforms.depthBias.value = bias;
  }
  setClippingPlane(plane: THREE.Plane | null) {
    this.material.uniforms.clipEnabled.value = plane !== null;
    if (plane) {
      (this.material.uniforms.clipPlane.value as THREE.Vector4).set(
        plane.normal.x,
        plane.normal.y,
        plane.normal.z,
        plane.constant
      );
    }
  }
  private reallocateGeometry(nextCapacity: number, cloud: PointCloud, activeCount: number): void {
    const nextPos = new Float32Array(nextCapacity * 3);
    if (activeCount > 0) {
      nextPos.set(cloud.positions.subarray(0, activeCount * 3), 0);
    }
    const nextScalar = new Float32Array(nextCapacity);
    const nextPresent = new Uint8Array(nextCapacity);
    const nextGeo = new THREE.BufferGeometry();
    this.trackIndexDisposal(nextGeo);
    nextGeo.setAttribute('position', createAttribute(nextPos, 3, true));
    nextGeo.setAttribute('value', createAttribute(nextScalar, 1, true));
    nextGeo.setAttribute('fieldPresent', createAttribute(nextPresent, 1, true));
    nextGeo.setDrawRange(0, activeCount);
    updateGeometryBounds(nextGeo, cloud, activeCount);

    const oldGeo = this.mesh.geometry;
    this.mesh.geometry = nextGeo;
    if (oldGeo.index) oldGeo.setIndex(null); // Transfer the EBO to the replacement geometry.
    oldGeo.dispose();

    this.positionScratch = nextPos;
    this.scalarScratch = nextScalar;
    this.presentScratch = nextPresent;
    this._capacity = nextCapacity;
    this.mask = 'empty';
    this.validTailHighWater = 0;
    this.pendingTailClearEnd = 0;
  }
  /**
   * Update particle frame data in place.
   * - Equal-count static clouds use the zero-copy view swap fast path.
   * - Variable-count clouds (inflow/outflow/AMR) reuse pooled BufferAttributes with 1.25x growth,
   *   delayed shrink, and all 5 correctness guardrails when `PARTICRAFT_REUSE_VAR_PARTICLE_BUFFER` is enabled.
   */
  updateCloud(cloud: PointCloud): boolean {
    const activeCount = Math.max(0, Math.min(cloud.count, Math.floor(cloud.positions.length / 3)));
    const prevCount = this._count;
    const reuseEnabled = isVariableParticleBufferReuseEnabled();

    // Fast path: equal-count unpooled buffer (zero copy, exact VBO size match).
    if (
      activeCount === this._count &&
      this._capacity === activeCount &&
      !this.positionScratch &&
      cloud.positions.length === activeCount * 3
    ) {
      const position = this.mesh.geometry.getAttribute('position') as THREE.BufferAttribute;
      if (position.array.length !== cloud.positions.length) return false;
      // MPB1 positions are immutable. Swap the view, keeping the WebGL buffer
      // and leaving other frames (including cached views) untouched.
      position.array = cloud.positions;
      position.clearUpdateRanges();
      position.needsUpdate = true;
      this.fields = cloud.fields;
      if (!cloud.fieldValidity) {
        cloud.fieldValidity = Object.create(null) as Record<string, PointCloudFieldValidity>;
      }
      this.fieldValidity = cloud.fieldValidity;
      this.cloudVersion += 1;
      this.uploadedFieldKey = null;
      updateGeometryBounds(this.mesh.geometry, cloud, activeCount);
      return true;
    }

    if (!reuseEnabled) {
      if (activeCount !== this._count) return false;
    }

    // Track low-watermark streak for delayed shrink.
    if (activeCount > 0 && activeCount < this._capacity * CAPACITY_SHRINK_WATERMARK) {
      this.lowWatermarkStreak += 1;
    } else {
      this.lowWatermarkStreak = 0;
    }

    const shouldGrow = activeCount > this._capacity;
    const shouldShrink =
      reuseEnabled &&
      !shouldGrow &&
      activeCount > 0 &&
      this.lowWatermarkStreak >= CAPACITY_SHRINK_DELAY_FRAMES;

    if (shouldGrow || shouldShrink) {
      this.lowWatermarkStreak = 0;
      const nextCapacity = Math.max(activeCount, Math.ceil(activeCount * CAPACITY_GROWTH_FACTOR));
      this.reallocateGeometry(nextCapacity, cloud, activeCount);
      this._count = activeCount;
    } else {
      // Fits inside existing allocatedCapacity: copy active slice into private scratch buffer
      // without mutating cached ResultMemoryBudget Float32Arrays (Guardrail 1).
      if (!this.positionScratch || this.positionScratch.length !== this._capacity * 3) {
        this.positionScratch = new Float32Array(this._capacity * 3);
      }
      if (activeCount > 0) {
        this.positionScratch.set(cloud.positions.subarray(0, activeCount * 3), 0);
      }
      const position = this.mesh.geometry.getAttribute('position') as THREE.BufferAttribute;
      position.array = this.positionScratch;
      position.clearUpdateRanges();
      if (activeCount > 0) {
        position.addUpdateRange(0, activeCount * 3);
      }
      position.needsUpdate = true;

      // Guardrail 3: Clear retired tail slots immediately on shrink so ghost particles can never appear.
      // Record `pendingTailClearEnd` rather than prematurely lowering `validTailHighWater` so a
      // same-frame `setField()` call never erases the retired tail clear from GPU `updateRanges`.
      const prevHighWater = Math.min(
        this._capacity,
        Math.max(prevCount, this.validTailHighWater, this.pendingTailClearEnd)
      );
      if (activeCount < prevHighWater) {
        this.pendingTailClearEnd = Math.max(this.pendingTailClearEnd, prevHighWater);
        const clearEnd = Math.min(this._capacity, this.pendingTailClearEnd);
        this.presentScratch.fill(0, activeCount, clearEnd);
        this.scalarScratch.fill(0, activeCount, clearEnd);
        const validity = this.mesh.geometry.getAttribute('fieldPresent') as THREE.BufferAttribute;
        validity.array = this.presentScratch;
        validity.clearUpdateRanges();
        validity.addUpdateRange(activeCount, clearEnd - activeCount);
        validity.needsUpdate = true;
        const valueAttr = this.mesh.geometry.getAttribute('value') as THREE.BufferAttribute;
        valueAttr.array = this.scalarScratch;
        valueAttr.clearUpdateRanges();
        valueAttr.addUpdateRange(activeCount, clearEnd - activeCount);
        valueAttr.needsUpdate = true;
      }
      this._count = activeCount;
      updateGeometryBounds(this.mesh.geometry, cloud, activeCount);
    }

    this.fields = cloud.fields;
    if (!cloud.fieldValidity) {
      cloud.fieldValidity = Object.create(null) as Record<string, PointCloudFieldValidity>;
    }
    this.fieldValidity = cloud.fieldValidity;
    this.cloudVersion += 1;
    this.uploadedFieldKey = null;

    this.syncInteractiveDetail();
    return true;
  }
  /** Hide color/depth in the beauty pass while retaining shadow casting. */
  setSurfaceOnly(enabled: boolean) {
    this.material.colorWrite = !enabled;
    this.material.depthWrite = !enabled;
  }
  get displayRadius() {
    return this.material.uniforms.radius.value as number;
  }
  setField(field: string | undefined, range: [number, number] | null) {
    const normalizedKey = field ?? '';
    const values = normalizedKey ? this.fields[normalizedKey] : undefined;
    if (
      this.uploadedFieldKey !== normalizedKey ||
      this.uploadedCloudVersion !== this.cloudVersion
    ) {
      const attribute = this.mesh.geometry.getAttribute('value') as THREE.BufferAttribute;
      const validity = this.mesh.geometry.getAttribute('fieldPresent') as THREE.BufferAttribute;
      const validArr = this.presentScratch;
      const activeCount = this._count;

      let cached = normalizedKey ? this.fieldValidity[normalizedKey] : undefined;
      if (cached && cached.source && cached.source !== values) {
        cached = undefined;
      }
      if (!cached && values) {
        cached = computeFieldValidity(values, activeCount);
        if (normalizedKey) {
          const previous = this.fieldValidity[normalizedKey];
          this.fieldValidity[normalizedKey] = cached;
          if (cached.mask === 'mixed' || previous?.mask === 'mixed') {
            sharedResultMemoryBudget.refreshFieldValidity(this.fieldValidity);
          }
        }
      }
      const mask: 'empty' | 'full' | 'mixed' = !values || !cached ? 'empty' : cached.mask;
      let uncommittedEnd = 0;
      for (const r of attribute.updateRanges) {
        if (r.count > 0) uncommittedEnd = Math.max(uncommittedEnd, r.start + r.count);
      }
      for (const r of validity.updateRanges) {
        if (r.count > 0) uncommittedEnd = Math.max(uncommittedEnd, r.start + r.count);
      }
      const pendingClearEnd = Math.min(
        this._capacity,
        Math.max(this.pendingTailClearEnd, uncommittedEnd)
      );
      const prevTail = Math.min(
        this._capacity,
        Math.max(this.validTailHighWater, pendingClearEnd)
      );
      const exactUnpooled =
        this._capacity === activeCount &&
        prevTail <= activeCount &&
        !this.positionScratch &&
        values?.length === activeCount;

      if (exactUnpooled && mask === 'full' && values) {
        // Equal-count zero-copy fast path: bind immutable scalar column directly.
        if (this.mask !== 'full' || validity.array !== validArr) {
          validArr.fill(1, 0, activeCount);
          validity.array = validArr;
          validity.clearUpdateRanges();
          if (activeCount > 0) {
            validity.addUpdateRange(0, activeCount);
          }
          validity.needsUpdate = true;
        }
        attribute.array = values;
        attribute.clearUpdateRanges();
        if (activeCount > 0) {
          attribute.addUpdateRange(0, activeCount);
        }
        attribute.needsUpdate = true;
        this.pendingTailClearEnd = 0;
        this.validTailHighWater = activeCount;
      } else {
        // Pooled variable-capacity buffer or mixed/empty mask: copy active range into scratch
        // buffers so source arrays are never mutated and VBO byteLength remains invariant.
        if (mask === 'full' && values) {
          if (activeCount > 0) {
            this.scalarScratch.set(values.subarray(0, activeCount), 0);
            validArr.fill(1, 0, activeCount);
          }
        } else if (mask === 'mixed' && cached?.sanitized && cached?.present) {
          if (activeCount > 0) {
            this.scalarScratch.set(cached.sanitized.subarray(0, activeCount), 0);
            validArr.set(cached.present.subarray(0, activeCount), 0);
          }
        } else {
          const zeroEnd = Math.max(activeCount, prevTail);
          if (zeroEnd > 0) {
            this.scalarScratch.fill(0, 0, zeroEnd);
            validArr.fill(0, 0, zeroEnd);
          }
        }

        // Guardrail 3: Ensure any tail slots beyond activeCount are strictly zeroed.
        const clearEnd = Math.max(prevTail, pendingClearEnd);
        if (clearEnd > activeCount) {
          validArr.fill(0, activeCount, clearEnd);
          this.scalarScratch.fill(0, activeCount, clearEnd);
        }

        const uploadCount = Math.max(activeCount, prevTail, pendingClearEnd);
        attribute.array = this.scalarScratch;
        attribute.clearUpdateRanges();
        if (uploadCount > 0) {
          attribute.addUpdateRange(0, uploadCount);
        }
        attribute.needsUpdate = true;

        const switchedValidityArray = validity.array !== validArr;
        if (
          switchedValidityArray ||
          mask !== this.mask ||
          mask === 'mixed' ||
          prevTail !== activeCount ||
          pendingClearEnd > activeCount
        ) {
          validity.array = validArr;
          validity.clearUpdateRanges();
          if (uploadCount > 0) {
            validity.addUpdateRange(0, uploadCount);
          }
          validity.needsUpdate = true;
        }
        this.pendingTailClearEnd = 0;
        this.validTailHighWater = mask === 'empty' ? 0 : activeCount;
      }

      this.mask = mask;
      this.uploadedFieldKey = normalizedKey;
      this.uploadedCloudVersion = this.cloudVersion;
    }
    this.material.uniforms.hasField.value = !!values && !!range;
    this.material.uniforms.limits.value.set(...(range ?? [0, 1]));
  }
  setView(camera: THREE.Camera, height: number, pixelRatio: number) {
    this.material.uniforms.perspective.value = camera instanceof THREE.PerspectiveCamera;
    this.material.uniforms.pixels.value =
      (height * pixelRatio * camera.projectionMatrix.elements[5]) / 2;
  }
}

/** Estimate once from the initial frame; changing frames never changes this radius.
 * Default particle diameter is 0.8x the gap-filling center-to-center spacing (radius = 0.4x spacing). */
export function estimateParticleRadius(cloud: PointCloud): number {
  // Guardrail 5: Restrict radius estimation strictly to `[0, activeCount)`.
  const activeCount = Math.max(0, Math.min(cloud.count, Math.floor(cloud.positions.length / 3)));
  const size = cloud.bounds[1].map((v, i) => Math.max(0, v - cloud.bounds[0][i]));
  const nonzero = size.filter((v) => v > Math.max(...size) * 1e-6);
  let radius =
    Math.pow(
      nonzero.reduce((a, b) => a * b, 1) / Math.max(1, activeCount),
      1 / Math.max(1, nonzero.length)
    ) * 0.4;
  // Combine local index neighbors (captures grid-ordered adjacent particles even for huge clouds)
  // with a bounded deterministic strided sample (captures spatially unordered clouds).
  const sampleCount = Math.min(activeCount, 4096);
  const probes = Math.min(12, activeCount);
  const localHalfWindow = 64;
  const estimates: number[] = [];
  for (let s = 0; s < probes; s++) {
    const pIdx = Math.floor(((s + 0.5) * activeCount) / probes);
    const i = pIdx * 3;
    const px = cloud.positions[i];
    const py = cloud.positions[i + 1];
    const pz = cloud.positions[i + 2];
    let nearest = Infinity;
    const winStart = Math.max(0, pIdx - localHalfWindow);
    const winEnd = Math.min(activeCount - 1, pIdx + localHalfWindow);
    for (let m = winStart; m <= winEnd; m++) {
      if (m === pIdx) continue;
      const k = m * 3;
      const dx = px - cloud.positions[k];
      const dy = py - cloud.positions[k + 1];
      const dz = pz - cloud.positions[k + 2];
      const d = dx * dx + dy * dy + dz * dz;
      if (d > 0 && d < nearest) nearest = d;
    }
    for (let j = 0; j < sampleCount; j++) {
      const m = Math.floor((j * activeCount) / sampleCount);
      if (m === pIdx) continue;
      const k = m * 3;
      const dx = px - cloud.positions[k];
      const dy = py - cloud.positions[k + 1];
      const dz = pz - cloud.positions[k + 2];
      const d = dx * dx + dy * dy + dz * dz;
      if (d > 0 && d < nearest) nearest = d;
    }
    if (Number.isFinite(nearest)) estimates.push(Math.sqrt(nearest));
  }
  estimates.sort((a, b) => a - b);
  if (estimates.length) radius = estimates[Math.floor(estimates.length / 2)] * 0.4;
  radius = Math.max(radius, Math.max(...size, 0.001) * 0.0001);
  return radius;
}

/** Compatibility for existing small JSON inputs. Never allocate objects for the whole source. */
export function cloudFromPoints(
  points: ParticlePoint[],
  bounds?: number[][],
  origin?: readonly number[]
): PointCloud {
  const count = points.length,
    positions = new Float32Array(count * 3),
    ids = new Uint32Array(count);
  const ox = origin?.[0] ?? 0;
  const oy = origin?.[1] ?? 0;
  const oz = origin?.[2] ?? 0;
  const off = [ox, oy, oz];
  const fields: Record<string, Float32Array> = {},
    ranges: Record<string, [number, number]> = {};
  const allowed = /^(pressure|velocity_(magnitude|x|y|z)|displacement_(magnitude|x|y|z))$/;
  const keys = Object.keys(points[0] ?? {}).filter(
    (key) => key !== 'particle_id' && key !== 'position' && allowed.test(key)
  );
  for (const key of keys) {
    const sample = points[0]?.[key];
    if (
      typeof sample === 'number' ||
      sample === null ||
      points.some((pt) => typeof pt[key] === 'number')
    ) {
      fields[key] = new Float32Array(count);
      ranges[key] = [Infinity, -Infinity];
    }
  }
  const fieldKeys = Object.keys(fields);
  const minimum = [Infinity, Infinity, Infinity],
    maximum = [-Infinity, -Infinity, -Infinity];
  for (let i = 0; i < count; i++) {
    const p = points[i]!;
    ids[i] = p.particle_id;
    for (let j = 0; j < 3; j++) {
      const coord = p.position[j]! - off[j]!;
      positions[3 * i + j] = coord;
      if (Number.isFinite(coord)) {
        if (coord < minimum[j]) minimum[j] = coord;
        if (coord > maximum[j]) maximum[j] = coord;
      }
    }
    for (let k = 0; k < fieldKeys.length; k++) {
      const key = fieldKeys[k]!;
      const rawVal = p[key as keyof ParticlePoint];
      const v = rawVal === null || rawVal === undefined ? Number.NaN : Number(rawVal);
      fields[key]![i] = v;
      if (Number.isFinite(v)) {
        if (v < ranges[key]![0]) ranges[key]![0] = v;
        if (v > ranges[key]![1]) ranges[key]![1] = v;
      }
    }
  }
  for (let k = 0; k < fieldKeys.length; k++) {
    const key = fieldKeys[k]!;
    if (!Number.isFinite(ranges[key]![0]) || !Number.isFinite(ranges[key]![1])) {
      ranges[key] = [0, 0];
    }
  }
  const shiftedBounds =
    bounds && bounds.length >= 2 && bounds[0]!.length >= 3 && bounds[1]!.length >= 3
      ? ox !== 0 || oy !== 0 || oz !== 0
        ? [
            [bounds[0]![0]! - ox, bounds[0]![1]! - oy, bounds[0]![2]! - oz],
            [bounds[1]![0]! - ox, bounds[1]![1]! - oy, bounds[1]![2]! - oz],
          ]
        : bounds
      : undefined;
  const computedBounds =
    count > 0 && (!minimum.every(Number.isFinite) || !maximum.every(Number.isFinite))
      ? [
          [0, 0, 0],
          [0, 0, 0],
        ]
      : [minimum, maximum];
  return {
    positions,
    ids,
    fields,
    ranges,
    count,
    totalCount: points.length,
    bounds: shiftedBounds ?? computedBounds,
  };
}
