import { MPM_RUNTIME_VERSION } from './mpmRuntime';
import type { GraphicsBackend, GpuRenderPreferences, RenderQualityPreset } from '../utils/settings';

export type { GraphicsBackend, GpuRenderPreferences, RenderQualityPreset };

export interface SolverLaunchConfiguration {
  initialization?: { script: string; arguments: string[] } | null;
}

export interface SolverInstallation {
  id: string;
  adapter: string;
  label: string;
  version: string;
  status: 'ready' | 'configured' | 'checking' | 'unavailable' | 'unverified';
  message?: string;
  checked_at?: string;
  executable?: string;
  launch?: SolverLaunchConfiguration;
  capabilities?: {
    analyses?: string[];
    fields?: string[];
    limitations?: string[];
    [key: string]: unknown;
  };
}
export interface DiscoveryState {
  status: 'idle' | 'running' | 'completed' | 'failed' | 'cancelled';
  message?: string;
  checked?: number;
  found?: number;
}
export type CudaStatus =
  | 'ready'
  | 'missing'
  | 'unsupported'
  | 'driver-unavailable'
  | 'driver-outdated'
  | 'runtime-error'
  | 'check-failed';

export interface CudaVersions {
  driverCuda?: string;
  computeCapability?: string;
  runtime?: string;
  compiler?: string;
  cupy?: string;
}

export interface CudaSetupTask {
  id: string;
  state: 'running' | 'pausing' | 'paused' | 'completed' | 'failed';
  phase: 'checking' | 'downloading' | 'installing' | 'verifying';
  downloaded: number;
  total: number;
  percent?: number;
  activeMirror?: string | null;
  mirrorUrl?: string | null;
  result?: CudaStatus | null;
}

export interface GpuAdapterInfo {
  name: string;
  vendorId?: string;
  deviceId?: string;
  vendorName: string;
  driverVersion?: string;
  active?: boolean;
  isSoftware: boolean;
  memoryMB?: number;
}

export interface GpuRenderState extends GpuRenderPreferences {
  activeGraphicsBackend: GraphicsBackend;
  restartRequired: boolean;
}

export interface GraphicsDetails {
  webgl: string;
  webgl2: string;
  vulkan?: string;
  activeBackend: GraphicsBackend;
  configuredBackend: GraphicsBackend;
  restartRequired: boolean;
}

export interface ComputeSummary {
  edition: 'preprocessing' | 'full';
  localCudaSupported: boolean;
  localCudaReady: boolean;
  remoteConfigured: boolean;
}

export interface ViewSettingsPatch {
  appearance?: 'field' | 'water';
  lighting?: boolean;
  shadows?: boolean;
  particleShape?: 'sphere' | 'disc' | 'cube' | 'square' | 'diamond' | 'ring';
  particleScale?: number;
  particleOutline?: boolean;
  backgroundStyle?: 'solid' | 'gradient' | 'studio' | 'grid';
  background?: string;
  followTheme?: boolean;
  perspective?: boolean;
  dimensions?: boolean;
  geometryStyle?: 'by_material' | 'by_geometry' | 'by_modeling' | 'uniform';
  cadBackgroundStyle?: 'solid' | 'gradient' | 'studio' | 'grid';
  showEdges?: boolean;
  particleSizeScale?: number;
}

export interface EnvironmentSystemInfo {
  cpuCores: number;
  totalRamBytes: number;
  availableRamBytes: number;
  lowDiskWarning: boolean;
}

export interface EnvironmentReport {
  graphics: 'hardware' | 'software' | 'missing' | 'unavailable' | 'unchecked';
  precisionCadReady?: boolean;
  results: 'ready' | 'missing';
  solver:
    | 'ready'
    | 'no-device'
    | 'dependency-missing'
    | 'runtime-error'
    | 'remote-ready'
    | 'remote-unavailable'
    | 'managed-unchecked'
    | 'not-configured';
  freeDiskBytes: number;
  cuda: CudaStatus;
  systemInfo?: EnvironmentSystemInfo;
  cudaVersions?: CudaVersions;
  gpuAdapters?: GpuAdapterInfo[];
  graphicsDetails?: GraphicsDetails;
  gpuRenderState?: GpuRenderState;
  computeSummary?: ComputeSummary;
}

