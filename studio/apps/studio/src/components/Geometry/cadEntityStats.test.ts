import { describe, expect, it } from 'vitest';
import type { CadDocument } from '../../geometry/precisionCad';
import {
  computeBodyKeys,
  computeEntityInspection,
  formatCadArea,
  formatCadLength,
  formatCadVolume,
} from './cadEntityStats';
import type { PrecisionCadMesh } from './PrecisionCadViewport';

function makeBoxMesh(offsetX: number, size: number, prefix: string): {
  vertices: number[][];
  triangles: number[][];
  face_ids: string[];
} {
  const x0 = offsetX;
  const x1 = offsetX + size;
  const vertices = [
    [x0, 0, 0],
    [x1, 0, 0],
    [x1, size, 0],
    [x0, size, 0],
    [x0, 0, size],
    [x1, 0, size],
    [x1, size, size],
    [x0, size, size],
  ];
  const triangles = [
    [0, 2, 1], [0, 3, 2], // bottom (-Z)
    [4, 5, 6], [4, 6, 7], // top (+Z)
    [0, 1, 5], [0, 5, 4], // front (-Y)
    [2, 3, 7], [2, 7, 6], // back (+Y)
    [0, 4, 7], [0, 7, 3], // left (-X)
    [1, 2, 6], [1, 6, 5], // right (+X)
  ];
  const face_ids = [
    `${prefix}:bottom`, `${prefix}:bottom`,
    `${prefix}:top`, `${prefix}:top`,
    `${prefix}:front`, `${prefix}:front`,
    `${prefix}:back`, `${prefix}:back`,
    `${prefix}:left`, `${prefix}:left`,
    `${prefix}:right`, `${prefix}:right`,
  ];
  return { vertices, triangles, face_ids };
}

describe('cadEntityStats', () => {
  it('groups triangles by instance_ids when present, and falls back to connected components when absent', () => {
    const a = makeBoxMesh(0, 10, 'a');
    const b = makeBoxMesh(50, 20, 'b');
    const offset = a.vertices.length;
    const meshNoInstances: PrecisionCadMesh = {
      vertices: [...a.vertices, ...b.vertices],
      triangles: [...a.triangles, ...b.triangles.map(([i, j, k]) => [i + offset, j + offset, k + offset])],
      face_ids: [...a.face_ids, ...b.face_ids],
    };

    const compKeys = computeBodyKeys(meshNoInstances);
    expect(new Set(compKeys).size).toBe(2);
    expect(compKeys[0]).toBe(compKeys[11]);
    expect(compKeys[12]).toBe(compKeys[23]);
    expect(compKeys[0]).not.toBe(compKeys[12]);

    const meshWithInstances: PrecisionCadMesh = {
      ...meshNoInstances,
      instance_ids: [...a.triangles.map(() => 'hull'), ...b.triangles.map(() => 'bridge')],
    };
    const instKeys = computeBodyKeys(meshWithInstances);
    expect(instKeys[0]).toBe('instance:hull');
    expect(instKeys[12]).toBe('instance:bridge');
  });

  it('computes exact face area, normal, body dimensions, surface area, volume, and metadata', () => {
    const box = makeBoxMesh(0, 10, 'cube');
    const mesh: PrecisionCadMesh = {
      ...box,
      instance_ids: box.triangles.map(() => 'inst_hull'),
    };
    const doc: CadDocument = {
      id: 'ship-doc',
      revision: 2,
      unit: 'mm',
      model_type: 'feature_model',
      parameters: {
        features: [
          {
            id: 'hull_base',
            kind: 'box',
            label: 'Ship Hull',
            material: 'marine_steel',
            phase: 'solid',
          },
          {
            id: 'asm',
            kind: 'assembly',
            instances: [{ id: 'inst_hull', source: 'hull_base', label: 'Hull Block A' }],
          },
        ],
      },
    };
    const bodyKeys = computeBodyKeys(mesh);
    // Triangle index 2 is part of cube:top (+Z face, 10x10 = 100 mm²)
    const inspection = computeEntityInspection({
      mesh,
      bodyKeys,
      rawTriIdx: 2,
      document: doc,
      resolveFaceLabel: (id) => (id === 'cube:top' ? 'Deck Face' : id),
      fallbackBodyLabel: 'Body',
    });

    expect(inspection).not.toBeNull();
    expect(inspection!.faceId).toBe('cube:top');
    expect(inspection!.faceLabel).toBe('Deck Face');
    expect(inspection!.faceAreaMm2).toBeCloseTo(100, 4);
    expect(inspection!.faceTriangleCount).toBe(2);
    expect(inspection!.faceNormal[2]).toBeCloseTo(1, 4);

    expect(inspection!.bodyLabel).toBe('Hull Block A');
    expect(inspection!.modelingKind).toBe('box');
    expect(inspection!.material).toBe('marine_steel');
    expect(inspection!.phase).toBe('solid');
    expect(inspection!.bodyDimensionsMm).toEqual([10, 10, 10]);
    expect(inspection!.bodySurfaceAreaMm2).toBeCloseTo(600, 4);
    expect(inspection!.bodyVolumeMm3).toBeCloseTo(1000, 4);
    expect(inspection!.bodyFaceCount).toBe(6);
    expect(inspection!.bodyTriangleCount).toBe(12);
  });

  it('formats length, area, and volume with clean engineering units', () => {
    expect(formatCadLength(120.5)).toContain('mm');
    expect(formatCadLength(25000)).toContain('m');
    expect(formatCadArea(450)).toContain('mm²');
    expect(formatCadArea(25000)).toContain('cm²');
    expect(formatCadArea(2_500_000)).toContain('m²');
    expect(formatCadVolume(8000)).toContain('mm³');
    expect(formatCadVolume(5_000_000)).toContain('cm³');
    expect(formatCadVolume(3_000_000_000)).toContain('m³');
  });
});
