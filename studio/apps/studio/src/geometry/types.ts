/** Metadata only. Full mesh/particle arrays remain in the project artifacts. */
export interface NativeDiscretizationLayer {
  kind: 'grid' | 'particles';
  status: 'current' | 'stale' | 'missing' | 'loading' | 'error';
  manifest_path: string;
  manifest_sha256?: string;
  source: {
    document?: string;
    objects?: string[];
    path?: string;
    snapshot_path?: string;
    sha256?: string;
    revision?: number;
    /** Actual BREP identities; camera/save revisions do not establish staleness. */
    shape_fingerprints?: Record<string, string>;
  };
  units: string;
  native_units: string;
  total_count: number;
  displayed_count: number;
  display_ratio: number;
  visible: boolean;
  /** Most recently requested dataset; older native layers remain preserved. */
  active?: boolean;
  cell_count?: number;
  node_count?: number;
  total_edges?: number;
  displayed_edges?: number;
  total_particles?: number;
  displayed_particles?: number;
}

export interface NativeGeometryFeature {
  name: string;
  label: string;
  type: string;
  parents: string[];
  visible: boolean;
  faces?: number;
  edges?: number;
  volume?: number;
  dimensions?: number[];
  valid?: boolean;
  bbox_min?: number[];
  bbox_max?: number[];
  discretization?: NativeDiscretizationLayer;
  parameters: Record<string, number | boolean>;
}
export interface NativeGeometryDocument {
  name: string;
  label: string;
  path: string;
  sha256?: string;
  units: string;
  features: NativeGeometryFeature[];
}
interface NativeReferenceIdentity {
  id: string;
  provider: string;
  label: string;
  revision: number;
  created_at: number;
}
/** Older saved CAD references omit kind and may omit an empty subelement list. */
export interface NativeCADReference extends NativeReferenceIdentity {
  kind?: 'cad';
  document: string;
  object: string;
  subelements?: string[];
  source_path: string;
}
/** Engineering identities are not synthetic CAD objects or face selections. */
export interface NativeEngineeringReference extends NativeReferenceIdentity {
  kind: 'engineering';
  node_id: string;
  engineering_revision?: number;
  job_id?: string;
  detail?: unknown;
  source?: unknown;
  action?: Record<string, unknown>;
  document?: never;
  object?: never;
  subelements?: never;
  source_path?: never;
}
/** A transient result display face is not a CAD document or a B-Rep FaceN. */
export interface NativeResultReference extends NativeReferenceIdentity {
  kind: 'result';
  source_path: string;
  result_selection: {
    job_id: string;
    manifest_revision: string;
    dataset_id: string;
    catalog_path: string;
    sample_id: string | null;
    scene: 'rigid' | 'visual';
    body_id: string;
    display_face: number;
    mesh_sha256: string;
    kind: 'result-display-face';
    face_origin: 'mapped' | 'coplanar';
    label: string;
  };
  document?: never;
  object?: never;
  subelements?: never;
}
export type NativeGeometryReference =
  NativeCADReference | NativeEngineeringReference | NativeResultReference;
export type NativeWorkspaceMode = 'pre' | 'post';
export interface NativeWorkspaceState {
  /** Explicit display-load identity, also published before a view is visible. */
  display_request?: string;
  mode: NativeWorkspaceMode;
  job_id?: string;
  available: boolean;
  pending?: boolean;
  error?: string;
  /** Qualifications from the displayed result catalog; never a failed view. */
  warnings?: string[];
  rigid_diagnostics?: Record<string, unknown> | null;
  revision: number;
  directory: string;
  runtime_id: string;
  pid: number;
  field?: string;
  component?: string;
  sample_id?: string;
  sample_index?: number;
  time?: number;
}
export interface NativeEngineeringNode {
  id: string;
  label: string;
  kind: string;
  status?: string;
  freshness?: string;
  job_id?: string;
  parent_id?: string;
  detail?: unknown;
  source?: unknown;
  [key: string]: unknown;
}
export interface NativeEngineeringTree {
  schema: string;
  title: string;
  revision: number;
  nodes: NativeEngineeringNode[];
}
export type NativeGeometryCommand =
  | { action: 'reference' | 'show_all' | 'hide_selected_faces' | 'show_hidden_faces' | 'fit' | 'refresh_view' }
  | { action: 'workspace_mode'; mode: NativeWorkspaceMode; request_id: string }
  | { action: 'open_job_result'; job_id: string }
  | { action: 'open_discrete_view'; identity: string; layer: 'grid' | 'particles' };
export type NativeGeometryRetainedField =
  'document' | 'engineering' | 'references' | 'selected_references';
