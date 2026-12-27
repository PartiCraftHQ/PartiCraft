import fs from 'node:fs';
import path from 'node:path';
import { shell } from 'electron';
import type { ProjectRepository } from '../projects/projectRepository';
import type { ConversationWorkspace, ProjectRegistry } from '../projects/types';
import type { FrameSelection, JobBackend, JobPage, JobQuery, JobRef, ManagedJob } from './types';
import { JobContinuationStore } from '../acp/jobContinuationStore';
import { fetchLoopback } from '../proxy';

const TRANSIENT_CONNECTION_ERROR_RE =
  /fetch failed|ECONNREFUSED|ECONNRESET|ETIMEDOUT|EPIPE|UND_ERR_|socket hang up|计算服务尚未完成端口初始化|正在重连或暂未就绪/i;

export function isTransientJobConnectionError(error: unknown): boolean {
  const message = error instanceof Error ? error.message : String(error ?? '');
  const cause =
    error instanceof Error && 'cause' in error && error.cause
      ? String((error.cause as { code?: string; message?: string }).code ?? error.cause)
      : '';
  return TRANSIENT_CONNECTION_ERROR_RE.test(`${message} ${cause}`);
}

const WORKSPACE_INDEX_TTL_MS = 15_000;

/** Main-process HTTP client. Service records are authoritative; project names are joined locally. */
export class JobService {
  readonly continuations: JobContinuationStore;
  private pathWorkspaceCache = new Map<
    string,
    { workspace: ConversationWorkspace | null; expiresAt: number }
  >();
  private workspaceIndexCache: {
    expiresAt: number;
    entries: Map<string, ConversationWorkspace | null>;
  } | null = null;

  python?: import('./pythonContinuations').PythonContinuations;
  constructor(private repository: () => ProjectRepository) {
    this.continuations = new JobContinuationStore(repository);
  }

  invalidateWorkspaceCache(): void {
    this.pathWorkspaceCache.clear();
    this.workspaceIndexCache = null;
  }
  private async request<T>(
    backend: JobBackend,
    route: string,
    body?: unknown,
    workspace?: string,
    binary = false
  ): Promise<T> {
    const baseUrl = process.env.SOLVER_API_URL;
    if (!baseUrl || /:0(?:\/|$)/.test(baseUrl)) {
      throw new Error('计算服务尚未完成端口初始化');
    }
    const response = await fetchLoopback(
      `${baseUrl}${backend === 'mpm' ? '/v1' : '/compute/v1'}${route}`,
      {
        method: body === undefined ? 'GET' : 'POST',
        headers: {
          Authorization: `Bearer ${process.env.SOLVER_API_KEY}`,
          'Content-Type': 'application/json',
          ...(workspace ? { 'X-Workspace-Id': workspace } : {}),
        },
        ...(body === undefined ? {} : { body: JSON.stringify(body) }),
        signal: AbortSignal.timeout(binary ? 180000 : 20000),
      }
    );
    if (!response.ok) {
      const error = await response.json().catch(() => null);
      const detail = error?.error ?? error;
      throw new Error(
        `${detail?.message ?? '计算服务请求失败'}（HTTP ${response.status}${detail?.code ? ` · ${detail.code}` : ''}）`
      );
    }
    return (binary ? await response.arrayBuffer() : await response.json()) as T;
  }
  private validate(ref: JobRef) {
    if (
      !ref ||
      !['mpm', 'compute'].includes(ref.backend) ||
      !/^(job|run)-[a-f0-9]+$/.test(ref.job_id)
    )
      throw new Error('任务引用无效');
  }
  private resolveWorkspaceByPath(
    workspacePath: string,
    repo: ProjectRepository,
    registry: ProjectRegistry
  ): ConversationWorkspace | null {
    const now = Date.now();
    const cached = this.pathWorkspaceCache.get(workspacePath);
    if (cached && cached.expiresAt > now) {
      return cached.workspace;
    }
    let resolved: ConversationWorkspace | null = null;
    try {
      resolved =
        typeof repo.resolveReadOnly === 'function'
          ? repo.resolveReadOnly(workspacePath, registry)
          : repo.resolve(workspacePath);
    } catch {
      resolved = null;
    }
    if (this.pathWorkspaceCache.size > 512) {
      this.pathWorkspaceCache.clear();
    }
    this.pathWorkspaceCache.set(workspacePath, {
      workspace: resolved,
      expiresAt: now + WORKSPACE_INDEX_TTL_MS,
    });
    return resolved;
  }

