import type { FrameFields } from './precisionCad';

export type Phase = keyof FrameFields;
export type FieldSelection = {
  framePath: string;
  fields: {
    datasetId: 'solid' | 'water' | 'rigid_surface';
    phase: Phase;
    sampleId: string;
    fieldId: string;
    component: 'magnitude' | number;
  }[];
};

export type SampleIndex = {
  sample_ids: Partial<Record<Phase, string>>;
  phase_fields: Partial<Record<Phase, string[]>>;
  hasSolid: boolean;
};

export type NativeFields = { revision: number; keys: Partial<FrameFields> };

function fieldKey({ fieldId, component }: FieldSelection['fields'][number]) {
  const magnitude = component === 'magnitude';
  if (!magnitude && (!Number.isSafeInteger(component) || component < 0)) return;
  if (['velocity', 'displacement', 'contact_normal_force', 'contact_tangent_force',
    'contact_tangent_traction_pa'].includes(fieldId)) {
    const suffix = magnitude ? component : ['x', 'y', 'z'][component];
    if (suffix) return fieldId.replace(/_pa$/, '') + '_' + suffix;
  } else if (['stress', 'strain', 'plastic_strain'].includes(fieldId)) {
    if (magnitude) return;
    const axis = ['xx', 'yy', 'zz', 'xy', 'xz', 'yz'][component];
    if (axis) return fieldId + '_' + axis;
  } else if (magnitude || component === 0) {
    if (fieldId === 'contact_normal_traction_pa') return 'contact_normal_traction';
    if (['mass', 'volume', 'pressure', 'body_id', 'region_id', 'material_id', 'body_index',
      'stress_zz', 'equiv_plastic_strain'].includes(fieldId)) return fieldId;
  }
  return undefined;
}

// Check both when registering and when reopening the persisted workflow.
export function resolveNativeFields(selection: FieldSelection, path?: string, index?: SampleIndex) {
  const keys: Partial<FrameFields> = {};
  if (!index || !path || selection?.framePath !== path || !Array.isArray(selection.fields) ||
      !selection.fields.length || selection.fields.length > 3) throw new Error('结果帧选择无效。');
  for (const field of selection.fields) {
    const { phase, datasetId, sampleId, fieldId } = field;
    const key = fieldKey(field);
    const published = index.phase_fields?.[phase];
    const target = phase === 'rigid' && !index.hasSolid ? 'solid' : phase;
    if (typeof fieldId !== 'string' || (fieldId.startsWith('contact_') && phase !== 'rigid') ||
        !['water', 'solid', 'rigid'].includes(phase) ||
        datasetId !== (phase === 'rigid' ? 'rigid_surface' : phase) ||
        typeof sampleId !== 'string' || !sampleId || index.sample_ids?.[phase] !== sampleId ||
        !Array.isArray(published) || !published.includes(fieldId) ||
        !key || keys[target] || (phase === 'solid' && !index.hasSolid))
      throw new Error('结果样本、字段或分量无效。');
    keys[target] = key;
  }
  return keys;
}

/** Public IDs, snapshot components and standalone VTU array labels share one picker policy. */
export function isDefaultField(phase: Phase, key: string) {
  const name = key.toLowerCase().replace(/ \[.*\]$/, '').replace('__', '_');
  if (phase === 'rigid')
    return /^(velocity|displacement)(?:_m|_m_s|_m_per_s|_magnitude|_[xyz])?$/.test(name);
  return !/^(mass(_kg)?|volume(_m3)?|displacement_m_magnitude|velocity_m(_per)?_s_magnitude)$/.test(name)
    && !(phase === 'solid' && /^stress_mean(_pa)?$/.test(name));
}
