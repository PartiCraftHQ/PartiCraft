import * as THREE from 'three';

/**
 * Non-indexed 24-vertex unit cube [0, 1]^3 wireframe (12 edges = 72 floats = 288 B).
 * Using a non-indexed 24-vertex base geometry guarantees immunity from WebGL Uint16
 * 65535 index overflow regardless of how many octree leaves are instanced.
 */
export const UNIT_CUBE_EDGE_POSITIONS = new Float32Array([
  // Bottom face (z = 0)
  0, 0, 0, 1, 0, 0,
  1, 0, 0, 1, 1, 0,
  1, 1, 0, 0, 1, 0,
  0, 1, 0, 0, 0, 0,
  // Top face (z = 1)
  0, 0, 1, 1, 0, 1,
  1, 0, 1, 1, 1, 1,
  1, 1, 1, 0, 1, 1,
  0, 1, 1, 0, 0, 1,
  // Vertical edges
  0, 0, 0, 0, 0, 1,
  1, 0, 0, 1, 0, 1,
  1, 1, 0, 1, 1, 1,
  0, 1, 0, 0, 1, 1,
]);

const VERTEX_SHADER = `
attribute vec3 aBoxLower;
attribute vec3 aBoxSize;
uniform float uScale;
uniform vec3 uOrigin;
uniform vec4 uClipPlane;
varying float vClipDist;

void main() {
  vec3 worldPos = (aBoxLower + position * aBoxSize) * uScale - uOrigin;
  vec4 transformed = modelMatrix * vec4(worldPos, 1.0);
  vClipDist = dot(transformed.xyz, uClipPlane.xyz) + uClipPlane.w;
  gl_Position = projectionMatrix * viewMatrix * transformed;
}
`;

const FRAGMENT_SHADER = `
uniform vec3 uColor;
uniform float uOpacity;
uniform float uClipEnabled;
varying float vClipDist;

void main() {
  if (uClipEnabled > 0.5 && vClipDist < 0.0) {
    discard;
  }
  gl_FragColor = vec4(uColor, uOpacity);
}
`;

export interface OctreeInstancedGridOptions {
  /** Coordinate multiplier from metre-based leaf boxes into viewport units (1000 for mm CAD, domainGridScale for post). */
  scale?: number;
  /** Viewport origin subtraction in viewport units ([0,0,0] for postprocessing, viewport.origin for mm CAD). */
  origin?: readonly number[] | THREE.Vector3;
  color?: THREE.ColorRepresentation;
  opacity?: number;
  clippingPlane?: THREE.Plane | null;
}

export function computeOctreeLeafOpacity(leafCount: number): number {
  if (leafCount <= 1_000) return 0.44;
  if (leafCount >= 100_000) return 0.18;
  const t = (leafCount - 1_000) / (100_000 - 1_000);
  return 0.44 - 0.26 * t;
}

function toOriginVec(origin?: readonly number[] | THREE.Vector3): THREE.Vector3 {
  if (origin instanceof THREE.Vector3) return origin.clone();
  if (origin && origin.length >= 3) {
    return new THREE.Vector3(origin[0] ?? 0, origin[1] ?? 0, origin[2] ?? 0);
  }
  return new THREE.Vector3(0, 0, 0);
}

/**
 * WebGL2 GPU-instanced 100% lossless octree/grid wireframe renderer.
 * Renders all N_leaf boxes in a single draw call directly from an interleaved
 * Float32Array of length 6 * N_leaf: [lx, ly, lz, sx, sy, sz] in metres.
 */
export class OctreeInstancedGrid extends THREE.LineSegments<
  THREE.InstancedBufferGeometry,
  THREE.ShaderMaterial
