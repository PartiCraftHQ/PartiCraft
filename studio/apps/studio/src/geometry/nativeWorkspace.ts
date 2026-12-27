import type { NativeGeometryState, NativeWorkspaceState } from './types';

/** Protocol ownership is independent of whether a native viewport is ready. */
export function isIntegrationSolverWorkspace(
  state: Record<string, unknown>,
  directory: string,
  registry?: { directory: string; jobIds: readonly string[] }
): boolean {
  if (!directory) return false;
  return (
    state.solver_protocol === 'tianix-solver-integration/1.0.0' ||
    (registry?.directory === directory &&
      typeof state.job_id === 'string' &&
      registry.jobIds.includes(state.job_id))
  );
}

/** A publication from another conversation or a retired CAD process is never current. */
export function currentNativeWorkspace(
  state: NativeGeometryState | null,
  directory: string | null
): NativeWorkspaceState | null {
  const value = state?.workspace;
  const engine = state?.engine;
  if (
    !value ||
    !engine ||
    !directory ||
    value.directory !== directory ||
    value.runtime_id !== engine.runtime_id ||
    value.pid !== engine.pid ||
    (engine.active_directory && engine.active_directory !== directory) ||
    !['pre', 'post'].includes(value.mode)
  )
    return null;
  return value;
}

export function resultIsOutdated(state: NativeGeometryState | null, jobId?: string): boolean {
  if (!jobId) return false;
  return Boolean(
    state?.engineering?.nodes.some(
      (node) =>
        node.job_id === jobId &&
        ['stale', 'outdated', 'modified'].includes(String(node.freshness ?? node.status ?? ''))
    )
  );
}

/** Use registry authority, never a guess based on a solver job's spelling. */
export function usesNativeWorkspace(
  state: NativeGeometryState | null,
  directory: string | null,
  backend: 'mpm' | 'compute',
  legacyJobId: string | null
): boolean {
  if (!state || backend !== 'mpm') return false;
  const workspace = currentNativeWorkspace(state, directory);
  return Boolean(
    (state.engine?.result_viewer || workspace) &&
    (!legacyJobId || state.integration_job_ids?.includes(legacyJobId) || workspace?.job_id)
  );
}
