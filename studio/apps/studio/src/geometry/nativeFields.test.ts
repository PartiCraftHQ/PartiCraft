import { expect, it } from 'vitest';
import { isDefaultField, resolveNativeFields, type FieldSelection } from './nativeFields';

it('keeps water and deformable fields independent of the rigid mesh', () => {
  const index = {
    hasSolid: true,
    sample_ids: { water: 'w', solid: 's', rigid: 'r' },
    phase_fields: { water: ['velocity'], solid: ['stress'], rigid: ['contact_normal_traction_pa'] },
  };
  const selection: FieldSelection = { framePath: 'frame', fields: [
    { phase: 'water', datasetId: 'water', sampleId: 'w', fieldId: 'velocity', component: 0 },
    { phase: 'rigid', datasetId: 'rigid_surface', sampleId: 'r', fieldId: 'contact_normal_traction_pa', component: 'magnitude' },
    { phase: 'solid', datasetId: 'solid', sampleId: 's', fieldId: 'stress', component: 5 },
  ] };
  expect(resolveNativeFields(selection, 'frame', index)).toEqual({
    water: 'velocity_x', rigid: 'contact_normal_traction', solid: 'stress_yz',
  });
  index.hasSolid = false;
  expect(() => resolveNativeFields(selection, 'frame', index)).toThrow();
  selection.fields.pop();
  expect(resolveNativeFields(selection, 'frame', index)).toEqual({
    water: 'velocity_x', solid: 'contact_normal_traction',
  });
  expect(() => resolveNativeFields(selection, 'other', index)).toThrow();
  index.sample_ids.water = 'new';
  expect(() => resolveNativeFields(selection, 'frame', index)).toThrow();
});

it('filters the initial menu by source phase without publishing a derived stress ID', () => {
  const keys = ['mass', 'volume_m3', 'stress_mean', 'velocity_x', 'displacement_magnitude', 'pressure'];
  expect(keys.filter(key => isDefaultField('rigid', key))).toEqual(keys.slice(3, 5));
  expect(keys.filter(key => isDefaultField('solid', key))).toEqual(keys.slice(3));
  expect(keys.filter(key => isDefaultField('water', key))).toEqual(keys.slice(2));
  expect(isDefaultField('rigid', 'velocity_m_s [1]')).toBe(true);
  expect(isDefaultField('solid', 'stress_mean_pa')).toBe(false);
  expect(() => resolveNativeFields({ framePath: 'f', fields: [
    { phase: 'solid', datasetId: 'solid', sampleId: 's', fieldId: 'stress_mean', component: 0 },
  ] }, 'f', { hasSolid: true, sample_ids: { solid: 's' }, phase_fields: { solid: ['stress'] } })).toThrow();
});
