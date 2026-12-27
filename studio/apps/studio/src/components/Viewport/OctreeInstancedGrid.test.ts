import * as THREE from 'three';
import { describe, expect, it, vi } from 'vitest';
import {
  OctreeInstancedGrid,
  UNIT_CUBE_EDGE_POSITIONS,
  computeOctreeLeafOpacity,
  isOctreeInstancedGrid,
} from './OctreeInstancedGrid';
import { buildGridSectionSliceGeometry } from './gridSectionSlice';
import { exportViewportToSvg } from './viewportSvgExporter';

describe('OctreeInstancedGrid & lossless 2D section slice', () => {
  it('instances 100,000 octree leaves with 24-vertex non-indexed cube, mm/m scales, and full dispose()', () => {
    const leafCount = 100_000;
    const leafBoxesM = new Float32Array(leafCount * 6);
    for (let i = 0; i < leafCount; i += 1) {
      const base = i * 6;
      leafBoxesM[base] = (i % 100) * 0.01;
      leafBoxesM[base + 1] = Math.floor((i % 10_000) / 100) * 0.01;
      leafBoxesM[base + 2] = Math.floor(i / 10_000) * 0.01;
      leafBoxesM[base + 3] = 0.01;
      leafBoxesM[base + 4] = 0.01;
      leafBoxesM[base + 5] = 0.01;
    }

    // Preprocessing mm viewport: uScale = 1000, non-zero origin
    const gridMm = new OctreeInstancedGrid(leafBoxesM, {
      scale: 1000,
      origin: [500, 500, 50],
      color: 0x64748b,
    });
    expect(isOctreeInstancedGrid(gridMm)).toBe(true);
    expect(gridMm.leafCount).toBe(leafCount);
    expect(gridMm.geometry.instanceCount).toBe(leafCount);
    expect(gridMm.geometry.getIndex()).toBeNull();
    const posAttr = gridMm.geometry.getAttribute('position');
    expect(posAttr.count).toBe(24);
    expect(UNIT_CUBE_EDGE_POSITIONS.length).toBe(72);

    const lowerAttr = gridMm.geometry.getAttribute('aBoxLower') as THREE.InterleavedBufferAttribute;
    const sizeAttr = gridMm.geometry.getAttribute('aBoxSize') as THREE.InterleavedBufferAttribute;
    expect(lowerAttr.data.array).toBe(leafBoxesM);
    expect(sizeAttr.data.array).toBe(leafBoxesM);
    expect(lowerAttr.offset).toBe(0);
    expect(sizeAttr.offset).toBe(3);

    expect(gridMm.scaleFactor).toBe(1000);
    expect(gridMm.originVector.toArray()).toEqual([500, 500, 50]);
    expect(gridMm.material.uniforms.uOpacity.value).toBeCloseTo(computeOctreeLeafOpacity(leafCount));
    expect(gridMm.userData.octreeLeafBoxes).toBe(leafBoxesM);

    // Clipping plane uniform toggle
    const plane = new THREE.Plane(new THREE.Vector3(0, 0, -1), 25);
    gridMm.setClippingPlane(plane);
    expect(gridMm.material.uniforms.uClipEnabled.value).toBe(1.0);
    expect((gridMm.material.uniforms.uClipPlane.value as THREE.Vector4).toArray()).toEqual([
      0, 0, -1, 25,
    ]);
    gridMm.setClippingPlane(null);
    expect(gridMm.material.uniforms.uClipEnabled.value).toBe(0.0);

    // Dispose releases GPU geometry, material, and typed array references
    const geoDisposeSpy = vi.spyOn(gridMm.geometry, 'dispose');
    const matDisposeSpy = vi.spyOn(gridMm.material, 'dispose');
    gridMm.dispose();
    expect(gridMm.isDisposed).toBe(true);
    expect(geoDisposeSpy).toHaveBeenCalledTimes(1);
    expect(matDisposeSpy).toHaveBeenCalledTimes(1);
    expect(gridMm.geometry.instanceCount).toBe(0);
    expect(gridMm.geometry.getAttribute('aBoxLower')).toBeUndefined();
    expect(gridMm.geometry.getAttribute('aBoxSize')).toBeUndefined();
    expect(gridMm.userData.octreeLeafBoxes).toBeNull();

    // Postprocessing metre viewport: uScale = 1, origin = [0, 0, 0]
    const gridM = new OctreeInstancedGrid(leafBoxesM.subarray(0, 60), { scale: 1 });
    expect(gridM.leafCount).toBe(10);
    expect(gridM.scaleFactor).toBe(1);
    expect(gridM.originVector.toArray()).toEqual([0, 0, 0]);
    gridM.dispose();
  });

  it('builds 100% lossless 2D section slice from leafBoxes without 40k segment truncation', () => {
    // 15,000 leaves all intersecting z = 0.5m => 60,000 exact 2D rectangle segments (> old 40,000 cap!)
    const hitLeaves = 15_000;
    const missLeaves = 500;
    const totalLeaves = hitLeaves + missLeaves;
    const leafBoxesM = new Float32Array(totalLeaves * 6);
    for (let i = 0; i < hitLeaves; i += 1) {
      const base = i * 6;
      leafBoxesM[base] = (i % 150) * 0.01;
      leafBoxesM[base + 1] = Math.floor(i / 150) * 0.01;
      leafBoxesM[base + 2] = 0.45;
      leafBoxesM[base + 3] = 0.01;
      leafBoxesM[base + 4] = 0.01;
      leafBoxesM[base + 5] = 0.1;
    }
    for (let i = 0; i < missLeaves; i += 1) {
      const base = (hitLeaves + i) * 6;
      leafBoxesM[base] = 0;
      leafBoxesM[base + 1] = 0;
      leafBoxesM[base + 2] = 2.0;
      leafBoxesM[base + 3] = 0.1;
      leafBoxesM[base + 4] = 0.1;
      leafBoxesM[base + 5] = 0.1;
    }

    const geom = buildGridSectionSliceGeometry({
      kind: 'octree',
      leafBoxes: leafBoxesM,
      edgeScale: 1000,
      origin: [100, 200, 300],
      axisIndex: 2,
      coord: 500 - 300, // z = 0.5m -> 500mm -> local 200mm
    });
    expect(geom).not.toBeNull();
    const pos = geom!.getAttribute('position');
    // Each intersected leaf emits 4 segments = 8 vertices = 24 floats; zero 40k truncation!
    expect(pos.count).toBe(hitLeaves * 8);
    expect(pos.count / 2).toBe(60_000);
    // Verify exact mm-local coordinate on cut plane (z = 200)
    expect(pos.getZ(0)).toBeCloseTo(200);
    expect(pos.getX(0)).toBeCloseTo(0 - 100);
    expect(pos.getY(0)).toBeCloseTo(0 - 200);
    geom!.dispose();
  });

  it('projects OctreeInstancedGrid cleanly during SVG export', () => {
    const boxes = new Float32Array([0, 0, 0, 1, 1, 1]);
    const grid = new OctreeInstancedGrid(boxes, { scale: 1, color: 0x64748b, opacity: 0.4 });
    const camera = new THREE.PerspectiveCamera(45, 1, 0.1, 100);
    camera.position.set(3, 3, 3);
    camera.lookAt(0.5, 0.5, 0.5);
    camera.updateMatrixWorld(true);
    camera.updateProjectionMatrix();

    const svg = exportViewportToSvg({
      width: 400,
      height: 400,
      camera,
      backgroundColor: '#101215',
      mode: 'vector',
      octreeGridObjects: [grid],
      showAxesTriad: false,
    });
    expect(svg).toContain('<g id="octree-grid">');
    expect(svg).toContain('<path d="M');
    grid.dispose();
  });
});
