import { hostModule } from './hostModule';
import { perfTrace } from './perfTrace';
import { CadJsonBuffer, CadReadLimitError, runCadProcess, stopCadTree } from './cadProcess';
import { execFile, spawn, type ChildProcess } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { constants, existsSync } from 'node:fs';
import { copyFile, lstat, mkdir, mkdtemp, readFile, readdir, realpath, rename, rm, stat, writeFile } from 'node:fs/promises';
import path from 'node:path';
import { SNAPSHOT_INDEX_VERSION, seriesBinding, sampleIndex } from './resultBinding';
import { app, dialog, ipcMain } from 'electron';
import { assertFrameMatches, hydrateBinaryViews, validFrameIdentity } from '../geometry/frameViews';
import { FramePacket } from './framePacket';
import type {
  CadReply,
  CadRequest,
  CadResultFile,
  DiscretizationLayerRequest,
  FrameIdentity,
  FrameRequest,
  ImportedResultSeriesPayload,
  ResultOctreeGridRequest,
} from '../geometry/precisionCad';
import { independentCad, pythonPath, runtimeRoot } from '../tianix/bootstrap';
import { projectRepository } from './projects';
import { requireRegularRendererWindow } from './windows';

const MAX_BINARY_PACKET_BYTES = 256 * 1024 * 1024;
const MAX_SNAPSHOT_FILE_BYTES = 512 * 1024 * 1024;
const WORKER_IDLE_TIMEOUT_MS = 90_000;
const SINGLE_THREAD_BLAS_ENV = {
  OPENBLAS_NUM_THREADS: '1',
  OMP_NUM_THREADS: '1',
  MKL_NUM_THREADS: '1',
  NUMEXPR_NUM_THREADS: '1',
} as const;
const actions = new Set<CadRequest['action']>([
  'workspace_state',
  'get_document',
  'get_selection',
  'select_face',
  'get_discretization_preview',
  'get_discretization_layer',
  'get_result_frame',
  'get_result_octree_grid',
]);

function envFlagEnabled(name: string, defaultValue = true): boolean {
  const raw = process.env[name];
  if (raw === undefined) return defaultValue;
  return !['0', 'false', 'no', 'off'].includes(raw.trim().toLowerCase());
}

// Only deliberate viewer cancellation is a normal IPC reply. Process failures,
// renderer crashes and workspace teardown must still reject.
class ViewerCancelled extends Error {
  constructor() {
    super('视图请求已取消。');
  }
}

function viewerRequest(
  start: (resolve: (reply: CadReply) => void, reject: (error: unknown) => void) => void
) {
  return new Promise<CadReply>((resolve, reject) => start(resolve, error => {
    if (error instanceof ViewerCancelled) {
      resolve({ ok: false, error: { code: 'viewer_cancelled', message: error.message }, cancelled: true });
    } else {
      reject(error);
    }
  }));
}

class WorkspaceResultWorker {
  private child: ChildProcess | null = null;
  private packet?: FramePacket | StatePacket;
  private transferring = false;

  get sending() {
    return this.transferring;
  }
  private idleTimer: ReturnType<typeof setTimeout> | null = null;
  private activeJob: {
    resolve: (reply: CadReply) => void;
    reject: (err: Error) => void;
    timeout: ReturnType<typeof setTimeout>;
    deadline: number;
  } | null = null;

  constructor(
    private readonly workspace: string,
    private readonly onDisposed?: () => void,
    private readonly readOnly = false
  ) {}

  private ensureProcess(): ChildProcess {
    if (this.child && !this.child.killed && this.child.exitCode === null) {
      return this.child;
    }
    const env = {
      SystemRoot: process.env.SystemRoot,
      TEMP: process.env.TEMP,
      TMP: process.env.TMP,
      PARTICRAFT_RUNTIME_ROOT: runtimeRoot,
      ...(process.env.PARTICRAFT_CAD_BINARY_DOC !== undefined
        ? { PARTICRAFT_CAD_BINARY_DOC: process.env.PARTICRAFT_CAD_BINARY_DOC }
        : {}),
      // Snapshot projection uses elementwise arrays. Keep BLAS/OpenMP from
      // reserving a full machine-sized thread pool for every reader.
      ...SINGLE_THREAD_BLAS_ENV,
    };
    const child = spawn(
      pythonPath,
      [
        ...hostModule('cad-runtime', 'particraft_cad'),
        this.workspace,
        this.readOnly ? '--read-worker' : '--worker',
      ],
      {
        cwd: path.dirname(pythonPath),
        env,
        windowsHide: true,
        stdio: ['pipe', 'pipe', 'ignore'],
      }
    );
    child.stdout?.on('data', (chunk: Buffer) => {
      if (this.child === child) void this.onStdoutChunk(chunk);
    });
    const failed = (error: Error) => {
      if (this.child !== child) return;
      this.failActive(error);
      this.dispose();
    };
    child.stdin?.on('error', failed);
    child.stdout?.on('error', failed);
    child.once('error', failed);
    child.once('exit', () => failed(new Error('结果读取进程已退出。')));
    this.child = child;
    return child;
  }

  private scheduleIdle() {
    if (this.idleTimer) clearTimeout(this.idleTimer);
    this.idleTimer = setTimeout(() => this.dispose(), WORKER_IDLE_TIMEOUT_MS);
    this.idleTimer.unref?.();
  }

  requestBinaryPacket(
    payload: Record<string, unknown>,
    limit = MAX_BINARY_PACKET_BYTES,
    timeoutMessage = '读取二进制数据超时。'
  ): Promise<CadReply> {
    return new Promise((resolve, reject) => {
      const child = this.ensureProcess();
      if (this.idleTimer) {
        clearTimeout(this.idleTimer);
        this.idleTimer = null;
      }
      const timeout = setTimeout(() => {
        this.failActive(new CadReadLimitError(timeoutMessage));
        this.dispose(undefined, true);
      }, 30_000);
      this.activeJob = { resolve, reject, timeout, deadline: Date.now() + 30_000 };
      this.packet = this.readOnly && payload.binary_mesh !== true
        ? new StatePacket()
        : new FramePacket(limit);
      this.transferring = false;
      const line = JSON.stringify(payload);
      child.stdin?.write(line + '\n', 'utf8', (err) => {
        if (err && this.child === child) {
          this.failActive(err);
          this.dispose();
        }
      });
    });
  }

  requestFrame(request: FrameRequest): Promise<CadReply> {
    const limit = request.max_packet_bytes ?? MAX_BINARY_PACKET_BYTES;
    return this.requestBinaryPacket(
      {
        action: 'get_result_frame',
        source_path: request.source_path,
        binary: true,
        include_grid: request.include_grid ?? false,
        job_id: request.job_id,
        manifest_revision: request.manifest_revision,
        phase_fields: request.phase_fields,
        rigid_only_field: request.phase_fields?.solid,
        max_packet_bytes: limit,
      },
      limit,
      '读取结果帧超时。'
    );
  }

  private async onStdoutChunk(chunk: Buffer) {
    const job = this.activeJob;
    try {
      if (!this.packet || !job) throw new Error('意外的结果帧数据。');
      const result = this.packet.push(chunk);
      const reply = result instanceof Promise ? await result : result;
      if (job !== this.activeJob) return;
      if (Date.now() >= job.deadline) throw new CadReadLimitError('读取文档超时。');
      if (!reply) {
        if (!this.transferring && reader?.worker === this) {
          this.transferring = true;
          overlapPrefetch();
        }
        return;
      }
      this.activeJob = null;
      if (this.packet instanceof StatePacket) this.packet.dispose();
      this.packet = undefined;
      clearTimeout(job.timeout);
      this.scheduleIdle();
      job.resolve(reply);
    } catch (cause) {
      if (job !== this.activeJob) return;
      this.failActive(cause instanceof Error ? cause : new Error('解析结果帧失败。'));
      this.dispose(undefined, true);
    }
  }