  private getWorkspaceJobIndex(
    repo: ProjectRepository,
    registry: ProjectRegistry
  ): Map<string, ConversationWorkspace | null> {
    const now = Date.now();
    if (this.workspaceIndexCache && this.workspaceIndexCache.expiresAt > now) {
      return this.workspaceIndexCache.entries;
    }
    const entries = new Map<string, ConversationWorkspace | null>();
    for (const { rootPath } of registry.projects) {
      const folder = path.join(rootPath, 'conversations');
      let dirEntries: fs.Dirent[];
      try {
        dirEntries = fs.readdirSync(folder, { withFileTypes: true });
      } catch {
        continue;
      }
      for (const item of dirEntries) {
        if (!item.isDirectory()) continue;
        const dir = path.join(folder, item.name);
        let state: { workspace_id?: unknown; jobs?: Record<string, unknown> };
        try {
          state = JSON.parse(
            fs.readFileSync(path.join(dir, '.solver-integration', 'state.json'), 'utf8')
          ) as { workspace_id?: unknown; jobs?: Record<string, unknown> };
        } catch {
          continue;
        }
        if (typeof state.workspace_id !== 'string' || !state.jobs || typeof state.jobs !== 'object') {
          continue;
        }
        const bound = this.resolveWorkspaceByPath(dir, repo, registry);
        if (!bound?.sessionId) continue;
        for (const jobId of Object.keys(state.jobs)) {
          const compositeKey = `${state.workspace_id}:${jobId}`;
          if (entries.has(compositeKey)) {
            entries.set(compositeKey, null);
          } else {
            entries.set(compositeKey, bound);
          }
        }
      }
    }
    this.workspaceIndexCache = { expiresAt: now + WORKSPACE_INDEX_TTL_MS, entries };
    return entries;
  }

