import { expect, it } from 'vitest';
import { hasResultField, restoredResultRevision, resultCatalog } from './resultField';
import type { WorkflowState } from '../../workflow/types';

it('replays durable display state without a cache, but preserves later manual view choices', () => {
  const state = {
    resultView: { jobId: 'job-a', revision: 7 },
    resultViewReceipt: { revision: 7, status: 'displayed' },
  } as WorkflowState;
  expect(restoredResultRevision(null, state)).toBe(-1);
  expect(restoredResultRevision({ jobId: 'job-a' }, state)).toBe(-1);
  expect(restoredResultRevision({ jobId: 'job-a', resultCommandRevision: 7 }, state)).toBe(7);
  expect(restoredResultRevision({ jobId: 'job-old', resultCommandRevision: 7 }, state)).toBe(-1);
  expect(restoredResultRevision({ jobId: 'job-a', resultCommandRevision: 6 }, state)).toBe(-1);
});

it('requires actual finite field data before acknowledging a cloud display', () => {
  expect(
    hasResultField({ points: [], mesh_fields: {}, ranges: { von_mises: [0, 1] } }, 'von_mises')
  ).toBe(false);
  expect(
    hasResultField(
      {
        points: [],
        mesh_fields: { von_mises: { association: 'node', values: [NaN] } },
        ranges: { von_mises: [0, 1] },
      },
      'von_mises'
    )
  ).toBe(false);
  expect(
    hasResultField(
      {
        points: [],
        mesh_fields: { von_mises: { association: 'node', values: [0, 5] } },
        ranges: { von_mises: [0, 5] },
      },
      'von_mises'
    )
  ).toBe(true);
  expect(
    hasResultField({ points: [{ particle_id: 0, position: [0, 0, 0], pressure: 0 }] }, 'pressure')
  ).toBe(true);
  expect(
    hasResultField(
      { points: [{ particle_id: 0, position: [0, 0, 0], pressure: 0 }] },
      'velocity_magnitude'
    )
  ).toBe(false);
});

it('uses the same mixed phase sources for default visibility, expanded menus and scalar reads', () => {
  const contact = 'contact_tangent_force__component_1';
  const parts = ['fluid_contact_normal_traction_pa', 'rigid_contact_normal_force_x', contact];
  const manifest = {
    phases: ['fluid', 'rigid_surface', 'solid'],
    fields: [...parts, 'pressure', 'stress_mean', 'mass', 'velocity_x', 'custom'].map(key => ({ key })),
  };
  const all = resultCatalog(manifest, 'all');
  expect(all.fields.filter(all.isDefault).map(f => f.key)).toEqual(['pressure', 'velocity_x', 'custom']);
  for (const key of parts) {
    expect(all.fields.some(field => field.key === key)).toBe(false);
    expect(all.phaseFields(key)).toEqual({ water: 'position', solid: 'position', rigid: 'position' });
  }
  expect(resultCatalog(manifest, 'fluid').fields.map(f => f.key)).toEqual([
    'pressure', 'mass', 'velocity_x', 'custom',
  ]);
  expect(resultCatalog(manifest, 'rigid_surface').fields.map(f => f.key)).toEqual([
    'velocity_x',
  ]);
  expect(all.phaseFields('stress_mean')).toEqual({ solid: 'stress_mean', water: 'position', rigid: 'position' });
  expect(all.phaseFields('custom')).toEqual({ solid: 'custom', water: 'custom', rigid: 'position' });
});

it('trusts explicit phase catalogs and keeps old single-phase and unphased arrays selectable', () => {
  const key = 'contact_normal_traction_pa';
  const fields = [{ key }];
  const split = { phases: ['water', 'rigid_surface'], fields, fields_by_phase: { water: fields, rigid: [] } };
  expect(resultCatalog(split, 'all').phaseFields(key)).toEqual({
    solid: 'position', water: key, rigid: 'position',
  });
  expect(resultCatalog({ fields, phases: ['solid'] }, 'all').phaseFields(key).solid).toBe(key);
  expect(resultCatalog({ fields }, 'all').phaseFields(key)).toEqual({
    solid: key, water: key, rigid: 'position',
  });
});
