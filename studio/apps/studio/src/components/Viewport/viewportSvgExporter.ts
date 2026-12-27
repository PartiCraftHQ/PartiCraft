import * as THREE from 'three';
import type { SvgExportMode } from '../../utils/screenshotSettings';
import { isOctreeInstancedGrid, UNIT_CUBE_EDGE_POSITIONS } from './OctreeInstancedGrid';

export interface SvgLegendSpec {
  id: string;
  label: string;
  unit?: string;
  minText: string;
  midText?: string;
  maxText: string;
  stops: ReadonlyArray<{ offset: number; color: string }>;
}

export interface SvgParticleCloudInput {
  positions: Float32Array;
  colors?: Float32Array;
  defaultColor?: string;
  radiusWorld: number;
  count: number;
  opacity?: number;
  matrixWorld?: THREE.Matrix4;
}

export interface SvgExportParams {
  width: number;
  height: number;
  camera: THREE.Camera;
  backgroundColor: string;
  mode: SvgExportMode;
  rasterBackdropDataUrl?: string | null;
  sectionPlane?: THREE.Plane | null;
  surfaceObjects?: THREE.Object3D[];
  octreeGridObjects?: THREE.Object3D[];
  sectionSliceObjects?: THREE.Object3D[];
  domainBoxObjects?: THREE.Object3D[];
  cadEdgeObjects?: THREE.Object3D[];
  boundaryPortObjects?: THREE.Object3D[];
  particleClouds?: SvgParticleCloudInput[];
  legends?: SvgLegendSpec[];
  timeHudText?: string;
  scaleBar?: { label: string; lengthPx: number } | null;
  showAxesTriad?: boolean;
  maxVectorTriangles?: number;
  maxVectorParticles?: number;
}

const EPS = 1e-7;
const DEFAULT_MAX_TRIANGLES = 25_000;
const DEFAULT_MAX_PARTICLES = 30_000;
const MAX_SVG_OCTREE_SEGMENTS = 120_000;

function fmt(n: number): string {
  if (!Number.isFinite(n)) return '0';
  const rounded = Math.round(n * 100) / 100;
  return Object.is(rounded, -0) ? '0' : String(rounded);
}

function escapeXml(value: string): string {
  return value
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
    .replaceAll("'", '&apos;');
}

function colorToHex(color: THREE.Color): string {
  return `#${color.getHexString()}`;
}

function rgbFloatToHex(r: number, g: number, b: number): string {
  const clamp = (v: number) => Math.max(0, Math.min(255, Math.round(v * 255)));
  // Quantize gently to 5-bit per channel for compact SVG <g fill="..."> grouping
  const qr = (clamp(r) >> 3) << 3;
  const qg = (clamp(g) >> 3) << 3;
  const qb = (clamp(b) >> 3) << 3;
  return `#${qr.toString(16).padStart(2, '0')}${qg.toString(16).padStart(2, '0')}${qb.toString(16).padStart(2, '0')}`;
}

function isDarkHex(hex: string): boolean {
  const clean = hex.replace('#', '').trim();
  if (clean.length !== 6) return true;
  const r = Number.parseInt(clean.slice(0, 2), 16);
  const g = Number.parseInt(clean.slice(2, 4), 16);
  const b = Number.parseInt(clean.slice(4, 6), 16);
  const luma = 0.2126 * r + 0.7152 * g + 0.0722 * b;
  return luma < 140;
}

/**
 * Exact 3D half-space segment clipping against a THREE.Plane.
 * Keeps the portion where plane.distanceToPoint(p) >= 0.
 */
export function clipSegmentToPlane(
  a: THREE.Vector3,
  b: THREE.Vector3,
  plane: THREE.Plane
): [THREE.Vector3, THREE.Vector3] | null {
  const da = plane.distanceToPoint(a);
  const db = plane.distanceToPoint(b);
  if (da < -EPS && db < -EPS) return null;
  if (da >= -EPS && db >= -EPS) return [a.clone(), b.clone()];
  const denom = da - db;
  const t = Math.abs(denom) > EPS ? Math.max(0, Math.min(1, da / denom)) : 0.5;
  const hit = new THREE.Vector3().lerpVectors(a, b, t);
  if (da < -EPS) {
    return [hit, b.clone()];
  }
  return [a.clone(), hit];
}

/**
 * Exact Sutherland-Hodgman clipping of a 3D triangle against a THREE.Plane.
 * Returns 0, 3, or 4 coplanar vertices on the kept side (distance >= 0).
 */
