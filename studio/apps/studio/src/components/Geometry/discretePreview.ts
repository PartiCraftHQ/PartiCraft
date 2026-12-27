import type { CadAppliedDataset } from '../../geometry/precisionCad';

export const SOLVER_INPUT_DOCUMENT_ID = '__solver_input__';
export type Discretization = Extract<CadAppliedDataset, { kind: 'discretization' }>;

export function normalizeManifestPath(value?: string): string {
  return typeof value === 'string' ? value.trim().replaceAll('\\', '/').toLowerCase() : '';
}

export function previewKey(ds: Discretization) {
  return JSON.stringify([ds.document_id, ds.revision, normalizeManifestPath(ds.manifest_path), ds.validation_id]);
}

export function resolvePreview(
  datasets: CadAppliedDataset[],
  target: { identity: string } | { manifest_path: string; validation_id?: string }
): Discretization | undefined {
  const previews = datasets.filter((ds): ds is Discretization => ds.kind === 'discretization');
  if ('manifest_path' in target) {
    const path = normalizeManifestPath(target.manifest_path);
    if (!path) return undefined;
    const matches = previews.filter((ds) => normalizeManifestPath(ds.manifest_path) === path);
    if (target.validation_id !== undefined) {
      const exact = matches.filter((ds) => target.validation_id && ds.validation_id === target.validation_id);
      return exact.length === 1 ? exact[0] : undefined;
    }
    const latest = matches.at(-1);
    if (!latest) return undefined;
    if (
      latest.validation_id &&
      matches.filter((ds) => ds.validation_id === latest.validation_id).length > 1
    ) {
      return undefined;
    }
    return latest;
  }
  if (target.identity.startsWith('validation-')) {
    const id = target.identity.slice('validation-'.length);
    const matches = previews.filter((ds) => id && ds.validation_id === id);
    if (matches.length !== 1 || !normalizeManifestPath(matches[0]?.manifest_path)) {
      return undefined;
    }
    return matches[0];
  }
  // Older task links do not identify a validation.
  return previews.find((ds) => ds.document_id === SOLVER_INPUT_DOCUMENT_ID) ?? previews[0];
}

export function previewUnavailable(isZh: boolean) {
  return isZh
    ? '无法定位此离散预览。请重新校验算例或生成预览。'
    : 'Preview unavailable. Revalidate the case or regenerate the preview.';
}
