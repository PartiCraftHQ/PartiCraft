import * as THREE from 'three';
import { describe, expect, it, vi } from 'vitest';
import { decodePointCloud } from './pointCloud';
import { computeSceneGridFingerprint, SimulationScene } from './SimulationScene';
import { buildPreviewGridGeometry } from '../Geometry/PrecisionCadViewport';

function buildMpm1BinaryFrame(header: Record<string, unknown>, floats: Float32Array): ArrayBuffer {
  const headerBytes = new TextEncoder().encode(JSON.stringify(header));
  const paddedHeaderLen = Math.ceil(headerBytes.byteLength / 4) * 4;
  const totalBytes = 8 + paddedHeaderLen + floats.byteLength;
  const buf = new ArrayBuffer(totalBytes);
  const view = new DataView(buf);
  const u8 = new Uint8Array(buf);
  u8.set([0x4d, 0x50, 0x4d, 0x31], 0); // "MPM1"
  view.setUint32(4, paddedHeaderLen, true);
  u8.fill(0x20, 8, 8 + paddedHeaderLen);
  u8.set(headerBytes, 8);
  new Uint8Array(buf, 8 + paddedHeaderLen).set(
    new Uint8Array(floats.buffer, floats.byteOffset, floats.byteLength)
  );
  return buf;
}