export function clipTriangleToPlane(
  v0: THREE.Vector3,
  v1: THREE.Vector3,
  v2: THREE.Vector3,
  plane: THREE.Plane
): THREE.Vector3[] {
  const input = [v0, v1, v2];
  const output: THREE.Vector3[] = [];
  for (let i = 0; i < input.length; i += 1) {
    const curr = input[i];
    const prev = input[(i + input.length - 1) % input.length];
    const dCurr = plane.distanceToPoint(curr);
    const dPrev = plane.distanceToPoint(prev);
    const currIn = dCurr >= -EPS;
    const prevIn = dPrev >= -EPS;
    if (currIn !== prevIn) {
      const denom = dPrev - dCurr;
      const t = Math.abs(denom) > EPS ? Math.max(0, Math.min(1, dPrev / denom)) : 0.5;
      output.push(new THREE.Vector3().lerpVectors(prev, curr, t));
    }
    if (currIn) {
      output.push(curr.clone());
    }
  }
  return output.length >= 3 ? output : [];
}

interface ProjectedPoint {
  x: number;
  y: number;
  depth: number;
  viewZ: number;
}

function getNearClip(camera: THREE.Camera): number {
  if (camera instanceof THREE.PerspectiveCamera || camera instanceof THREE.OrthographicCamera) {
    return Math.max(1e-5, camera.near);
  }
  return 1e-3;
}

function projectViewPoint(
  viewPos: THREE.Vector3,
  projectionMatrix: THREE.Matrix4,
  width: number,
  height: number
): ProjectedPoint {
  const ndc = viewPos.clone().applyMatrix4(projectionMatrix);
  return {
    x: (ndc.x * 0.5 + 0.5) * width,
    y: (-ndc.y * 0.5 + 0.5) * height,
    depth: ndc.z,
    viewZ: viewPos.z,
  };
}

function clipViewSegmentToNear(
  aView: THREE.Vector3,
  bView: THREE.Vector3,
  near: number
): [THREE.Vector3, THREE.Vector3] | null {
  const nearZ = -near;
  const aIn = aView.z <= nearZ + EPS;
  const bIn = bView.z <= nearZ + EPS;
  if (!aIn && !bIn) return null;
  if (aIn && bIn) return [aView, bView];
  const denom = bView.z - aView.z;
  const t = Math.abs(denom) > EPS ? Math.max(0, Math.min(1, (nearZ - aView.z) / denom)) : 0.5;
  const hit = new THREE.Vector3().lerpVectors(aView, bView, t);
  return aIn ? [aView, hit] : [hit, bView];
}

