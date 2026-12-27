import { app, BrowserWindow, dialog, ipcMain, type IpcMainInvokeEvent } from 'electron';
import { isTransientJobConnectionError, type JobService } from '../jobs/jobService';
import { JobMonitor } from '../jobs/jobMonitor';
import { withJobHistory } from '../jobs/jobHistory';
import type { JobBackend, JobPage, JobQuery, JobRef } from '../jobs/types';
import type { LocalTaskHost, LocalTaskRef } from './localTaskHost';

const DEFAULT_RECOVERY_BACKOFF_MS = [350, 750] as const;

interface QuitWork extends JobPage {
  localTasks: LocalTaskRef[];
}

class UnconfirmedOwnedJobs extends Error {
  constructor(
    readonly knownActive: number,
    cause: unknown
  ) {
    super('Owned background job status is unavailable.', { cause });
  }
}

/** The desktop process hosts local tasks; closing it stops every process it started. */
export class JobHost {
  readonly monitor: JobMonitor;
  private quitting = false;
  private checkingQuit = false;
  private draining = false;
  private pendingStarts = 0;
  private unavailableRecipients = new WeakSet<BrowserWindow>();
  private recoveryInFlight?: Promise<void>;
  constructor(
    private service: JobService,
    authorize: (event: IpcMainInvokeEvent) => BrowserWindow,
    private windows: () => BrowserWindow[],
    // Kept for call-site compatibility; there is no background tray mode.
    _restore: () => Promise<void>,
    _icon: string,
    private ownedBackends: () => readonly JobBackend[],
    private localTasks?: Pick<LocalTaskHost, 'list' | 'cancel'>,
    private ensureBackendReady?: () => Promise<void>,
    private recoveryBackoffMs: readonly number[] = DEFAULT_RECOVERY_BACKOFF_MS
  ) {
    this.monitor = new JobMonitor(service, (state) => {
      for (const window of windows()) {
        // A BrowserWindow can outlive its renderer, including during reload.
        // A lost recipient must not break monitoring or updates to other windows.
        try {
          if (window.isDestroyed() || window.webContents.isDestroyed()) continue;
          const frame = window.webContents.mainFrame;
          // Electron 42 can leave detached=true on a live frame after renderer
          // recovery. isDestroyed() reflects whether IPC is still possible.
          if (frame.isDestroyed()) continue;
          frame.send('jobs:updated', state);
          this.unavailableRecipients.delete(window);
        } catch (error) {
          if (!this.unavailableRecipients.has(window)) {
            this.unavailableRecipients.add(window);
            console.warn('作业状态接收界面暂时不可用，后台监控继续。', window.id, String(error));
          }
        }
      }
    });
    ipcMain.handle('jobs:python', (event, command) => {
      const id = authorize(event).id;
      const request = () => service.python?.request(id, command);
      return command?.action === 'claim' || command?.action === 'dispatch'
        ? this.startWork(request)
        : request();
    });
    const handler = <Args extends unknown[]>(name: string, fn: (...args: Args) => unknown) =>
      ipcMain.handle(name, (e, ...args) => {
        authorize(e);
        return fn(...(args as Args));
      });
    handler('jobs:list', async (query: JobQuery) => {
      const page = await this.withBackendRecovery(() => service.list(query));
      if (query?.status !== 'active' || !this.ownedBackends().includes('mpm')) return page;
      const { solverStateRoot } = await import('./bootstrap');
      const storage = process.env.TIANIX_MPM_STORAGE_DIR || `${solverStateRoot}/service`;
      return { ...page, jobs: await Promise.all(page.jobs.map(job => withJobHistory(storage, job))) };
    });
    handler('jobs:detail', (ref: JobRef) => this.withBackendRecovery(() => service.detail(ref)));
    handler(
      'jobs:action',
      async (ref: JobRef, action: string, payload: Record<string, unknown>) => {
        const execute = () => this.withBackendRecovery(() => service.action(ref, action, payload));
        // Keep stop controls available. Unknown future actions must not start work during drain.
        const result = await (action === 'cancel' || action === 'pause'
          ? execute()
          : this.startWork(execute));
        void this.monitor.refresh();
        return result;
      }
    );
    handler('jobs:reveal', (ref: JobRef, kind: 'input' | 'source' | 'result') =>
      service.reveal(ref, kind)
    );
    handler('jobs:open', async (ref: JobRef) => {
      const job = await service.detail(ref);
      if (!job.sessionId) throw new Error('找不到该作业所属的对话。');
      if (
        !job.can_open_results &&
        !job.results_available &&
        job.status !== 'completed' &&
        job.status !== 'succeeded'
      )
        throw new Error('该作业还没有可查看的结果帧。');
      return {
        sessionId: job.sessionId,
        backend: job.backend,
        jobId: job.job_id,
        native: job.backend === 'mpm' && Boolean(job.public_job),
      };
    });
  }
  start() {
    this.monitor.start();
  }
  stop() {
    this.quitting = true;
    this.monitor.stop();
  }
  private async startWork<T>(operation: () => Promise<T> | undefined) {
    if (this.draining || this.quitting) {
      throw new Error('正在退出软件，暂时无法提交、重试或恢复作业。');
    }
    this.pendingStarts++;
    try {
      return await operation();
    } finally {
      this.pendingStarts--;
    }
  }
  private triggerBackendRecovery(): Promise<void> {
    if (!this.ensureBackendReady || this.quitting || this.draining) return Promise.resolve();
    this.recoveryInFlight ??= this.ensureBackendReady()
      .catch((error) => {
        console.warn('后台计算服务自动重连未立即就绪，将继续退避重试。', String(error));
      })
      .finally(() => {
        this.recoveryInFlight = undefined;
      });
    return this.recoveryInFlight;
  }
  private async withBackendRecovery<T>(operation: () => Promise<T>): Promise<T> {
    let lastError: unknown;
    for (let attempt = 0; attempt <= this.recoveryBackoffMs.length; attempt += 1) {
      try {
        return await operation();
      } catch (error) {
        lastError = error;
        if (
          this.quitting ||
          this.draining ||
          !isTransientJobConnectionError(error) ||
          attempt >= this.recoveryBackoffMs.length
        ) {
          break;
        }
        await this.triggerBackendRecovery();
        if (this.quitting) break;
        const delayMs = this.recoveryBackoffMs[attempt];
        if (delayMs > 0) {
          await new Promise<void>((resolve) => setTimeout(resolve, delayMs));
        }
      }
    }
    if (isTransientJobConnectionError(lastError)) {
      throw new Error('本地计算服务正在重连或暂未就绪，请稍候点击“重试连接”。');
    }
    throw lastError;
  }
  /** Inspect only services this desktop will actually stop on exit. */
  private async activeOwnedJobs(
    collectAll = false,
    windowId?: number,
    includeSolvers = true
  ): Promise<QuitWork> {
    const backends = includeSolvers ? [...new Set(this.ownedBackends())] : [];
    const validate = (page: JobPage) => {
      if (
        !Array.isArray(page.jobs) ||
        !Number.isSafeInteger(page.total) ||
        page.total < 0 ||
        !Number.isSafeInteger(page.active_count) ||
        page.active_count < 0 ||
        page.complete === false
      ) {
        throw new Error('计算服务返回的任务状态不完整。');
      }
      return page;
    };
    const [results, localResults] = await Promise.all([
      Promise.allSettled(
        backends.map(async (backend) => {
          const query: JobQuery = { backend, status: 'active', limit: 100, archived: 'all' };
          const first = validate(await this.service.list(query));
          const jobs = [...first.jobs];
          let offset = first.jobs.length;
          // Each backend has its own pagination. A combined offset skips jobs.
          while (collectAll && offset < first.total) {
            const next = validate(await this.service.list({ ...query, offset }));
            if (!next.jobs.length) throw new Error('任务列表不完整。');
            jobs.push(...next.jobs);
            offset += next.jobs.length;
          }
          return { ...first, jobs };
        })
      ),
      Promise.allSettled([this.localTasks?.list(windowId) ?? Promise.resolve([])]),
    ]);
    const stillOwned = new Set(this.ownedBackends());
    const pages: JobPage[] = [];
    const failures: unknown[] = [];
    results.forEach((result, index) => {
      if (!stillOwned.has(backends[index])) return;
      if (result.status === 'fulfilled') pages.push(result.value);
      else failures.push(result.reason);
    });
    const local = localResults[0];
    const localTasks = local.status === 'fulfilled' ? local.value : [];
    if (local.status === 'rejected') failures.push(local.reason);
    const activeJobs = pages.flatMap((page) => page.jobs);
    const backendActiveCount = Math.max(
      pages.reduce((sum, page) => sum + page.active_count, 0),
      activeJobs.length
    );
    const active_count = backendActiveCount + localTasks.length;
    if (failures.length) throw new UnconfirmedOwnedJobs(active_count, failures);
    return {
      jobs: activeJobs,
      active_count,
      total:
        Math.max(
          pages.reduce((sum, page) => sum + page.total, 0),
          activeJobs.length
        ) + localTasks.length,
      localTasks,
    };
  }
  attach(win: BrowserWindow) {
    let approved = false;
    let checking = false;
    win.on('close', (event) => {
      if (this.quitting || approved) return;
      const hasSibling = this.windows().some(
        (other) => other.id !== win.id && !other.isDestroyed()
      );
      if (hasSibling) {
        if (!this.localTasks) return;
        event.preventDefault();
        if (checking) return;
        checking = true;
        void (async () => {
          try {
            const tasks = await withTimeout(this.localTasks!.list(win.id), 4000);
            if (tasks.length) {
              const choice = await dialog.showMessageBox(win, {
                type: 'question',
                title: 'PartiCraft',
                message: `此窗口还有 ${tasks.length} 项任务正在运行`,
                detail: '关闭此窗口会停止这些任务，其他窗口和已保存文件保留。',
                buttons: ['停止任务并关闭窗口', '返回窗口'],
                defaultId: 1,
                cancelId: 1,
              });
              if (choice.response !== 0) return;
              await withTimeout(this.localTasks!.cancel(tasks), 5000);
            }
            approved = true;
            if (!win.isDestroyed()) win.close();
          } catch (error) {
            console.warn('无法确认窗口任务已停止，保留窗口供重试。', error);
          } finally {
            checking = false;
          }
        })();
        return;
      }
      event.preventDefault();
      // Only the last chat window closes the application. A secondary chat
      // releases its own backend lease without stopping its siblings.
      app.quit();
    });
  }
  async idleForUpdate(): Promise<boolean> {
    if (this.pendingStarts) return false;
    try {
      const page = await withTimeout(this.activeOwnedJobs(), 4000);
      return (
        !this.quitting &&
        !this.pendingStarts &&
        !page.active_count &&
        !page.total &&
        !this.monitor.state.active_count
      );
    } catch {
      return false;
    }
  }

