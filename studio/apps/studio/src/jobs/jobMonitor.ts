import type { JobService } from './jobService';
import type { JobUpdate, ManagedJob } from './types';
import { activeStatuses } from './types';

/** One status source per desktop host, shared by chat, navigation and jobs page. */
export class JobMonitor {
  private timer?: ReturnType<typeof setTimeout>;
  private pending?: Promise<JobUpdate>;
  private generation = 0;
  private known = new Map<string, string>();
  private initialized = false;
  private stopped = true;
  state: JobUpdate = { active_count: 0, connected: false, completed: [] };
  constructor(
    private service: JobService,
    private publish: (state: JobUpdate) => void
  ) {}
  refresh(): Promise<JobUpdate> {
    return (this.pending ??= this.read(this.generation).finally(() => {
      this.pending = undefined;
    }));
  }
  private hasPendingContinuations(): boolean {
    for (const intent of this.service.continuations?.list() ?? []) {
      if (!['waiting', 'running', 'interrupted', 'failed'].includes(intent.state)) continue;
      if (['interrupted', 'failed'].includes(intent.state) && intent.notified_at) continue;
      return true;
    }
    return false;
  }

  private hasActiveKnownJobs(): boolean {
    for (const status of this.known.values()) {
      if (activeStatuses.has(status)) return true;
    }
    return false;
  }

  private async read(generation: number) {
    try {
      const idleActiveOnly =
        this.initialized &&
        this.state.connected &&
        this.state.active_count === 0 &&
        !this.hasActiveKnownJobs() &&
        !this.hasPendingContinuations();
      let page: { jobs: ManagedJob[]; errors?: string[] } = { jobs: [], errors: [] };
      let active;
      if (idleActiveOnly) {
        active = await this.service.list({ status: 'active', limit: 100, archived: 'all' });
      } else {
        [page, active] = await Promise.all([
          this.service.list({ limit: 100, archived: 'all' }),
          this.service.list({ status: 'active', limit: 100, archived: 'all' }),
        ]);
      }
      const jobs = new Map(
        [...page.jobs, ...active.jobs].map((job) => [`${job.backend}:${job.job_id}`, job])
      );
      let offset = active.jobs.length;
      while (offset < active.total) {
        const more = await this.service.list({
          status: 'active',
          limit: 100,
          offset,
          archived: 'all',
        });
        if (!more.jobs.length) break;
        more.jobs.forEach((job) => jobs.set(`${job.backend}:${job.job_id}`, job));
        offset += more.jobs.length;
      }
      const unresolved = new Map<string, string>();
      let error: string | undefined;
      const listErrors = [...(page.errors ?? []), ...(active.errors ?? [])];
      if (listErrors.length) error = listErrors.join('\n');
      for (const [key, status] of this.known) {
        if (activeStatuses.has(status) && !jobs.has(key)) {
          const [backend, job_id] = key.split(':');
          try {
            const job = await this.service.detail({
              backend: backend as ManagedJob['backend'],
              job_id,
            });
            jobs.set(key, job);
          } catch (e) {
            // One missing historical result must not suppress other jobs' completion or progress.
            unresolved.set(key, status);
            error = String(e);
          }
        }
      }
      const completed: ManagedJob[] = [];
      const continuations = [];
      for (const intent of this.service.continuations?.list() ?? []) {
        if (!['waiting', 'running', 'interrupted', 'failed'].includes(intent.state)) continue;
        if (['interrupted', 'failed'].includes(intent.state) && intent.notified_at) continue;
        let job = jobs.get(`${intent.backend}:${intent.job_id}`);
        if (!job && intent.state === 'waiting') {
          try {
            job = await this.service.detail(intent);
          } catch (e) {
            error = String(e);
          }
        }
        // Only publish to the bound conversation; unrelated service jobs cannot trigger it.
        if (!job || (job.sessionId === intent.sessionId && job.projectId === intent.projectId))
          continuations.push({
            intent: job ? (this.service.continuations.observe?.(intent, job) ?? intent) : intent,
            job,
          });
      }
      if (generation !== this.generation) return this.state;
      for (const job of jobs.values()) {
        const key = `${job.backend}:${job.job_id}`,
          before = this.known.get(key);
        if (
          this.initialized &&
          before &&
          job.status !== 'unknown' &&
          activeStatuses.has(before) &&
          !activeStatuses.has(job.status)
        )
          completed.push(job);
        this.known.set(
          key,
          job.status === 'unknown' ? (before ?? job.last_known_status ?? 'unknown') : job.status
        );
      }
      this.known = new Map(
        [...jobs.values()]
          .map((job) => {
            const key = `${job.backend}:${job.job_id}`;
            return [key, this.known.get(key) ?? job.status] as [string, string];
          })
          .concat([...unresolved])
      );
      this.initialized = true;
      this.state = {
        active_count: active.active_count,
        connected: !error,
        completed,
        error,
        continuations,
      };
    } catch (error) {
      if (generation !== this.generation) return this.state;
      this.state = { ...this.state, connected: false, completed: [], error: String(error) };
    }
    this.publish(this.state);
    return this.state;
  }
  start() {
    if (!this.stopped) return;
    this.stopped = false;
    const generation = this.generation;
    const tick = async () => {
      await this.refresh();
      if (!this.stopped && generation === this.generation) {
        const hasPending = (this.state.continuations?.length ?? 0) > 0;
        const delayMs = !this.state.connected
          ? 5000
          : this.state.active_count === 0 && !hasPending
            ? 8000
            : 2000;
        this.timer = setTimeout(tick, delayMs);
      }
    };
    void tick();
  }
  stop() {
    this.stopped = true;
    this.generation++;
    clearTimeout(this.timer);
  }
}
