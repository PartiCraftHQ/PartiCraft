import { describe, expect, it } from 'vitest';
import type {
  CadDisplay,
  CadDiscretizationPreview,
  CadPreviewRigidMesh,
} from '../../geometry/precisionCad';
import { rigidPositionsMm, rigidPreview } from './rigidPreview';

const display: CadDisplay = {
  document: {
    id: 'cad',
    revision: 2,
    model_type: 'feature_model',
    unit: 'mm',
    parameters: { features: ['a', 'b', 'ordinary'].map((id) => ({ id, kind: 'box' })) },
  },
  measurements: { volume_mm3: 1 },
  mesh: {
    vertices: [
      [0, 0, 0],
      [1, 0, 0],
      [0, 1, 0],
    ],
    triangles: [
      [0, 1, 2],
      [0, 1, 2],
      [0, 1, 2],
    ],
    face_ids: ['fa', 'fb', 'fc'],
    instance_ids: ['a', 'b', 'ordinary'],
  },
};
const source = { document_id: 'cad', revision: 2, feature_ids: ['a', 'b'] };
const rigid: CadPreviewRigidMesh = {
  id: 'ram_custom',
  cad_source: source,
  vertices_m: new Float32Array([0.25, 0.5, 0.75, 0.25, 0.625, 0.75, 0.125, 0.5, 0.75]),
  triangles: new Uint32Array([0, 1, 2]),
};
const preview: CadDiscretizationPreview = {
  unit: 'mm',
  axes_mm: { x: [], y: [], z: [] },
  total_particles: 0,
  metadata_only: true,
  rigids_meta: [
    { id: rigid.id, cad_source: { ...source, feature_ids: ['b', 'a'] }, triangle_count: 1 },
  ],
};

describe('frozen rigid surfaces', () => {
  it('keeps the rotated world vertices and subtracts the CAD origin exactly once', () => {
    const mm = [250, 500, 750, 250, 625, 750, 125, 500, 750];
    const legacy = { ...rigid, vertices_m: undefined, vertices_mm: mm };
    for (const mesh of [legacy, rigid]) {
      expect(Array.from(rigidPositionsMm(mesh, [125, 500, 250])!)).toEqual([
        125, 0, 500, 125, 125, 500, 0, 0, 500,
      ]);
    }
    expect(
      rigidPreview(display, { ...preview, metadata_only: false, rigids: [legacy] }, null).replaced
        .size
    ).toBe(2);
  });
  it('binds a composite by exact feature set, and restores CAD when the preview is removed', () => {
    const plan = rigidPreview(display, preview, [rigid]);
    expect([...plan.replaced]).toEqual(['instance:a', 'instance:b']);
    expect(plan.features.get('a')).toEqual(plan.features.get('b'));
    expect(plan.visible(new Set(['instance:b']))).toEqual([]);
    expect(plan.visible(new Set(['instance:ordinary']))).toEqual([rigid]);
    expect(rigidPreview(display, undefined, null).replaced.size).toBe(0);
    expect(rigidPreview(display, preview, null).replaced.size).toBe(0);
  });
  it('keeps unbound world surfaces without matching by name or accepting stale or conflicting claims', () => {
    for (const cad_source of [
      undefined,
      { ...source, document_id: 'other' },
      { ...source, revision: 1 },
      { ...source, revision: -1 },
      { ...source, feature_ids: ['a', 'missing'] },
      { ...source, feature_ids: ['a', 'a'] },
      { ...source, feature_ids: [] },
    ]) {
      const m = { ...rigid, id: 'ordinary', cad_source };
      const plan = rigidPreview(display, { ...preview, rigids_meta: [{ id: m.id, cad_source }] }, [
        m,
      ]);
      expect(plan.replaced.size).toBe(0);
      expect(plan.visible(new Set(['instance:ordinary']))).toEqual([m]);
    }
    const forged = { ...rigid, cad_source: { ...source, feature_ids: ['ordinary'] } };
    expect(rigidPreview(display, preview, [forged]).replaced.size).toBe(0);
    expect(rigidPreview(display, preview, [rigid, { ...rigid, id: 'second' }]).replaced.size).toBe(
      0
    );
    expect(
      rigidPreview({ ...display, mesh: { ...display.mesh, instance_ids: ['a'] } }, preview, [rigid])
        .replaced.size
    ).toBe(0);
  });
  it('never replaces a CAD surface with invalid triangles or nonfinite geometry', () => {
    for (const m of [
      { ...rigid, triangles: [0, 0, 0] },
      { ...rigid, triangles: [0, 1, 9] },
      { ...rigid, vertices_m: new Float32Array(9).fill(NaN) },
    ]) {
      const plan = rigidPreview(display, preview, [m]);
      expect(plan.replaced.size).toBe(0);
      expect(plan.visible(new Set())).toEqual([]);
    }
  });
});