  private failActive(err: Error) {
    if (!this.activeJob) return;
    const job = this.activeJob;
    this.activeJob = null;
    clearTimeout(job.timeout);
    job.reject(err);
  }

  dispose(reason?: ViewerCancelled, force = false) {
    if (this.idleTimer) {
      clearTimeout(this.idleTimer);
      this.idleTimer = null;
    }
    if (this.packet instanceof StatePacket) this.packet.dispose();
    this.packet = undefined;
    this.failActive(reason ?? new Error('结果读取器已关闭。'));
    const child = this.child;
    this.child = null;
    if (child && !child.killed) {
      try {
        if (force) stopCadTree(child);
        else {
          child.stdin?.end();
          child.kill();
        }
      } catch {
        // ignore shutdown errors
      }
    }
    this.onDisposed?.();
  }
}


class StatePacket extends CadJsonBuffer {
  push(chunk: Buffer) {
    this.append(chunk);
    return chunk.includes(10) ? this.parse() : undefined;
  }
}

type ReadSlot = {
  workspace: string;
  worker: WorkspaceResultWorker;
  key?: string;
  pending?: Promise<CadReply>;
  superseded?: boolean;
};
const reads = new Map<string, ReadSlot>();
const READ_WORKER_CRASH_BACKOFF_MS = 10_000;
let readWorkerConsecutiveCrashes = 0;
let readWorkerBackoffUntil = 0;

function readCad(
  prefix: string,
  workspace: string,
  request: Extract<CadRequest, { action: 'workspace_state' | 'get_document' | 'get_selection' }>,
) {
  if (!envFlagEnabled('PARTICRAFT_CAD_READ_WORKER', true) || Date.now() < readWorkerBackoffUntil) {
    return viewerRequest((resolve, reject) => {
      void runCad(workspace, request).then(resolve, reject);
    });
  }
  const id = prefix + request.action;
  for (const [owner, slot] of reads) {
    if (owner.startsWith(prefix) && slot.workspace !== workspace) {
      slot.superseded = true;
      slot.worker.dispose(new ViewerCancelled());
    }
  }
  const doc = request.action === 'get_document';
  const binaryDoc = doc && envFlagEnabled('PARTICRAFT_CAD_BINARY_DOC', true);
  const key = doc ? JSON.stringify([request.document_id, request.revision, binaryDoc]) : request.action;
  let slot = reads.get(id);
  if (slot?.pending) {
    if (slot.key === key) return slot.pending;
    slot.superseded = true;
    slot.worker.dispose(new ViewerCancelled());
    slot = undefined;
  }
  const trace = doc ? perfTrace(!slot) : undefined;
  if (!slot) {
    const worker = new WorkspaceResultWorker(
      workspace,
      () => {
        if (reads.get(id)?.worker === worker) reads.delete(id);
      },
      true,
    );
    slot = { worker, workspace };
    reads.set(id, slot);
  }
  const current = slot;
  current.key = key;
  current.superseded = false;
  const payload = doc
    ? {
        action: 'get_document',
        document_id: request.document_id,
        revision: request.revision,
        ...(binaryDoc ? { binary_mesh: true } : {}),
      }
    : { action: request.action };

  const validateDocumentReply = (reply: CadReply): CadReply => {
    if (current.superseded || reads.get(id) !== current) throw new ViewerCancelled();
    if (doc && reply.ok) {
      if (
        !('document' in reply.result) ||
        reply.result.document.id !== request.document_id ||
        (request.revision !== undefined && reply.result.document.revision !== request.revision)
      ) {
        throw new Error('CAD revision mismatch');
      }
      if (binaryDoc) {
        trace?.((reply.binaryMetadataBytes ?? 0) + (reply.binary?.byteLength ?? 0) + 12);
      }
    }
    return reply;
  };

  current.pending = viewerRequest((resolve, reject) => {
    void current.worker
      .requestBinaryPacket(payload)
      .then((reply) => {
        readWorkerConsecutiveCrashes = 0;
        readWorkerBackoffUntil = 0;
        resolve(validateDocumentReply(reply));
      })
      .catch(async (error: unknown) => {
        if (error instanceof ViewerCancelled || current.superseded) {
          reject(new ViewerCancelled());
          return;
        }
        if (error instanceof CadReadLimitError || (error instanceof Error && error.message === 'CAD revision mismatch')) {
          reject(error);
          return;
        }
        readWorkerConsecutiveCrashes += 1;
        if (readWorkerConsecutiveCrashes >= 2) {
          readWorkerBackoffUntil = Date.now() + READ_WORKER_CRASH_BACKOFF_MS;
        }
        try {
          const fallback = await runCad(workspace, request);
          if (current.superseded) {
            reject(new ViewerCancelled());
            return;
          }
          if (doc && fallback.ok) {
            if (
              !('document' in fallback.result) ||
              fallback.result.document.id !== request.document_id ||
              (request.revision !== undefined && fallback.result.document.revision !== request.revision)
            ) {
              reject(new Error('CAD revision mismatch'));
              return;
            }
          }
          resolve(fallback);
        } catch (fallbackError) {
          reject(fallbackError);
        }
      });
  }).finally(() => {
    if (current.pending) current.pending = undefined;
  });
  return current.pending;
}

// Only the active viewer can overlap two explicitly budgeted prefetches.
// Foreground reads, downloads and unbounded legacy requests stay serialized.
type FrameTask = {
  owner: string;
  workspace: string;
  request: FrameRequest;
  probe?: Promise<CadReply | 'serial' | 'filled'>;
  resolve: (reply: CadReply) => void;
  reject: (error: unknown) => void;
};
const pending: FrameTask[] = [];
const materializations = new Map<string, { owner: string; workspace: string; controller: AbortController }>();
interface ReaderSession {
  cancellation?: ViewerCancelled;
  owner: string;
  workspace: string;
  worker: WorkspaceResultWorker;
  helper?: WorkspaceResultWorker;
  active?: FrameRequest;
  speculative?: FrameTask;
  missing?: boolean;
  retrying?: FrameRequest;
  probing?: FrameTask;
  fetcher?: FrameFetcher;
}
let reader: ReaderSession | undefined;
let reading = false;

type BinaryLayerTask = {
  owner: string;
  workspace: string;
  request: DiscretizationLayerRequest | ResultOctreeGridRequest;
  resolve: (reply: CadReply) => void;
  reject: (error: unknown) => void;
};
const pendingBinaryLayers: BinaryLayerTask[] = [];
let layerReader: { owner: string; workspace: string; worker: WorkspaceResultWorker } | undefined;
let readingBinaryLayer = false;

function releaseFrames(
  matches: (task: Pick<FrameTask, 'owner' | 'workspace'>) => boolean,
  reason?: ViewerCancelled
) {
  for (let i = pending.length - 1; i >= 0; i--) {
    if (matches(pending[i])) pending.splice(i, 1)[0].reject(reason ?? new Error('结果帧请求已取消。'));
  }
  for (let i = pendingBinaryLayers.length - 1; i >= 0; i--) {
    if (matches(pendingBinaryLayers[i])) {
      pendingBinaryLayers.splice(i, 1)[0].reject(reason ?? new Error('图层数据请求已取消。'));
    }
  }
  for (const task of materializations.values()) {
    if (matches(task)) task.controller.abort(reason);
  }
  if (reader && matches(reader)) {
    reader.cancellation = reason;
    reader.worker.dispose(reason);
  }
  if (layerReader && matches(layerReader)) layerReader.worker.dispose(reason);
}