  private join(job: ManagedJob, backend: JobBackend, sharedRegistry?: ProjectRegistry): ManagedJob {
    const repo = this.repository();
    const registry =
      sharedRegistry ?? (typeof repo.list === 'function' ? repo.list() : { projects: [] });
    let workspace = job.workspace_path
      ? this.resolveWorkspaceByPath(job.workspace_path, repo, registry)
      : null;
    if (!workspace && backend === 'mpm' && job.public_job && job.workspace_id) {
      // Restored projects can have their solver receipt before the gateway's
      // workspace index has been rebuilt. Match both the job and its workspace
      // via the batched 15s TTL workspace index cache (never rescan per job).
      const index = this.getWorkspaceJobIndex(repo, registry);
      const matched = index.get(`${job.workspace_id}:${job.job_id}`);
      if (matched) workspace = matched;
    }
    return {
      ...job,
      backend,
      projectId: workspace?.project.id,
      projectName: workspace?.project.name,
      sessionId: workspace?.sessionId,
    };
  }
  async list(query: JobQuery = {}): Promise<JobPage> {
    const offset = Math.max(0, Math.floor(query.offset ?? 0)),
      limit = Math.min(100, Math.max(1, Math.floor(query.limit ?? 30)));
    if (offset > 100000) throw new Error('分页范围无效');
    const repo = this.repository();
    const registry = typeof repo.list === 'function' ? repo.list() : { projects: [] };
    const project = query.projectId
      ? registry.projects.find((p) => p.id === query.projectId)
      : undefined;
    if (query.projectId && !project) throw new Error('项目不存在');
    const backends: JobBackend[] = query.backend ? [query.backend] : ['mpm', 'compute'];
    if (backends.some((b) => !['mpm', 'compute'].includes(b))) throw new Error('求解器筛选无效');
    const results = await Promise.allSettled(
      backends.map(async (backend) => {
        const params = new URLSearchParams();
        for (const name of ['q', 'status', 'since', 'until', 'archived', 'sort'] as const)
          if (query[name]) params.set(name, query[name]!);
        if (project) params.set('workspace_prefix', project.rootPath);
        const jobs: ManagedJob[] = [];
        let total: number, active_count: number;
        let complete = true;
        let unknown_count: number;
        const errors: string[] = [];
        do {
          params.set('offset', String(jobs.length));
          params.set('limit', String(Math.min(100, offset + limit - jobs.length)));
          const page = await this.request<JobPage>(backend, `/jobs?${params}`);
          total = page.total;
          active_count = page.active_count;
          complete &&= page.complete !== false;
          unknown_count = page.unknown_count ?? 0;
          errors.push(...(page.errors ?? []));
          jobs.push(...page.jobs.map((j) => this.join(j, backend, registry)));
          if (!page.jobs.length) break;
        } while (jobs.length < Math.min(total, offset + limit));
        return { jobs, total, active_count, complete, unknown_count, errors };
      })
    );
    const pages = results.flatMap((result) =>
      result.status === 'fulfilled' ? [result.value] : []
    );
    const errors = results.flatMap((result, index) =>
      result.status === 'rejected'
        ? [
            isTransientJobConnectionError(result.reason)
              ? `${backends[index] === 'mpm' ? '物质点求解' : '外部计算'}服务暂未就绪，正在重连。`
              : `${backends[index]}: ${String(result.reason)}`,
          ]
        : result.value.errors
    );
    if (!pages.length) {
      const allTransient = results.every(
        (result) => result.status === 'rejected' && isTransientJobConnectionError(result.reason)
      );
      if (allTransient) {
        const error = new Error('本地计算服务正在重连或暂未就绪，请稍候点击“重试连接”。');
        (error as { cause?: unknown }).cause = results.map((r) =>
          r.status === 'rejected' ? r.reason : null
        );
        throw error;
      }
      throw new Error(errors.join('\n'));
    }
    const jobs = pages
      .flatMap((p) => p.jobs)
      .sort((a, b) => {
        const date = (job: ManagedJob) => Date.parse(job[query.sort ?? 'created_at'] ?? '') || 0;
        return date(b) - date(a) || b.job_id.localeCompare(a.job_id);
      });
    return {
      jobs: jobs.slice(offset, offset + limit),
      total: pages.reduce((n, p) => n + p.total, 0),
      active_count: pages.reduce((n, p) => n + p.active_count, 0),
      complete: errors.length === 0 && pages.every((p) => p.complete),
      unknown_count: pages.reduce((n, p) => n + p.unknown_count, 0),
      errors,
    };
  }
  async resolve(ref: JobRef): Promise<JobRef> {
    this.validate(ref);
    if (ref.backend === 'mpm' || ref.workspace_id) return ref;
    // Deep links carry identity only; obtain the authorized workspace from the service index.
    let offset = 0;
    while (true) {
      const page = await this.request<JobPage>(
        'compute',
        `/jobs?archived=all&offset=${offset}&limit=100`
      );
      const found = page.jobs.find((j) => j.job_id === ref.job_id);
      if (found) return { ...ref, workspace_id: found.workspace_id };
      offset += page.jobs.length;
      if (!page.jobs.length || offset >= page.total) throw new Error('任务不存在');
    }
  }
  async detail(ref: JobRef): Promise<ManagedJob> {
    ref = await this.resolve(ref);
    return this.join(
      await this.request<ManagedJob>(
        ref.backend,
        `/jobs/${ref.job_id}/detail`,
        undefined,
        ref.workspace_id
      ),
      ref.backend
    );
  }
  async action(ref: JobRef, action: string, payload: Record<string, unknown> = {}) {
    if (action === 'metadata' && payload.continuation) {
      this.validate(ref);
      const change = payload.continuation as {
        id: string;
        state: string;
        sessionId?: string;
        dispatcher?: string;
      };
      if (change.state === 'cancelled' && change.sessionId)
        return this.continuations.cancelSession(change.sessionId);
      if (change.state === 'running') {
        const intent = this.continuations
          .list()
          .find(
            (item) =>
              item.id === change.id && item.backend === ref.backend && item.job_id === ref.job_id
          );
        if (!intent) throw new Error('Unknown continuation');
        const job = await this.detail(intent);
        if (
          job.sessionId !== intent.sessionId ||
          job.projectId !== intent.projectId ||
          !['succeeded', 'completed', 'failed', 'cancelled', 'interrupted'].includes(job.status)
        )
          return { claimed: false, continuation: intent };
        const observed = this.continuations.observe(intent, job);
        return this.continuations.transition(
          ref,
          change.id,
          change.state,
          observed.event,
          change.dispatcher
        );
      }
      return this.continuations.transition(ref, change.id, change.state);
    }
    ref = await this.resolve(ref);
    if (!['pause', 'resume', 'cancel', 'retry', 'metadata'].includes(action))
      throw new Error('任务操作无效');
    const result = await this.request<ManagedJob>(
      ref.backend, `/jobs/${ref.job_id}/${action}`, payload, ref.workspace_id
    );
    // A lost response or a race with completion must not cancel follow-ups.
    if (action === 'cancel' && result.job_id === ref.job_id &&
        ['cancel_requested', 'cancelled'].includes(result.status)) {
      for (const intent of this.continuations.list())
        if (intent.backend === ref.backend && intent.job_id === ref.job_id)
          this.continuations.transition(ref, intent.id, 'cancelled');
    }
    return this.join(result, ref.backend);
  }
  async reveal(ref: JobRef, kind: 'input' | 'source' | 'result') {
    const job = await this.detail(ref);
    const target =
      kind === 'result' &&
      job.backend === 'mpm' &&
      job.public_job?.solver?.id === 'mpm.implicit.solid'
        ? (
            await this.request<{ path: string }>(
              job.backend,
              `/jobs/${job.job_id}/materialize-results`,
              {},
              job.workspace_id
            )
          ).path
        : job[`${kind}_path`];
    if (!target || !job.workspace_path) throw new Error('此任务没有可定位的本地文件');
    const root = fs.realpathSync(job.workspace_path),
      file = fs.realpathSync(target);
    const relative = path.relative(root, file);
    if (!relative || relative.startsWith('..') || path.isAbsolute(relative))
      throw new Error('任务文件已移出所属工作目录');
    if (fs.statSync(file).isDirectory()) {
      const error = await shell.openPath(file);
      if (error) throw new Error(error);
    } else shell.showItemInFolder(file);
  }
  async manifest(ref: JobRef, phase: string) {
    if (!['all', 'water', 'solid', 'particles'].includes(phase)) throw new Error('材料选择无效');
    return this.request(
      ref.backend,
      `/jobs/${ref.job_id}/results?phase=${phase}`,
      undefined,
      ref.workspace_id
    );
  }
  async frame(ref: JobRef, index: number, phase: string, selection?: FrameSelection) {
    const revision = typeof selection === 'string' ? selection : selection?.revision;
    const field = typeof selection === 'object' ? selection.field : undefined;
    if (field !== undefined && (typeof field !== 'string' || field.length > 512))
      throw new Error('显示场选择无效');
    if (revision !== undefined && !/^[a-f0-9]{64}$/.test(revision)) throw new Error('结果修订无效');
    if (
      !Number.isSafeInteger(index) ||
      index < 0 ||
      !['all', 'water', 'solid', 'particles'].includes(phase)
    )
      throw new Error('帧选择无效');
    return this.request(
      ref.backend,
      `/jobs/${ref.job_id}/frames/${index}${ref.backend === 'mpm' ? `?phase=${phase}&format=binary${revision ? `&revision=${revision}` : ''}${field !== undefined ? `&field=${encodeURIComponent(field)}` : ''}` : ''}`,
      undefined,
      ref.workspace_id,
      ref.backend === 'mpm'
    );
  }
}
