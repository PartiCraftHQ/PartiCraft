import * as THREE from 'three';
import type { PointCloud } from './pointCloud';
import { getPalette, normalizeField, type PaletteId } from './viewerColors';
import type { ViewSettings } from './viewSettings';
import {
  SECTION_PHASE_CAP_RENDER_ORDER_BASE,
  SectionStencilCapController,
  type SectionStencilCapEntry,
} from '../Viewport/sectionStencilCap';

const CREASE_COS_THRESHOLD = Math.cos(THREE.MathUtils.degToRad(22));

function buildCreaseEdgeIndices(positions: Float32Array, triangles: Uint32Array): Uint32Array {
  const edgeMap = new Map<
    string,
    { a: number; b: number; nx: number; ny: number; nz: number; count: number; crease: boolean }
  >();
  const triCount = Math.floor(triangles.length / 3);
  for (let t = 0; t < triCount; t++) {
    const i0 = triangles[t * 3];
    const i1 = triangles[t * 3 + 1];
    const i2 = triangles[t * 3 + 2];
    const ax = positions[i0 * 3];
    const ay = positions[i0 * 3 + 1];
    const az = positions[i0 * 3 + 2];
    const ux = positions[i1 * 3] - ax;
    const uy = positions[i1 * 3 + 1] - ay;
    const uz = positions[i1 * 3 + 2] - az;
    const vx = positions[i2 * 3] - ax;
    const vy = positions[i2 * 3 + 1] - ay;
    const vz = positions[i2 * 3 + 2] - az;
    let nx = uy * vz - uz * vy;
    let ny = uz * vx - ux * vz;
    let nz = ux * vy - uy * vx;
    const len = Math.hypot(nx, ny, nz);
    if (len > 1e-12) {
      nx /= len;
      ny /= len;
      nz /= len;
    }
    const pairs: [number, number][] = [
      [i0, i1],
      [i1, i2],
      [i2, i0],
    ];
    for (const [p, q] of pairs) {
      const a = p < q ? p : q;
      const b = p < q ? q : p;
      const key = `${a}:${b}`;
      const existing = edgeMap.get(key);
      if (!existing) {
        edgeMap.set(key, { a, b, nx, ny, nz, count: 1, crease: false });
      } else {
        existing.count += 1;
        const dot = existing.nx * nx + existing.ny * ny + existing.nz * nz;
        if (dot < CREASE_COS_THRESHOLD) {
          existing.crease = true;
        }
      }
    }
  }
  const indices: number[] = [];
  for (const edge of edgeMap.values()) {
    if (edge.count === 1 || edge.crease) {
      indices.push(edge.a, edge.b);
    }
  }
  return Uint32Array.from(indices);
}

/**
 * Renders a rigid-body / surface-mesh simulation phase as a shaded 3D triangle mesh
 * with crisp crease edges and fast zero-allocation frame updates.
 */
export class PhaseMeshLayer {
  readonly mesh: THREE.Group;
  readonly isMesh = true;
  readonly displayRadius = 0;

  private surfaceMesh: THREE.Mesh;
  private surfaceGeo: THREE.BufferGeometry;
  private surfaceMat: THREE.MeshStandardMaterial | THREE.MeshBasicMaterial;
  private edgeLines: THREE.LineSegments;
  private edgeGeo: THREE.BufferGeometry;
  private edgeMat: THREE.LineBasicMaterial;
  private edgeVertexIndices: Uint32Array;
  private edgePositions: Float32Array;
  private vertexColors: Float32Array;
  private cloud: PointCloud;
  private paletteId: PaletteId | string = 'rainbow';
  private uniformColor = false;
  private opacity = 1.0;
  private lighting = true;
  private shadows = true;
  private activeField: string | undefined;
  private activeRange: [number, number] | null = null;
  private readonly _stops: THREE.Color[] = [];
  private readonly _tmpColor = new THREE.Color();