function collectLinePaths(
  roots: THREE.Object3D[] | undefined,
  viewMatrix: THREE.Matrix4,
  projectionMatrix: THREE.Matrix4,
  width: number,
  height: number,
  near: number,
  sectionPlane: THREE.Plane | null | undefined,
  defaultStrokeWidth: number,
  defaultColor: string
): string[] {
  if (!roots || roots.length === 0) return [];
  const buckets = new Map<string, string[]>();
  const aWorld = new THREE.Vector3();
  const bWorld = new THREE.Vector3();
  const aView = new THREE.Vector3();
  const bView = new THREE.Vector3();

  const pushSegment = (
    p0: THREE.Vector3,
    p1: THREE.Vector3,
    stroke: string,
    opacity: number,
    strokeWidth: number,
    clipPlane: THREE.Plane | null
  ) => {
    let segA = p0;
    let segB = p1;
    if (clipPlane) {
      const clipped = clipSegmentToPlane(p0, p1, clipPlane);
      if (!clipped) return;
      [segA, segB] = clipped;
    }
    aView.copy(segA).applyMatrix4(viewMatrix);
    bView.copy(segB).applyMatrix4(viewMatrix);
    const viewClipped = clipViewSegmentToNear(aView, bView, near);
    if (!viewClipped) return;
    const pa = projectViewPoint(viewClipped[0], projectionMatrix, width, height);
    const pb = projectViewPoint(viewClipped[1], projectionMatrix, width, height);
    // Reject completely off-screen segments with generous margin
    const margin = 40;
    if (
      (pa.x < -margin && pb.x < -margin) ||
      (pa.x > width + margin && pb.x > width + margin) ||
      (pa.y < -margin && pb.y < -margin) ||
      (pa.y > height + margin && pb.y > height + margin)
    ) {
      return;
    }
    const key = `${stroke}|${fmt(opacity)}|${fmt(strokeWidth)}`;
    let list = buckets.get(key);
    if (!list) {
      list = [];
      buckets.set(key, list);
    }
    list.push(`M${fmt(pa.x)} ${fmt(pa.y)}L${fmt(pb.x)} ${fmt(pb.y)}`);
  };

  for (const root of roots) {
    root.updateWorldMatrix(true, true);
    root.traverse((obj) => {
      if (!obj.visible) return;
      // Check ancestor visibility up to root
      let p: THREE.Object3D | null = obj;
      while (p && p !== root) {
        if (!p.visible) return;
        p = p.parent;
      }
      if (isOctreeInstancedGrid(obj)) {
        const leafBoxes = obj.userData?.octreeLeafBoxes;
        if (!(leafBoxes instanceof Float32Array) || leafBoxes.length < 6) return;
        const leafCount = Math.floor(leafBoxes.length / 6);
        const uniforms = obj.material.uniforms;
        const scale = typeof uniforms?.uScale?.value === 'number' ? uniforms.uScale.value : 1;
        const origin =
          uniforms?.uOrigin?.value instanceof THREE.Vector3
            ? uniforms.uOrigin.value
            : new THREE.Vector3(0, 0, 0);
        const stroke =
          uniforms?.uColor?.value instanceof THREE.Color
            ? colorToHex(uniforms.uColor.value)
            : defaultColor;
        const opacity =
          typeof uniforms?.uOpacity?.value === 'number' ? uniforms.uOpacity.value : 0.35;
        const activePlane =
          sectionPlane &&
          typeof uniforms?.uClipEnabled?.value === 'number' &&
          uniforms.uClipEnabled.value > 0.5
            ? sectionPlane
            : null;
        const worldMat = obj.matrixWorld;
        const maxLeaves = Math.max(1, Math.floor(MAX_SVG_OCTREE_SEGMENTS / 12));
        const leafStride = leafCount > maxLeaves ? Math.ceil(leafCount / maxLeaves) : 1;
        for (let leaf = 0; leaf < leafCount; leaf += leafStride) {
          const base = leaf * 6;
          const lx = leafBoxes[base]!;
          const ly = leafBoxes[base + 1]!;
          const lz = leafBoxes[base + 2]!;
          const sx = leafBoxes[base + 3]!;
          const sy = leafBoxes[base + 4]!;
          const sz = leafBoxes[base + 5]!;
          for (let e = 0; e < UNIT_CUBE_EDGE_POSITIONS.length; e += 6) {
            aWorld
              .set(
                (lx + UNIT_CUBE_EDGE_POSITIONS[e]! * sx) * scale - origin.x,
                (ly + UNIT_CUBE_EDGE_POSITIONS[e + 1]! * sy) * scale - origin.y,
                (lz + UNIT_CUBE_EDGE_POSITIONS[e + 2]! * sz) * scale - origin.z
              )
              .applyMatrix4(worldMat);
            bWorld
              .set(
                (lx + UNIT_CUBE_EDGE_POSITIONS[e + 3]! * sx) * scale - origin.x,
                (ly + UNIT_CUBE_EDGE_POSITIONS[e + 4]! * sy) * scale - origin.y,
                (lz + UNIT_CUBE_EDGE_POSITIONS[e + 5]! * sz) * scale - origin.z
              )
              .applyMatrix4(worldMat);
            pushSegment(aWorld, bWorld, stroke, opacity, defaultStrokeWidth, activePlane);
          }
        }
        return;
      }
      if (!(obj instanceof THREE.LineSegments || obj instanceof THREE.Line)) return;
      const pos = obj.geometry.getAttribute('position');
      if (!pos || pos.count < 2) return;
      const mat = Array.isArray(obj.material) ? obj.material[0] : obj.material;
      const stroke =
        mat && 'color' in mat && mat.color instanceof THREE.Color
          ? colorToHex(mat.color)
          : defaultColor;
      const opacity =
        mat && typeof mat.opacity === 'number' && mat.transparent ? mat.opacity : 1;
      const strokeWidth =
        mat && 'linewidth' in mat && typeof mat.linewidth === 'number' && mat.linewidth > 1
          ? Math.min(3, mat.linewidth)
          : defaultStrokeWidth;
      const respectSection =
        sectionPlane &&
        mat &&
        Array.isArray(mat.clippingPlanes) &&
        mat.clippingPlanes.length > 0;
      const activePlane = respectSection ? sectionPlane : null;
      const worldMat = obj.matrixWorld;
      const index = obj.geometry.getIndex();

      if (obj instanceof THREE.LineSegments) {
        if (index) {
          for (let i = 0; i + 1 < index.count; i += 2) {
            aWorld.fromBufferAttribute(pos, index.getX(i)).applyMatrix4(worldMat);
            bWorld.fromBufferAttribute(pos, index.getX(i + 1)).applyMatrix4(worldMat);
            pushSegment(aWorld, bWorld, stroke, opacity, strokeWidth, activePlane);
          }
        } else {
          for (let i = 0; i + 1 < pos.count; i += 2) {
            aWorld.fromBufferAttribute(pos, i).applyMatrix4(worldMat);
            bWorld.fromBufferAttribute(pos, i + 1).applyMatrix4(worldMat);
            pushSegment(aWorld, bWorld, stroke, opacity, strokeWidth, activePlane);
          }
        }
      } else {
        // Continuous THREE.Line or THREE.LineLoop
        const isLoop = obj instanceof THREE.LineLoop;
        const count = index ? index.count : pos.count;
        for (let i = 0; i + 1 < count; i += 1) {
          const i0 = index ? index.getX(i) : i;
          const i1 = index ? index.getX(i + 1) : i + 1;
          aWorld.fromBufferAttribute(pos, i0).applyMatrix4(worldMat);
          bWorld.fromBufferAttribute(pos, i1).applyMatrix4(worldMat);
          pushSegment(aWorld, bWorld, stroke, opacity, strokeWidth, activePlane);
        }
        if (isLoop && count >= 2) {
          const i0 = index ? index.getX(count - 1) : count - 1;
          const i1 = index ? index.getX(0) : 0;
          aWorld.fromBufferAttribute(pos, i0).applyMatrix4(worldMat);
          bWorld.fromBufferAttribute(pos, i1).applyMatrix4(worldMat);
          pushSegment(aWorld, bWorld, stroke, opacity, strokeWidth, activePlane);
        }
      }
    });
  }

  const paths: string[] = [];
  for (const [key, commands] of buckets.entries()) {
    if (commands.length === 0) continue;
    const [stroke, opacity, sw] = key.split('|');
    const opacityAttr = opacity !== '1' ? ` stroke-opacity="${opacity}"` : '';
    paths.push(
      `    <path d="${commands.join('')}" fill="none" stroke="${stroke}" stroke-width="${sw}" stroke-linecap="round" stroke-linejoin="round"${opacityAttr} />`
    );
  }
  return paths;
}