export function disposeWorkspaceResources(rootOrWorkspace: string) {
  readWorkerConsecutiveCrashes = 0;
  readWorkerBackoffUntil = 0;
  const target = path.resolve(rootOrWorkspace).toLowerCase();
  for (const slot of reads.values()) {
    const norm = path.resolve(slot.workspace).toLowerCase();
    if (norm === target || norm.startsWith(target + path.sep)) {
      slot.superseded = true;
      slot.worker.dispose(new ViewerCancelled());
    }
  }
  releaseFrames(({ workspace }) => {
    const norm = path.resolve(workspace).toLowerCase();
    return norm === target || norm.startsWith(target + path.sep);
  });
}

// A revision can change while MPB1 is already in the pipe or being cloned
// by Electron. Re-read just the small public descriptor and its index.
async function matchesFrameIndex(workspace: string, frame: FrameIdentity, adjacentTo?: string) {
  if (!frame || typeof frame !== 'object' || !validFrameIdentity(frame) || !frame.job_id ||
      typeof frame.source_path !== 'string' || frame.source_path.length > 32768 ||
      !/^results\/imported-[\w-]+\/frames\/[\w-]+\.json$/.test(frame.source_path)) return false;
  if (!frame.manifest_revision ||
      frame.source_path.split('/')[1] !== seriesBinding(frame.job_id, frame.manifest_revision).folder) return false;
  const file = path.join(workspace, frame.source_path);
  const index = path.join(path.dirname(path.dirname(file)), 'series.json');
  try {
    const [descriptor, series] = await Promise.all([readResultJson(file), readResultJson(index)]);
    if (![descriptor, series].every(value => value.snapshot_index_version === SNAPSHOT_INDEX_VERSION &&
      value.job_id === frame.job_id &&
      value.manifest_revision === frame.manifest_revision) || !Array.isArray(series.frames)) return false;
    if (adjacentTo) {
      const source = series.frames.findIndex((row: CadResultFile) => row?.path === adjacentTo);
      const target = series.frames.findIndex((row: CadResultFile) => row?.path === frame.source_path);
      if (source < 0 || target < 0 || Math.abs(source - target) !== 1) return false;
    }
    const matches = series.frames.filter((row: CadResultFile) => row?.path === frame.source_path);
    return matches.length === 1 && ['step', 'time', 'job_id', 'manifest_revision'].every(key =>
      !(key in matches[0]) || matches[0][key] === descriptor[key]);
  } catch {
    return false;
  }
}

const identityMismatch: CadReply = {
  ok: false, error: { code: 'frame_identity_mismatch', message: '结果帧作业、版本或路径不匹配。' },
};

async function checkedFrame(session: ReaderSession, request: FrameRequest, reply: CadReply) {
  if (reply.ok) {
    if (!('result_frame' in reply.result)) throw new Error('结果帧回执无效。');
    const frame = reply.result.result_frame;
    assertFrameMatches(request, frame);
    if (frame.job_id && !await matchesFrameIndex(session.workspace, frame)) return identityMismatch;
  }
  if (reader !== session) throw session.cancellation ?? new Error('结果读取器已关闭。');
  return request.viewer ? reply : hydrateBinaryViews(reply);
}

function cancelProbe(session: ReaderSession, reason?: ViewerCancelled) {
  const task = session.probing;
  if (!task) return;
  session.probing = undefined;
  const index = pending.indexOf(task);
  if (index >= 0) pending.splice(index, 1);
  session.helper?.dispose();
  session.fetcher?.close();
  task.reject(reason ?? new Error('结果帧预取已取消。'));
}

async function fillMiss(session: ReaderSession, request: FrameRequest, task?: FrameTask) {
  const { owner, workspace } = session;
  const current = () => reader === session && (!task || session.probing === task);
  if (!request.job_id || !request.manifest_revision || !current() ||
      !await matchesFrameIndex(workspace, request) || !current()) return identityMismatch;
  // A background miss must never abort an unrelated operation on this owner.
  if (task && materializations.has(owner)) return identityMismatch;
  const result = await materializeFrame(owner, workspace, request.job_id, request);
  if (session.cancellation) throw session.cancellation;
  if (!current() || result?.materialized !== true || result.job_id !== request.job_id ||
      result.manifest_revision !== request.manifest_revision ||
      result.frame_path !== request.source_path) throw new Error('结果帧未就绪或版本已变更。');
  return 'filled' as const;
}

function overlapPrefetch() {
  const session = reader;
  const active = session?.retrying ?? session?.active;
  const next = pending[0];
  if (!session || (!session.retrying && (!session.worker.sending || session.missing)) ||
      session.probing || session.speculative || !active?.prefetch || next?.probe ||
      !active.viewer || !active.job_id || !active.max_packet_bytes || !next?.request.prefetch ||
      !next.request.max_packet_bytes || next.workspace !== session.workspace || next.owner !== session.owner ||
      next.request.job_id !== active.job_id || next.request.manifest_revision !== active.manifest_revision ||
      active.max_packet_bytes + next.request.max_packet_bytes > 128 * 1024 * 1024) return;
  if (!session.helper) {
    const helper = new WorkspaceResultWorker(session.workspace, () => {
      if (session.helper === helper) session.helper = undefined;
    });
    session.helper = helper;
  }
  if (session.retrying) {
    // Leave the descriptor at the queue head. Only the single serial consumer
    // may retry it; this helper can overlap one confirmed miss with a reread.
    session.probing = next;
    const helper = session.helper;
    next.probe = (async () => {
      if (!await matchesFrameIndex(session.workspace, next.request, active.source_path)) {
        // Non-adjacent targets remain ordinary serial reads.
        return 'serial' as const;
      }
      if (session.probing !== next || session !== reader) return identityMismatch;
      const reply = await helper.requestFrame(next.request);
      if (reply.ok || reply.error.code !== 'frame_not_materialized') return reply;
      return fillMiss(session, next.request, next);
    })();
    void next.probe.catch(() => undefined);
    return;
  }
  pending.shift();
  session.speculative = next;
  // The helper is a credential-free CAD reader. Route an explicit miss back
  // through the serial queue, behind any interactive targets.
  void session.helper.requestFrame(next.request).then(async reply => {
    if (reader !== session || session.speculative !== next) throw session.cancellation ?? new Error('结果读取器已关闭。');
    if (!reply.ok && reply.error.code === 'frame_not_materialized') {
      session.missing = true;
      pending.push(next);
      void drainFrames();
      return;
    }
    next.resolve(await checkedFrame(session, next.request, reply));
  }).catch(next.reject).finally(() => {
    if (session.speculative === next) session.speculative = undefined;
    if (reader === session) overlapPrefetch();
  });
}

async function drainFrames() {
  if (reading) return;
  reading = true;
  while (pending.length) {
    const task = pending.shift()!;
    const { owner, workspace, request, resolve, reject } = task;
    try {
      if (!reader || reader.owner !== owner || reader.workspace !== workspace) {
        reader?.worker.dispose();
        const worker = new WorkspaceResultWorker(workspace, () => {
          if (reader?.worker === worker) {
            cancelProbe(reader, reader.cancellation);
            reader.helper?.dispose(reader.cancellation);
            reader.fetcher?.close();
            reader = undefined;
          }
        });
        reader = { owner, workspace, worker };
      }
      const session = reader;
      const worker = session.worker;
      let reply: CadReply | 'serial' | 'filled' = 'serial';
      if (task.probe) {
        try {
          reply = await task.probe;
          if (reply === 'filled' && !await matchesFrameIndex(workspace, request)) reply = identityMismatch;
          if (reader !== session || session.probing !== task) throw session.cancellation ?? new Error('结果帧预取已取消。');
        } finally {
          if (session.probing === task) session.probing = undefined;
        }
      }
      if (reply === 'serial') {
        session.active = request;
        try {
          reply = await worker.requestFrame(request);
        } finally {
          session.active = undefined;
        }
      }
      if (reply !== 'filled' && reply.ok) session.missing = false;
      if (reply !== 'filled' && !reply.ok && reply.error.code === 'frame_not_materialized' &&
          request.job_id && request.manifest_revision) {
        session.missing = true;
        reply = await fillMiss(session, request);
        if (reply === 'filled' && !await matchesFrameIndex(workspace, request)) reply = identityMismatch;
      }
      if (reply === 'filled') {
        if (reader !== session) throw session.cancellation ?? new Error('结果读取器已关闭。');
        session.retrying = request;
        try {
          const retry = worker.requestFrame(request);
          overlapPrefetch();
          reply = await retry;
        } finally {
          session.retrying = undefined;
        }
      }
      if (reader?.worker !== worker) throw session.cancellation ?? new Error('结果读取器已关闭。');
      resolve(await checkedFrame(session, request, reply));
    } catch (error) {
      // A small descriptor may expand to hundreds of MiB. JSON fallback would
      // materialize millions of Python objects before execFile could limit it.
      reject(error);
    }
  }
  reading = false;
}

