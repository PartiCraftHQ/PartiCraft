import * as THREE from 'three';
import { describe, expect, it, vi } from 'vitest';
import {
  SECTION_CAP_RENDER_ORDER_BASE,
  SECTION_GUIDE_RENDER_ORDER,
  SECTION_SLICE_RENDER_ORDER,
  SectionStencilCapController,
  buildClosedBodyColorGroupedIndices,
  buildColorGroupedTriangleIndices,
} from './sectionStencilCap';
import { RigidBodyLayer } from '../Simulation/RigidBodyLayer';
import { PhaseMeshLayer } from '../Simulation/PhaseMeshLayer';
import { PresentationStage } from '../Simulation/PresentationStage';
import { SimulationScene } from '../Simulation/SimulationScene';
import type { WebGLCapabilityProfile } from '../Simulation/renderCapabilities';
import { DEFAULT_VIEW_SETTINGS } from '../Simulation/viewSettings';
import { CadScene, type PrecisionCadMesh } from '../Geometry/PrecisionCadViewport';
import { computeBodyKeys } from '../Geometry/cadEntityStats';
import {
  DEFAULT_CAD_VIEWPORT_SETTINGS,
  getCadGeometryPreset,
  resolveCadTriangleColors,
} from '../Geometry/cadViewStyles';
import type { CadDocument } from '../../geometry/precisionCad';
import type { PointCloud } from '../Simulation/pointCloud';
import type { RigidBody, RigidPose } from '../Simulation/simulationClient';

function makeBoxGeometry(): THREE.BufferGeometry {
  const geo = new THREE.BoxGeometry(2, 2, 2);
  geo.computeBoundingBox();
  return geo;
}

