import runtime from '../../../../packaging/windows/mpm-runtime.lock.json';

// This build-time descriptor is shared by the renderer and desktop bootstrap.
// The launcher uses the same lock to select the executable at runtime.
export const MPM_RUNTIME_VERSION = runtime.solver.version;

// A persistent database namespace, not an executable version. Keep existing
// jobs, result assets and the local service credential across engine upgrades.
export const MPM_STATE_DIRECTORY = 'solver-mpm-2.0.0';