export interface NativeGeometryPublication extends Record<NativeGeometryRetainedField, string> {
  version: string;
}
export interface NativeGeometryState {
  /** Scoped to the project/provider and actual publication file revisions. */
  publication?: NativeGeometryPublication;
  unchanged?: boolean;
  /** Null/empty fields refer to this caller's same-version cached snapshot. */
  retained_fields?: NativeGeometryRetainedField[];
  task_window?: {
    active: boolean;
    hidden: boolean;
    task_id: string;
    runtime_id: string;
    pid: number;
    directory: string;
  } | null;
  ok: boolean;
  summary: string;
  engine: {
    provider: string;
    pid: number;
    status: string;
    native_window?: string;
    startup_wait_seconds?: number;
    startup_message?: string;
    capacity_wait?: boolean;
    retry_after_seconds?: number;
    runtime_id?: string;
    runtime_base?: string;
    active_directory?: string;
    context_generation?: number;
    publication_pending?: boolean;
    deferred_publication_id?: string;
    /** Published only after the running native UI installs its viewport tools. */
    viewport_controls?: boolean;
    /** Native horizontal model tree, preserving the upstream feature identities. */
    feature_map?: boolean;
    /** Transient public result point clouds and playback inside the CAD view. */
    result_viewer?: boolean;
    error?: string;
  } | null;
  task: {
    task_id: string;
    title: string;
    source_path: string;
    status: 'queued' | 'running' | 'completed' | 'failed' | 'cancelled';
    error?: string;
    created_at?: number;
    started_at?: number;
    completed_at?: number;
    execution?: { mode: 'worker' | 'inline'; reason: string };
    diagnostic?: { code?: string; message?: string };
    phase?:
      string | { code: string; label: string; current?: number; total?: number; unit?: string };
    full_task_path?: string;
    checkpoints: Array<{ revision: number; label: string; time: number }>;
  } | null;
  document: {
    provider: string;
    revision: number;
    label: string;
    documents: NativeGeometryDocument[];
  } | null;
  references: NativeGeometryReference[];
  selected_references?: NativeGeometryReference[];
  workspace?: NativeWorkspaceState | null;
  engineering?: NativeEngineeringTree | null;
  /** Internal routing only; no auth, parameters or numeric payload. */
  integration_job_ids?: string[];
}
/** Shared product colors for the embedded native application (CSS-free). */
export interface NativeGeometryAppearance {
  theme: 'light' | 'dark';
  background: string;
  surface: string;
  text: string;
  muted: string;
  border: string;
  accent: string;
}
export interface NativeHostReason {
  code: string;
  message: string;
  retryable?: boolean;
}
export interface NativeGeometryAPI {
  resourceHealth(directory?: string): Promise<ResourceHealthState>;
  taskFacts(directory: string): Promise<NativeTaskFacts | null>;
  cancelTasks(directory: string, request: TaskCancellationRequest): Promise<TaskCancellationResult>;
  resources(directory?: string): Promise<ProjectResourceState>;
  state(directory: string, known?: NativeGeometryPublication): Promise<NativeGeometryState>;
  open(
    directory: string,
    provider?: string,
    options?: { restartFailed?: boolean; restoreDeferred?: string }
  ): Promise<{
    ok: boolean;
    summary?: string;
    error?: string;
    engine?: NativeGeometryState['engine'];
  }>;
  selectReferences(directory: string, ids: string[]): Promise<{ ok: boolean; summary?: string }>;
  host(
    directory: string,
    bounds: { x: number; y: number; width: number; height: number } | null,
    appearance?: NativeGeometryAppearance
  ): Promise<{ ok: boolean; summary?: string; reason?: NativeHostReason }>;
  command(directory: string, command: NativeGeometryCommand): Promise<{ ok: boolean }>;
}

export type TaskCancellationRequest =
  { mode: 'turn'; since: number; through: number } | { mode: 'tasks'; task_ids: string[] };
export interface NativeTaskFacts {
  observedAtUtc: string;
  taskId: string;
  state: string;
  registeredAtUtc: string | null;
  scriptHasStarted: true | null;
  scriptStartedAtUtc: string | null;
  finishedAtUtc: string | null;
  lastWorkerPhase: string | null;
  phasePreview: boolean;
  cancellationPhase: string | null;
  modelCommitted: boolean | null;
}
export interface TaskCancellationResult {
  ok: boolean;
  requested: Array<{ task_id: string; kind: string; title?: string; status: 'cancel_requested' }>;
  errors: Array<{ task_id: string; error: string }>;
  summary: string;
}
export interface ProjectResourceState {
  ok: boolean;
  observed_at: number;
  memory: {
    total_bytes: number;
    available_bytes: number;
    commit_bytes?: number;
    commit_limit_bytes?: number;
  } | null;
  cad_sessions: number | null;
  cad_workers: number | null;
  cad_rss_bytes: number | null;
  cad_private_bytes: number | null;
  object_count?: number | null;
}

export interface GpuSnapshot {
  index: number;
  used_bytes: number | null;
  available_bytes: number | null;
  total_bytes: number | null;
  utilization: number | null;
}

export interface ResourceHealthState {
  gpus?: GpuSnapshot[] | null;
  gpu_observed_at?: number;
  observed_at: number;
  memory: { total_bytes: number; available_bytes: number } | null;
  disk: { total_bytes: number; available_bytes: number; volume: string } | null;
  gpu?: { used_bytes: number; total_bytes: number } | null;
}