  constructor(cloud: PointCloud) {
    this.cloud = cloud;
    const triangles = cloud.triangles ?? new Uint32Array(0);

    this.surfaceGeo = new THREE.BufferGeometry();
    const posCopy = new Float32Array(cloud.positions);
    this.surfaceGeo.setAttribute('position', new THREE.BufferAttribute(posCopy, 3));
    this.surfaceGeo.setIndex(new THREE.BufferAttribute(new Uint32Array(triangles), 1));
    this.vertexColors = new Float32Array(cloud.count * 3);
    this.surfaceGeo.setAttribute('color', new THREE.BufferAttribute(this.vertexColors, 3));
    this.surfaceGeo.computeVertexNormals();
    this.surfaceGeo.computeBoundingSphere();

    this.surfaceMat = new THREE.MeshStandardMaterial({
      color: 0xffffff,
      vertexColors: true,
      roughness: 0.56,
      metalness: 0.1,
      side: THREE.DoubleSide,
      polygonOffset: true,
      polygonOffsetFactor: 1,
      polygonOffsetUnits: 1,
    });
    this.surfaceMesh = new THREE.Mesh(this.surfaceGeo, this.surfaceMat);
    this.surfaceMesh.castShadow = true;
    this.surfaceMesh.receiveShadow = true;

    this.edgeVertexIndices = buildCreaseEdgeIndices(cloud.positions, triangles);
    this.edgePositions = new Float32Array(this.edgeVertexIndices.length * 3);
    this.syncEdgePositions(cloud.positions);
    this.edgeGeo = new THREE.BufferGeometry();
    this.edgeGeo.setAttribute('position', new THREE.BufferAttribute(this.edgePositions, 3));
    this.edgeMat = new THREE.LineBasicMaterial({
      color: 0x000000,
      transparent: true,
      opacity: 0.88,
      depthWrite: false,
    });
    this.edgeLines = new THREE.LineSegments(this.edgeGeo, this.edgeMat);
    this.edgeLines.renderOrder = 1;

    this.mesh = new THREE.Group();
    this.mesh.name = 'phase-rigid-mesh';
    this.mesh.add(this.surfaceMesh, this.edgeLines);

    this.rebuildPaletteStops();
    this.recolorVertices();
  }

  get count(): number {
    return this.cloud.count;
  }

  private syncEdgePositions(positions: Float32Array) {
    const idx = this.edgeVertexIndices;
    const out = this.edgePositions;
    for (let i = 0; i < idx.length; i++) {
      const vi = idx[i] * 3;
      const oi = i * 3;
      out[oi] = positions[vi];
      out[oi + 1] = positions[vi + 1];
      out[oi + 2] = positions[vi + 2];
    }
  }

  private rebuildPaletteStops() {
    const pal = getPalette(this.paletteId);
    this._stops.length = 0;
    for (const hex of pal.stops) {
      this._stops.push(new THREE.Color(hex));
    }
  }

  private samplePalette(t: number, target: THREE.Color) {
    const clamped = Math.max(0, Math.min(1, t));
    const stops = this._stops;
    const segments = stops.length - 1;
    if (segments <= 0) {
      target.setHex(0xd97706);
      return;
    }
    const scaled = clamped * segments;
    const idx = Math.min(segments - 1, Math.floor(scaled));
    const local = scaled - idx;
    target.copy(stops[idx]).lerp(stops[idx + 1], local);
  }

