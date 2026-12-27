export type JobBackend = 'mpm' | 'compute';
export type JobAction = 'pause' | 'resume' | 'cancel' | 'retry' | 'metadata';
export interface JobRef {
  backend: JobBackend;
  job_id: string;
  workspace_id?: string;
}
export interface ResourceEstimate {
  lower_bytes?: number | null;
  expected_bytes?: number | null;
  upper_bytes?: number | null;
  basis?: string | null;
  confidence?: string | null;
}
export interface ManagedJob extends JobRef {
  estimate?: { resources?: Partial<Record<'host_commit' | 'device_live' | 'device_reserved' |
    'pinned' | 'snapshot_raw' | 'disk', ResourceEstimate | null>> | null } | null;
  event_seq?: number;
  diagnostic_artifacts?: Array<{ artifact_id: string; sha256?: string }>;
  title: string;
  status: string;
  progress?: number | null;
  progress_phase?: string;
  progress_diagnostics?: {
    physical_time?: { value: number; unit: string };
    total_time?: { value: number; unit: string };
    time_step?: { value: number; unit: string } | null;
    step?: number;
    elapsed_seconds?: number;
    eta_seconds?: number | null;
    saved_frames?: number;
    latest_frame_time?: { value: number; unit: string } | null;
    native_stage?: string | null;
    attempt?: number | null;
    worker_state?: 'unknown' | 'not_started' | 'active' | 'reaped' | null;
    queue_position?: number | null;
    queue_reason?: string | null;
    stage_fraction?: number | null;
    stage_elapsed_seconds?: number | null;
    heartbeat_at?: string | null;
    sampled_at?: string | null;
    sample_source?: string | null;
    host_commit_bytes?: number | null;
    gpu_pool_used_bytes?: number | null;
    gpu_pool_reserved_bytes?: number | null;
    whole_device_memory_status?: string | null;
    external_gpu_usage_uncertain?: boolean | null;
    lifecycle?: Partial<Record<'request' | 'ack' | 'worker_seen' | 'last_safe_point' |
      'drained' | 'worker_exit' | 'device_released' | 'published', string | null>> | null;
    equilibrium_time?: { value: number; unit: string } | null;
    equilibrium_total_time?: { value: number; unit: string } | null;
    equilibrium_time_step?: { value: number; unit: string } | null;
    equilibrium_time_s?: number | null;
    equilibrium_end_s?: number | null;
    equilibrium_dt_s?: number | null;
    equilibrium_step?: number | null;
    equilibrium_retries?: number | null;
    equilibrium_damping_per_s?: number | null;
    equilibrium_fraction?: number | null;
    equilibrium_progress_fraction?: number | null;
    equilibrium_max_rms_speed_m_s?: number | null;
    equilibrium_rms_speeds_m_s?: number[] | Record<string, number> | null;
  };
  message?: string;
  created_at: string;
  started_at?: string;
  finished_at?: string;
  updated_at?: string;
  solver_name: string;
  solver_version?: string;
  public_job?: { solver?: { id: string } };
  archived?: boolean;
  workspace_path?: string;
  projectId?: string;
  projectName?: string;
  sessionId?: string;
  input_path?: string;
  source_path?: string;
  result_path?: string;
  effective_parameters?: unknown;
  computational_domain?: unknown;
  error?: {
    code?: string;
    message?: string;
    fault_id?: string;
    details?: { classification?: string; returncode?: number | null; last_stage?: string;
      cuda_status?: string; fault_id?: string;
      memory_budget?: {
        resource?: 'ram' | 'vram' | null;
        required_bytes?: number | null;
        budget_bytes?: number | null;
        limiting_source?: string | null;
        whole_device_memory_status?: string | null;
        external_gpu_usage_uncertain?: boolean | null;
      } | null;
    } | null;
  };
  parent_job_id?: string;
  results_available?: boolean;
  can_open_results?: boolean;
  available_actions?: JobAction[];
  input_summary?: {
    grid?: { cells: number[]; cell_count: number; units: string };
    rigid_contact_bodies?: number;
  };
  last_known_status?: string;
  refresh_error?: { code: string; message: string; http_status?: number; retryable?: boolean };
}
export interface JobQuery {
  offset?: number;
  limit?: number;
  q?: string;
  projectId?: string;
  backend?: JobBackend;
  status?: string;
  since?: string;
  until?: string;
  archived?: 'all' | 'true' | 'false';
  sort?: 'created_at' | 'finished_at';
}
export interface JobPage {
  jobs: ManagedJob[];
  total: number;
  active_count: number;
  complete?: boolean;
  unknown_count?: number;
  errors?: string[];
}
export interface JobUpdate {
  active_count: number;
  connected: boolean;
  completed: ManagedJob[];
  error?: string;
  continuations?: Array<{ intent: JobContinuation; job?: ManagedJob }>;
}
export interface JobContinuation extends JobRef {
  id: string;
  projectId: string;
  sessionId: string;
  directory: string;
  validation_id: string;
  intentRevision: number;
  instructions: string;
  constraints: Record<string, unknown>;
  state: 'waiting' | 'running' | 'completed' | 'failed' | 'cancelled' | 'interrupted';
  created_at: string;
  updated_at?: string;
  notified_at?: string;
  owner?: string;
  dispatcher?: string;
  event?: { id: string; status: string; validation_id?: string; observed_at: string };
}
export type PythonEvent = {
  task: string;
  revision: number;
  seq: number;
  session: string;
  status: string;
  instruction?: string;
  interrupted?: boolean;
};
export type PythonCommand = {
  action: 'scan' | 'scan_interrupted' | 'claim' | 'dispatch' | 'check' | 'cancel' | 'completed' | 'failed' | 'dismiss';
  event?: PythonEvent;
  session?: string;
};
export interface JobsAPI {
 pythonContinuation?:(command:PythonCommand)=>Promise<PythonEvent|undefined>;
  onNavigate(callback: () => void): () => void;
  list(query?: JobQuery): Promise<JobPage>;
  detail(ref: JobRef): Promise<ManagedJob>;
  action(
    ref: JobRef,
    action: JobAction,
    payload?: Record<string, unknown>
  ): Promise<unknown>;
  reveal(ref: JobRef, kind: 'input' | 'source' | 'result'): Promise<void>;
  open(ref: JobRef): Promise<{ sessionId: string; backend: JobBackend; jobId: string; native: boolean }>;
  subscribe(callback: (update: JobUpdate) => void): () => void;
}
export type FrameSelection = string | { revision?: string; field: string };
export const activeStatuses = new Set([
  'queued',
  'preparing',
  'running',
  'finalizing',
  'pause_requested',
  'paused',
  'cancel_requested',
]);
export function supportsJobAction(job: ManagedJob, action: JobAction): boolean {
  if (job.status === 'cancel_requested' && ['cancel', 'pause', 'resume'].includes(action)) return false;
  if (job.available_actions) return job.available_actions.includes(action);
  // External jobs still use the compute service's established action routes.
  if (job.backend !== 'compute') return false;
  if (action === 'pause' || action === 'resume') return false;
  if (action === 'metadata') return true;
  if (action === 'cancel') return activeStatuses.has(job.status);
  return ['completed', 'succeeded', 'failed', 'cancelled', 'interrupted'].includes(job.status);
}
export function parseJobLink(link: string): JobRef | null {
  const match = /^tianix-job:(mpm|compute):(job-[a-f0-9]+|run-[a-f0-9]+)$/.exec(link);
  return match ? { backend: match[1] as JobBackend, job_id: match[2] } : null;
}