describe('HUB-111: Hardware WebGL stencil cross-section capping', () => {
  it('partitions multi-color triangle indices accurately and respects visibility filter', () => {
    const rawIndices = new Uint32Array([0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11]);
    const triColors = new Uint32Array([0xd08c46, 0x3b9ae1, 0xd08c46, 0x7e8b9b]);

    const allGroups = buildColorGroupedTriangleIndices(rawIndices, triColors);
    expect(allGroups).toHaveLength(3);
    expect(allGroups[0]!.colorHex).toBe(0xd08c46);
    expect(Array.from(allGroups[0]!.indices)).toEqual([0, 1, 2, 6, 7, 8]);
    expect(allGroups[1]!.colorHex).toBe(0x3b9ae1);
    expect(Array.from(allGroups[1]!.indices)).toEqual([3, 4, 5]);
    expect(allGroups[2]!.colorHex).toBe(0x7e8b9b);
    expect(Array.from(allGroups[2]!.indices)).toEqual([9, 10, 11]);

    // Filter out triangle 0 and 3 -> only triangle 1 (blue) and 2 (ochre) remain
    const visibleOnly = buildColorGroupedTriangleIndices(rawIndices, triColors, [1, 2]);
    expect(visibleOnly).toHaveLength(2);
    expect(visibleOnly.map((g) => g.colorHex)).toEqual([0x3b9ae1, 0xd08c46]);
    expect(Array.from(visibleOnly[0]!.indices)).toEqual([3, 4, 5]);
    expect(Array.from(visibleOnly[1]!.indices)).toEqual([6, 7, 8]);
  });

  it('builds strictly ordered stencil triplets with auto-zeroing cap pass and zero GPU leak on dispose', () => {
    const sourceGeo = makeBoxGeometry();
    const origPosAttr = sourceGeo.getAttribute('position');
    const rawIdx = sourceGeo.getIndex()!.array;
    const triCount = rawIdx.length / 3;
    const triColors = new Uint32Array(triCount);
    for (let i = 0; i < triCount; i += 1) {
      triColors[i] = i < triCount / 2 ? 0xd08c46 : 0x3b9ae1;
    }

    const groups = buildColorGroupedTriangleIndices(rawIdx, triColors);
    const controller = new SectionStencilCapController(SECTION_CAP_RENDER_ORDER_BASE);
    const entries = controller.addColorGroupedSolid(sourceGeo, groups, {
      roughness: 0.62,
      metalness: 0.14,
      lighting: true,
    });

    expect(entries).toHaveLength(2);
    expect(controller.entryCount).toBe(2);

    // Verify strictly sequential renderOrder and below slice/guide overlay orders
    expect(entries[0]!.backMesh.renderOrder).toBe(100);
    expect(entries[0]!.frontMesh.renderOrder).toBe(101);
    expect(entries[0]!.capMesh.renderOrder).toBe(102);
    expect(entries[1]!.backMesh.renderOrder).toBe(103);
    expect(entries[1]!.frontMesh.renderOrder).toBe(104);
    expect(entries[1]!.capMesh.renderOrder).toBe(105);
    expect(entries[1]!.capMesh.renderOrder).toBeLessThan(SECTION_SLICE_RENDER_ORDER);
    expect(SECTION_SLICE_RENDER_ORDER).toBeLessThan(SECTION_GUIDE_RENDER_ORDER);

    // Verify exact stencil states on Back, Front, and Cap materials
    const e0 = entries[0]!;
    expect(e0.backMaterial.side).toBe(THREE.BackSide);
    expect(e0.backMaterial.depthTest).toBe(false);
    expect(e0.backMaterial.depthWrite).toBe(false);
    expect(e0.backMaterial.colorWrite).toBe(false);
    expect(e0.backMaterial.stencilWrite).toBe(true);
    expect(e0.backMaterial.stencilFunc).toBe(THREE.AlwaysStencilFunc);
    expect(e0.backMaterial.stencilZPass).toBe(THREE.IncrementWrapStencilOp);

    expect(e0.frontMaterial.side).toBe(THREE.FrontSide);
    expect(e0.frontMaterial.depthTest).toBe(false);
    expect(e0.frontMaterial.depthWrite).toBe(false);
    expect(e0.frontMaterial.colorWrite).toBe(false);
    expect(e0.frontMaterial.stencilWrite).toBe(true);
    expect(e0.frontMaterial.stencilFunc).toBe(THREE.AlwaysStencilFunc);
    expect(e0.frontMaterial.stencilZPass).toBe(THREE.DecrementWrapStencilOp);

    expect(e0.capMaterial).toBeInstanceOf(THREE.MeshStandardMaterial);
    expect(e0.capMaterial.color.getHex()).toBe(0xd08c46);
    expect(entries[1]!.capMaterial.color.getHex()).toBe(0x3b9ae1);
    expect(e0.capMaterial.side).toBe(THREE.DoubleSide);
    expect(e0.capMaterial.polygonOffset).toBe(true);
    expect(e0.capMaterial.depthTest).toBe(true);
    expect(e0.capMaterial.depthWrite).toBe(true);
    expect(e0.capMaterial.colorWrite).toBe(true);
    expect(e0.capMaterial.stencilWrite).toBe(true);
    expect(e0.capMaterial.stencilFunc).toBe(THREE.NotEqualStencilFunc);
    expect(e0.capMaterial.stencilRef).toBe(0);
    expect(e0.capMaterial.stencilFail).toBe(THREE.ZeroStencilOp);
    expect(e0.capMaterial.stencilZFail).toBe(THREE.ZeroStencilOp);
    expect(e0.capMaterial.stencilZPass).toBe(THREE.ZeroStencilOp);

    // Update plane pose: x <= 0.4 kept => plane normal (-1, 0, 0), constant 0.4, outward cap normal (+1, 0, 0)
    const plane = new THREE.Plane(new THREE.Vector3(-1, 0, 0), 0.4);
    const bounds = new THREE.Box3(new THREE.Vector3(-1, -1, -1), new THREE.Vector3(1, 1, 1));
    controller.updatePlane(plane, bounds);

    expect(e0.capMesh.position.x).toBeCloseTo(0.4, 5);
    const capNormal = new THREE.Vector3(0, 0, 1).applyQuaternion(e0.capMesh.quaternion);
    expect(capNormal.x).toBeCloseTo(1, 5);
    expect(capNormal.y).toBeCloseTo(0, 5);
    expect(capNormal.z).toBeCloseTo(0, 5);
    expect(e0.capMesh.scale.x).toBeGreaterThan(2);

    // Switching lighting off replaces MeshStandardMaterial with MeshBasicMaterial and disposes old material
    const oldCapDispose = vi.spyOn(e0.capMaterial, 'dispose');
    controller.setLighting(false);
    expect(oldCapDispose).toHaveBeenCalledTimes(1);
    expect(e0.capMaterial).toBeInstanceOf(THREE.MeshBasicMaterial);
    expect(e0.capMaterial.color.getHex()).toBe(0xd08c46);

    // Dispose cleans up sub-geometries and materials without touching parent geometry's position attribute
    const subGeoDispose = vi.spyOn(e0.backMesh.geometry, 'dispose');
    const backMatDispose = vi.spyOn(e0.backMaterial, 'dispose');
    const frontMatDispose = vi.spyOn(e0.frontMaterial, 'dispose');
    const capMatDispose = vi.spyOn(e0.capMaterial, 'dispose');
    const capPlaneDispose = vi.spyOn(e0.capMesh.geometry, 'dispose');

    controller.dispose();
    expect(subGeoDispose).toHaveBeenCalledTimes(1);
    expect(backMatDispose).toHaveBeenCalledTimes(1);
    expect(frontMatDispose).toHaveBeenCalledTimes(1);
    expect(capMatDispose).toHaveBeenCalledTimes(1);
    expect(capPlaneDispose).toHaveBeenCalledTimes(1);
    expect(e0.backMesh.geometry.getAttribute('position')).toBeUndefined();
    expect(sourceGeo.getAttribute('position')).toBe(origPosAttr);
    sourceGeo.dispose();
  });

  it('syncs RigidBodyLayer stencil cap transforms per frame and disposes cleanly', () => {
    const bodies: RigidBody[] = [
      {
        body_id: 1,
        name: 'cutterhead',
        local_center_m: [0, 0, 0],
        vertices: [
          [0, 0, 0],
          [1, 0, 0],
          [0, 1, 0],
          [0, 0, 1],
        ],
        faces: [
          [0, 1, 2],
          [0, 1, 3],
          [1, 2, 3],
          [2, 0, 3],
        ],
      },
    ];
    const poseA: RigidPose = {
      body_id: 1,
      name: 'cutterhead',
      center_m: [2, 3, 4],
      rotation: [
        [1, 0, 0],
        [0, 1, 0],
        [0, 0, 1],
      ],
    };
    const poseB: RigidPose = {
      body_id: 1,
      name: 'cutterhead',
      center_m: [5, 6, 7],
      rotation: [
        [0, -1, 0],
        [1, 0, 0],
        [0, 0, 1],
      ],
    };

    const layer = new RigidBodyLayer();
    layer.update(bodies, [poseA], true);
    expect(layer.group.children).toHaveLength(1);

    const plane = new THREE.Plane(new THREE.Vector3(0, -1, 0), 3.5);
    layer.setClippingPlane(plane, new THREE.Box3(new THREE.Vector3(0, 0, 0), new THREE.Vector3(10, 10, 10)));
    const capGroup = layer.group.children.find((c) => c.userData?.isSectionStencilCap) as THREE.Group;
    expect(capGroup).toBeDefined();
    const entryGroup = capGroup.children[0] as THREE.Group;
    const backMesh = entryGroup.children[0] as THREE.Mesh;
    expect(backMesh.matrix.elements[12]).toBe(2);
    expect(backMesh.matrix.elements[13]).toBe(3);
    expect(backMesh.matrix.elements[14]).toBe(4);

    // Frame update moves rigid body -> stencil meshes follow exact matrix
    layer.update(bodies, [poseB], true);
    expect(backMesh.matrix.elements[12]).toBe(5);
    expect(backMesh.matrix.elements[13]).toBe(6);
    expect(backMesh.matrix.elements[14]).toBe(7);
    expect(entryGroup.visible).toBe(true);

    // Missing pose hides rigid body and its stencil cap entry
    layer.update(bodies, [], true);
    expect(entryGroup.visible).toBe(false);

    // Disabling section clipping removes and disposes caps
    layer.setClippingPlane(null);
    expect(layer.group.children.find((c) => c.userData?.isSectionStencilCap)).toBeUndefined();
    layer.dispose();
    expect(layer.group.children).toHaveLength(0);
  });

  it('uses pure black 0x000000 crease edges and opaque-only stencil cap in PhaseMeshLayer', () => {
    const cloud: PointCloud = {
      positions: new Float32Array([0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1]),
      triangles: new Uint32Array([0, 1, 2, 0, 1, 3, 1, 2, 3, 2, 0, 3]),
      ids: new Uint32Array([0, 1, 2, 3]),
      fields: {},
      ranges: {},
      bounds: [
        [0, 0, 0],
        [1, 1, 1],
      ],
      count: 4,
      totalCount: 4,
      sampled: false,
      fieldRangeScope: 'full',
    };

    const layer = new PhaseMeshLayer(cloud);
    const edgeLines = layer.mesh.children.find((c) => c instanceof THREE.LineSegments) as THREE.LineSegments;
    const edgeMat = edgeLines.material as THREE.LineBasicMaterial;
    expect(edgeMat.color.getHex()).toBe(0x000000);
    expect(edgeMat.opacity).toBeCloseTo(0.88, 2);

    const plane = new THREE.Plane(new THREE.Vector3(-1, 0, 0), 0.5);
    layer.setClippingPlane(plane, 120);
    const capGroup = layer.mesh.children.find((c) => c.userData?.isSectionStencilCap) as THREE.Group;
    expect(capGroup).toBeDefined();
    expect(capGroup.visible).toBe(true);

    // Translucent phase hides stencil cap
    layer.setOpacity(0.5);
    expect(capGroup.visible).toBe(false);
    expect(edgeMat.opacity).toBeCloseTo(0.44, 2);

    // Restoring opaque re-enables stencil cap
    layer.setOpacity(1.0);
    expect(capGroup.visible).toBe(true);

    // Disabling section removes cap cleanly
    layer.setClippingPlane(null);
    expect(layer.mesh.children.find((c) => c.userData?.isSectionStencilCap)).toBeUndefined();
    layer.dispose();
    expect(layer.mesh.children).toHaveLength(0);
  });

  it('keeps single-body multi-face-color solids (by_geometry) & through-hole plates (by_modeling) in one closed stencil entry, and skips bodies opened by hiddenFaceIds', () => {
    // 1. Non-cubic single solid (20 x 10 x 4 mm): top/bottom faces have largest area (200 mm² each)
    const makeSolidBox = (
      ox: number,
      lx: number,
      ly: number,
      lz: number,
      prefix: string
    ): { vertices: number[][]; triangles: number[][]; face_ids: string[] } => ({
      vertices: [
        [ox, 0, 0],
        [ox + lx, 0, 0],
        [ox + lx, ly, 0],
        [ox, ly, 0],
        [ox, 0, lz],
        [ox + lx, 0, lz],
        [ox + lx, ly, lz],
        [ox, ly, lz],
      ],
      triangles: [
        [0, 2, 1], [0, 3, 2], // bottom (area lx*ly)
        [4, 5, 6], [4, 6, 7], // top (area lx*ly)
        [0, 1, 5], [0, 5, 4], // front (area lx*lz)
        [2, 3, 7], [2, 7, 6], // back (area lx*lz)
        [0, 4, 7], [0, 7, 3], // left (area ly*lz)
        [1, 2, 6], [1, 6, 5], // right (area ly*lz)
      ],
      face_ids: [
        `${prefix}:bottom`, `${prefix}:bottom`,
        `${prefix}:top`, `${prefix}:top`,
        `${prefix}:front`, `${prefix}:front`,
        `${prefix}:back`, `${prefix}:back`,
        `${prefix}:left`, `${prefix}:left`,
        `${prefix}:right`, `${prefix}:right`,
      ],
    });

    const singleBox: PrecisionCadMesh = makeSolidBox(0, 20, 10, 4, 'box');
    const singleBodyKeys = computeBodyKeys(singleBox);
    expect(new Set(singleBodyKeys).size).toBe(1);

    const byGeoColors = resolveCadTriangleColors(singleBox, null, 'by_geometry');
    // `by_geometry` colors each face differently on a single-body model
    expect(new Set(byGeoColors).size).toBe(6);

    const singleRawIndices = new Uint32Array(singleBox.triangles.flat());
    const singlePositions = new Float32Array(singleBox.vertices.flat());
    const singleGroups = buildClosedBodyColorGroupedIndices({
      rawIndices: singleRawIndices,
      positions: singlePositions,
      triColors: byGeoColors,
      bodyKeys: singleBodyKeys,
      faceIds: singleBox.face_ids,
    });
    // Entire closed body MUST remain undivided in 1 stencil entry (all 12 triangles = 36 indices)
    expect(singleGroups).toHaveLength(1);
    expect(singleGroups[0]!.indices).toHaveLength(36);
    expect(singleGroups[0]!.colorHex).toBe(byGeoColors[0]); // dominant largest-area face color

    // Hiding a single face (`box:top`) breaks watertightness -> skip body cap entirely (0 entries)
    const brokenSingleGroups = buildClosedBodyColorGroupedIndices({
      rawIndices: singleRawIndices,
      positions: singlePositions,
      triColors: byGeoColors,
      bodyKeys: singleBodyKeys,
      faceIds: singleBox.face_ids,
      hiddenFaceIds: new Set(['box:top']),
    });
    expect(brokenSingleGroups).toHaveLength(0);

    // 2. `rectangular_through_hole_plate` under `by_modeling`:
    // Outer shell (100x100x10 mm) vs inner square through-hole (10x10x10 mm, subdivided into 24 small
    // triangles so hole triangle count > outer triangle count, proving area-weighted dominant color
    // still picks outer shell 0x5383c3 and keeps 100% of outer + hole triangles in one entry!)
    const plateVertices: number[][] = [
      // Outer 0..7: [0..100, 0..100, 0..10]
      [0, 0, 0], [100, 0, 0], [100, 100, 0], [0, 100, 0],
      [0, 0, 10], [100, 0, 10], [100, 100, 10], [0, 100, 10],
      // Inner hole 8..15: [45..55, 45..55, 0..10]
      [45, 45, 0], [55, 45, 0], [55, 55, 0], [45, 55, 0],
      [45, 45, 10], [55, 45, 10], [55, 55, 10], [45, 55, 10],
      // Mid-height hole ring 16..19 at z=5 so hole walls have more triangles than outer shell
      [45, 45, 5], [55, 45, 5], [55, 55, 5], [45, 55, 5],
      // Quarter-height hole ring 20..23 at z=2.5
      [45, 45, 2.5], [55, 45, 2.5], [55, 55, 2.5], [45, 55, 2.5],
    ];
    const outerTriangles: number[][] = [
      // 4 outer side walls (8 tris)
      [0, 1, 5], [0, 5, 4],
      [1, 2, 6], [1, 6, 5],
      [2, 3, 7], [2, 7, 6],
      [3, 0, 4], [3, 4, 7],
      // Top annular face connecting outer 4..7 and hole 12..15 (8 tris)
      [4, 5, 13], [4, 13, 12],
      [5, 6, 14], [5, 14, 13],
      [6, 7, 15], [6, 15, 14],
      [7, 4, 12], [7, 12, 15],
      // Bottom annular face connecting outer 0..3 and hole 8..11 (8 tris) -> total 24 outer tris
      [0, 9, 1], [0, 8, 9],
      [1, 10, 2], [1, 9, 10],
      [2, 11, 3], [2, 10, 11],
      [3, 8, 0], [3, 11, 8],
    ];
    // 3 vertical bands x 4 hole walls x 2 tris = 24 hole tris (plus extra split -> 26 hole tris > 24 outer tris)
    const holeTriangles: number[][] = [
      // z: 0 -> 2.5
      [8, 20, 21], [8, 21, 9],
      [9, 21, 22], [9, 22, 10],
      [10, 22, 23], [10, 23, 11],
      [11, 23, 20], [11, 20, 8],
      // z: 2.5 -> 5
      [20, 16, 17], [20, 17, 21],
      [21, 17, 18], [21, 18, 22],
      [22, 18, 19], [22, 19, 23],
      [23, 19, 16], [23, 16, 20],
      // z: 5 -> 10
      [16, 12, 13], [16, 13, 17],
      [17, 13, 14], [17, 14, 18],
      [18, 14, 15], [18, 15, 19],
      [19, 15, 12], [19, 12, 16],
      // 2 degenerate/tiny extra hole triangles so hole count (26) > outer count (24)
      [16, 12, 13], [17, 13, 14],
    ];
    const plateMesh: PrecisionCadMesh = {
      vertices: plateVertices,
      triangles: [...outerTriangles, ...holeTriangles],
      face_ids: [
        ...outerTriangles.map((_, idx) => (idx < 8 ? 'side' : idx < 16 ? 'top' : 'bottom')),
        ...holeTriangles.map(() => 'hole'),
      ],
    };
    const plateDoc: CadDocument = {
      id: 'plate-doc',
      revision: 1,
      unit: 'mm',
      model_type: 'rectangular_through_hole_plate',
      parameters: {
        width_mm: 100,
        depth_mm: 100,
        thickness_mm: 10,
        hole_radius_mm: 5,
      },
    };
    const plateBodyKeys = computeBodyKeys(plateMesh);
    expect(new Set(plateBodyKeys).size).toBe(1);

    const plateTriColors = resolveCadTriangleColors(plateMesh, plateDoc, 'by_modeling');
    expect(plateTriColors[0]).toBe(0x5383c3); // primitive outer shell
    expect(plateTriColors[outerTriangles.length]).toBe(0xcf8c45); // boolean hole wall

    const plateGroups = buildClosedBodyColorGroupedIndices({
      rawIndices: new Uint32Array(plateMesh.triangles.flat()),
      positions: new Float32Array(plateMesh.vertices.flat()),
      triColors: plateTriColors,
      bodyKeys: plateBodyKeys,
      faceIds: plateMesh.face_ids,
    });
    expect(plateGroups).toHaveLength(1);
    expect(plateGroups[0]!.colorHex).toBe(0x5383c3);
    expect(plateGroups[0]!.indices).toHaveLength(plateMesh.triangles.length * 3);

    // 3. Multi-body assembly: 2 ochre parts + 1 blue part -> batches intact bodies by dominant color,
    // and hiding 1 face on partA skips ONLY partA while keeping partB (ochre) & partC (blue) capped!
    const partA = makeSolidBox(0, 10, 10, 10, 'a');
    const partB = makeSolidBox(30, 10, 10, 10, 'b');
    const partC = makeSolidBox(60, 10, 10, 10, 'c');
    const vOffB = partA.vertices.length;
    const vOffC = vOffB + partB.vertices.length;
    const asmTriangles = [
      ...partA.triangles,
      ...partB.triangles.map(([i, j, k]) => [i + vOffB, j + vOffB, k + vOffB]),
      ...partC.triangles.map(([i, j, k]) => [i + vOffC, j + vOffC, k + vOffC]),
    ];
    const asmMesh: PrecisionCadMesh = {
      vertices: [...partA.vertices, ...partB.vertices, ...partC.vertices],
      triangles: asmTriangles,
      face_ids: [...partA.face_ids, ...partB.face_ids, ...partC.face_ids],
      instance_ids: [
        ...partA.triangles.map(() => 'partA'),
        ...partB.triangles.map(() => 'partB'),
        ...partC.triangles.map(() => 'partC'),
      ],
    };
    const asmColors = new Uint32Array([
      ...partA.triangles.map(() => 0xd08c46),
      ...partB.triangles.map(() => 0xd08c46),
      ...partC.triangles.map(() => 0x3b9ae1),
    ]);
    const asmBodyKeys = computeBodyKeys(asmMesh);
    const asmRawIndices = new Uint32Array(asmTriangles.flat());
    const asmPositions = new Float32Array(asmMesh.vertices.flat());

    const fullAsmGroups = buildClosedBodyColorGroupedIndices({
      rawIndices: asmRawIndices,
      positions: asmPositions,
      triColors: asmColors,
      bodyKeys: asmBodyKeys,
      faceIds: asmMesh.face_ids,
    });
    expect(fullAsmGroups).toHaveLength(2);
    expect(fullAsmGroups[0]!.colorHex).toBe(0xd08c46);
    expect(fullAsmGroups[0]!.indices).toHaveLength(24 * 3); // partA + partB batched
    expect(fullAsmGroups[1]!.colorHex).toBe(0x3b9ae1);
    expect(fullAsmGroups[1]!.indices).toHaveLength(12 * 3); // partC

    const partialHiddenAsmGroups = buildClosedBodyColorGroupedIndices({
      rawIndices: asmRawIndices,
      positions: asmPositions,
      triColors: asmColors,
      bodyKeys: asmBodyKeys,
      faceIds: asmMesh.face_ids,
      hiddenFaceIds: new Set(['a:front']),
    });
    expect(partialHiddenAsmGroups).toHaveLength(2);
    expect(partialHiddenAsmGroups[0]!.colorHex).toBe(0xd08c46);
    expect(partialHiddenAsmGroups[0]!.indices).toHaveLength(12 * 3); // ONLY partB remains!
    expect(partialHiddenAsmGroups[1]!.colorHex).toBe(0x3b9ae1);
    expect(partialHiddenAsmGroups[1]!.indices).toHaveLength(12 * 3); // partC intact
  });

  it('allocates WebGL2 DepthStencilFormat background FBO in PresentationStage and suppresses stencil caps on stencil-less fallback', () => {
    const makeCaps = (isWebGL2: boolean): WebGLCapabilityProfile => ({
      isWebGL2,
      supportsFloatColorBuffer: true,
      supportsHalfFloatColorBuffer: true,
      supportsFragDepth: true,
      supportsWater: true,
      fluidDepthType: THREE.FloatType,
      isSoftwareRenderer: false,
      maxTextureSize: 4096,
    });

    const createMockRenderer = (options: {
      isWebGL2: boolean;
      failStencilFbo?: boolean;
      onSceneRender?: () => void;
    }) => {
      let currentTarget: THREE.WebGLRenderTarget | null = null;
      const seenTargets: THREE.WebGLRenderTarget[] = [];
      const glMock = {
        FRAMEBUFFER: 0x8d40,
        FRAMEBUFFER_COMPLETE: 0x8cd5,
        checkFramebufferStatus: () =>
          options.failStencilFbo && currentTarget?.stencilBuffer ? 0x8cd6 : 0x8cd5,
      };
      const renderer = {
        capabilities: { isWebGL2: options.isWebGL2, maxTextureSize: 4096 },
        shadowMap: { autoUpdate: true, enabled: false, needsUpdate: false },
        autoClear: true,
        getContext: () => glMock,
        getDrawingBufferSize: (target: THREE.Vector2) => target.set(320, 200),
        getRenderTarget: () => currentTarget,
        setRenderTarget: vi.fn((target: THREE.WebGLRenderTarget | null) => {
          currentTarget = target;
          if (target) seenTargets.push(target);
        }),
        setViewport: vi.fn(),
        getClearColor: (target: THREE.Color) => target.setHex(0x000000),
        getClearAlpha: () => 1,
        setClearColor: vi.fn(),
        render: vi.fn((sceneArg: THREE.Scene) => {
          if (sceneArg && options.onSceneRender && currentTarget === (stageRef.current as unknown as { background: THREE.WebGLRenderTarget | null })?.background) {
            options.onSceneRender();
          }
        }),
      } as unknown as THREE.WebGLRenderer;
      return { renderer, seenTargets };
    };

    const stageRef: { current: PresentationStage | null } = { current: null };
    const camera = new THREE.PerspectiveCamera(45, 1.6, 0.1, 100);
    const bounds = new THREE.Box3(new THREE.Vector3(0, 0, 0), new THREE.Vector3(2, 2, 2));
    const waterSettings = { ...DEFAULT_VIEW_SETTINGS, appearance: 'water' as const };
    const fakeWaterLayer = {
      mesh: Object.assign(new THREE.Points(new THREE.BufferGeometry()), { visible: true }),
      displayRadius: 0.02,
      setSurfaceOnly: vi.fn(),
    };

    // Case A: WebGL2 supports DepthStencilFormat + UnsignedInt248Type
    const sceneA = new THREE.Scene();
    const rigidA = new RigidBodyLayer();
    rigidA.update(
      [
        {
          body_id: 1,
          name: 'gate',
          local_center_m: [0, 0, 0],
          vertices: [[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1]],
          faces: [[0, 1, 2], [0, 1, 3], [1, 2, 3], [2, 0, 3]],
        },
      ],
      [{ body_id: 1, name: 'gate', center_m: [0.5, 0.5, 0.5], rotation: [[1, 0, 0], [0, 1, 0], [0, 0, 1]] }],
      true
    );
    rigidA.setClippingPlane(new THREE.Plane(new THREE.Vector3(-1, 0, 0), 0.5), bounds);
    sceneA.add(rigidA.group);

    let capVisibleDuringWebGL2Pass = false;
    const mockA = createMockRenderer({
      isWebGL2: true,
      onSceneRender: () => {
        capVisibleDuringWebGL2Pass = rigidA.getSectionCapVisible();
      },
    });
    const stageA = new PresentationStage(mockA.renderer, sceneA, makeCaps(true));
    stageRef.current = stageA;
    expect(stageA.prepareWaterTarget()).toBe(true);
    expect(stageA.hasStencilBuffer).toBe(true);
    stageA.render(camera, fakeWaterLayer as never, bounds, waterSettings);

    const bgA = (stageA as unknown as { background: THREE.WebGLRenderTarget }).background;
    expect(bgA.stencilBuffer).toBe(true);
    expect(bgA.depthTexture?.type).toBe(THREE.UnsignedInt248Type);
    expect(bgA.depthTexture?.format).toBe(THREE.DepthStencilFormat);
    expect(capVisibleDuringWebGL2Pass).toBe(true);
    stageA.dispose();
    rigidA.dispose();

    // Case B: WebGL2 incomplete depth-stencil FBO -> graceful fallback + zero fullscreen quad leak!
    const sceneB = new THREE.Scene();
    const rigidB = new RigidBodyLayer();
    rigidB.update(
      [
        {
          body_id: 1,
          name: 'paddle',
          local_center_m: [0, 0, 0],
          vertices: [[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1]],
          faces: [[0, 1, 2], [0, 1, 3], [1, 2, 3], [2, 0, 3]],
        },
      ],
      [{ body_id: 1, name: 'paddle', center_m: [0.5, 0.5, 0.5], rotation: [[1, 0, 0], [0, 1, 0], [0, 0, 1]] }],
      true
    );
    rigidB.setClippingPlane(new THREE.Plane(new THREE.Vector3(-1, 0, 0), 0.5), bounds);
    const phaseCloud: PointCloud = {
      positions: new Float32Array([0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1]),
      triangles: new Uint32Array([0, 1, 2, 0, 1, 3, 1, 2, 3, 2, 0, 3]),
      ids: new Uint32Array([0, 1, 2, 3]),
      fields: {},
      ranges: {},
      bounds: [[0, 0, 0], [1, 1, 1]],
      count: 4,
      totalCount: 4,
      sampled: false,
      fieldRangeScope: 'full',
    };
    const phaseB = new PhaseMeshLayer(phaseCloud);
    phaseB.setClippingPlane(new THREE.Plane(new THREE.Vector3(-1, 0, 0), 0.5), 120, bounds);
    sceneB.add(rigidB.group, phaseB.mesh);

    let rigidCapDuringFallbackPass = true;
    let phaseCapDuringFallbackPass = true;
    const mockB = createMockRenderer({
      isWebGL2: true,
      failStencilFbo: true,
      onSceneRender: () => {
        rigidCapDuringFallbackPass = rigidB.getSectionCapVisible();
        phaseCapDuringFallbackPass = phaseB.getSectionCapVisible();
      },
    });
    const stageB = new PresentationStage(mockB.renderer, sceneB, makeCaps(true));
    stageRef.current = stageB;
    expect(stageB.prepareWaterTarget()).toBe(false);
    expect(stageB.hasStencilBuffer).toBe(false);
    stageB.render(camera, fakeWaterLayer as never, bounds, waterSettings);

    const bgB = (stageB as unknown as { background: THREE.WebGLRenderTarget }).background;
    expect(bgB.stencilBuffer).toBe(false);
    expect(bgB.depthTexture?.format).toBe(THREE.DepthFormat);
    // Caps MUST be suppressed while rendering into the stencil-less FBO, and restored immediately after!
    expect(rigidCapDuringFallbackPass).toBe(false);
    expect(phaseCapDuringFallbackPass).toBe(false);
    expect(rigidB.getSectionCapVisible()).toBe(true);
    expect(phaseB.getSectionCapVisible()).toBe(true);

    // Also verify SimulationScene.drawFrame water path directly when stage.hasStencilBuffer is false vs true
    const surfaceCap = new SectionStencilCapController(SECTION_CAP_RENDER_ORDER_BASE);
    const boxGeo = makeBoxGeometry();
    surfaceCap.addSolid(boxGeo, { color: 0x9ca3af });
    surfaceCap.setVisible(true);

    const observedDuringStageRender: Array<{
      hasStencil: boolean;
      rigidCap: boolean;
      phaseCap: boolean;
      surfaceCap: boolean;
    }> = [];
    let mockStageHasStencil = false;
    const fakeSimScene: Record<string, unknown> = {
      disposed: false,
      contextLost: false,
      interacting: false,
      interactionMoved: false,
      lastDrawTime: 0,
      frameTimes: [],
      controls: { enableDamping: false, update: vi.fn() },
      adaptiveController: {
        getFluidQuality: () => ({ scale: 0.5, blurPasses: 1 }),
        recordFrameDuration: vi.fn(),
      },
      applyInteractiveLod: () => false,
      applyEffectivePixelRatio: vi.fn(),
      renderer: {
        getPixelRatio: () => 1,
        setViewport: vi.fn(),
        clearDepth: vi.fn(),
        render: vi.fn(),
        autoClear: true,
      },
      particleLayer: {
        mesh: { visible: true, geometry: { drawRange: { count: 100 } } },
        displayRadius: 0.02,
        setView: vi.fn(),
      },
      phaseLayers: { rigid: phaseB },
      _phaseLayersList: [],
      camera,
      width: 320,
      height: 200,
      bounds,
      dimensionAxes: [],
      _projA: new THREE.Vector3(),
      _projB: new THREE.Vector3(),
      settings: waterSettings,
      surfaceMesh: new THREE.Mesh(boxGeo, new THREE.MeshBasicMaterial()),
      surfaceSectionCap: surfaceCap,
      rigidLayer: rigidB,
      canvas: { dataset: {} },
      orientationBottomOffset: 8,
      orientation: new THREE.Group(),
      orientationScene: new THREE.Scene(),
      orientationCamera: new THREE.OrthographicCamera(-1, 1, 1, -1, 0.1, 10),
      stage: {
        supportsWater: true,
        get hasStencilBuffer() {
          return mockStageHasStencil;
        },
        prepareWaterTarget: () => mockStageHasStencil,
        render: vi.fn(() => {
          observedDuringStageRender.push({
            hasStencil: mockStageHasStencil,
            rigidCap: rigidB.getSectionCapVisible(),
            phaseCap: phaseB.getSectionCapVisible(),
            surfaceCap: surfaceCap.group.visible,
          });
        }),
      },
    };
    // Single-phase water (`phaseLayers` empty for `water` activation, or verify `rigidLayer` cap suppression):
    fakeSimScene.phaseLayers = {};
    (SimulationScene.prototype['drawFrame'] as (sync: boolean) => void).call(fakeSimScene, true);
    mockStageHasStencil = true;
    (SimulationScene.prototype['drawFrame'] as (sync: boolean) => void).call(fakeSimScene, true);

    expect(observedDuringStageRender).toEqual([
      // No stencil -> rigidCap & surfaceCap suppressed during water render
      { hasStencil: false, rigidCap: false, phaseCap: true, surfaceCap: false },
      // With stencil -> rigidCap preserved in refractive background FBO; surfaceCap hidden with replaced initial shell
      { hasStencil: true, rigidCap: true, phaseCap: true, surfaceCap: false },
    ]);
    // Both restored cleanly after drawFrame completes
    expect(rigidB.getSectionCapVisible()).toBe(true);
    expect(surfaceCap.group.visible).toBe(true);

    surfaceCap.dispose();
    boxGeo.dispose();
    stageB.dispose();
    rigidB.dispose();
    phaseB.dispose();
    fakeWaterLayer.mesh.geometry.dispose();
  });

  it('hides caps for simulation outlines but keeps solid CAD sections during interaction', () => {
    vi.useFakeTimers();
    try {
      // 1. SimulationScene heavy-mesh (>300k tris) `motionOutline` interaction cycle
      const boxGeo = makeBoxGeometry();
      const surfaceMesh = new THREE.Mesh(boxGeo, new THREE.MeshStandardMaterial({ color: 0x9ca3af }));
      const motionOutline = new THREE.Box3Helper(
        new THREE.Box3(new THREE.Vector3(-1, -1, -1), new THREE.Vector3(1, 1, 1)),
        0x9ca3af
      );
      motionOutline.visible = false;
      const simSceneStub: Record<string, unknown> = {
        interacting: false,
        interactionMoved: false,
        interactiveSimplified: false,
        interactionTimer: undefined,
        _startCamPos: new THREE.Vector3(),
        _startCamTarget: new THREE.Vector3(),
        _startCamZoom: 1,
        camera: new THREE.PerspectiveCamera(45, 1, 0.1, 100),
        controls: { target: new THREE.Vector3() },
        canvas: { dataset: {} },
        scene: new THREE.Scene(),
        bounds: new THREE.Box3(new THREE.Vector3(-1, -1, -1), new THREE.Vector3(1, 1, 1)),
        settings: { ...DEFAULT_VIEW_SETTINGS, lighting: true, shadows: false },
        surfaceMode: 'solid',
        sectionPlane: new THREE.Plane(new THREE.Vector3(-1, 0, 0), 0),
        surfaceMesh,
        motionOutline,
        highlights: new THREE.Group(),
        selection: new THREE.Group(),
        surfaceSectionCap: null,
        surfaceSectionCapEntry: null,
        surfaceSectionCapGeometry: null,
        render: vi.fn(),
        onCameraChange: vi.fn(),
        disposeSurfaceSectionCap: SimulationScene.prototype['disposeSurfaceSectionCap'],
        syncSurfaceSectionCap: SimulationScene.prototype['syncSurfaceSectionCap'],
      };
      // Bind arrow-function interaction handlers from a lightweight prototype/closure equivalent:
      // In SimulationScene, startInteraction / endInteraction / forceEndInteraction are instance arrow fields,
      // so we instantiate or verify via syncSurfaceSectionCap + start/end flow on a real SimulationScene-like setup.
      (SimulationScene.prototype['syncSurfaceSectionCap'] as () => void).call(simSceneStub);
      const simCap = simSceneStub.surfaceSectionCap as SectionStencilCapController;
      expect(simCap).not.toBeNull();
      expect(simCap.group.visible).toBe(true);

      // Invoke exact production heavy-mesh interaction toggle (`startInteraction` -> true, `endInteraction`/`forceEndInteraction` -> false)
      (SimulationScene.prototype['applyHeavySurfaceMotionSimplified'] as (a: boolean) => void).call(
        simSceneStub,
        true
      );
      expect(motionOutline.visible).toBe(true);
      expect(surfaceMesh.visible).toBe(false);
      expect(simCap.group.visible).toBe(false);

      // Even if applySurfaceSettings() runs mid-drag (e.g. live frame update), surfaceMesh and cap stay hidden!
      (SimulationScene.prototype['applySurfaceSettings'] as () => void).call(simSceneStub);
      expect(surfaceMesh.visible).toBe(false);
      expect(simCap.group.visible).toBe(false);

      // Interaction end -> motionOutline off, surfaceMesh & stencil cap restored!
      (SimulationScene.prototype['applyHeavySurfaceMotionSimplified'] as (a: boolean) => void).call(
        simSceneStub,
        false
      );
      expect(motionOutline.visible).toBe(false);
      expect(surfaceMesh.visible).toBe(true);
      expect(simCap.group.visible).toBe(true);

      (SimulationScene.prototype['disposeSurfaceSectionCap'] as () => void).call(simSceneStub);
      surfaceMesh.material.dispose();
      boxGeo.dispose();

      // 2. PrecisionCadViewport `CadScene.applyInteractiveSimplification` (with and without feature edges)
      const cadBoxGeo = makeBoxGeometry();
      const rawIdx = new Uint32Array(cadBoxGeo.getIndex()!.array);
      const rawPos = new Float32Array(cadBoxGeo.getAttribute('position').array);
      const triCount = rawIdx.length / 3;
      const triangles: number[][] = [];
      for (let t = 0; t < triCount; t += 1) {
        triangles.push([rawIdx[t * 3]!, rawIdx[t * 3 + 1]!, rawIdx[t * 3 + 2]!]);
      }
      const vertices: number[][] = [];
      for (let v = 0; v < rawPos.length / 3; v += 1) {
        vertices.push([rawPos[v * 3]!, rawPos[v * 3 + 1]!, rawPos[v * 3 + 2]!]);
      }
      const edgeGeoWithCreases = new THREE.BufferGeometry();
      edgeGeoWithCreases.setAttribute(
        'position',
        new THREE.Float32BufferAttribute(new Float32Array(18), 3) // 6 vertices >= 6 -> hasUsableEdges = true
      );
      const preset = getCadGeometryPreset('uniform');
      const cadStub: Record<string, unknown> = {
        scene: new THREE.Scene(),
        canvas: { dataset: {} },
        bodyMaterial: new THREE.MeshStandardMaterial({
          color: preset.bodyHex,
          roughness: preset.roughness,
          metalness: preset.metalness,
        }),
        rigidMaterial: new THREE.MeshStandardMaterial({ color: preset.bodyHex }),
        selectedMaterial: new THREE.MeshBasicMaterial({ color: 0xf59e0b }),
        particleMaterial: new THREE.PointsMaterial(),
        solidParticleMaterial: new THREE.PointsMaterial(),
        fluidParticleMaterial: new THREE.PointsMaterial(),
        styleSettings: {
          ...DEFAULT_CAD_VIEWPORT_SETTINGS,
          geometryStyle: 'uniform',
          showEdges: true,
          sectionEnabled: true,
        },
        adaptiveController: {
          getPreset: () => 'auto',
          isSoftware: false,
          frameTimeEmaMs: 10,
        },
        body: new THREE.Mesh(cadBoxGeo),
        edges: new THREE.LineSegments(edgeGeoWithCreases, new THREE.LineBasicMaterial()),
        highlight: undefined,
        bodyHighlight: undefined,
        bodyVisible: true,
        interactiveSimplified: false,
        preprocessingWireframe: false,
        preprocessingFaded: false,
        sectionPlane: new THREE.Plane(new THREE.Vector3(-1, 0, 0), 0),
        sectionCaps: null,
        sectionCapsDirty: true,
        data: { geometry: cadBoxGeo, positions: rawPos, indices: rawIdx, faceTriangles: new Map() },
        rawMesh: { vertices, triangles, face_ids: triangles.map((_, i) => `f${i}`) },
        cadDocument: null,
        bodyKeys: triangles.map(() => 'component:1'),
        faceIds: triangles.map((_, i) => `f${i}`),
        visibleTriToRawTri: [],
        hiddenFaceIds: new Set<string>(),
        hiddenBodyIds: new Set<string>(),
        previewBounds: null,
        previewRigids: undefined,
        particles: undefined,
        solidParticles: undefined,
        fluidParticles: undefined,
        particleCount: 0,
        solidParticleCount: 0,
        fluidParticleCount: 0,
        baseParticleSize: 1,
        baseSolidParticleSize: 1,
        baseFluidParticleSize: 1,
        getActiveSectionBox: CadScene.prototype['getActiveSectionBox'],
        shouldEnableSolidSectionCaps: CadScene.prototype['shouldEnableSolidSectionCaps'],
        disposeSectionCaps: CadScene.prototype['disposeSectionCaps'],
        syncSectionCaps: CadScene.prototype['syncSectionCaps'],
        updateBodyAppearance: CadScene.prototype['updateBodyAppearance'],
        applyInteractiveSimplification: CadScene.prototype['applyInteractiveSimplification'],
      };

      // Initial sync builds visible solid section cap
      (CadScene.prototype['syncSectionCaps'] as () => void).call(cadStub);
      const cadCaps = cadStub.sectionCaps as SectionStencilCapController;
      expect(cadCaps).not.toBeNull();
      expect(cadCaps.group.visible).toBe(true);

      // Solid with feature edges
      (CadScene.prototype['applyInteractiveSimplification'] as (a: boolean) => boolean).call(
        cadStub,
        true
      );
      expect((cadStub.body as THREE.Mesh).visible).toBe(true);
      expect(cadCaps.group.visible).toBe(true);

      // Mark dirty mid-drag -> ending interaction MUST still rebuild and restore visible caps!
      cadStub.sectionCapsDirty = true;
      (CadScene.prototype['applyInteractiveSimplification'] as (a: boolean) => boolean).call(
        cadStub,
        false
      );
      expect((cadStub.body as THREE.Mesh).visible).toBe(true);
      expect(cadStub.sectionCapsDirty).toBe(false);
      expect(cadCaps.group.visible).toBe(true);

      // Smooth solid with edges off
      (cadStub.styleSettings as { showEdges: boolean }).showEdges = false;
      (CadScene.prototype['applyInteractiveSimplification'] as (a: boolean) => boolean).call(
        cadStub,
        true
      );
      expect((cadStub.body as THREE.Mesh).visible).toBe(true);
      expect((cadStub.bodyMaterial as THREE.MeshStandardMaterial).wireframe).toBe(false);
      expect(cadCaps.group.visible).toBe(true);

      (CadScene.prototype['applyInteractiveSimplification'] as (a: boolean) => boolean).call(
        cadStub,
        false
      );
      expect((cadStub.bodyMaterial as THREE.MeshStandardMaterial).wireframe).toBe(false);
      expect(cadCaps.group.visible).toBe(true);

      // Also verify CadScene.syncSectionCaps skips broken body even under `uniform` style when a face is hidden!
      (cadStub.hiddenFaceIds as Set<string>).add('f0');
      cadStub.visibleTriToRawTri = [1, 2, 3];
      cadStub.sectionCapsDirty = true;
      (CadScene.prototype['syncSectionCaps'] as () => void).call(cadStub);
      expect(cadCaps.entryCount).toBe(0);
      expect(cadCaps.group.visible).toBe(false);

      (cadStub.hiddenFaceIds as Set<string>).clear();
      cadStub.visibleTriToRawTri = [];
      cadStub.sectionCapsDirty = true;
      (CadScene.prototype['syncSectionCaps'] as () => void).call(cadStub);
      expect(cadCaps.entryCount).toBe(1);
      expect(cadCaps.group.visible).toBe(true);

      (CadScene.prototype['disposeSectionCaps'] as () => void).call(cadStub);
      edgeGeoWithCreases.dispose();
      cadBoxGeo.dispose();
    } finally {
      vi.useRealTimers();
    }
  });
});