export interface ComputeRequestOptions {
  phase?: string;
  field?: string;
  phase_fields?: Record<string, string>;
  prefetch?: boolean;
  signal?: AbortSignal;
}

const ALLOWED_COMPUTE_QUERY_KEYS = new Set([
  'phase',
  'field',
  'phase_fields',
  'prefetch',
  'format',
]);

export function isAllowedComputeResultRoute(route: string): boolean {
  if (typeof route !== 'string' || route.includes('#') || /[\r\n]/.test(route)) {
    return false;
  }
  const qIdx = route.indexOf('?');
  const pathname = qIdx >= 0 ? route.slice(0, qIdx) : route;
  const rawQuery = qIdx >= 0 ? route.slice(qIdx + 1) : '';
  if (!/^\/jobs\/run-[a-f0-9]+(?:\/results|\/frames\/\d+)?$/.test(pathname)) {
    return false;
  }
  if (!rawQuery) return true;
  if (!/\/(?:results|frames\/\d+)$/.test(pathname)) {
    return false;
  }
  const params = new URLSearchParams(rawQuery);
  for (const key of params.keys()) {
    if (!ALLOWED_COMPUTE_QUERY_KEYS.has(key)) return false;
  }
  return true;
}

export function buildComputeRouteWithParams(
  route: string,
  options?: Pick<ComputeRequestOptions, 'phase' | 'field' | 'phase_fields' | 'prefetch'>
): string {
  if (!options || !/\/frames\/\d+(?:\?|$)/.test(route)) return route;
  const qIdx = route.indexOf('?');
  const pathname = qIdx >= 0 ? route.slice(0, qIdx) : route;
  const params = new URLSearchParams(qIdx >= 0 ? route.slice(qIdx + 1) : '');
  if (options.phase && !params.has('phase')) {
    params.set('phase', options.phase);
  }
  if (options.field && !params.has('field')) {
    params.set('field', options.field);
  }
  if (
    options.phase_fields &&
    Object.keys(options.phase_fields).length > 0 &&
    !params.has('phase_fields')
  ) {
    params.set('phase_fields', JSON.stringify(options.phase_fields));
  }
  if (options.prefetch && !params.has('prefetch')) {
    params.set('prefetch', '1');
  }
  const qs = params.toString();
  return qs ? `${pathname}?${qs}` : pathname;
}

export interface ComputeAPI {
  checkEnvironment?(): Promise<EnvironmentReport>;
  getGpuRenderState?(): Promise<GpuRenderState>;
  configureGpuRendering?(settings: Partial<GpuRenderPreferences>): Promise<GpuRenderState>;
  relaunchApp?(): Promise<void>;
  onGpuRenderSettingsChanged?(callback: (state: GpuRenderState) => void): () => void;
  getCudaSetup?(): Promise<CudaSetupTask | null>;
  startCudaSetup?(): Promise<CudaSetupTask>;
  pauseCudaSetup?(): Promise<CudaSetupTask | null>;
  installations(): Promise<SolverInstallation[]>;
  configureLaunch?(
    installationId: string,
    configuration: SolverLaunchConfiguration
  ): Promise<SolverInstallation>;
  discover(paths?: string[]): Promise<DiscoveryState>;
  discovery(): Promise<DiscoveryState>;
  cancelDiscovery(): Promise<void>;
  select(directory: string | null, installationId: string): Promise<void>;
  state(directory: string, knownRevision?: string): Promise<Record<string, unknown>>;
  request(directory: string, route: string, options?: ComputeRequestOptions): Promise<unknown>;
}
export const DEFAULT_SOLVER: SolverInstallation = {
  id: 'mpm',
  adapter: 'mpm',
  label: `物质点求解器 ${MPM_RUNTIME_VERSION}`,
  version: MPM_RUNTIME_VERSION,
  status: 'configured',
};