function getResultFrameFast(owner: string, workspace: string, request: FrameRequest) {
  const limit = request.max_packet_bytes ?? MAX_BINARY_PACKET_BYTES;
  if (!Number.isSafeInteger(limit) || limit < 12 || limit > MAX_BINARY_PACKET_BYTES ||
      typeof request.source_path !== 'string' || request.source_path.length > 32768 ||
      (request.viewer != null && (typeof request.viewer !== 'string' || request.viewer.length > 128)) ||
      !validFrameIdentity(request) ||
      (request.phase_fields && JSON.stringify(request.phase_fields).length > 4096)) {
    throw new Error('结果帧请求无效。');
  }
  return viewerRequest((resolve, reject) => {
    const task = { owner, workspace, request, resolve, reject };
    if (request.prefetch) {
      pending.push(task);
      overlapPrefetch();
    } else {
      if (reader?.probing) cancelProbe(reader, request.viewer && reader.owner === owner ? new ViewerCancelled() : undefined);
      const firstPrefetch = pending.findIndex(item => item.request.prefetch);
      pending.splice(firstPrefetch < 0 ? pending.length : firstPrefetch, 0, task);
    }
    void drainFrames();
  });
}

function available() {
  const site = path.join(path.dirname(pythonPath), 'Lib', 'site-packages');
  return [pythonPath, path.join(site, 'particraft_cad', '__main__.py'), path.join(site, 'OCP')]
    .every(existsSync);
}

function boundWorkspace(directory: unknown, sessionId: unknown) {
  if (typeof directory !== 'string' || !path.isAbsolute(directory) ||
      typeof sessionId !== 'string' || !sessionId) {
    throw new Error('精确建模请求无效。');
  }
  if (!available()) throw new Error('精确建模运行时未安装。');
  const workspace = projectRepository().resolve(directory);
  if (workspace?.sessionId !== sessionId) throw new Error('精确建模请求未绑定当前对话。');
  return workspace.path;
}

async function drainBinaryLayers() {
  if (readingBinaryLayer) return;
  readingBinaryLayer = true;
  while (pendingBinaryLayers.length) {
    const task = pendingBinaryLayers.shift()!;
    const { owner, workspace, request, resolve, reject } = task;
    try {
      if (!layerReader || layerReader.workspace !== workspace) {
        layerReader?.worker.dispose();
        const worker = new WorkspaceResultWorker(workspace, () => {
          if (layerReader?.worker === worker) layerReader = undefined;
        });
        layerReader = { owner, workspace, worker };
      } else {
        layerReader.owner = owner;
      }
      const worker = layerReader.worker;
      const limit = request.max_packet_bytes ?? MAX_BINARY_PACKET_BYTES;
      const payload =
        request.action === 'get_discretization_layer'
          ? {
              action: 'get_discretization_layer',
              document_id: request.document_id,
              expected_revision: request.expected_revision,
              manifest_path: request.manifest_path,
              ...(request.validation_id ? { validation_id: request.validation_id } : {}),
              layer: request.layer,
              phase: request.phase,
              binary: true,
              max_packet_bytes: limit,
            }
          : {
              action: 'get_result_octree_grid',
              source_path: request.source_path,
              frame_index: request.frame_index,
              step: request.step,
              job_id: request.job_id,
              manifest_revision: request.manifest_revision,
              binary: true,
              max_packet_bytes: limit,
            };
      const reply = await worker.requestBinaryPacket(
        payload,
        limit,
        request.action === 'get_discretization_layer'
          ? '读取前处理二进制图层超时。'
          : '读取八叉树网格超时。'
      );
      resolve(request.viewer ? reply : hydrateBinaryViews(reply));
    } catch (error) {
      reject(error);
    }
  }
  readingBinaryLayer = false;
}

function getBinaryLayerFast(
  owner: string,
  workspace: string,
  request: DiscretizationLayerRequest | ResultOctreeGridRequest
) {
  const limit = request.max_packet_bytes ?? MAX_BINARY_PACKET_BYTES;
  if (
    !Number.isSafeInteger(limit) ||
    limit < 12 ||
    limit > MAX_BINARY_PACKET_BYTES ||
    (request.viewer != null && (typeof request.viewer !== 'string' || request.viewer.length > 128))
  ) {
    throw new Error('二进制图层请求无效。');
  }
  if (request.action === 'get_discretization_layer') {
    if (
      typeof request.document_id !== 'string' ||
      !request.document_id ||
      !['grid', 'particles', 'rigids'].includes(request.layer)
    ) {
      throw new Error('前处理二进制图层请求无效。');
    }
  } else {
    if (
      typeof request.source_path !== 'string' ||
      !request.source_path ||
      request.source_path.length > 32768 ||
      !validFrameIdentity(request)
    ) {
      throw new Error('八叉树网格请求无效。');
    }
  }
  return viewerRequest((resolve, reject) => {
    pendingBinaryLayers.push({ owner, workspace, request, resolve, reject });
    void drainBinaryLayers();
  });
}

function runCad(directory: string, request: CadRequest): Promise<CadReply> {
  return runCadProcess(
    pythonPath,
    [...hostModule('cad-runtime', 'particraft_cad'), directory],
    {
      cwd: path.dirname(pythonPath),
      windowsHide: true,
      env: {
        SystemRoot: process.env.SystemRoot,
        TEMP: process.env.TEMP,
        TMP: process.env.TMP,
        PARTICRAFT_RUNTIME_ROOT: runtimeRoot,
        ...(process.env.PARTICRAFT_CAD_BINARY_DOC !== undefined
          ? { PARTICRAFT_CAD_BINARY_DOC: process.env.PARTICRAFT_CAD_BINARY_DOC }
          : {}),
        ...SINGLE_THREAD_BLAS_ENV,
      },
    },
    JSON.stringify(request),
    30_000
  );
}

async function readResultJson(name: string) {
  const info = await lstat(name);
  if (!info.isFile() || info.size > 8 * 1024 * 1024 || path.relative(name, await realpath(name)))
    throw new Error('结果索引无效。');
  return JSON.parse(await readFile(name, 'utf8'));
}

type SavedSeries = Omit<ImportedResultSeriesPayload, 'frames'> & {
  snapshot_index_version?: number;
  frame_count?: number;
  source_run_dir?: string;
  frames: (CadResultFile & Pick<FrameIdentity, 'job_id' | 'manifest_revision'>)[];
};

async function validSeriesBinding(workspace: string, folder: string, series: SavedSeries) {
  if (!validFrameIdentity(series)) return false;
  if (!series.job_id || !series.manifest_revision) return !('snapshot_index_version' in series);
  const binding = seriesBinding(series.job_id, series.manifest_revision);
  const source = series.source_run_dir;
  if (series.kind !== 'unified-dual-phase' || series.snapshot_index_version !== SNAPSHOT_INDEX_VERSION ||
      folder !== binding.folder || series.frame_count !== series.frames.length ||
      typeof source !== 'string' || !path.isAbsolute(source) || path.basename(source) !== binding.cache) return false;
  const relative = path.relative(workspace, source);
  return !!relative && !relative.startsWith('..') && !path.isAbsolute(relative) &&
    !path.relative(source, await realpath(source)) && (await lstat(source)).isDirectory();
}