interface ProjectedTriangle {
  d: string;
  fill: string;
  opacity: number;
  depth: number;
}

function collectSurfaceTriangles(
  roots: THREE.Object3D[] | undefined,
  camera: THREE.Camera,
  viewMatrix: THREE.Matrix4,
  projectionMatrix: THREE.Matrix4,
  width: number,
  height: number,
  near: number,
  sectionPlane: THREE.Plane | null | undefined,
  maxTriangles: number
): string[] {
  if (!roots || roots.length === 0) return [];
  const triangles: ProjectedTriangle[] = [];
  const keyLightDir = new THREE.Vector3(0.45, 0.72, 0.53).normalize();
  const fillLightDir = new THREE.Vector3(-0.6, 0.25, -0.45).normalize();
  const cameraWorldPos = new THREE.Vector3();
  camera.getWorldPosition(cameraWorldPos);

  const v0 = new THREE.Vector3();
  const v1 = new THREE.Vector3();
  const v2 = new THREE.Vector3();
  const e1 = new THREE.Vector3();
  const e2 = new THREE.Vector3();
  const normal = new THREE.Vector3();
  const baseColor = new THREE.Color();
  const shadedColor = new THREE.Color();

  // First count total triangles across visible meshes to compute deterministic stride if over budget
  const meshes: THREE.Mesh[] = [];
  let totalTris = 0;
  for (const root of roots) {
    root.updateWorldMatrix(true, true);
    root.traverse((obj) => {
      if (!obj.visible || obj.userData?.isSectionStencilCap) return;
      let p: THREE.Object3D | null = obj;
      while (p && p !== root) {
        if (!p.visible || p.userData?.isSectionStencilCap) return;
        p = p.parent;
      }
      if (obj instanceof THREE.Mesh && !(obj instanceof THREE.InstancedMesh)) {
        const pos = obj.geometry.getAttribute('position');
        if (!pos) return;
        const idx = obj.geometry.getIndex();
        const triCount = Math.floor((idx ? idx.count : pos.count) / 3);
        if (triCount > 0) {
          meshes.push(obj);
          totalTris += triCount;
        }
      }
    });
  }

  const stride = totalTris > maxTriangles ? Math.ceil(totalTris / maxTriangles) : 1;

  for (const mesh of meshes) {
    const pos = mesh.geometry.getAttribute('position');
    const colorAttr = mesh.geometry.getAttribute('color');
    const idx = mesh.geometry.getIndex();
    const triCount = Math.floor((idx ? idx.count : pos.count) / 3);
    const mat = Array.isArray(mesh.material) ? mesh.material[0] : mesh.material;
    if (!mat) continue;
    const isWireframe = 'wireframe' in mat && Boolean(mat.wireframe);
    if (isWireframe) continue;
    const opacity = typeof mat.opacity === 'number' && mat.transparent ? mat.opacity : 1;
    if (opacity <= 0.01) continue;
    const matColor =
      'color' in mat && mat.color instanceof THREE.Color ? mat.color : new THREE.Color('#94a3b8');
    const keepBackfaces =
      opacity < 0.99 ||
      Boolean(sectionPlane) ||
      mat.side === THREE.DoubleSide ||
      mat.side === THREE.BackSide;
    const worldMat = mesh.matrixWorld;

    for (let t = 0; t < triCount; t += stride) {
      const i0 = idx ? idx.getX(t * 3) : t * 3;
      const i1 = idx ? idx.getX(t * 3 + 1) : t * 3 + 1;
      const i2 = idx ? idx.getX(t * 3 + 2) : t * 3 + 2;
      v0.fromBufferAttribute(pos, i0).applyMatrix4(worldMat);
      v1.fromBufferAttribute(pos, i1).applyMatrix4(worldMat);
      v2.fromBufferAttribute(pos, i2).applyMatrix4(worldMat);

      const clippedVerts = sectionPlane
        ? clipTriangleToPlane(v0, v1, v2, sectionPlane)
        : [v0, v1, v2];
      if (clippedVerts.length < 3) continue;

      e1.subVectors(v1, v0);
      e2.subVectors(v2, v0);
      normal.crossVectors(e1, e2);
      const areaLen = normal.length();
      if (areaLen < 1e-12) continue;
      normal.divideScalar(areaLen);

      if (colorAttr) {
        baseColor.setRGB(
          (colorAttr.getX(i0) + colorAttr.getX(i1) + colorAttr.getX(i2)) / 3,
          (colorAttr.getY(i0) + colorAttr.getY(i1) + colorAttr.getY(i2)) / 3,
          (colorAttr.getZ(i0) + colorAttr.getZ(i1) + colorAttr.getZ(i2)) / 3
        );
      } else {
        baseColor.copy(matColor);
      }

      const subTris: Array<[THREE.Vector3, THREE.Vector3, THREE.Vector3]> =
        clippedVerts.length === 4
          ? [
              [clippedVerts[0], clippedVerts[1], clippedVerts[2]],
              [clippedVerts[0], clippedVerts[2], clippedVerts[3]],
            ]
          : [[clippedVerts[0], clippedVerts[1], clippedVerts[2]]];

      for (const [a, b, c] of subTris) {
        const av = a.clone().applyMatrix4(viewMatrix);
        const bv = b.clone().applyMatrix4(viewMatrix);
        const cv = c.clone().applyMatrix4(viewMatrix);
        if (av.z > -near || bv.z > -near || cv.z > -near) continue;

        const pa = projectViewPoint(av, projectionMatrix, width, height);
        const pb = projectViewPoint(bv, projectionMatrix, width, height);
        const pc = projectViewPoint(cv, projectionMatrix, width, height);

        // Screen-space signed area for backface culling
        const area2d = (pb.x - pa.x) * (pc.y - pa.y) - (pc.x - pa.x) * (pb.y - pa.y);
        if (!keepBackfaces && area2d > 0) continue;

        const facingNormal = area2d > 0 ? normal.clone().negate() : normal;
        const keyDiffuse = Math.max(0, facingNormal.dot(keyLightDir));
        const fillDiffuse = Math.max(0, facingNormal.dot(fillLightDir));
        const lum = Math.min(1.15, 0.34 + 0.56 * keyDiffuse + 0.22 * fillDiffuse);
        shadedColor.copy(baseColor).multiplyScalar(lum);

        const depth = (pa.depth + pb.depth + pc.depth) / 3;
        triangles.push({
          d: `M${fmt(pa.x)} ${fmt(pa.y)}L${fmt(pb.x)} ${fmt(pb.y)}L${fmt(pc.x)} ${fmt(pc.y)}Z`,
          fill: colorToHex(shadedColor),
          opacity,
          depth,
        });
      }
    }
  }

  // Painter's sort: farthest (largest NDC z) to nearest (smallest NDC z)
  triangles.sort((a, b) => b.depth - a.depth);
  return triangles.map((tri) => {
    const opAttr = tri.opacity < 0.99 ? ` fill-opacity="${fmt(tri.opacity)}"` : '';
    return `    <path d="${tri.d}" fill="${tri.fill}" stroke="${tri.fill}" stroke-width="0.35" stroke-linejoin="round"${opAttr} />`;
  });
}