  private recolorVertices() {
    const pal = getPalette(this.paletteId);
    const colors = this.vertexColors;
    const n = this.cloud.count;
    const values = this.activeField ? this.cloud.fields[this.activeField] : undefined;
    const range =
      this.activeRange ?? (this.activeField ? (this.cloud.ranges[this.activeField] ?? null) : null);

    if (this.uniformColor || !values || !range) {
      this._tmpColor.set(pal.uniformHex);
      for (let i = 0; i < n; i++) {
        const o = i * 3;
        colors[o] = this._tmpColor.r;
        colors[o + 1] = this._tmpColor.g;
        colors[o + 2] = this._tmpColor.b;
      }
    } else {
      const fallback = new THREE.Color(pal.uniformHex);
      for (let i = 0; i < n; i++) {
        const norm = normalizeField(values[i], range);
        if (norm === null) {
          this._tmpColor.copy(fallback);
        } else {
          this.samplePalette(norm, this._tmpColor);
        }
        const o = i * 3;
        colors[o] = this._tmpColor.r;
        colors[o + 1] = this._tmpColor.g;
        colors[o + 2] = this._tmpColor.b;
      }
    }
    const attr = this.surfaceGeo.getAttribute('color') as THREE.BufferAttribute;
    attr.needsUpdate = true;
  }

  updateCloud(cloud: PointCloud): boolean {
    if (!cloud.triangles || cloud.triangles.length === 0) return false;
    const posAttr = this.surfaceGeo.getAttribute('position') as THREE.BufferAttribute | undefined;
    const idxAttr = this.surfaceGeo.getIndex();
    if (!posAttr || !idxAttr) return false;
    if (
      cloud.count !== this.cloud.count ||
      cloud.positions.length !== posAttr.array.length ||
      cloud.triangles.length !== idxAttr.count
    ) {
      return false;
    }
    this.cloud = cloud;
    (posAttr.array as Float32Array).set(cloud.positions);
    posAttr.needsUpdate = true;
    this.surfaceGeo.computeVertexNormals();
    this.surfaceGeo.computeBoundingBox();
    this.surfaceGeo.computeBoundingSphere();

    this.syncEdgePositions(cloud.positions);
    const edgePosAttr = this.edgeGeo.getAttribute('position') as THREE.BufferAttribute;
    edgePosAttr.needsUpdate = true;
    this.edgeGeo.computeBoundingSphere();

    this.recolorVertices();
    if (this.clippingPlane) {
      this.syncSectionCap();
    }
    return true;
  }

  private clippingPlanes: THREE.Plane[] = [];
  private clippingPlane: THREE.Plane | null = null;
  private clipBounds: THREE.Box3 | null = null;
  private capRenderOrderBase = SECTION_PHASE_CAP_RENDER_ORDER_BASE;
  private capController: SectionStencilCapController | null = null;
  private capEntry: SectionStencilCapEntry | null = null;

  private disposeSectionCap() {
    if (this.capController) {
      this.mesh.remove(this.capController.group);
      this.capController.dispose();
      this.capController = null;
      this.capEntry = null;
    }
  }

  private syncSectionCap() {
    if (!this.clippingPlane) {
      this.disposeSectionCap();
      return;
    }
    const opaque = this.opacity >= 0.99;
    if (!opaque) {
      this.capController?.setVisible(false);
      return;
    }
    const capColor = new THREE.Color(getPalette(this.paletteId).uniformHex);
    if (!this.capController) {
      this.capController = new SectionStencilCapController(this.capRenderOrderBase);
      this.capEntry = this.capController.addSolid(this.surfaceGeo, {
        color: capColor,
        roughness: 0.56,
        metalness: 0.1,
        lighting: this.lighting,
      });
      this.mesh.add(this.capController.group);
    } else {
      this.capController.setRenderOrderBase(this.capRenderOrderBase);
      this.capEntry?.updateAppearance({
        color: capColor,
        lighting: this.lighting,
      });
    }
    if (!this.surfaceGeo.boundingBox) {
      this.surfaceGeo.computeBoundingBox();
    }
    const activeBounds =
      this.clipBounds && !this.clipBounds.isEmpty()
        ? this.clipBounds
        : this.surfaceGeo.boundingBox;
    this.capController.updatePlane(this.clippingPlane, activeBounds);
    this.capController.setVisible(true);
  }

  getSectionCapVisible(): boolean {
    return Boolean(this.capController?.group.visible);
  }

  setSectionCapVisible(visible: boolean) {
    this.capController?.setVisible(visible);
  }