async function savedResults(workspace: string, signal: AbortSignal, jobId: string | null, revision?: string) {
  const target = jobId && revision ? seriesBinding(jobId, revision).folder : null;
  const root = path.join(workspace, 'results');
  if (!existsSync(root)) return null;
  if (path.relative(root, await realpath(root))) throw new Error('结果目录必须位于当前对话的工作区。');
  let latest: { payload: ImportedResultSeriesPayload; time: number } | null = null;
  for (const entry of await readdir(root, { withFileTypes: true })) {
    signal.throwIfAborted();
    if (target && entry.name !== target) continue;
    if (!entry.isDirectory() || !/^imported-[0-9a-f-]{36}$/.test(entry.name)) continue;
    const folder = path.join(root, entry.name);
    const index = path.join(folder, 'series.json');
    try {
      const details = await lstat(index);
      if (
        !details.isFile() ||
        details.size > 8 * 1024 * 1024 ||
        (latest && latest.time >= details.mtimeMs) ||
        path.relative(index, await realpath(index))
      )
        continue;
      const series = JSON.parse(await readFile(index, 'utf8')) as SavedSeries;
      if ((jobId && series.job_id !== jobId) || (revision && series.manifest_revision !== revision)) continue;
      if (!Array.isArray(series.frames) || !series.frames.length ||
          !await validSeriesBinding(workspace, entry.name, series)) continue;
      const isDualPhase = series.kind === 'unified-dual-phase';
      if (!isDualPhase && series.kind !== undefined && series.kind !== 'vtu') continue;
      let selectedSample: ImportedResultSeriesPayload['selectedSample'];
      const frames: CadResultFile[] = [];
      let lastTime = -Infinity;
      for (const [position, frame] of series.frames.entries()) {
        signal.throwIfAborted();
        const relFile = isDualPhase
          ? path.posix.join('frames', `${position.toString().padStart(6, '0')}.json`)
          : `${position.toString().padStart(6, '0')}.vtu`;
        const location = path.join(folder, ...relFile.split('/'));
        if (
          typeof frame?.name !== 'string' ||
          !frame.name ||
          frame.path !== `results/${entry.name}/${relFile}`
        )
          break;
        if (isDualPhase) {
          const descriptor = await readResultJson(location);
          if (!validFrameIdentity(descriptor) || descriptor.job_id !== series.job_id ||
              descriptor.manifest_revision !== series.manifest_revision) break;
          if (series.job_id) {
            if (frame.path === series.selected_frame_path && descriptor.sample_ids && descriptor.phases)
              selectedSample = sampleIndex(descriptor);
            if (descriptor.snapshot_index_version !== SNAPSHOT_INDEX_VERSION ||
                descriptor.schema !== 'particraft.unified-dual-phase-frame/1' ||
                !descriptor.phases || typeof descriptor.phases !== 'object' || Array.isArray(descriptor.phases) ||
                !Object.keys(descriptor.phases).length ||
                !descriptor.snapshot_stamps || typeof descriptor.snapshot_stamps !== 'object' ||
                Array.isArray(descriptor.snapshot_stamps) ||
                !validFrameIdentity(frame) || (frame.job_id !== undefined &&
                  (frame.job_id !== series.job_id || frame.manifest_revision !== series.manifest_revision)) ||
                frame.step === undefined || !Number.isSafeInteger(frame.step) ||
                frame.step <= (frames[position - 1]?.step ?? -1) || descriptor.step !== frame.step ||
                descriptor.time !== frame.time || (frame.time !== undefined &&
                  (!Number.isFinite(frame.time) || frame.time < lastTime))) break;
            lastTime = frame.time ?? lastTime;
          } else if ('snapshot_stamps' in descriptor || 'snapshot_index_version' in descriptor) break;
        } else if (!(await lstat(location)).isFile() || path.relative(location, await realpath(location))) break;
        frames.push({
          name: frame.name,
          path: frame.path,
          ...(typeof frame.step === 'number' ? { step: frame.step } : {}),
          ...(typeof frame.time === 'number' ? { time: frame.time } : {}),
          ...(typeof frame.time_unit === 'string' ? { time_unit: frame.time_unit } : {}),
        });
      }
      if (series.job_id && series.selected_frame_path !== undefined &&
          !frames.some(frame => frame.path === series.selected_frame_path)) continue;
      if (frames.length === series.frames.length) {
        latest = {
          payload: {
            ...(series.kind ? { kind: series.kind } : {}),
            ...(selectedSample ? { selectedSample } : {}),
            ...(frames.some(frame => frame.path === series.selected_frame_path)
              ? { selected_frame_path: series.selected_frame_path } : {}),
            ...(series.materialization === 'on_demand' || series.materialization === 'complete'
              ? { materialization: series.materialization } : {}),
            ...(typeof series.manifest_complete === 'boolean'
              ? { manifest_complete: series.manifest_complete } : {}),
            ...(typeof series.ready_frame_count === 'number'
              ? { ready_frame_count: series.ready_frame_count } : {}),
            ...(typeof series.title === 'string' ? { title: series.title } : {}),
            ...(typeof series.job_id === 'string' ? { job_id: series.job_id } : {}),
            ...(typeof series.manifest_revision === 'string'
              ? { manifest_revision: series.manifest_revision }
              : {}),
            frames,
          },
          time: details.mtimeMs,
        };
      }
    } catch {
      signal.throwIfAborted();
      // An incomplete series does not replace the latest intact snapshot.
    }
  }
  return latest ? latest.payload : null;
}

type Materialized = { job_id: string; materialized?: boolean; manifest_revision?: string; frame_path?: string };
type SeriesReceipt = { job_id: string; manifest_revision: string; series_dir: string; materialized: boolean };
function materializerEnvironment(): NodeJS.ProcessEnv {
  return {
    SystemRoot: process.env.SystemRoot,
    WINDIR: process.env.WINDIR,
    TEMP: process.env.TEMP,
    TMP: process.env.TMP,
    USERPROFILE: process.env.USERPROFILE,
    LOCALAPPDATA: process.env.LOCALAPPDATA,
    APPDATA: process.env.APPDATA,
    PARTICRAFT_RUNTIME_ROOT: runtimeRoot,
    SOLVER_API_URL: process.env.SOLVER_API_URL,
    SOLVER_API_KEY: process.env.SOLVER_API_KEY,
    TIANIX_SOLVER_URL: process.env.TIANIX_SOLVER_URL,
    TIANIX_SOLVER_KEY: process.env.TIANIX_SOLVER_KEY,
    TIANIX_DATA_DIR: process.env.TIANIX_DATA_DIR,
    NO_PROXY: '127.0.0.1,localhost,::1',
    no_proxy: '127.0.0.1,localhost,::1',
    PYTHONUTF8: '1',
    ...SINGLE_THREAD_BLAS_ENV,
  };
}

// Keep imports warm only across adjacent misses. The solver client, manifest,
// target path and artifact checks are resolved afresh on each call. No API
// credentials are passed to either CAD process.
const fetchScript = `import json, sys
from contextlib import nullcontext
from tianix_solver_sdk import integration
from pathlib import Path
from tianix_solver_mcp import precision_cad
with getattr(integration, "result_read_session", nullcontext)():
    for line in sys.stdin:
        target = json.loads(line)
        res = precision_cad.ensure_workspace_job_results(Path(sys.argv[1]), target_job_id=sys.argv[2],
            target_manifest_revision=sys.argv[3], target_frame_path=target)
        print(json.dumps({k:(res or {}).get(k) for k in ("job_id","manifest_revision","frame_path","materialized")}), flush=True)
`;

class FrameFetcher {
  private readonly child: ChildProcess;
  private timer?: ReturnType<typeof setTimeout>;
  private closed = false;
  private complete?: (value?: Materialized) => void;
  private line = '';