function collectParticleCircles(
  clouds: SvgParticleCloudInput[] | undefined,
  camera: THREE.Camera,
  viewMatrix: THREE.Matrix4,
  projectionMatrix: THREE.Matrix4,
  width: number,
  height: number,
  near: number,
  sectionPlane: THREE.Plane | null | undefined,
  maxParticles: number
): string[] {
  if (!clouds || clouds.length === 0) return [];
  const totalParticles = clouds.reduce((sum, item) => sum + Math.max(0, item.count), 0);
  if (totalParticles === 0) return [];
  const stride = totalParticles > maxParticles ? Math.ceil(totalParticles / maxParticles) : 1;

  const isPerspective = camera instanceof THREE.PerspectiveCamera;
  const focalPx = isPerspective
    ? height / (2 * Math.tan(THREE.MathUtils.degToRad(camera.fov) * 0.5))
    : camera instanceof THREE.OrthographicCamera
      ? height / Math.max(1e-5, (camera.top - camera.bottom) / Math.max(1e-5, camera.zoom))
      : height * 0.5;

  const projected: Array<{ x: number; y: number; r: number; depth: number; fill: string }> = [];
  const worldPos = new THREE.Vector3();
  const viewPos = new THREE.Vector3();

  for (const cloud of clouds) {
    const { positions, colors, defaultColor = '#38bdf8', radiusWorld, count, matrixWorld } = cloud;
    for (let i = 0; i < count; i += stride) {
      const i3 = i * 3;
      if (i3 + 2 >= positions.length) break;
      worldPos.set(positions[i3], positions[i3 + 1], positions[i3 + 2]);
      if (matrixWorld) worldPos.applyMatrix4(matrixWorld);
      if (sectionPlane && sectionPlane.distanceToPoint(worldPos) < -EPS) continue;
      viewPos.copy(worldPos).applyMatrix4(viewMatrix);
      if (viewPos.z > -near) continue;

      const p = projectViewPoint(viewPos, projectionMatrix, width, height);
      const rPx = isPerspective
        ? Math.max(0.9, Math.min(28, (radiusWorld * focalPx) / Math.max(near, -viewPos.z)))
        : Math.max(0.9, Math.min(28, radiusWorld * focalPx));

      if (p.x < -rPx || p.x > width + rPx || p.y < -rPx || p.y > height + rPx) continue;
      const fill =
        colors && i3 + 2 < colors.length
          ? rgbFloatToHex(colors[i3], colors[i3 + 1], colors[i3 + 2])
          : defaultColor;
      projected.push({ x: p.x, y: p.y, r: rPx, depth: p.depth, fill });
    }
  }

  projected.sort((a, b) => b.depth - a.depth);
  // Group contiguous runs by fill color to keep SVG compact while preserving depth ordering
  const elements: string[] = [];
  let idx = 0;
  while (idx < projected.length) {
    const fill = projected[idx].fill;
    const circles: string[] = [];
    while (idx < projected.length && projected[idx].fill === fill) {
      const pt = projected[idx];
      circles.push(`<circle cx="${fmt(pt.x)}" cy="${fmt(pt.y)}" r="${fmt(pt.r)}" />`);
      idx += 1;
    }
    elements.push(`    <g fill="${fill}">${circles.join('')}</g>`);
  }
  return elements;
}