describe('Dynamic octree topology_digest, MPM1 grid_edges_floats & section clipping', () => {
  it('distinguishes consecutive adaptive octree frames via topology_digest even when edge count and endpoints match', () => {
    const sharedEdges = new Float32Array([
      0, 0, 0, 1, 0, 0,
      0.25, 0.25, 0, 0.5, 0.25, 0,
      1, 1, 0, 1, 1, 1,
    ]);
    const fp1 = computeSceneGridFingerprint(
      {
        kind: 'octree',
        cell_count: 64,
        max_level: 2,
        topology_digest: 'sha256:step-0010-leaf-hash',
        edges_m: sharedEdges,
      },
      1
    );
    const fp2 = computeSceneGridFingerprint(
      {
        kind: 'octree',
        cell_count: 64,
        max_level: 2,
        topology_digest: 'sha256:step-0011-leaf-hash',
        edges_m: sharedEdges,
      },
      1
    );
    expect(fp1).not.toBe(fp2);
    expect(fp1).toContain('sha256:step-0010-leaf-hash');
    expect(fp2).toContain('sha256:step-0011-leaf-hash');
  });

  it('decodes MPM1 binary frame per-frame computational_domain and Float32Array grid_edges_floats', () => {
    // 1 particle (x, y, z, id = 4 floats = 16 bytes) + 2 octree edges (12 floats) = 16 floats
    const payload = new Float32Array([
      0.1, 0.2, 0.3, 1,
      0, 0, 0, 1, 0, 0,
      0.5, 0, 0, 0.5, 1, 0,
    ]);
    const buffer = buildMpm1BinaryFrame(
      {
        version: 1,
        count: 1,
        total_points: 1,
        fields: [],
        computational_domain: {
          unit: 'm',
          bounds_m: { min: [0, 0, 0], max: [1, 1, 1] },
          grid: {
            kind: 'octree',
            cell_count: 16,
            max_level: 2,
            topology_digest: 'oct-frame-42',
          },
        },
        grid_edges_floats: 12,
      },
      payload
    );

    const decoded = decodePointCloud(buffer);
    expect(decoded.count).toBe(1);
    expect(decoded.computationalDomain?.grid?.kind).toBe('octree');
    expect(decoded.computationalDomain?.grid?.topology_digest).toBe('oct-frame-42');
    const edges = decoded.computationalDomain?.grid?.edges_m;
    expect(edges).toBeInstanceOf(Float32Array);
    expect(edges?.length).toBe(12);
    expect(Array.from(edges as Float32Array)).toEqual([
      0, 0, 0, 1, 0, 0,
      0.5, 0, 0, 0.5, 1, 0,
    ]);
  });

  it('accepts Float32Array grid_edges_mm in buildPreviewGridGeometry (no Array.isArray rejection)', () => {
    const floatEdges = new Float32Array([0, 0, 0, 50, 0, 0, 50, 0, 0, 50, 50, 0]);
    const geom = buildPreviewGridGeometry(
      {
        grid_kind: 'octree',
        axes_mm: { x: [0, 50], y: [0, 50], z: [0, 50] },
        grid_edges_mm: floatEdges,
      },
      [10, 0, 0]
    );
    const pos = geom.getAttribute('position');
    expect(pos.count).toBe(4);
    expect(Array.from(pos.array as Float32Array)).toEqual([
      -10, 0, 0, 40, 0, 0,
      40, 0, 0, 40, 50, 0,
    ]);
    geom.dispose();
  });

  it('applies non-empty clippingPlanes to grid/domain and builds & disposes 2D sectionSliceLayer cleanly', () => {
    const gridMat = new THREE.LineBasicMaterial({ color: 0x38bdf8 });
    const domainMat = new THREE.LineBasicMaterial({ color: 0x94a3b8 });
    const gridLine = new THREE.LineSegments(new THREE.BufferGeometry(), gridMat);
    const domainLine = new THREE.LineSegments(new THREE.BufferGeometry(), domainMat);
    const gridLayer = new THREE.Group();
    gridLayer.visible = true;
    gridLayer.add(gridLine);
    const domainLayer = new THREE.Group();
    domainLayer.visible = true;
    domainLayer.add(domainLine);
    const sectionSliceLayer = new THREE.Group();
    sectionSliceLayer.visible = false;

    const fakeScene: Record<string, unknown> = {
      settings: {
        sectionEnabled: true,
        sectionAxis: 'x',
        sectionPosition: 0.5,
        sectionFlip: false,
      },
      sectionPlane: null,
      bounds: new THREE.Box3(new THREE.Vector3(0, 0, 0), new THREE.Vector3(1, 1, 1)),
      renderer: { localClippingEnabled: false },
      gridLayer,
      domainLayer,
      sectionSliceLayer,
      gridVisible: true,
      lastGrid: {
        grid: {
          kind: 'uniform',
          axes_m: { x: [0, 0.5, 1], y: [0, 0.5, 1], z: [0, 0.5, 1] },
        },
        scale: 1,
      },
      surfaceMesh: null,
      contourLines: null,
      particleLayer: null,
      phaseLayers: {},
      rigidLayer: { setClippingPlane: vi.fn() },
      stage: { setClippingPlane: vi.fn() },
      canvas: { dataset: {} },
      background: '#0b0e14',
      computeSectionBounds: () => ({ min: [0, 0, 0], max: [1, 1, 1] }),
      rebuildSectionGuide: vi.fn(),
      rebuildSectionSlice: SimulationScene.prototype['rebuildSectionSlice'],
      applySectionClip: SimulationScene.prototype['applySectionClip'],
    };

    // Enable section clipping
    (SimulationScene.prototype['applySectionClip'] as () => void).call(fakeScene);
    expect(fakeScene.sectionPlane).toBeInstanceOf(THREE.Plane);
    expect(gridMat.clippingPlanes).toHaveLength(1);
    expect(domainMat.clippingPlanes).toHaveLength(1);
    expect(sectionSliceLayer.visible).toBe(true);
    expect(sectionSliceLayer.children.length).toBe(1);

    const sliceChild = sectionSliceLayer.children[0] as THREE.LineSegments;
    const disposeGeomSpy = vi.spyOn(sliceChild.geometry, 'dispose');
    const disposeMatSpy = vi.spyOn(sliceChild.material as THREE.Material, 'dispose');

    // Disable section clipping -> clears clippingPlanes & disposes slice resources with zero leak
    (fakeScene.settings as { sectionEnabled: boolean }).sectionEnabled = false;
    (SimulationScene.prototype['applySectionClip'] as () => void).call(fakeScene);
    expect(fakeScene.sectionPlane).toBeNull();
    expect(gridMat.clippingPlanes).toHaveLength(0);
    expect(domainMat.clippingPlanes).toHaveLength(0);
    expect(sectionSliceLayer.visible).toBe(false);
    expect(sectionSliceLayer.children.length).toBe(0);
    expect(disposeGeomSpy).toHaveBeenCalledTimes(1);
    expect(disposeMatSpy).toHaveBeenCalledTimes(1);

    gridMat.dispose();
    domainMat.dispose();
    gridLine.geometry.dispose();
    domainLine.geometry.dispose();
  });
});