  constructor(workspace: string, private job: string, private revision: string, private env: NodeJS.ProcessEnv) {
    const child = this.child = spawn(pythonPath,
      ['-I', '-B', '-X', 'utf8', '-c', fetchScript, workspace, job, revision],
      { cwd: path.dirname(pythonPath), env, windowsHide: true, stdio: ['pipe', 'pipe', 'ignore'] });
    const close = () => this.close();
    child.once('error', close);
    child.once('exit', close);
    child.stdin?.on('error', close);
    child.stdout?.on('error', close);
    child.stdout?.on('data', (chunk: Buffer) => {
      // json.dumps emits ASCII, even for non-ASCII paths.
      this.line += chunk.toString('utf8');
      if (!this.complete || this.line.length > 2 * 1024 * 1024) return close();
      if (!this.line.includes('\n')) return;
      try {
        const reply = JSON.parse(this.line);
        this.line = '';
        this.complete(reply);
      } catch {
        close();
      }
    });
  }

  matches(job: string, revision: string, env: NodeJS.ProcessEnv) {
    return !this.closed && this.job === job && this.revision === revision &&
      Object.keys(env).every(key => env[key] === this.env[key]);
  }

  fetch(path: string, signal: AbortSignal) {
    return new Promise<Materialized>((resolve, reject) => {
      if (this.closed || this.complete || signal.aborted) return reject(new Error('结果帧下载已中止。'));
      const abort = () => this.close();
      signal.addEventListener('abort', abort, { once: true });
      clearTimeout(this.timer);
      this.timer = setTimeout(abort, 25_000);
      this.complete = value => {
        signal.removeEventListener('abort', abort);
        this.complete = undefined;
        clearTimeout(this.timer);
        if (!value) {
          this.close();
          reject(signal.reason instanceof ViewerCancelled ? signal.reason : new Error('结果帧下载失败或已中止。'));
          return;
        }
        // EOF lets the optional SDK context close its connection normally.
        this.timer = setTimeout(() => this.close(true), 1500);
        resolve(value);
      };
      this.child.stdin?.write(JSON.stringify(path) + '\n', 'utf8', error => { if (error) abort(); });
    });
  }

  close(idle = false) {
    if (this.closed) return;
    this.closed = true;
    clearTimeout(this.timer);
    this.complete?.();
    this.env = {};
    if (idle && this.child.stdin) {
      const fallback = setTimeout(() => this.child.kill(), 500);
      this.child.once('exit', () => clearTimeout(fallback));
      this.child.stdin.end();
    } else {
      this.child.kill();
    }
  }
}

async function materializeFrame(owner: string, workspace: string, job: string, frame: FrameRequest) {
  const controller = new AbortController();
  materializations.get(owner)?.controller.abort();
  materializations.set(owner, { owner, workspace, controller });
  try {
    const session = reader;
    if (frame.manifest_revision && session?.owner === owner && session.workspace === workspace) {
      const env = { ...materializerEnvironment(), OPENBLAS_NUM_THREADS: '1' };
      let fetcher = session.fetcher;
      if (!fetcher?.matches(job, frame.manifest_revision, env)) {
        fetcher?.close();
        fetcher = new FrameFetcher(workspace, job, frame.manifest_revision, env);
        session.fetcher = fetcher;
      }
      const result = await fetcher.fetch(frame.source_path, controller.signal);
      controller.signal.throwIfAborted();
      return result;
    }
    throw new Error('结果读取器已关闭。');
  } finally {
    if (materializations.get(owner)?.controller === controller) materializations.delete(owner);
  }
}

// A host cache hit checks the header only. If the desktop found a damaged
// timeline or descriptor, rebuild from that exact manifest without pulling
// every snapshot (all_frames) or modifying the previous index ourselves.
const repairSeriesScript = `from tianix_solver_mcp import integration_tools
client, state, resolved, _ = integration_tools._result_context(root, dict(job_id=job, manifest_revision=revision))
if resolved != job:
    raise ValueError("Unexpected job")
manifest = client.results(job, revision=revision)
if manifest.get("job_id", job) != job or manifest.get("revision") != revision:
    raise ValueError("Unexpected result manifest")
res = precision_cad.materialize_unified_dual_phase_series(root, client, job, manifest,
    title=((state.get("jobs") or {}).get(job) or {}).get("title"))
if res:
    res["materialized"] = True`;

async function ensureWorkspaceResultsMaterialized(
  workspace: string,
  targetJobId: string | null,
  revision: string | undefined,
  signal: AbortSignal,
  repair = false
): Promise<SeriesReceipt | null | undefined> {
  const hasSolverState =
    existsSync(path.join(workspace, '.solver-integration', 'state.json')) ||
    existsSync(path.join(workspace, '.mpm-studio', 'state.json'));
  if (!hasSolverState && !targetJobId) return undefined;
  const action = repair ? repairSeriesScript :
    'res = precision_cad.ensure_workspace_job_results(root, target_job_id=job, target_manifest_revision=revision)';
  const script = `import json, sys
from pathlib import Path
from tianix_solver_mcp import precision_cad
root, job, revision = Path(sys.argv[1]), sys.argv[2] or None, sys.argv[3] or None
${action}
print(json.dumps({k:(res or {}).get(k) for k in ("job_id","manifest_revision","series_dir","materialized")}))`;
  return new Promise((resolve) => {
    const env = materializerEnvironment();
    execFile(
      pythonPath,
      ['-I', '-B', '-X', 'utf8', '-c', script, workspace, targetJobId ?? '', revision ?? ''],
      {
        cwd: path.dirname(pythonPath),
        env,
        windowsHide: true,
        signal,
        timeout: 25_000,
        maxBuffer: 2 * 1024 * 1024,
      },
      (err, stdout) => {
        if (err) {
          resolve(undefined);
          return;
        }
        try {
          const result = JSON.parse(stdout.trim()) as SeriesReceipt;
          if (!result?.job_id || !result.manifest_revision || !validFrameIdentity(result) ||
              (targetJobId && result.job_id !== targetJobId) ||
              (revision && result.manifest_revision !== revision) ||
              typeof result.materialized !== 'boolean' ||
              result.series_dir !== `results/${seriesBinding(result.job_id, result.manifest_revision).folder}`) {
            resolve(null);
            return;
          }
          resolve(result);
        } catch {
          resolve(null);
        }
      }
    );
  });
}

function resolveContainedChild(parent: string, relative: string): string {
  if (!relative || relative.includes('\\') || path.isAbsolute(relative)) {
    throw new Error('结果快照路径无效。');
  }
  const normalized = path.posix.normalize(relative);
  if (normalized.startsWith('..') || path.posix.isAbsolute(normalized)) {
    throw new Error('结果快照路径越界。');
  }
  const resolved = path.resolve(parent, ...normalized.split('/'));
  const rel = path.relative(parent, resolved);
  if (!rel || rel.startsWith('..') || path.isAbsolute(rel)) {
    throw new Error('结果快照必须位于所选结果目录内。');
  }
  return resolved;
}