> {
  readonly isOctreeInstancedGrid = true;
  readonly leafCount: number;
  private disposed = false;

  constructor(leafBoxesM: Float32Array, options: OctreeInstancedGridOptions = {}) {
    const leafCount = Math.floor(leafBoxesM.length / 6);
    const scale = options.scale ?? 1;
    const originVec = toOriginVec(options.origin);
    const color = new THREE.Color(options.color ?? 0x64748b);
    const opacity = options.opacity ?? computeOctreeLeafOpacity(leafCount);
    const clipPlane = options.clippingPlane ?? null;

    const geometry = new THREE.InstancedBufferGeometry();
    geometry.setAttribute('position', new THREE.BufferAttribute(UNIT_CUBE_EDGE_POSITIONS, 3));

    const usable = leafCount * 6;
    const packed =
      usable === leafBoxesM.length ? leafBoxesM : leafBoxesM.subarray(0, usable);
    const interleaved = new THREE.InstancedInterleavedBuffer(packed, 6, 1);
    geometry.setAttribute('aBoxLower', new THREE.InterleavedBufferAttribute(interleaved, 3, 0, false));
    geometry.setAttribute('aBoxSize', new THREE.InterleavedBufferAttribute(interleaved, 3, 3, false));
    geometry.instanceCount = leafCount;

    // Compute exact bounds in viewport coordinates for camera/scene queries.
    if (leafCount > 0) {
      let minX = Infinity;
      let minY = Infinity;
      let minZ = Infinity;
      let maxX = -Infinity;
      let maxY = -Infinity;
      let maxZ = -Infinity;
      for (let i = 0; i < leafCount; i += 1) {
        const base = i * 6;
        const x0 = packed[base]! * scale - originVec.x;
        const y0 = packed[base + 1]! * scale - originVec.y;
        const z0 = packed[base + 2]! * scale - originVec.z;
        const x1 = x0 + packed[base + 3]! * scale;
        const y1 = y0 + packed[base + 4]! * scale;
        const z1 = z0 + packed[base + 5]! * scale;
        if (x0 < minX) minX = x0;
        if (y0 < minY) minY = y0;
        if (z0 < minZ) minZ = z0;
        if (x1 > maxX) maxX = x1;
        if (y1 > maxY) maxY = y1;
        if (z1 > maxZ) maxZ = z1;
      }
      if (Number.isFinite(minX)) {
        const box = new THREE.Box3(
          new THREE.Vector3(minX, minY, minZ),
          new THREE.Vector3(maxX, maxY, maxZ)
        );
        geometry.boundingBox = box;
        geometry.boundingSphere = box.getBoundingSphere(new THREE.Sphere());
      }
    }

    const clipVec = clipPlane
      ? new THREE.Vector4(
          clipPlane.normal.x,
          clipPlane.normal.y,
          clipPlane.normal.z,
          clipPlane.constant
        )
      : new THREE.Vector4(0, 0, 0, 0);

    const material = new THREE.ShaderMaterial({
      vertexShader: VERTEX_SHADER,
      fragmentShader: FRAGMENT_SHADER,
      uniforms: {
        uScale: { value: scale },
        uOrigin: { value: originVec },
        uColor: { value: color },
        uOpacity: { value: opacity },
        uClipEnabled: { value: clipPlane ? 1.0 : 0.0 },
        uClipPlane: { value: clipVec },
      },
      transparent: true,
      depthWrite: false,
      depthTest: true,
    });

    super(geometry, material);
    this.leafCount = leafCount;
    this.name = 'octree-instanced-grid';
    this.frustumCulled = false;
    this.userData = {
      isOctreeInstancedGrid: true,
      octreeLeafBoxes: packed,
      octreeLeafCount: leafCount,
      octreeScale: scale,
      octreeOrigin: [originVec.x, originVec.y, originVec.z],
    };
  }

  get scaleFactor(): number {
    return this.material.uniforms.uScale.value as number;
  }

  get originVector(): THREE.Vector3 {
    return this.material.uniforms.uOrigin.value as THREE.Vector3;
  }

  setScale(scale: number) {
    this.material.uniforms.uScale.value = scale;
    this.userData.octreeScale = scale;
  }

  setOrigin(origin: readonly number[] | THREE.Vector3) {
    const next = toOriginVec(origin);
    (this.material.uniforms.uOrigin.value as THREE.Vector3).copy(next);
    this.userData.octreeOrigin = [next.x, next.y, next.z];
  }

  setColor(color: THREE.ColorRepresentation) {
    (this.material.uniforms.uColor.value as THREE.Color).set(color);
  }

  setOpacity(opacity: number) {
    this.material.uniforms.uOpacity.value = opacity;
  }

  setClippingPlane(plane: THREE.Plane | null) {
    if (plane) {
      this.material.uniforms.uClipEnabled.value = 1.0;
      (this.material.uniforms.uClipPlane.value as THREE.Vector4).set(
        plane.normal.x,
        plane.normal.y,
        plane.normal.z,
        plane.constant
      );
    } else {
      this.material.uniforms.uClipEnabled.value = 0.0;
    }
  }

  get isDisposed(): boolean {
    return this.disposed;
  }

  dispose() {
    if (this.disposed) return;
    this.disposed = true;
    this.geometry.instanceCount = 0;
    this.geometry.deleteAttribute('aBoxLower');
    this.geometry.deleteAttribute('aBoxSize');
    this.geometry.dispose();
    this.material.dispose();
    this.userData.octreeLeafBoxes = null;
    this.userData.octreeOrigin = null;
    this.userData.octreeLeafCount = 0;
  }
}

export function isOctreeInstancedGrid(object: THREE.Object3D | null | undefined): object is OctreeInstancedGrid {
  return Boolean(
    object &&
      (object instanceof OctreeInstancedGrid ||
        (object as { isOctreeInstancedGrid?: boolean }).isOctreeInstancedGrid === true ||
        object.userData?.isOctreeInstancedGrid === true)
  );
}
