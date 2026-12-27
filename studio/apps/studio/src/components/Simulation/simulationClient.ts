import { stableParticleFrame } from './resultParticles';
import { decodePointCloud, type PointCloud } from './pointCloud';
import { decodeMpb1Packet } from '../../geometry/frameViews';
import type { CadBinaryViewDescriptor, CadOctreeGridResult } from '../../geometry/precisionCad';
import type { ManagedJob } from '../../jobs/types';
import {
  RESULT_CACHE_PRIORITY,
  buildResultFrameKey,
  measurePointCloudBytes,
  sharedResultMemoryBudget,
  type ResultCachePriority,
} from './resultMemoryBudget';
import { precomputePointCloudFieldValidity } from './particleMaskWorker';
import type {
  BoundaryPort,
  BoundaryPortArrow,
  BoundaryPortMesh,
  BoundaryPortRole,
} from './boundaryPorts';

export type { BoundaryPort, BoundaryPortArrow, BoundaryPortMesh, BoundaryPortRole };
export interface SimulationScope {
  backend_instance_id: string;
  project_id: string;
  conversation_id: string;
}

export interface SimulationHealth {
  ok: boolean;
  service_instance_id?: string;
  backend_type?: string;
}

export interface SimulationGeometry {
  computational_domain?: ComputationalDomain;
  geometry_id?: string;
  geometry_revision?: number;
  geometry_version?: string;
  representation?: string;
  bounding_box?: number[][];
  units?: string;
  source_type?: string;
  display_reference?: { type?: string; size?: number[] };
  mesh_vertices?: number[][];
  mesh_edges?: number[][];
  mesh_faces?: number[][];
  mesh_face_cells?: number[];
  mesh_schema_version?: number;
  particle_points?: ParticlePoint[];
  particle_cloud?: PointCloud;
}

export interface ComputationalGrid {
  kind: 'uniform' | 'orthogonal' | 'rectilinear' | 'octree';
  origin_offset_m?: [number, number, number];
  cell_count?: number;
  leaf_count?: number;
  max_level?: number;
  axes_m?: { x: number[]; y: number[]; z: number[] };
  edges_m?: number[] | Float32Array;
  leaf_boxes_m?: Float32Array;
  total_edges?: number;
  topology_digest?: string;
}

export interface ComputationalDomain {
  solver: 'mpm';
  source: 'input' | 'geometry_draft';
  units: string;
  display_units?: string;
  bounding_box: number[][];
  fixed_planes: Array<{ plane: string; axes: string[] }>;
  outlet_planes: string[];
  boundary_ports?: BoundaryPort[];
  grid?: ComputationalGrid;
}

export interface SimulationJob {
  error?: ManagedJob['error'];
  diagnostic_artifacts?: ManagedJob['diagnostic_artifacts'];
  available_actions?: ManagedJob['available_actions'];
  event_seq?: number;
  job_id: string;
  geometry_id?: string;
  status: string;
  progress: number;
  progress_phase?: string;
  progress_diagnostics?: ManagedJob['progress_diagnostics'];
  message?: string;
  step?: number;
  steps?: number | null;
  backend_type?: string;
  finished_at?: string | null;
}

export interface SimulationCase {
  case_id: string;
  name?: string;
  parameters?: Record<string, unknown>;
  backend_type?: string;
  created_at?: string;
  latest_job?: SimulationJob | null;
  geometry?: SimulationGeometry;
}

export interface ParticlePoint {
  particle_id: number;
  position: number[];
  [key: string]: unknown;
  displacement_magnitude?: number;
  velocity_magnitude?: number;
  pressure?: number;
}

export interface PhaseParticleData {
  origin_offset_m?: [number, number, number];
  phase: 'solid' | 'rigid' | 'water';
  label: string;
  representation?: 'particles' | 'mesh';
  bodyCount?: number;
  cloud: PointCloud;
  totalCount: number;
  fields: ResultField[];
  ranges: Record<string, [number, number]>;
  bounding_box?: number[][];
}

export interface ParticleFrame {
  origin_offset_m?: [number, number, number];
  rigid_poses?: RigidPose[];
  rigid_diagnostic?: string;
  geometry?: SimulationGeometry;
  mesh_fields?: Record<string, { association: 'node' | 'cell'; values: number[] }>;
  ranges?: Record<string, [number, number]>;
  cloud?: PointCloud;
  total_points?: number;
  particle_radius?: number;
  frame_id?: string;
  frame_index?: number;
  step?: number;
  bounding_box?: number[][];
  computational_domain?: ComputationalDomain;
  time?: number;
  time_unit?: string;
  points: ParticlePoint[];
  phases?: Partial<Record<'solid' | 'rigid' | 'water', PhaseParticleData>>;
  backend_type?: string;
}