async function importUnifiedDualPhase(
  resultJsonPath: string,
  workspace: string,
  temporary: string,
  destination: string
): Promise<ImportedResultSeriesPayload> {
  const runDir = await realpath(path.dirname(resultJsonPath));
  const raw = await readFile(resultJsonPath, 'utf8');
  const manifest = JSON.parse(raw.replace(/^\uFEFF/, '')) as {
    schema_version?: unknown;
    solver?: unknown;
    name?: string;
    files?: Record<string, unknown>;
  };
  if (manifest?.solver !== 'coupled' || manifest?.schema_version !== 1) {
    throw new Error('请选择受支持的统一 MPM 双相 result.json 结果文件。');
  }
  const allFiles = Object.values(manifest.files ?? {}).flatMap((list) =>
    Array.isArray(list) ? list.filter((item): item is string => typeof item === 'string') : []
  );

  type StepEntry = {
    stepKey: string;
    stepNum: number;
    solid?: string;
    rigid?: string;
    water?: string;
  };
  const stepMap = new Map<string, StepEntry>();
  for (const rel of allFiles) {
    const posixRel = rel.replace(/\\/g, '/');
    const base = path.posix.basename(posixRel);
    if (
      base !== 'solid_state.npz' &&
      base !== 'rigid_state.npz' &&
      base !== 'rigid_state.vtu' &&
      base !== 'water_state.npz'
    ) {
      continue;
    }
    const match =
      /^output\/snapshots\/(step-(\d+))\/(solid_state\.npz|rigid_state\.(?:npz|vtu)|water_state\.npz)$/.exec(
        posixRel
      );
    if (!match) continue;
    const [, stepKey, digits] = match;
    const entry = stepMap.get(stepKey) ?? { stepKey, stepNum: Number.parseInt(digits, 10) };
    if (base === 'solid_state.npz') entry.solid = posixRel;
    else if (base === 'rigid_state.npz') entry.rigid = posixRel;
    else if (base === 'rigid_state.vtu' && !entry.rigid) entry.rigid = posixRel;
    else if (base === 'water_state.npz') entry.water = posixRel;
    stepMap.set(stepKey, entry);
  }

  // Discover step-* snapshot folders when pure-rigid runs omit rigid_state.* from result.json files
  if (!stepMap.size) {
    try {
      const snapsDir = resolveContainedChild(runDir, 'output/snapshots');
      if (existsSync(snapsDir) && (await lstat(snapsDir)).isDirectory()) {
        for (const dirent of await readdir(snapsDir, { withFileTypes: true })) {
          if (!dirent.isDirectory()) continue;
          const m = /^step-(\d+)$/.exec(dirent.name);
          if (!m) continue;
          stepMap.set(dirent.name, { stepKey: dirent.name, stepNum: Number.parseInt(m[1], 10) });
        }
      }
    } catch {
      // Ignore missing output/snapshots directory
    }
  }

  // Coupled runs often write rigid_state.vtu (or rigid_state.npz) alongside solid/water snapshots
  // in output/snapshots/step-XXXX/ without enumerating them in result.json's files list.
  for (const entry of stepMap.values()) {
    for (const [phaseField, candidates] of [
      ['solid', ['solid_state.npz']] as const,
      ['rigid', ['rigid_state.npz', 'rigid_state.vtu']] as const,
      ['water', ['water_state.npz']] as const,
    ]) {
      if (entry[phaseField]) continue;
      for (const candidateName of candidates) {
        const candidateRel = `output/snapshots/${entry.stepKey}/${candidateName}`;
        try {
          const candidateAbs = resolveContainedChild(runDir, candidateRel);
          if (existsSync(candidateAbs) && (await lstat(candidateAbs)).isFile()) {
            entry[phaseField] = candidateRel;
            break;
          }
        } catch {
          // Ignore inaccessible or out-of-bounds candidates
        }
      }
    }
  }

  const orderedSteps = [...stepMap.values()]
    .filter((entry) => Boolean(entry.solid || entry.rigid || entry.water))
    .sort((a, b) => a.stepNum - b.stepNum);
  if (!orderedSteps.length) {
    throw new Error('result.json 中未包含可展示的固相、液相或刚体快照。');
  }

  // Optional snapshot_times.csv lookup for display timestamps (supports both step,time and requested_time_s,time_s,step)
  const timeByStep = new Map<number, number>();
  try {
    const timesCsv = resolveContainedChild(runDir, 'output/snapshot_times.csv');
    if (existsSync(timesCsv)) {
      const lines = (await readFile(timesCsv, 'utf8')).trim().split(/\r?\n/);
      const headers = (lines[0] ?? '')
        .replace(/^\uFEFF/, '')
        .split(',')
        .map((h) => h.trim().toLowerCase());
      const stepIdx = headers.findIndex((h) => h === 'step');
      const timeIdx = headers.findIndex((h) => h === 'time_s' || h === 'time');
      const resolvedStepIdx = stepIdx >= 0 ? stepIdx : 0;
      const resolvedTimeIdx = timeIdx >= 0 ? timeIdx : 1;
      for (const line of lines.slice(1)) {
        const cols = line.split(',');
        const step = Number.parseInt((cols[resolvedStepIdx] ?? '').trim(), 10);
        const time = Number.parseFloat((cols[resolvedTimeIdx] ?? '').trim());
        if (Number.isFinite(step) && Number.isFinite(time)) {
          timeByStep.set(step, time);
        }
      }
    }
  } catch {
    // Timestamp lookup falls back cleanly to NPZ internal time_s when absent.
  }

  const framesDir = path.join(temporary, 'frames');
  await mkdir(framesDir, { recursive: true });
  const frames: CadResultFile[] = [];

  for (const [index, entry] of orderedSteps.entries()) {
    const phases: Partial<Record<'solid' | 'rigid' | 'water', string>> = {};
    for (const phaseKey of ['solid', 'rigid', 'water'] as const) {
      const rel = entry[phaseKey];
      if (!rel) continue;
      const src = resolveContainedChild(runDir, rel);
      const srcStat = await lstat(src);
      if (
        !srcStat.isFile() ||
        srcStat.isSymbolicLink() ||
        srcStat.size > MAX_SNAPSHOT_FILE_BYTES ||
        path.relative(src, await realpath(src))
      ) {
        throw new Error(`快照文件过大或不可读: ${rel}`);
      }
      phases[phaseKey] = rel;
    }
    const time = timeByStep.get(entry.stepNum);
    const frameFilename = `${index.toString().padStart(6, '0')}.json`;
    const descriptor = {
      schema: 'particraft.unified-dual-phase-frame/1',
      step: entry.stepNum,
      ...(time !== undefined ? { time, time_unit: 's' } : {}),
      phases,
    };
    await writeFile(path.join(framesDir, frameFilename), JSON.stringify(descriptor), 'utf8');
    const frameRel = path.posix.join(
      path.relative(workspace, destination).split(path.sep).join('/'),
      'frames',
      frameFilename
    );
    frames.push({
      name: time !== undefined ? `Step ${entry.stepNum} · ${time.toFixed(3)} s` : `Step ${entry.stepNum}`,
      path: frameRel,
      step: entry.stepNum,
      ...(time !== undefined ? { time, time_unit: 's' } : {}),
    });
  }

  const series: ImportedResultSeriesPayload = {
    kind: 'unified-dual-phase',
    title: typeof manifest.name === 'string' ? manifest.name : 'unified-mpm',
    frames,
  };
  await writeFile(
    path.join(temporary, 'series.json'),
    JSON.stringify({ ...series, source_run_dir: runDir }),
    'utf8'
  );
  return series;
}