  setClippingPlane(
    plane: THREE.Plane | null,
    renderOrderBase?: number,
    bounds?: THREE.Box3 | null
  ) {
    this.clippingPlane = plane ? plane.clone() : null;
    if (renderOrderBase !== undefined) {
      this.capRenderOrderBase = renderOrderBase;
    }
    this.clipBounds = bounds && !bounds.isEmpty() ? bounds.clone() : null;
    this.clippingPlanes = plane ? [plane] : [];
    this.surfaceMat.clippingPlanes = this.clippingPlanes;
    this.edgeMat.clippingPlanes = this.clippingPlanes;
    this.surfaceMat.needsUpdate = true;
    this.edgeMat.needsUpdate = true;
    this.syncSectionCap();
  }

  setDisplaySettings(settings: ViewSettings) {
    this.shadows = settings.shadows;
    if (this.lighting !== settings.lighting) {
      this.lighting = settings.lighting;
      const prev = this.surfaceMat;
      const common = {
        color: 0xffffff,
        vertexColors: true,
        side: THREE.DoubleSide,
        transparent: this.opacity < 0.999,
        opacity: this.opacity,
        depthWrite: this.opacity >= 0.999,
        polygonOffset: true,
        polygonOffsetFactor: 1,
        polygonOffsetUnits: 1,
        clippingPlanes: this.clippingPlanes,
      };
      this.surfaceMat = settings.lighting
        ? new THREE.MeshStandardMaterial({ ...common, roughness: 0.56, metalness: 0.1 })
        : new THREE.MeshBasicMaterial(common);
      this.surfaceMesh.material = this.surfaceMat;
      prev.dispose();
      this.capEntry?.updateAppearance({ lighting: this.lighting });
    }
    this.surfaceMesh.castShadow = this.shadows && this.lighting && this.opacity >= 0.95;
    this.surfaceMesh.receiveShadow = this.shadows && this.lighting;
    this.edgeMat.color.setHex(0x000000);
    this.edgeMat.opacity = Math.min(0.88, 0.88 * this.opacity);
  }

  setPalette(paletteId: PaletteId | string) {
    if (this.paletteId === paletteId) return;
    this.paletteId = paletteId;
    this.rebuildPaletteStops();
    this.recolorVertices();
    this.capEntry?.updateAppearance({
      color: new THREE.Color(getPalette(this.paletteId).uniformHex),
    });
  }

  setUniformColor(uniform: boolean) {
    if (this.uniformColor === uniform) return;
    this.uniformColor = uniform;
    this.recolorVertices();
  }

  setOpacity(opacity: number) {
    const clamped = Math.max(0.05, Math.min(1, opacity));
    if (Math.abs(this.opacity - clamped) < 1e-4) return;
    this.opacity = clamped;
    const transparent = clamped < 0.999;
    if (this.surfaceMat.transparent !== transparent || this.surfaceMat.depthWrite === transparent) {
      this.surfaceMat.transparent = transparent;
      this.surfaceMat.depthWrite = !transparent;
      this.surfaceMat.needsUpdate = true;
    }
    this.surfaceMat.opacity = clamped;
    this.edgeMat.opacity = Math.min(0.88, 0.88 * clamped);
    this.surfaceMesh.castShadow = this.shadows && this.lighting && clamped >= 0.95;
    this.syncSectionCap();
  }

  dispose() {
    this.disposeSectionCap();
    this.surfaceGeo.dispose();
    this.surfaceMat.dispose();
    this.edgeGeo.dispose();
    this.edgeMat.dispose();
    this.mesh.clear();
  }

  setDepthBias(_bias: number) {
    // PolygonOffset on surface material handles surface/edge ordering.
  }

  setField(field: string | undefined, range: [number, number] | null) {
    this.activeField = field;
    this.activeRange = range;
    this.recolorVertices();
  }

  setView(_camera: THREE.Camera, _height: number, _pixelRatio: number) {
    // No view-dependent shader uniforms required for triangle mesh.
  }
}