function buildHudOverlay(
  params: SvgExportParams,
  width: number,
  height: number
): { defs: string[]; body: string[] } {
  const defs: string[] = [];
  const body: string[] = [];
  const darkBg = isDarkHex(params.backgroundColor);
  const textColor = darkBg ? '#f1f5f9' : '#0f172a';
  const mutedColor = darkBg ? '#cbd5e1' : '#475569';
  const panelFill = darkBg ? 'rgba(15,23,42,0.78)' : 'rgba(255,255,255,0.88)';
  const panelStroke = darkBg ? 'rgba(255,255,255,0.14)' : 'rgba(15,23,42,0.14)';

  if (params.timeHudText) {
    body.push(
      `    <text x="16" y="28" fill="${textColor}" font-family="JetBrains Mono, ui-monospace, monospace" font-size="12" font-weight="600">${escapeXml(params.timeHudText)}</text>`
    );
  }

  if (params.showAxesTriad !== false) {
    const cx = 44;
    const cy = height - 44;
    const armLen = 24;
    const invQuat = params.camera.quaternion.clone().invert();
    const axes: Array<{ label: string; vec: THREE.Vector3; color: string }> = [
      { label: 'X', vec: new THREE.Vector3(1, 0, 0).applyQuaternion(invQuat), color: '#ef4444' },
      { label: 'Y', vec: new THREE.Vector3(0, 1, 0).applyQuaternion(invQuat), color: '#22c55e' },
      { label: 'Z', vec: new THREE.Vector3(0, 0, 1).applyQuaternion(invQuat), color: '#3b82f6' },
    ];
    axes.sort((a, b) => a.vec.z - b.vec.z);
    body.push('    <g id="axes-triad">');
    for (const axis of axes) {
      const ex = cx + axis.vec.x * armLen;
      const ey = cy - axis.vec.y * armLen;
      const lx = cx + axis.vec.x * (armLen + 9);
      const ly = cy - axis.vec.y * (armLen + 9) + 3.5;
      body.push(
        `      <line x1="${fmt(cx)}" y1="${fmt(cy)}" x2="${fmt(ex)}" y2="${fmt(ey)}" stroke="${axis.color}" stroke-width="1.8" stroke-linecap="round" />`
      );
      body.push(
        `      <text x="${fmt(lx)}" y="${fmt(ly)}" text-anchor="middle" fill="${axis.color}" font-family="JetBrains Mono, ui-monospace, monospace" font-size="10" font-weight="700">${axis.label}</text>`
      );
    }
    body.push('    </g>');
  }

  if (params.scaleBar && params.scaleBar.lengthPx > 4) {
    const sx = 96;
    const sy = height - 30;
    const ex = sx + params.scaleBar.lengthPx;
    body.push('    <g id="scale-bar">');
    body.push(
      `      <path d="M${fmt(sx)} ${fmt(sy - 4)}V${fmt(sy)}H${fmt(ex)}V${fmt(sy - 4)}" fill="none" stroke="${textColor}" stroke-width="1.4" />`
    );
    body.push(
      `      <text x="${fmt((sx + ex) * 0.5)}" y="${fmt(sy - 7)}" text-anchor="middle" fill="${textColor}" font-family="JetBrains Mono, ui-monospace, monospace" font-size="10">${escapeXml(params.scaleBar.label)}</text>`
    );
    body.push('    </g>');
  }

  if (params.legends && params.legends.length > 0) {
    const cardW = 216;
    const cardH = 54;
    const gap = 8;
    let bottomY = height - 16;
    for (let i = params.legends.length - 1; i >= 0; i -= 1) {
      const leg = params.legends[i];
      const x = width - cardW - 16;
      const y = bottomY - cardH;
      bottomY = y - gap;
      const gradId = `legend-grad-${i}-${leg.id.replace(/[^a-zA-Z0-9_-]/g, '')}`;
      const stopTags = leg.stops
        .map(
          (stop) =>
            `<stop offset="${fmt(stop.offset * 100)}%" stop-color="${escapeXml(stop.color)}" />`
        )
        .join('');
      defs.push(`    <linearGradient id="${gradId}" x1="0%" y1="0%" x2="100%" y2="0%">${stopTags}</linearGradient>`);

      const title = leg.unit ? `${leg.label} (${leg.unit})` : leg.label;
      body.push(`    <g id="legend-${i}">`);
      body.push(
        `      <rect x="${fmt(x)}" y="${fmt(y)}" width="${cardW}" height="${cardH}" rx="4" fill="${panelFill}" stroke="${panelStroke}" stroke-width="1" />`
      );
      body.push(
        `      <text x="${fmt(x + 10)}" y="${fmt(y + 16)}" fill="${textColor}" font-family="sans-serif" font-size="10.5" font-weight="600">${escapeXml(title)}</text>`
      );
      body.push(
        `      <rect x="${fmt(x + 10)}" y="${fmt(y + 23)}" width="${cardW - 20}" height="10" rx="2" fill="url(#${gradId})" />`
      );
      body.push(
        `      <text x="${fmt(x + 10)}" y="${fmt(y + 46)}" fill="${mutedColor}" font-family="JetBrains Mono, ui-monospace, monospace" font-size="9.5">${escapeXml(leg.minText)}</text>`
      );
      if (leg.midText) {
        body.push(
          `      <text x="${fmt(x + cardW * 0.5)}" y="${fmt(y + 46)}" text-anchor="middle" fill="${mutedColor}" font-family="JetBrains Mono, ui-monospace, monospace" font-size="9.5">${escapeXml(leg.midText)}</text>`
        );
      }
      body.push(
        `      <text x="${fmt(x + cardW - 10)}" y="${fmt(y + 46)}" text-anchor="end" fill="${mutedColor}" font-family="JetBrains Mono, ui-monospace, monospace" font-size="9.5">${escapeXml(leg.maxText)}</text>`
      );
      body.push('    </g>');
    }
  }

  return { defs, body };
}