export function registerPrecisionCad() {
  app.once('will-quit', () => {
    for (const slot of reads.values()) slot.worker.dispose();
    releaseFrames(() => true);
  });
  const watched = new WeakSet<Electron.WebContents>();
  function watch(sender: Electron.WebContents) {
    const prefix = sender.id + ':';
    if (!watched.has(sender)) {
      const release = () => {
        releaseFrames(({ owner }) => owner.startsWith(prefix));
        for (const [owner, slot] of reads) {
          if (owner.startsWith(prefix)) {
            slot.superseded = true;
            slot.worker.dispose(new ViewerCancelled());
          }
        }
      };
      sender.on('did-start-loading', release);
      watched.add(sender);
      sender.once('destroyed', release);
      sender.on('render-process-gone', release);
    }
    return prefix;
  }
  ipcMain.on('precision-cad:cancel-document', (event) => {
    const slot = reads.get(event.sender.id + ':get_document');
    if (slot?.pending) {
      slot.superseded = true;
      slot.worker.dispose(new ViewerCancelled());
    }
  });
  ipcMain.on('precision-cad:prune-prefetch', (event, viewer: unknown) => {
    if (typeof viewer !== 'string' || !viewer) return;
    const owner = event.sender.id + ':' + viewer;
    const reason = new ViewerCancelled();
    if (reader?.owner === owner) cancelProbe(reader, reason);
    if (reader?.owner === owner && reader.speculative) {
      reader.speculative.reject(reason);
      reader.speculative = undefined;
      reader.helper?.dispose();
    }
    for (let i = pending.length - 1; i >= 0; i--) {
      if (pending[i].owner === owner && pending[i].request.prefetch) {
        pending.splice(i, 1)[0].reject(reason);
      }
    }
  });
  ipcMain.on('precision-cad:release', (event, viewer: unknown) => {
    if (typeof viewer === 'string' && viewer) {
      releaseFrames(({ owner }) => owner === event.sender.id + ':' + viewer, new ViewerCancelled());
    }
  });
  ipcMain.handle('precision-cad:verify-frame', (event, directory, sessionId, frame: FrameIdentity) => {
    requireRegularRendererWindow(event);
    return matchesFrameIndex(boundWorkspace(directory, sessionId), frame);
  });
  ipcMain.handle('precision-cad:independent', (event) => {
    requireRegularRendererWindow(event);
    return independentCad;
  });
  ipcMain.handle('precision-cad:available', (event) => {
    requireRegularRendererWindow(event);
    return available();
  });
  ipcMain.handle('precision-cad:request', (event, directory: unknown, sessionId: unknown, request: CadRequest) => {
    requireRegularRendererWindow(event);
    if (!request || !actions.has(request.action)) throw new Error('请通过 Agent 执行建模操作。');
    const workspace = boundWorkspace(directory, sessionId);
    if (request.action === 'get_result_frame') {
      const prefix = watch(event.sender);
      return getResultFrameFast(prefix + (request.viewer ?? ''), workspace, request);
    }
    if (
      request.action === 'get_discretization_layer' ||
      request.action === 'get_result_octree_grid'
    ) {
      const prefix = watch(event.sender);
      return getBinaryLayerFast(prefix + (request.viewer ?? ''), workspace, request);
    }
    if (
      request.action === 'workspace_state' ||
      request.action === 'get_document' ||
      request.action === 'get_selection'
    ) {
      return readCad(watch(event.sender), workspace, request);
    }
    return runCad(workspace, request);
  });
  ipcMain.handle(
    'precision-cad:read-results',
    async (event, directory: unknown, sessionId: unknown, targetJobId?: unknown, viewer?: unknown, revision?: unknown) => {
      requireRegularRendererWindow(event);
      const ws = boundWorkspace(directory, sessionId);
      const owner = watch(event.sender) + (typeof viewer === 'string' ? viewer : randomUUID());
      materializations.get(owner)?.controller.abort(new ViewerCancelled());
      if (targetJobId != null && (typeof targetJobId !== 'string' || !targetJobId.trim() ||
          targetJobId !== targetJobId.trim() || targetJobId.length > 256 || targetJobId.includes('\0'))) return null;
      const requestedJob = targetJobId ?? null;
      if (revision !== undefined && (!requestedJob || typeof revision !== 'string' ||
          revision !== revision.trim() || revision.includes('\0') ||
          !validFrameIdentity({ job_id: requestedJob, manifest_revision: revision }))) return null;

      const controller = new AbortController();
      const { signal } = controller;
      materializations.set(owner, { owner, workspace: ws, controller });
      try {
        const existing = await savedResults(ws, signal, requestedJob, revision);
        signal.throwIfAborted();
        if (existing && (revision || !existing.job_id)) return existing;
        // Unpinned reads still refresh even if the frame count did not change.
        const result = await ensureWorkspaceResultsMaterialized(ws, requestedJob, revision, signal);
        signal.throwIfAborted();
        // Only an offline refresh can reuse a previously validated series.
        // An invalid receipt must never be interpreted as a cache hit.
        if (!result) {
          if (result === null || !existing?.job_id || !existing.manifest_revision) return null;
          const cached = await savedResults(ws, signal, existing.job_id, existing.manifest_revision);
          signal.throwIfAborted();
          return cached;
        }
        const { job_id: job, manifest_revision: resolved } = result;
        const updated = await savedResults(ws, signal, job, resolved);
        signal.throwIfAborted();
        if (updated || result.materialized) return updated;
        const repaired = await ensureWorkspaceResultsMaterialized(ws, job, resolved, signal, true);
        signal.throwIfAborted();
        if (!repaired?.materialized) return null;
        const rebuilt = await savedResults(ws, signal, job, resolved);
        signal.throwIfAborted();
        return rebuilt;
      } catch (error) {
        // Series reads have a nullable payload, unlike binary CadReply requests.
        if (signal.reason instanceof ViewerCancelled) return null;
        throw error;
      } finally {
        if (materializations.get(owner)?.controller === controller) materializations.delete(owner);
      }
    }
  );
  ipcMain.handle('precision-cad:import-results', async (event, directory: unknown, sessionId: unknown) => {
    const owner = requireRegularRendererWindow(event);
    const workspace = boundWorkspace(directory, sessionId);
    const selected = await dialog.showOpenDialog(owner, {
      properties: ['openFile', 'multiSelections'],
      filters: [{ name: 'Simulation Results (VTU / result.json)', extensions: ['vtu', 'json'] }],
    });
    if (selected.canceled || !selected.filePaths.length) return null;
    if (boundWorkspace(directory, sessionId) !== workspace) throw new Error('对话工作目录已变更。');
    const paths = [...selected.filePaths].sort((a, b) =>
      path.basename(a).localeCompare(path.basename(b), undefined, { numeric: true })
    );
    const isJson = paths.length === 1 && path.basename(paths[0]).toLowerCase() === 'result.json';
    if (!isJson && paths.some((file) => path.extname(file).toLowerCase() !== '.vtu')) {
      throw new Error('请选择 VTU 结果文件或统一 MPM 的 result.json。');
    }
    const results = path.join(workspace, 'results');
    await mkdir(results, { recursive: true });
    if ((await lstat(results)).isSymbolicLink() || path.relative(results, await realpath(results))) {
      throw new Error('结果目录必须位于当前对话的工作区。');
    }
    const temporary = await mkdtemp(path.join(results, '.import-'));
    const destination = path.join(results, `imported-${randomUUID()}`);
    let committed = false;
    try {
      let payload: ImportedResultSeriesPayload;
      if (isJson) {
        payload = await importUnifiedDualPhase(paths[0], workspace, temporary, destination);
      } else {
        const frames = [];
        for (const [index, file] of paths.entries()) {
          const before = await stat(file);
          if (!before.isFile() || before.size > MAX_SNAPSHOT_FILE_BYTES) {
            throw new Error('请选择不超过 512 MiB 的 VTU 结果文件。');
          }
          const name = path.basename(file);
          const target = `${index.toString().padStart(6, '0')}.vtu`;
          await copyFile(file, path.join(temporary, target), constants.COPYFILE_EXCL);
          const after = await stat(file);
          if (after.size !== before.size || after.mtimeMs !== before.mtimeMs) {
            throw new Error('结果文件仍在变化。请在文件写入完成后重新导入。');
          }
          frames.push({ name, path: path.relative(workspace, path.join(destination, target)).split(path.sep).join('/') });
        }
        payload = { kind: 'vtu', frames };
        await writeFile(path.join(temporary, 'series.json'), JSON.stringify(payload), 'utf8');
      }
      await rename(temporary, destination);
      committed = true;
      return payload;
    } finally {
      if (!committed) {
        const resolved = await realpath(temporary);
        const relative = path.relative(results, resolved);
        if (relative.startsWith('.import-') && !relative.includes(path.sep)) {
          await rm(temporary, { recursive: true, force: true });
        }
      }
    }
  });
}