export interface ResultField {
  key: string;
  label?: string;
  unit?: string;
  public_field_id?: string;
  component_label?: string;
  global_min?: number;
  global_max?: number;
}

export interface ResultManifest {
  fields_by_phase?: Record<string, ResultField[]>;
  rigid_bodies?: RigidBody[];
  rigid_diagnostic?: string;
  status?: string;
  public_manifest?: { revision: string; complete: boolean };
  computational_domain?: ComputationalDomain;
  phases?: string[];
  fields?: ResultField[];
  frames?: Array<{ frame_id: string; time?: number; time_unit?: string }>;
  backend_type?: string;
}

export interface RigidBody {
  body_id: number;
  name: string;
  local_center_m: number[];
  vertices: number[][];
  faces: number[][];
}
export interface RigidPose {
  body_id: number;
  name: string;
  center_m: number[];
  rotation: number[][];
}

const configuredBaseUrl = String(
  window.appConfig?.get('TIANIX_SOLVER_URL') ?? import.meta.env.VITE_MPM_SOLVER_URL ?? ''
).trim();
const baseUrl = (configuredBaseUrl || 'http://127.0.0.1:8787').replace(/\/$/, '');
const apiKey = String(
  window.appConfig?.get('TIANIX_SOLVER_KEY') ??
    import.meta.env.VITE_MPM_SOLVER_KEY ??
    'dev-local-solver-key'
);

export const simulationServiceUrl = baseUrl;

export class SolverRequestError extends Error {
  constructor(
    message: string,
    readonly status: number,
    readonly code?: string
  ) {
    super(message);
    this.name = 'SolverRequestError';
  }
}

export async function solverRequest<T>(
  method: 'GET' | 'POST',
  route: string,
  payload?: Record<string, unknown>,
  signal?: AbortSignal
): Promise<T> {
  const response = await fetch(`${baseUrl}${route}`, {
    method,
    headers: {
      Authorization: `Bearer ${apiKey}`,
      ...(method === 'POST' ? { 'Content-Type': 'application/json' } : {}),
    },
    ...(method === 'POST' ? { body: JSON.stringify(payload ?? {}) } : {}),
    signal: signal
      ? AbortSignal.any([signal, AbortSignal.timeout(60000)])
      : AbortSignal.timeout(60000),
  });
  const data = (await response.json()) as T & { ok?: boolean; error?: { message?: string; code?: string } };
  if (!response.ok || data.ok === false) {
    throw new SolverRequestError(
      (response.status === 409 && data.error?.code === 'DEVICE_BUSY'
        ? '设备忙，请稍后重试。'
        : data.error?.message) || `求解服务请求失败（${response.status}）`,
      response.status,
      data.error?.code
    );
  }
  return data;
}

const POINT_CLOUD_BUDGET_SCOPE = 'simulation-client:point-cloud';

export function clearPointCloudCache(): void {
  sharedResultMemoryBudget.clearKind('point-cloud', POINT_CLOUD_BUDGET_SCOPE);
  sharedResultMemoryBudget.cancelScope(POINT_CLOUD_BUDGET_SCOPE);
}

export async function loadJobOctreeGrid(
  jobId: string,
  frameIndex: number,
  signal?: AbortSignal
): Promise<CadOctreeGridResult | null> {
  const response = await fetch(
    `${baseUrl}/v1/jobs/${encodeURIComponent(jobId)}/grid?frame=${encodeURIComponent(String(frameIndex))}&format=binary`,
    {
      headers: { Authorization: `Bearer ${apiKey}` },
      signal: signal
        ? AbortSignal.any([signal, AbortSignal.timeout(60000)])
        : AbortSignal.timeout(60000),
    }
  );
  if (response.status === 404) return null;
  if (!response.ok) {
    throw new SolverRequestError(`读取八叉树网格失败（${response.status}）`, response.status);
  }
  const buffer = await response.arrayBuffer();
  signal?.throwIfAborted();
  const { meta, binary } = decodeMpb1Packet<
    CadOctreeGridResult & {
      leaf_boxes_binary_view?: CadBinaryViewDescriptor | [number, number];
    }
  >(buffer);
  const view = meta.leaf_boxes_binary_view;
  let leafBoxesM: Float32Array | undefined;
  if (view) {
    const off = Array.isArray(view) ? view[0] : view.offset;
    const len = Array.isArray(view) ? view[1] : view.length;
    const nbytes = len * 4;
    if (off >= 0 && len >= 0 && off + nbytes <= binary.byteLength) {
      leafBoxesM =
        off === 0 && nbytes === binary.byteLength
          ? new Float32Array(binary, 0, len)
          : new Float32Array(binary.slice(off, off + nbytes));
    }
  } else if (binary.byteLength > 0 && binary.byteLength % 24 === 0) {
    leafBoxesM = new Float32Array(binary);
  }
  return {
    origin_offset_m: meta.origin_offset_m,
    grid_kind: meta.grid_kind ?? meta.kind,
    kind: meta.kind ?? meta.grid_kind,
    leaf_count: meta.leaf_count ?? (leafBoxesM ? Math.floor(leafBoxesM.length / 6) : 0),
    cell_count: meta.cell_count ?? meta.leaf_count,
    max_level: meta.max_level,
    topology_digest: meta.topology_digest,
    bounding_box: meta.bounding_box,
    axes_m: meta.axes_m,
    leaf_boxes_m: leafBoxesM,
  };
}