export function exportViewportToSvg(params: SvgExportParams): string {
  const width = Math.max(1, Math.round(params.width));
  const height = Math.max(1, Math.round(params.height));
  params.camera.updateMatrixWorld(true);
  const viewMatrix = params.camera.matrixWorldInverse.clone();
  const projectionMatrix = params.camera.projectionMatrix.clone();
  const near = getNearClip(params.camera);
  const sectionPlane = params.sectionPlane ?? null;
  const darkBg = isDarkHex(params.backgroundColor);
  const defaultGridColor = darkBg ? '#64748b' : '#475569';
  const defaultEdgeColor = darkBg ? '#e2e8f0' : '#0f172a';

  const surfacePaths =
    params.mode === 'vector'
      ? collectSurfaceTriangles(
          params.surfaceObjects,
          params.camera,
          viewMatrix,
          projectionMatrix,
          width,
          height,
          near,
          sectionPlane,
          params.maxVectorTriangles ?? DEFAULT_MAX_TRIANGLES
        )
      : [];

  const particleElements =
    params.mode === 'vector'
      ? collectParticleCircles(
          params.particleClouds,
          params.camera,
          viewMatrix,
          projectionMatrix,
          width,
          height,
          near,
          sectionPlane,
          params.maxVectorParticles ?? DEFAULT_MAX_PARTICLES
        )
      : [];

  const domainPaths = collectLinePaths(
    params.domainBoxObjects,
    viewMatrix,
    projectionMatrix,
    width,
    height,
    near,
    sectionPlane,
    1.1,
    defaultGridColor
  );

  const octreePaths = collectLinePaths(
    params.octreeGridObjects,
    viewMatrix,
    projectionMatrix,
    width,
    height,
    near,
    sectionPlane,
    0.7,
    defaultGridColor
  );

  const sectionSlicePaths = collectLinePaths(
    params.sectionSliceObjects,
    viewMatrix,
    projectionMatrix,
    width,
    height,
    near,
    null,
    1.25,
    '#29ffa4'
  );

  const cadEdgePaths = collectLinePaths(
    params.cadEdgeObjects,
    viewMatrix,
    projectionMatrix,
    width,
    height,
    near,
    sectionPlane,
    1.0,
    defaultEdgeColor
  );

  const portSurfacePaths =
    params.mode === 'vector'
      ? collectSurfaceTriangles(
          params.boundaryPortObjects,
          params.camera,
          viewMatrix,
          projectionMatrix,
          width,
          height,
          near,
          sectionPlane,
          2_500
        )
      : [];
  const portLinePaths = collectLinePaths(
    params.boundaryPortObjects,
    viewMatrix,
    projectionMatrix,
    width,
    height,
    near,
    sectionPlane,
    1.3,
    '#0ea5e9'
  );
  const portPaths = [...portSurfacePaths, ...portLinePaths];

  const hud = buildHudOverlay(params, width, height);

  const lines: string[] = [
    `<?xml version="1.0" encoding="UTF-8"?>`,
    `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${width} ${height}" width="${width}" height="${height}">`,
  ];

  if (hud.defs.length > 0) {
    lines.push('  <defs>', ...hud.defs, '  </defs>');
  }

  lines.push(
    '  <g id="background">',
    `    <rect x="0" y="0" width="${width}" height="${height}" fill="${escapeXml(params.backgroundColor || '#0d0d0f')}" />`,
    '  </g>'
  );

  if (params.mode === 'hybrid' && params.rasterBackdropDataUrl) {
    lines.push(
      '  <g id="surfaces">',
      `    <image x="0" y="0" width="${width}" height="${height}" href="${escapeXml(params.rasterBackdropDataUrl)}" preserveAspectRatio="none" />`,
      '  </g>'
    );
  } else if (surfacePaths.length > 0) {
    lines.push('  <g id="surfaces">', ...surfacePaths, '  </g>');
  }

  if (particleElements.length > 0) {
    lines.push('  <g id="particles">', ...particleElements, '  </g>');
  }

  if (octreePaths.length > 0) {
    lines.push('  <g id="octree-grid">', ...octreePaths, '  </g>');
  }

  if (sectionSlicePaths.length > 0) {
    lines.push('  <g id="section-slice-grid">', ...sectionSlicePaths, '  </g>');
  }

  if (domainPaths.length > 0) {
    lines.push('  <g id="domain-box">', ...domainPaths, '  </g>');
  }

  if (cadEdgePaths.length > 0) {
    lines.push('  <g id="cad-edges">', ...cadEdgePaths, '  </g>');
  }

  if (portPaths.length > 0) {
    lines.push('  <g id="boundary-ports">', ...portPaths, '  </g>');
  }

  if (hud.body.length > 0) {
    lines.push('  <g id="hud-overlay">', ...hud.body, '  </g>');
  }

  lines.push('</svg>');
  return lines.join('\n');
}