  /** A failed probe is not evidence that an owned service is idle. */
  async allowQuit(updating = false): Promise<boolean> {
    if (this.quitting) return true;
    if (this.checkingQuit) return false;
    this.checkingQuit = true;
    // Close admission before the first asynchronous probe, then let quitting keep it closed.
    this.draining = updating;
    try {
      if (updating) {
        if (!(await this.idleForUpdate())) return false;
        this.stop();
        return true;
      }
      let page: QuitWork | undefined;
      for (;;) {
        try {
          page = await withTimeout(this.activeOwnedJobs(true), 4000);
          break;
        } catch (error) {
          const known = error instanceof UnconfirmedOwnedJobs ? error.knownActive : 0;
          if (!this.ownedBackends().length && !known) break;
          const count = Math.max(known, this.monitor.state.active_count);
          const choice = await dialog.showMessageBox({
            type: 'question',
            title: 'PartiCraft',
            message: count ? `无法确认任务状态，上次有 ${count} 项未结束` : '无法确认计算任务状态',
            detail: '退出会停止本软件启动的任务。',
            buttons: ['重试', '停止并退出', '返回软件'],
            defaultId: 2,
            cancelId: 2,
          });
          if (choice.response === 0) continue;
          if (choice.response !== 1) return false;
          break;
        }
      }
      if (page?.active_count) {
        const pausedCount = page.jobs.filter(
          (job) => job.status === 'paused' || job.status === 'pause_requested'
        ).length;
        const message =
          pausedCount > 0 && pausedCount === page.active_count
            ? `还有 ${page.active_count} 项已暂停的计算任务尚未结束`
            : pausedCount > 0
              ? `还有 ${page.active_count} 项计算或任务未结束（含 ${pausedCount} 项已暂停）`
              : `还有 ${page.active_count} 项计算或任务正在运行`;
        const detail =
          pausedCount > 0 && pausedCount === page.active_count
            ? '关闭软件会停止本软件启动的全部进程，已暂停的任务将被终止；输入和已输出的文件保留。'
            : pausedCount > 0
              ? '关闭软件会停止本软件启动的全部进程，运行中与已暂停的任务都将终止；输入和已输出的文件保留。'
              : '关闭软件会停止本软件启动的全部进程，正在运行的任务将中断；输入和已输出的文件保留。';
        const choice = await dialog.showMessageBox({
          type: 'question',
          title: 'PartiCraft',
          message,
          detail,
          buttons: ['停止并退出', '返回软件'],
          defaultId: 1,
          cancelId: 1,
        });
        if (choice.response !== 0) return false;
        // Best effort: record cancellation before the process trees stop.
        // Stopping the owned services is what actually ends the work.
        await withTimeout(
          Promise.allSettled([
            ...page.jobs
              .filter((job) => this.ownedBackends().includes(job.backend))
              .map((job) => this.service.action(job, 'cancel', {})),
            ...(page.localTasks.length && this.localTasks
              ? [this.localTasks.cancel(page.localTasks)]
              : []),
          ]),
          5000
        ).catch(() => undefined);
      }
      this.stop();
      return true;
    } finally {
      this.draining = false;
      this.checkingQuit = false;
    }
  }
  forceStop() {
    this.stop();
  }
  resumeAfterAbortedQuit() {
    this.draining = false;
    this.quitting = false;
    this.monitor.start();
  }
}

function withTimeout<T>(promise: Promise<T>, ms: number): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error('读取后台状态超时。')), ms);
    promise.then(
      (value) => {
        clearTimeout(timer);
        resolve(value);
      },
      (error) => {
        clearTimeout(timer);
        reject(error);
      }
    );
  });
}
