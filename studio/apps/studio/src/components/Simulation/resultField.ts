import { isDefaultField, type Phase } from '../../geometry/nativeFields';
import type { ParticleFrame, ResultField, ResultManifest } from './simulationClient';
import type { WorkflowState } from '../../workflow/types';

/** A display receipt from another renderer origin is not a local view cache. */
export function restoredResultRevision(
  saved: { jobId?: string; resultCommandRevision?: number } | null,
  workflow: WorkflowState
): number {
  const receipt = workflow.resultViewReceipt;
  return saved?.jobId === workflow.resultView?.jobId &&
    receipt?.status === 'displayed' &&
    saved?.resultCommandRevision === receipt.revision
    ? receipt.revision
    : -1;
}

/** A manifest may include fields absent from an initial frame or material. */
export function hasResultField(frame: ParticleFrame, field: string): boolean {
  const mesh = frame.mesh_fields?.[field];
  if (mesh) return !!frame.ranges?.[field] && mesh.values.some(Number.isFinite);
  const cloud = frame.cloud;
  if (cloud) return !!cloud.ranges[field] && !!cloud.fields[field]?.some(Number.isFinite);
  return (
    frame.points?.some((point) => Number.isFinite(point[field as keyof typeof point])) ?? false
  );
}

function resultPhase(phase: string) {
  if (phase === 'rigid' || phase === 'rigid_surface') return 'rigid';
  return phase === 'water' || phase === 'fluid' ? 'water' : 'solid';
}

// Single-phase VTU and legacy jobs can carry a rigid cloud in the solid or flat slot.
export function rigidPreview(frame: ParticleFrame | null, field: string) {
  const cloud = frame?.phases?.rigid?.cloud ?? frame?.phases?.solid?.cloud ?? frame?.cloud;
  if (!frame || !cloud) return { frame };
  const rigid = {
    phase: 'rigid' as const, label: '', cloud, totalCount: cloud.totalCount ?? cloud.count,
    fields: [], ranges: cloud.ranges,
  };
  return {
    frame: { ...frame, phases: { rigid } },
    phaseOptions: { rigid: { visible: true, field, uniformColor: !field, palette: field ? 'cool_warm' : 'cividis' } },
  };
}

// Old manifests contain a union of fields. Only infer standard quantities when
// multiple phases share that union. Custom arrays may belong to any listed phase.
function legacySource(field: ResultField, phase: Phase) {
  const id = (field.public_field_id ?? field.key).toLowerCase().replace(/__(component_\d+|magnitude)$/, '');
  if (/^(?:(?:solid|fluid|rigid)_)?contact_(normal|tangent)_(force|traction)(_n|_pa)?(_[xyz]|_magnitude)?$/.test(id))
    return phase === 'rigid';
  if (/^(stress|strain|plastic_strain)(_(xx|yy|zz|xy|xz|yz|mean))?(_pa)?$|^equiv_plastic_strain$/.test(id))
    return phase === 'solid';
  if (/^pressure(_pa)?$/.test(id)) return phase === 'water';
  if (/^(mass(_kg)?|volume(_m3)?|material_id|region_id)$/.test(id)) return phase !== 'rigid';
  if (id === 'body_index' || id === 'body_id') return phase === 'rigid';
  return true;
}

export function resultCatalog(manifest: ResultManifest, selected: string) {
  const split = manifest.fields_by_phase;
  const phases = manifest.phases?.length ? manifest.phases : Object.keys(split ?? {});
  const targets = selected === 'all' ? (phases.length ? phases : ['solid', 'water']) : [selected];
  const sources = new Map<string, Set<Phase>>();
  const fields = new Map<string, ResultField>();
  for (const id of targets) {
    const phase = resultPhase(id);
    const alias = phase === 'rigid' ? 'rigid_surface' : phase === 'water' ? 'fluid' : id;
    const published = split?.[id] ?? split?.[phase] ?? split?.[alias];
    for (const field of published ?? manifest.fields ?? []) {
      const key = field.public_field_id ?? field.key;
      if (phase === 'rigid' && !isDefaultField(phase, key.replace(/__component_[012]$/, ''))) continue;
      if (!published && phases.length > 1 && !legacySource(field, phase)) continue;
      if (!fields.has(field.key)) fields.set(field.key, field);
      const owners = sources.get(field.key) ?? new Set<Phase>();
      owners.add(phase);
      sources.set(field.key, owners);
    }
  }
  return {
    rigidOnly: targets.every(id => resultPhase(id) === 'rigid'),
    fields: [...fields.values()],
    isDefault(field: ResultField) {
      return [...(sources.get(field.key) ?? [])].some(phase =>
        phase === 'rigid' || isDefaultField(phase, field.public_field_id ?? field.key)
      );
    },
    phaseFields(key: string) {
      const request = { solid: 'position', water: 'position', rigid: 'position' };
      for (const phase of sources.get(key) ?? []) request[phase] = key;
      return request;
    },
  };
}
