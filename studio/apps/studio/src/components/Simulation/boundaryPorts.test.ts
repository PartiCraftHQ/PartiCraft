import * as THREE from 'three';
import { describe, expect, it, vi } from 'vitest';
import {
  BOUNDARY_PORT_STYLE,
  boundaryPortsFingerprint,
  buildBoundaryPortsGroup,
  disposeBoundaryPortsGroup,
  type BoundaryPort,
} from './boundaryPorts';
import { domainMetersScale } from './computationalDomain';
import type { ComputationalDomain } from './simulationClient';

const sampleInletPort: BoundaryPort = {
  id: 'nozzle_1',
  label: '斜向喷嘴入口',
  role: 'inlet',
  placement: 'interior',
  shape: 'disk',
  mode: 'flow_rate',
  mode_label: '定量流量',
  active_time_s: [0, 2.5],
  center_m: [0.5, 0.5, 0.8],
  normal: [0, 0, -1],
  bounds_m: [0.4, 0.4, 0.8, 0.6, 0.6, 0.8],
  arrow: {
    origin_m: [0.5, 0.5, 0.8],
    direction: [0, 0, -1],
    length_m: 0.25,
  },
  mesh: {
    vertices: [
      [0.4, 0.4, 0.8],
      [0.6, 0.4, 0.8],
      [0.6, 0.6, 0.8],
      [0.4, 0.6, 0.8],
    ],
    triangles: [
      [0, 1, 2],
      [0, 2, 3],
    ],
    outline_segments: [
      [
        [0.4, 0.4, 0.8],
        [0.6, 0.4, 0.8],
      ],
      [
        [0.6, 0.4, 0.8],
        [0.6, 0.6, 0.8],
      ],
      [
        [0.6, 0.6, 0.8],
        [0.4, 0.6, 0.8],
      ],
      [
        [0.4, 0.6, 0.8],
        [0.4, 0.4, 0.8],
      ],
    ],
  },
};

const sampleOutletPort: BoundaryPort = {
  id: 'drain_x_max',
  label: '侧壁泄流口',
  role: 'outlet',
  placement: 'surface',
  plane: 'x_max',
  mode: 'pressure_zero',
  mode_label: '零压出口',
  unidirectional: true,
  center_m: [1.0, 0.5, 0.2],
  normal: [1, 0, 0],
  bounds_m: [1.0, 0.3, 0.1, 1.0, 0.7, 0.3],
  arrow: {
    origin_m: [1.0, 0.5, 0.2],
    direction: [1, 0, 0],
    length_m: 0.2,
  },
  mesh: {
    vertices: [1.0, 0.3, 0.1, 1.0, 0.7, 0.1, 1.0, 0.7, 0.3, 1.0, 0.3, 0.3],
    triangles: [0, 1, 2, 0, 2, 3],
    outline_segments: [
      1.0, 0.3, 0.1, 1.0, 0.7, 0.1,
      1.0, 0.7, 0.1, 1.0, 0.7, 0.3,
      1.0, 0.7, 0.3, 1.0, 0.3, 0.3,
      1.0, 0.3, 0.3, 1.0, 0.3, 0.1,
    ],
  },
};