export async function loadPointCloud(
  route: string,
  signal?: AbortSignal,
  options?: {
    priority?: ResultCachePriority;
    scope?: string;
    jobId?: string;
    field?: string;
    phaseFields?: Record<string, string>;
  }
): Promise<PointCloud> {
  const scope = options?.scope ?? POINT_CLOUD_BUDGET_SCOPE;
  const priority = options?.priority ?? RESULT_CACHE_PRIORITY.VISIBLE_PHASE;
  const cacheKey = buildResultFrameKey({
    scope: POINT_CLOUD_BUDGET_SCOPE,
    job_id: options?.jobId,
    source_path: route,
    phase_fields: options?.phaseFields ?? options?.field,
  });
  const cached = sharedResultMemoryBudget.get<PointCloud>(cacheKey, priority);
  if (cached) {
    return cached;
  }
  return sharedResultMemoryBudget.runSingleFlight(
    cacheKey,
    { scope, priority, externalSignal: signal },
    async (flightSignal) => {
      const response = await fetch(`${baseUrl}${route}`, {
        headers: { Authorization: `Bearer ${apiKey}` },
        signal: AbortSignal.any([flightSignal, AbortSignal.timeout(60000)]),
      });
      if (!response.ok) throw new Error(`读取粒子预览失败（${response.status}）`);
      const buffer = await response.arrayBuffer();
      flightSignal.throwIfAborted();
      const cloud = decodePointCloud(buffer);
      const bytes = Math.max(buffer.byteLength, measurePointCloudBytes(cloud));
      sharedResultMemoryBudget.put(cacheKey, cloud, {
        scope,
        kind: 'point-cloud',
        bytes,
        priority,
      });
      void precomputePointCloudFieldValidity(cloud, flightSignal);
      return cloud;
    }
  );
}

function mapJob(job: Record<string, unknown>): SimulationJob {
  const diag =
    typeof job.progress_diagnostics === 'object' && job.progress_diagnostics !== null
      ? (job.progress_diagnostics as Record<string, unknown>)
      : undefined;
  const progressPhase = typeof job.progress_phase === 'string' ? job.progress_phase : undefined;
  const isEq = progressPhase === 'equilibrating' || diag?.native_stage === 'equilibrating';
  return {
    job_id: String(job.job_id ?? ''),
    geometry_id: typeof job.geometry_id === 'string' ? job.geometry_id : undefined,
    status: job.status === 'succeeded' ? 'completed' : String(job.status ?? 'unknown'),
    diagnostic_artifacts: Array.isArray(job.diagnostic_artifacts) ? job.diagnostic_artifacts : undefined,
    progress:
      job.progress == null
        ? Number.NaN
        : typeof job.progress === 'number'
          ? job.progress
          : Number(job.progress),
    progress_phase: progressPhase,
    error: job.error as ManagedJob['error'],
    available_actions: Array.isArray(job.available_actions) ? job.available_actions : undefined,
    event_seq: typeof job.event_seq === 'number' ? job.event_seq : undefined,
    progress_diagnostics: diag as ManagedJob['progress_diagnostics'] | undefined,
    step:
      isEq && typeof diag?.equilibrium_step === 'number'
        ? diag.equilibrium_step
        : typeof job.step === 'number'
          ? job.step
          : typeof diag?.step === 'number'
            ? diag.step
            : undefined,
    message: typeof job.message === 'string' ? job.message : undefined,
    finished_at: typeof job.finished_at === 'string' ? job.finished_at : null,
    backend_type: 'real_mpm_solver',
  };
}

function mapManifest(payload: Record<string, unknown>): ResultManifest {
  const artifacts = Array.isArray(payload.artifacts) ? payload.artifacts : [];
  return {
    computational_domain: payload.computational_domain as ComputationalDomain | undefined,
    backend_type: 'real_mpm_solver',
    phases: Array.isArray(payload.phases) ? (payload.phases as string[]) : [],
    fields: Array.isArray(payload.fields) ? (payload.fields as ResultField[]) : [],
    frames: Array.isArray(payload.frames)
      ? payload.frames.map((frame) => {
          const item = frame as Record<string, unknown>;
          return {
            frame_id: String(item.filename),
            time: typeof item.time === 'number' ? item.time : undefined,
            time_unit: 's',
          };
        })
      : artifacts
          .filter((artifact) =>
            /^(water|solid|particles)_/.test(
              String((artifact as Record<string, unknown>).filename ?? '')
            )
          )
          .map((artifact) => ({
            frame_id: String((artifact as Record<string, unknown>).filename),
          })),
  };
}

