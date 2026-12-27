import * as THREE from 'three';
import { describe, expect, it } from 'vitest';
import { buildGridSectionSliceGeometry } from './gridSectionSlice';
import {
  clipSegmentToPlane,
  clipTriangleToPlane,
  exportViewportToSvg,
} from './viewportSvgExporter';

describe('viewportSvgExporter & gridSectionSlice', () => {
  it('clips 3D segments accurately against a THREE.Plane', () => {
    // Keep x <= 0.5  =>  normal = (-1, 0, 0), constant = 0.5  =>  -x + 0.5 >= 0
    const plane = new THREE.Plane(new THREE.Vector3(-1, 0, 0), 0.5);

    const clipped = clipSegmentToPlane(
      new THREE.Vector3(0, 1, 2),
      new THREE.Vector3(1, 3, 2),
      plane
    );
    expect(clipped).not.toBeNull();
    expect(clipped![0].x).toBeCloseTo(0, 6);
    expect(clipped![1].x).toBeCloseTo(0.5, 6);
    expect(clipped![1].y).toBeCloseTo(2, 6);

    const rejected = clipSegmentToPlane(
      new THREE.Vector3(0.6, 0, 0),
      new THREE.Vector3(1.2, 0, 0),
      plane
    );
    expect(rejected).toBeNull();
  });

  it('clips 3D triangles via Sutherland-Hodgman into 0, 3 (triangle), or 4 (quad) vertices', () => {
    const plane = new THREE.Plane(new THREE.Vector3(-1, 0, 0), 0.5);
    // 2 vertices inside (x=0), 1 outside (x=1) => clipped quad (4 vertices)
    const quadVerts = clipTriangleToPlane(
      new THREE.Vector3(0, 0, 0),
      new THREE.Vector3(0, 1, 0),
      new THREE.Vector3(1, 0.5, 0),
      plane
    );
    expect(quadVerts).toHaveLength(4);
    for (const v of quadVerts) {
      expect(v.x).toBeLessThanOrEqual(0.5 + 1e-5);
    }

    // 1 vertex inside, 2 outside => clipped triangle (3 vertices)
    const triVerts = clipTriangleToPlane(
      new THREE.Vector3(0, 0, 0),
      new THREE.Vector3(1, 0, 0),
      new THREE.Vector3(1, 1, 0),
      plane
    );
    expect(triVerts).toHaveLength(3);
    for (const v of triVerts) {
      expect(v.x).toBeLessThanOrEqual(0.5 + 1e-5);
    }
  });

  it('builds exact 2D cut-plane grid geometry for both structured axes_m and octree wireframes', () => {
    const structured = buildGridSectionSliceGeometry({
      kind: 'uniform',
      axes_m: { x: [0, 0.5, 1.0], y: [0, 0.5, 1.0], z: [0, 0.5, 1.0] },
      edgeScale: 1,
      axisIndex: 0,
      coord: 0.4,
    });
    expect(structured).not.toBeNull();
    const sPos = structured!.getAttribute('position').array as Float32Array;
    // 3 Y lines + 3 Z lines = 6 segments = 12 vertices
    expect(structured!.getAttribute('position').count).toBe(12);
    for (let i = 0; i < sPos.length; i += 3) {
      expect(sPos[i]).toBeCloseTo(0.4, 5);
    }
    structured!.dispose();

    // Unit cube octree leaf [0,1]^3 has 12 edges
    const cubeEdges = new Float32Array([
      // 4 X-edges
      0, 0, 0, 1, 0, 0,
      0, 1, 0, 1, 1, 0,
      0, 0, 1, 1, 0, 1,
      0, 1, 1, 1, 1, 1,
      // 4 Y-edges
      0, 0, 0, 0, 1, 0,
      1, 0, 0, 1, 1, 0,
      0, 0, 1, 0, 1, 1,
      1, 0, 1, 1, 1, 1,
      // 4 Z-edges
      0, 0, 0, 0, 0, 1,
      1, 0, 0, 1, 0, 1,
      0, 1, 0, 0, 1, 1,
      1, 1, 0, 1, 1, 1,
    ]);
    const octreeSlice = buildGridSectionSliceGeometry({
      kind: 'octree',
      edges: cubeEdges,
      edgeScale: 1,
      axisIndex: 0,
      coord: 0.5,
    });
    expect(octreeSlice).not.toBeNull();
    // Cut plane intersects 4 side faces => 4 square boundary edges => 8 vertices
    expect(octreeSlice!.getAttribute('position').count).toBe(8);
    const oPos = octreeSlice!.getAttribute('position').array as Float32Array;
    for (let i = 0; i < oPos.length; i += 3) {
      expect(oPos[i]).toBeCloseTo(0.5, 5);
    }
    octreeSlice!.dispose();
  });

  it('exports valid layered SVG with sectionPlane clipping, octree edges, CAD edges, particles and vector legend', () => {
    const camera = new THREE.PerspectiveCamera(45, 800 / 600, 0.1, 100);
    camera.position.set(2.5, 2.2, 3.0);
    camera.lookAt(0.5, 0.5, 0.5);
    camera.updateMatrixWorld(true);
    camera.updateProjectionMatrix();

    // Octree grid lines
    const gridGeom = new THREE.BufferGeometry();
    gridGeom.setAttribute(
      'position',
      new THREE.Float32BufferAttribute([0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 1], 3)
    );
    const gridLines = new THREE.LineSegments(gridGeom, new THREE.LineBasicMaterial({ color: 0x38bdf8 }));
    gridLines.updateMatrixWorld(true);

    // CAD surface + edges
    const boxGeom = new THREE.BoxGeometry(1, 1, 1);
    const boxMesh = new THREE.Mesh(boxGeom, new THREE.MeshStandardMaterial({ color: 0x94a3b8 }));
    boxMesh.position.set(0.5, 0.5, 0.5);
    boxMesh.updateMatrixWorld(true);

    const edgeGeom = new THREE.EdgesGeometry(boxGeom);
    const cadEdges = new THREE.LineSegments(edgeGeom, new THREE.LineBasicMaterial({ color: 0x1e293b }));
    cadEdges.position.set(0.5, 0.5, 0.5);
    cadEdges.updateMatrixWorld(true);

    const sectionPlane = new THREE.Plane(new THREE.Vector3(-1, 0, 0), 0.5);

    const svg = exportViewportToSvg({
      width: 800,
      height: 600,
      camera,
      backgroundColor: '#0b0e14',
      mode: 'vector',
      sectionPlane,
      surfaceObjects: [boxMesh],
      octreeGridObjects: [gridLines],
      cadEdgeObjects: [cadEdges],
      particleClouds: [
        {
          positions: new Float32Array([0.2, 0.3, 0.4, 0.8, 0.3, 0.4]), // second particle clipped out
          count: 2,
          radiusWorld: 0.03,
          defaultColor: '#38bdf8',
        },
      ],
      legends: [
        {
          id: 'vel',
          label: 'Velocity',
          unit: 'm/s',
          minText: '0.00',
          midText: '1.50',
          maxText: '3.00',
          stops: [
            { offset: 0, color: '#2563eb' },
            { offset: 1, color: '#ef4444' },
          ],
        },
      ],
      timeHudText: 't = 0.25 s',
      showAxesTriad: true,
    });

    expect(svg.startsWith('<?xml')).toBe(true);
    expect(svg).toContain('<svg ');
    expect(svg.endsWith('</svg>')).toBe(true);
    expect(svg).toContain('id="surfaces"');
    expect(svg).toContain('id="particles"');
    expect(svg).toContain('id="octree-grid"');
    expect(svg).toContain('id="cad-edges"');
    expect(svg).toContain('id="hud-overlay"');
    expect(svg).toContain('<linearGradient');
    expect(svg).toContain('Velocity');
    expect(svg).toContain('t = 0.25 s');
    // Only 1 particle should survive sectionPlane clipping (x=0.2 <= 0.5, x=0.8 > 0.5)
    const particleCircles = svg.match(/<circle\b/g) ?? [];
    expect(particleCircles.length).toBe(1);

    // Hybrid mode embeds raster backdrop + vector wireframes
    const hybridSvg = exportViewportToSvg({
      width: 800,
      height: 600,
      camera,
      backgroundColor: '#0b0e14',
      mode: 'hybrid',
      rasterBackdropDataUrl: 'data:image/png;base64,iVBORw0KGgo=',
      sectionPlane,
      octreeGridObjects: [gridLines],
      cadEdgeObjects: [cadEdges],
    });
    expect(hybridSvg).toContain('<image');
    expect(hybridSvg).toContain('data:image/png;base64,iVBORw0KGgo=');
    expect(hybridSvg).toContain('id="octree-grid"');

    gridGeom.dispose();
    boxGeom.dispose();
    edgeGeom.dispose();
  });

  it('clips line segments against sectionPlane only when material.clippingPlanes is active', () => {
    const camera = new THREE.PerspectiveCamera(45, 800 / 600, 0.1, 100);
    camera.position.set(0.5, 0.5, 3.0);
    camera.lookAt(0.5, 0.5, 0);
    camera.updateMatrixWorld(true);
    camera.updateProjectionMatrix();

    // Keep x <= 0.5; segment lies wholly in x > 0.5 (x in [0.7, 0.9])
    const sectionPlane = new THREE.Plane(new THREE.Vector3(-1, 0, 0), 0.5);
    const outsideGeom = new THREE.BufferGeometry();
    outsideGeom.setAttribute(
      'position',
      new THREE.Float32BufferAttribute([0.7, 0.5, 0, 0.9, 0.5, 0], 3)
    );

    const clippedLine = new THREE.LineSegments(
      outsideGeom,
      new THREE.LineBasicMaterial({ color: 0xff3333, clippingPlanes: [sectionPlane] })
    );
    const unclippedLine = new THREE.LineSegments(
      outsideGeom,
      new THREE.LineBasicMaterial({ color: 0x22c55e })
    );

    const svg = exportViewportToSvg({
      width: 400,
      height: 300,
      camera,
      backgroundColor: '#0b0e14',
      mode: 'vector',
      sectionPlane,
      cadEdgeObjects: [clippedLine, unclippedLine],
    });

    // Clipped material in x > 0.5 must be culled, while unclipped material must survive
    expect(svg).not.toContain('stroke="#ff3333"');
    expect(svg).toContain('stroke="#22c55e"');

    outsideGeom.dispose();
    (clippedLine.material as THREE.Material).dispose();
    (unclippedLine.material as THREE.Material).dispose();
  });
});