describe('boundaryPorts Three.js builder & resource lifecycle', () => {
  it('handles missing or empty boundary_ports gracefully', () => {
    expect(buildBoundaryPortsGroup(undefined).children).toHaveLength(0);
    expect(buildBoundaryPortsGroup([]).children).toHaveLength(0);
    expect(boundaryPortsFingerprint(undefined, 1)).toBe('');
    expect(boundaryPortsFingerprint([], 1)).toBe('');
  });

  it('builds translucent surface, 1px outline, and directional arrows with industrial palette and unit scaling', () => {
    const group = buildBoundaryPortsGroup([sampleInletPort, sampleOutletPort], {
      scale: 1000,
      origin: [500, 500, 500],
    });

    expect(group.children).toHaveLength(2);
    const inletGroup = group.children[0] as THREE.Group;
    const outletGroup = group.children[1] as THREE.Group;

    expect(inletGroup.name).toBe('boundary-port:inlet:nozzle_1');
    expect(inletGroup.userData.role).toBe('inlet');
    expect(outletGroup.name).toBe('boundary-port:outlet:drain_x_max');
    expect(outletGroup.userData.unidirectional).toBe(true);

    const inletSurface = inletGroup.getObjectByName('boundary-port-surface') as THREE.Mesh;
    const inletOutline = inletGroup.getObjectByName('boundary-port-outline') as THREE.LineSegments;
    const inletShaft = inletGroup.getObjectByName('boundary-port-arrow-shaft') as THREE.LineSegments;
    const inletHead = inletGroup.getObjectByName('boundary-port-arrow-head') as THREE.Mesh;

    expect(inletSurface).toBeInstanceOf(THREE.Mesh);
    expect(inletOutline).toBeInstanceOf(THREE.LineSegments);
    expect(inletShaft).toBeInstanceOf(THREE.LineSegments);
    expect(inletHead).toBeInstanceOf(THREE.Mesh);

    const inletFillMat = inletSurface.material as THREE.MeshBasicMaterial;
    expect(inletFillMat.color.getHex()).toBe(BOUNDARY_PORT_STYLE.inlet.fillColor);
    expect(inletFillMat.transparent).toBe(true);
    expect(inletFillMat.depthWrite).toBe(false);

    const inletOutlineMat = inletOutline.material as THREE.LineBasicMaterial;
    expect(inletOutlineMat.color.getHex()).toBe(BOUNDARY_PORT_STYLE.inlet.outlineColor);

    // Verify mm scaling (x1000) and origin subtraction (-500)
    const inletPos = inletSurface.geometry.getAttribute('position');
    expect(Array.from(inletPos.array.slice(0, 3))).toEqual([-100, -100, 300]);

    const outletSurface = outletGroup.getObjectByName('boundary-port-surface') as THREE.Mesh;
    const outletOutline = outletGroup.getObjectByName('boundary-port-outline') as THREE.LineSegments;
    expect((outletSurface.material as THREE.MeshBasicMaterial).color.getHex()).toBe(
      BOUNDARY_PORT_STYLE.outlet.fillColor
    );
    expect((outletOutline.material as THREE.LineBasicMaterial).color.getHex()).toBe(
      BOUNDARY_PORT_STYLE.outlet.outlineColor
    );

    disposeBoundaryPortsGroup(group);
  });

  it('supports outlets without arrow and bounds_m fallback when mesh is absent', () => {
    const boundsOnlyOutlet: BoundaryPort = {
      id: 'sump_box',
      role: 'outlet',
      placement: 'interior',
      shape: 'box',
      mode: 'flow_rate',
      center_m: [0.5, 0.5, 0.1],
      bounds_m: [0.4, 0.4, 0.0, 0.6, 0.6, 0.2],
    };

    const group = buildBoundaryPortsGroup([boundsOnlyOutlet], { scale: 1 });
    expect(group.children).toHaveLength(1);
    const portGroup = group.children[0] as THREE.Group;
    expect(portGroup.getObjectByName('boundary-port-surface')).toBeUndefined();
    expect(portGroup.getObjectByName('boundary-port-arrow')).toBeUndefined();
    const outline = portGroup.getObjectByName('boundary-port-outline') as THREE.LineSegments;
    expect(outline).toBeInstanceOf(THREE.LineSegments);
    // 12 edges * 2 vertices = 24 vertices
    expect(outline.geometry.getAttribute('position').count).toBe(24);
    disposeBoundaryPortsGroup(group);
  });

  it('scales vertices_mm and outline_segments_mm accurately across metre (scale: 1) and millimetre (scale: 1000) scenes with nullable backend fields', () => {
    const mmBackendPort: BoundaryPort = {
      id: 'interior_mm_jet',
      label: null,
      role: 'inlet',
      placement: 'interior',
      plane: null,
      shape: 'polygon',
      mode: 'velocity',
      mode_label: null,
      unidirectional: null,
      active_time_s: [0.0, null],
      center_m: [0.5, 0.5, 0.8],
      normal: null,
      bounds_m: null,
      arrow: {
        origin_m: [0.5, 0.5, 0.8],
        direction: [0, 0, -1],
        length_m: 0.2,
      },
      mesh: {
        vertices: null,
        outline_segments: null,
        vertices_mm: [
          [400, 400, 800],
          [600, 400, 800],
          [600, 600, 800],
          [400, 600, 800],
        ],
        triangles: [
          [0, 1, 2],
          [0, 2, 3],
        ],
        outline_segments_mm: [
          [
            [400, 400, 800],
            [600, 400, 800],
          ],
          [
            [600, 400, 800],
            [600, 600, 800],
          ],
        ],
      },
    };

    // 1. Metre scene (scale: 1): 400 mm -> 0.4 m (must NOT stay at 400)
    const metreGroup = buildBoundaryPortsGroup([mmBackendPort], {
      scale: 1,
      origin: [0, 0, 0],
    });
    expect(metreGroup.children).toHaveLength(1);
    const metrePort = metreGroup.children[0] as THREE.Group;
    expect(metrePort.userData.label).toBe('interior_mm_jet');
    expect(metrePort.userData.plane).toBeNull();
    expect(metrePort.userData.unidirectional).toBeNull();
    expect(metrePort.userData.activeTimeS).toEqual([0.0, null]);

    const metreSurface = metrePort.getObjectByName('boundary-port-surface') as THREE.Mesh;
    const metreOutline = metrePort.getObjectByName('boundary-port-outline') as THREE.LineSegments;
    const metrePos = metreSurface.geometry.getAttribute('position');
    expect(metrePos.getX(0)).toBeCloseTo(0.4, 6);
    expect(metrePos.getY(0)).toBeCloseTo(0.4, 6);
    expect(metrePos.getZ(0)).toBeCloseTo(0.8, 6);

    const metreOutlinePos = metreOutline.geometry.getAttribute('position');
    expect(metreOutlinePos.getX(0)).toBeCloseTo(0.4, 6);
    expect(metreOutlinePos.getY(0)).toBeCloseTo(0.4, 6);
    expect(metreOutlinePos.getZ(0)).toBeCloseTo(0.8, 6);
    expect(metreOutlinePos.getX(1)).toBeCloseTo(0.6, 6);
    disposeBoundaryPortsGroup(metreGroup);

    // 2. Millimetre scene (scale: 1000): 400 mm * (1000 / 1000) - 500 = -100 mm
    const mmGroup = buildBoundaryPortsGroup([mmBackendPort], {
      scale: 1000,
      origin: [500, 500, 500],
    });
    expect(mmGroup.children).toHaveLength(1);
    const mmPort = mmGroup.children[0] as THREE.Group;
    const mmSurface = mmPort.getObjectByName('boundary-port-surface') as THREE.Mesh;
    const mmOutline = mmPort.getObjectByName('boundary-port-outline') as THREE.LineSegments;
    const mmPos = mmSurface.geometry.getAttribute('position');
    expect(Array.from(mmPos.array.slice(0, 3))).toEqual([-100, -100, 300]);

    const mmOutlinePos = mmOutline.geometry.getAttribute('position');
    expect(Array.from(mmOutlinePos.array.slice(0, 6))).toEqual([-100, -100, 300, 100, -100, 300]);
    disposeBoundaryPortsGroup(mmGroup);
  });

  it('disposes every BufferGeometry and Material without leaks', () => {
    const group = buildBoundaryPortsGroup([sampleInletPort, sampleOutletPort]);
    let geoCount = 0;
    let matCount = 0;
    let geoDisposeCalls = 0;
    let matDisposeCalls = 0;

    group.traverse((obj) => {
      const renderable = obj as THREE.Mesh | THREE.LineSegments;
      if (renderable.geometry) {
        geoCount += 1;
        vi.spyOn(renderable.geometry, 'dispose').mockImplementation(() => {
          geoDisposeCalls += 1;
        });
      }
      if (renderable.material) {
        const mats = Array.isArray(renderable.material)
          ? renderable.material
          : [renderable.material];
        mats.forEach((m) => {
          matCount += 1;
          vi.spyOn(m, 'dispose').mockImplementation(() => {
            matDisposeCalls += 1;
          });
        });
      }
    });

    expect(geoCount).toBeGreaterThanOrEqual(8);
    expect(matCount).toBeGreaterThanOrEqual(8);

    disposeBoundaryPortsGroup(group);

    expect(group.children).toHaveLength(0);
    expect(geoDisposeCalls).toBe(geoCount);
    expect(matDisposeCalls).toBe(matCount);
  });

  it.each(['vertices', 'vertices_mm', 'triangles', 'outline_segments', 'outline_segments_mm'] as const)(
    'detects equal-length changes to %s with unchanged bounds and arrow',
    (key) => {
      const points = [[0, 0.010, 0], [1, 0, 0], [1, 1, 1]];
      const port: BoundaryPort = { ...sampleInletPort, mesh: { [key]: points } };
      const before = boundaryPortsFingerprint([port], 1);
      points[0][1] = 0.025;
      expect(boundaryPortsFingerprint([port], 1)).not.toBe(before);
      const copy = { ...port, mesh: { [key]: points.map((row) => [...row]) } };
      expect(boundaryPortsFingerprint([copy], 1)).toBe(boundaryPortsFingerprint([port], 1));
    }
  );

  it('computes deterministic fingerprints and unit conversion scales', () => {
    const fp1 = boundaryPortsFingerprint([sampleInletPort], 1);
    const fp2 = boundaryPortsFingerprint([sampleInletPort], 1);
    const fpScaled = boundaryPortsFingerprint([sampleInletPort], 1000);
    const fpBoth = boundaryPortsFingerprint([sampleInletPort, sampleOutletPort], 1);
    expect(fp1).toBe(fp2);
    expect(fp1).not.toBe(fpScaled);
    expect(fp1).not.toBe(fpBoth);

    const domain: ComputationalDomain = {
      solver: 'mpm',
      source: 'input',
      units: 'm',
      bounding_box: [
        [0, 0, 0],
        [1, 1, 1],
      ],
      fixed_planes: [],
      outlet_planes: [],
      boundary_ports: [sampleInletPort],
    };
    expect(domainMetersScale(domain, 'm')).toBe(1);
    expect(domainMetersScale(domain, 'cm')).toBe(100);
    expect(domainMetersScale(domain, 'mm')).toBe(1000);
    expect(domainMetersScale(domain, 'model units')).toBeUndefined();
  });
});