export async function simulationRequest<T>(
  route: string,
  payload?: Record<string, unknown>,
  signal?: AbortSignal
): Promise<T> {
  if (route === '/tools/get_job_status') {
    const response = await solverRequest<Record<string, unknown>>(
      'GET',
      `/v1/jobs/${encodeURIComponent(String(payload?.job_id ?? ''))}`,
      undefined,
      signal
    );
    return mapJob(response) as T;
  }
  if (route === '/tools/get_result_manifest') {
    const response = await solverRequest<Record<string, unknown>>(
      'GET',
      `/v1/jobs/${encodeURIComponent(String(payload?.job_id ?? ''))}/results?phase=${encodeURIComponent(String(payload?.phase ?? 'all'))}`,
      undefined,
      signal
    );
    return mapManifest(response) as T;
  }
  if (route === '/tools/get_particle_frame') {
    const jobId = String(payload?.job_id ?? payload?.case_id ?? '');
    const phase = String(payload?.phase ?? 'all');
    const rawPhaseFields =
      payload?.phase_fields && typeof payload.phase_fields === 'object'
        ? (payload.phase_fields as Record<string, string>)
        : undefined;
    const requestedField =
      typeof payload?.field === 'string' && payload.field.trim() ? payload.field.trim() : undefined;
    const priority =
      payload?.prefetch === true
        ? RESULT_CACHE_PRIORITY.PREFETCH
        : RESULT_CACHE_PRIORITY.CURRENT_FRAME;
    const params = new URLSearchParams({ phase, format: 'binary' });
    if (requestedField) {
      params.set('field', requestedField);
    }
    if (rawPhaseFields && Object.keys(rawPhaseFields).length > 0) {
      params.set('phase_fields', JSON.stringify(rawPhaseFields));
    }
    const query = params.toString();
    return (await stableParticleFrame(
      `${jobId}:${phase}`,
      Number(payload?.frame_index ?? 0),
      (index) =>
        loadPointCloud(`/v1/jobs/${encodeURIComponent(jobId)}/frames/${index}?${query}`, signal, {
          priority,
          jobId,
          field: requestedField,
          phaseFields: rawPhaseFields,
        })
    )) as T;
  }
  if (route === '/tools/get_geometry_artifact') {
    const response = await solverRequest<{
      geometry?: SimulationGeometry;
      computational_domain?: ComputationalDomain;
    }>(
      'GET',
      payload?.geometry_id
        ? `/v1/geometries/${encodeURIComponent(String(payload.geometry_id))}`
        : `/v1/jobs/${encodeURIComponent(String(payload?.job_id ?? ''))}/model`,
      undefined,
      signal
    );
    return { ...response.geometry, computational_domain: response.computational_domain } as T;
  }
  if (route === '/tools/pause_job') {
    const response = await solverRequest<Record<string, unknown>>(
      'POST',
      `/v1/jobs/${encodeURIComponent(String(payload?.job_id ?? ''))}/pause`,
      {},
      signal
    );
    return mapJob(response) as T;
  }
  if (route === '/tools/resume_job') {
    const response = await solverRequest<Record<string, unknown>>(
      'POST',
      `/v1/jobs/${encodeURIComponent(String(payload?.job_id ?? ''))}/resume`,
      {},
      signal
    );
    return mapJob(response) as T;
  }
  if (route === '/tools/cancel_job') {
    const response = await solverRequest<Record<string, unknown>>(
      'POST',
      `/v1/jobs/${encodeURIComponent(String(payload?.job_id ?? ''))}/cancel`,
      {},
      signal
    );
    return mapJob(response) as T;
  }
  throw new Error(`未支持的求解服务操作：${route}`);
}

export async function readSimulationHealth(signal?: AbortSignal): Promise<SimulationHealth> {
  const response = await solverRequest<{ solver?: { name?: string } }>(
    'GET',
    '/v1/capabilities',
    undefined,
    signal
  );
  return {
    ok: true,
    service_instance_id: 'standalone-mpm-solver-api',
    backend_type: response.solver?.name ? 'real_mpm_solver' : undefined,
  };
}

export function createSimulationProjectId(workingDir: string): string {
  const normalized = workingDir.trim().replaceAll('\\', '/').toLowerCase();
  return normalized ? `mpm-project:${normalized}` : 'mpm-project:default';
}
