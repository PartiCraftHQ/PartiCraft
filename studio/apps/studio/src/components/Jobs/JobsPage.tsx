import { useEffect, useRef, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router';
import {
  ArrowLeft,
  ArrowUpRight,
  Archive,
  Box,
  Copy,
  FolderOpen,
  Pause,
  Play,
  RefreshCw,
  Search,
  Square,
  X,
} from 'lucide-react';
import { useIntl } from '../../i18n';
import { jobMessages as m } from '../../jobs/messages';
import {
  activeStatuses,
  supportsJobAction,
  type JobPage,
  type JobQuery,
  type ManagedJob,
  type JobRef,
} from '../../jobs/types';
import { useJobUpdates } from '../../jobs/useJobUpdates';
import { readJobFilters } from '../../jobs/jobFilters';
import { isEquilibrating } from '../../jobs/progress';
import { sanitizeClientErrorText } from '../../acp/errors';
import { acpListSessions } from '../../acp/sessions';
import type { ProjectRecord } from '../../projects/types';
import { GpuPressureNotice } from '../Geometry/ProjectResources';
import { jobDiagnostics, lifecycleText, newerJob, resourceEstimates } from '../../jobs/lifecycle';
import JobProgress, { JobCurves } from './JobProgress';
import { AppSelect } from '../ui/AppSelect';
import { HintTooltip } from '../ui/Tooltip';
import { SoftDatePicker } from '../ui/SoftDatePicker';
import {
  readJobsPageCache,
  writeJobsPageActive,
  writeJobsPageHistory,
  writeJobsPageProjects,
  writeJobsPageTitles,
} from '../../jobs/jobsPageCache';
import { lastConversationUrl } from '../../utils/lastConversation';
import {
  CudaRequiredDialog,
  isLocalCudaMissingError,
  isLocalCudaMissingReport,
} from '../settings/compute/CudaRequiredDialog';

const control =
  'rounded-lg border border-border-primary bg-background-primary px-3 py-2 text-sm text-text-primary outline-none transition-colors focus:border-border-tertiary focus-visible:ring-1 focus-visible:ring-accent/35';
const actionClass =
  'inline-flex min-h-8 shrink-0 whitespace-nowrap items-center justify-center gap-1.5 rounded-lg px-2.5 py-1.5 text-sm hover:bg-background-tertiary disabled:opacity-40';
const taskAction =
  'inline-flex shrink-0 items-center gap-1 rounded-lg px-2 py-1 text-[13px] text-text-secondary transition-colors hover:bg-background-tertiary hover:text-text-primary disabled:opacity-40';
const localDate = (value?: string) =>
  value
    ? new Date(Date.parse(value) - new Date(value).getTimezoneOffset() * 60000)
        .toISOString()
        .slice(0, 10)
    : '';
const emptyPage: JobPage = { jobs: [], total: 0, active_count: 0 };

const CONNECTION_ERROR_RE =
  /fetch failed|ECONNREFUSED|ECONNRESET|ETIMEDOUT|EPIPE|UND_ERR_|socket hang up|计算服务尚未完成端口初始化|正在重连或暂未就绪/i;

export function formatSolverDisplay(name?: string, version?: string): string {
  const cleanName = (name ?? '').trim();
  const cleanVersion = (version ?? '').trim();
  if (!cleanVersion || cleanVersion.toLowerCase() === 'bundled') return cleanName;
  if (!cleanName) return cleanVersion;
  const escaped = cleanVersion.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  if (new RegExp(`(?:^|[\\s_-])v?${escaped}(?:$|[\\s_-])`, 'i').test(cleanName)) {
    return cleanName;
  }
  return `${cleanName} ${cleanVersion}`;
}

export function formatJobErrorMessage(
  error: unknown,
  fallback: string,
  offlineMessage: string,
  isZh: boolean
): string {
  const raw = error instanceof Error ? error.message : String(error ?? '');
  if (CONNECTION_ERROR_RE.test(raw)) {
    return offlineMessage;
  }
  const sanitized = sanitizeClientErrorText(raw);
  if (sanitized !== raw) {
    if (!isZh && /[\u3400-\u9fff]/.test(sanitized)) {
      const codeMatch = /\bPC-ERR-[A-F0-9]{6,16}\b/i.exec(sanitized);
      return codeMatch
        ? `Internal service error (${codeMatch[0].toUpperCase()}). Check input settings or retry.`
        : fallback;
    }
    return sanitized;
  }
  const start = raw.search(/[\u3400-\u9fff]/);
  if (start >= 0) {
    return raw.slice(start);
  }
  if (/SNAPSHOT_MISSING|SOURCE_UNAVAILABLE|INPUT_MISSING/i.test(raw)) {
    return isZh
      ? '该历史任务缺少可复用的运行快照，请打开所属对话重新提交。'
      : 'This historical job has no reusable run snapshot. Open its conversation to resubmit.';
  }
  if (/VALIDATION_EXPIRED/i.test(raw)) {
    return isZh
      ? '原作业的冻结校验已过期，请在对话中重新校验后提交。'
      : 'The frozen validation for this job has expired. Revalidate in chat before submitting.';
  }
  return fallback;
}

function formatElapsedSeconds(totalSeconds: number): string {
  const s = Math.max(0, Math.floor(totalSeconds));
  const hours = Math.floor(s / 3600)
    .toString()
    .padStart(2, '0');
  const minutes = (Math.floor(s / 60) % 60).toString().padStart(2, '0');
  const seconds = (s % 60).toString().padStart(2, '0');
  return `${hours}:${minutes}:${seconds}`;
}

function isCompletedJobStatus(status: string): boolean {
  return status === 'completed' || status === 'succeeded';
}

export function elapsed(job: ManagedJob): string {
  const diagElapsed = job.progress_diagnostics?.elapsed_seconds;
  if (typeof diagElapsed === 'number' && Number.isFinite(diagElapsed) && diagElapsed >= 0) {
    return formatElapsedSeconds(diagElapsed);
  }
  const directElapsed = (job as ManagedJob & { elapsed_seconds?: unknown }).elapsed_seconds;
  if (typeof directElapsed === 'number' && Number.isFinite(directElapsed) && directElapsed >= 0) {
    return formatElapsedSeconds(directElapsed);
  }
  const start = job.started_at || (job.status === 'queued' || job.status === 'preparing' ? job.created_at : null);
  if (!start) return '—';
  const startedMs = Date.parse(start);
  if (!Number.isFinite(startedMs)) return '—';

  let endMs: number | undefined;
  if (job.finished_at) {
    const parsedFinished = Date.parse(job.finished_at);
    if (Number.isFinite(parsedFinished)) {
      endMs = parsedFinished;
    }
  }
  if (endMs === undefined && (job.status === 'paused' || job.status === 'pause_requested')) {
    const lifecycle = job.progress_diagnostics?.lifecycle;
    const pauseCandidates = [
      (job as ManagedJob & { paused_at?: string }).paused_at,
      job.updated_at,
      lifecycle?.last_safe_point,
      lifecycle?.ack,
      lifecycle?.request,
      job.progress_diagnostics?.sampled_at,
      job.progress_diagnostics?.heartbeat_at,
    ];
    for (const candidate of pauseCandidates) {
      if (typeof candidate === 'string' && candidate.trim()) {
        const parsed = Date.parse(candidate);
        if (Number.isFinite(parsed)) {
          endMs = parsed;
          break;
        }
      }
    }
  }
  return formatElapsedSeconds(((endMs ?? Date.now()) - startedMs) / 1000);
}

export default function JobsPage() {
  const intl = useIntl(),
    navigate = useNavigate(),
    [params] = useSearchParams();
  const update = useJobUpdates();
  const appliedRequest = useRef(0);
  const t = (key: keyof typeof m) => intl.formatMessage(m[key]);
  const isZh = intl.locale.toLowerCase().startsWith('zh');
  const reconnectMessage = isZh
    ? '本地计算服务正在重连或暂未就绪，请稍候点击“重试连接”。'
    : 'Local compute service is reconnecting or unavailable. Click Retry connection to try again.';
  const retryConnectLabel = isZh ? '重试连接' : 'Retry connection';
  const resubmittedNotice = isZh ? '已重新提交为新计算任务。' : 'Resubmitted as a new job.';
  const actionError = (error: unknown) =>
    formatJobErrorMessage(error, t('actionFailed'), reconnectMessage, isZh);
  const listError = (error: unknown) =>
    formatJobErrorMessage(error, reconnectMessage, reconnectMessage, isZh);
  const [query, setQuery] = useState<JobQuery>(() => {
    try {
      return readJobFilters(localStorage.getItem('tianix.jobs.filters'));
    } catch {
      return {};
    }
  });
  const queryRef = useRef(query);
  queryRef.current = query;
  const initialCacheRef = useRef<ReturnType<typeof readJobsPageCache> | null>(null);
  if (!initialCacheRef.current) {
    initialCacheRef.current = readJobsPageCache(query);
  }
  const [search, setSearch] = useState(query.q ?? ''),
    [projects, setProjects] = useState<ProjectRecord[]>(() => initialCacheRef.current!.projects),
    [titles, setTitles] = useState<Record<string, string>>(() => initialCacheRef.current!.titles);
  const [page, setPage] = useState<JobPage>(() => initialCacheRef.current!.page ?? emptyPage),
    [active, setActive] = useState<ManagedJob[]>(() => initialCacheRef.current!.active ?? []),
    [selected, setSelected] = useState<ManagedJob | null>(null);
  const [name, setName] = useState(''),
    [error, setError] = useState(''),
    [notice, setNotice] = useState(''),
    [busy, setBusy] = useState(new Map<string, string>()),
    [revision, refresh] = useState(0);
  const [cudaDialog, setCudaDialog] = useState<{
    open: boolean;
    reason?: string;
    pendingJob?: ManagedJob;
    pendingAction?: 'retry' | 'resume';
  }>({ open: false });
  const retryKeys = useRef(new Map<string, string>());
  const operations = useRef(new Map<string, string>());
  const isBusy = (job: ManagedJob) => busy.has(job.backend + ':' + job.job_id);
  const detailRequest = useRef(0);
  // Keep the accepted list and detail observations in sync across promises
  // settling in the same turn, before React commits the next render.
  const activeRef = useRef(active);
  const selectedRef = useRef(selected);
  const selectJob = (item: ManagedJob | null) => {
    selectedRef.current = item;
    setSelected(item);
  };
  const applyActive = (rows: ManagedJob[]) => {
    activeRef.current = rows;
    writeJobsPageActive(queryRef.current, rows);
    setActive(rows);
  };
  const reconcile = (item: ManagedJob) => {
    const same = (job: ManagedJob) => job.job_id === item.job_id && job.backend === item.backend;
    const row = activeRef.current.find(same);
    const current = selectedRef.current;
    return newerJob(current && same(current) ? current : null, newerJob(row, item));
  };
  const closeDetail = () => {
    detailRequest.current++;
    setNotice('');
    selectJob(null);
  };
  useEffect(() => {
    const requests = detailRequest;
    void window.electron.projects
      .list()
      .then((r) => {
        writeJobsPageProjects(r.projects);
        setProjects(r.projects);
        setQuery((q) =>
          q.projectId && !r.projects.some((p) => p.id === q.projectId)
            ? { ...q, projectId: undefined, offset: 0 }
            : q
        );
      })
      .catch((e) => setError(String(e)));
    void acpListSessions()
      .then((r) => {
        const nextTitles = Object.fromEntries(r.sessions.map((s) => [s.id, s.name]));
        writeJobsPageTitles(nextTitles);
        setTitles(nextTitles);
      })
      .catch(() => {});
    return () => {
      requests.current++;
    };
  }, []);
  useEffect(() => {
    const timer = setTimeout(
      () => setQuery((q) => ((q.q ?? '') === search ? q : { ...q, q: search, offset: 0 })),
      250
    );
    return () => clearTimeout(timer);
  }, [search]);
  useEffect(() => {
    try {
      localStorage.setItem('tianix.jobs.filters', JSON.stringify(query));
    } catch {
      /* Preferences must not interrupt the job manager. */
    }
  }, [query]);
  // Reload only when the set of running/finished jobs actually changes. The
  // monitor publishes every few seconds; reloading on each publish discarded
  // a slower list request before it could ever be shown.
  const updateSignature = `${update.active_count}|${update.completed
    .map((job) => `${job.backend}:${job.job_id}:${job.status}`)
    .join(',')}`;
  const activeTickRef = useRef(0);
  const prevUpdateRef = useRef(update);
  if (prevUpdateRef.current !== update) {
    prevUpdateRef.current = update;
    if (update.active_count > 0 || update.completed.length > 0) {
      activeTickRef.current += 1;
    }
  }
  const activeUpdateKey = `${updateSignature}|${activeTickRef.current}`;
  const listRequest = useRef(0);
  useEffect(() => {
    const request = ++listRequest.current;
    // A newer query supersedes this one; a newer refresh of the same query
    // does not hide its result while that refresh is still loading.
    const disposed = () => request < listRequest.current && queryRef.current !== query;
    void window.electron.jobs
      .list({ ...query, status: query.status || 'terminal', limit: 20 })
      .then((history) => {
        if (!disposed() && request >= appliedRequest.current) {
          appliedRequest.current = request;
          writeJobsPageHistory(query, history);
          setPage(history);
          setError(
            history.errors?.length
              ? history.errors.map((item) => listError(item)).join('\n')
              : ''
          );
          if ((query.offset ?? 0) > 0 && (query.offset ?? 0) >= history.total)
            setQuery((q) => ({
              ...q,
              offset: Math.max(0, Math.ceil(history.total / 20) - 1) * 20,
            }));
        }
      })
      .catch((e) => {
        if (!disposed() && request >= appliedRequest.current) setError(listError(e));
      });
  }, [query, revision, updateSignature]);
  const activeRequest = useRef(0);
  const activeApplied = useRef(0);
  useEffect(() => {
    const request = ++activeRequest.current;
    void window.electron.jobs
      .list({ ...query, status: 'active', archived: 'false', offset: 0, limit: 100 })
      .then((running) => {
        if (queryRef.current === query && request >= activeApplied.current) {
          activeApplied.current = request;
          const rows = running.jobs.map(reconcile);
          applyActive(rows);
          const current = selectedRef.current;
          const updated = current && rows.find(item =>
            current.job_id === item.job_id && current.backend === item.backend);
          if (updated) selectJob(updated);
          if (running.errors?.length) {
            setError(running.errors.map((item) => listError(item)).join('\n'));
          }
        }
      })
      .catch((e) => {
        if (queryRef.current === query && request >= activeApplied.current) setError(listError(e));
      });
  }, [query, revision, activeUpdateKey]);
  const detail = async (ref: JobRef) => {
    const request = ++detailRequest.current;
    setNotice('');
    try {
      const item = await window.electron.jobs.detail(ref);
      if (request !== detailRequest.current) return;
      if (item.job_id !== ref.job_id || item.backend !== ref.backend) return;
      const accepted = reconcile(item);
      setError('');
      selectJob(accepted);
      setName(accepted.title);
    } catch (e) {
      if (request === detailRequest.current) setError(actionError(e));
    }
  };
  useEffect(() => {
    const id = params.get('job'),
      backend = params.get('backend');
    if (id && (backend === 'mpm' || backend === 'compute')) void detail({ job_id: id, backend });
  }, [params]);
  useEffect(() => {
    const current = selectedRef.current;
    if (!current || !activeStatuses.has(current.status)) return;
    let disposed = false;
    void window.electron.jobs
      .detail(current)
      .then((job) => {
        const selected = selectedRef.current;
        if (!disposed && selected?.job_id === job.job_id && selected.backend === job.backend)
          selectJob(reconcile(job));
      })
      .catch(() => {});
    return () => {
      disposed = true;
    };
  }, [update, selected?.job_id, selected?.backend]);
  const mutate = async (
    job: ManagedJob,
    action: 'pause' | 'resume' | 'cancel' | 'retry' | 'metadata',
    payload: Record<string, unknown> = {},
    bypassCudaCheck = false
  ) => {
    const key = `${job.backend}:${job.job_id}`;
    if (operations.current.has(key)) return;
    operations.current.set(key, action);
    setBusy(new Map(operations.current));
    setError('');
    setNotice('');
    const request = detailRequest.current;
    try {
      const checkEnv = window.electron?.compute?.checkEnvironment;
      if (
        !bypassCudaCheck &&
        job.backend === 'mpm' &&
        (action === 'retry' || action === 'resume') &&
        typeof checkEnv === 'function'
      ) {
        const envReport = await checkEnv().catch(() => undefined);
        if (isLocalCudaMissingReport(envReport)) {
          setCudaDialog({
            open: true,
            pendingJob: job,
            pendingAction: action,
          });
          return;
        }
      }
      if (action === 'retry') {
        if (!retryKeys.current.has(key)) retryKeys.current.set(key, window.crypto.randomUUID());
        payload.idempotency_key = retryKeys.current.get(key);
      }
      const result = (await window.electron.jobs.action(job, action, payload)) as ManagedJob;
      if (action === 'cancel' && result?.job_id === job.job_id && result.status) {
        const receipt = { ...job, ...result };
        if (receipt.backend !== job.backend || reconcile(receipt) !== receipt) return;
        const apply = (item: ManagedJob) => item.job_id === job.job_id && item.backend === job.backend
          ? { ...item, ...result } : item;
        applyActive(activeRef.current.map(apply));
        if (selectedRef.current) selectJob(apply(selectedRef.current));
      }
      if (action === 'retry') {
        retryKeys.current.delete(key);
        if (result?.job_id && activeStatuses.has(result.status)) {
          applyActive([
            reconcile(result),
            ...activeRef.current.filter(
              (item) => !(item.backend === result.backend && item.job_id === result.job_id)
            ),
          ]);
        }
      }
      refresh((r) => r + 1);
      if (
        request === detailRequest.current &&
        selectedRef.current?.job_id === job.job_id &&
        selectedRef.current.backend === job.backend
      ) {
        if (action === 'retry' && result?.job_id) {
          detailRequest.current++;
          selectJob(reconcile(result));
          setName(result.title);
          setNotice(resubmittedNotice);
        } else if (action !== 'cancel' || !result?.status || result.job_id !== job.job_id) {
          const fresh = await window.electron.jobs.detail(job);
          if (request === detailRequest.current && fresh.job_id === job.job_id && fresh.backend === job.backend)
            selectJob(reconcile(fresh));
        }
      }
    } catch (e) {
      if (action === 'cancel') refresh(r => r + 1);
      if (
        job.backend === 'mpm' &&
        (action === 'retry' || action === 'resume') &&
        isLocalCudaMissingError(e)
      ) {
        setCudaDialog({
          open: true,
          reason: e instanceof Error ? e.message : String(e),
          pendingJob: job,
          pendingAction: action,
        });
      } else {
        setError(actionError(e));
      }
    } finally {
      operations.current.delete(key);
      setBusy(new Map(operations.current));
    }
  };
  const open = (job: ManagedJob) => {
    void window.electron.jobs.open(job).then((result) => {
      navigate(`/pair?${new URLSearchParams({
        resumeSessionId: result.sessionId,
        resultJob: result.jobId,
        resultBackend: result.backend,
        ...(result.native ? { nativeResult: '1' } : {}),
      })}`);
    }).catch((e) => setError(actionError(e)));
  };
  const reveal = (job: ManagedJob, kind: 'input' | 'source' | 'result') => {
    void window.electron.jobs.reveal(job, kind).catch((e) => setError(actionError(e)));
  };
  const pauseLabel = isZh ? '暂停' : 'Pause';
  const resumeLabel = isZh ? '继续' : 'Resume';
  const status = (job: ManagedJob) => {
    if (busy.get(job.backend + ':' + job.job_id) === 'cancel' && activeStatuses.has(job.status))
      return isZh ? '正在发送取消请求…' : 'Sending cancellation…';
    if (job.status === 'paused') return t('paused');
    if (job.status === 'pause_requested') return isZh ? '暂停中' : 'Pausing';
    if (job.status === 'succeeded') return t('completed');
    if (isEquilibrating(job)) return t('equilibrating');
    return t((job.status in m ? job.status : 'unknown') as keyof typeof m);
  };
  const visibleActive =
    query.status === 'paused'
      ? active.filter((job) => job.status === 'paused' || job.status === 'pause_requested')
      : active;
  // A history query may finish after the same job has begun a new attempt,
  // and paused jobs already displayed in the active section should not duplicate below.
  const history = page.jobs.filter((item) => {
    const live = visibleActive.find(
      (row) => row.job_id === item.job_id && row.backend === item.backend
    );
    if (!live) return true;
    if (activeStatuses.has(item.status)) return false;
    return newerJob(live, item) === item;
  });
  const date = (value?: string) =>
    value
      ? `${intl.formatDate(value, { year: 'numeric', month: '2-digit', day: '2-digit' })} ${intl.formatTime(value, { hour: '2-digit', minute: '2-digit', second: '2-digit' })}`
      : '—';
  const filter = (patch: JobQuery) => setQuery((q) => ({ ...q, ...patch, offset: 0 }));
  const affiliation = (job: ManagedJob) => {
    const label = `${job.projectName ?? t('unlinked')}${job.sessionId ? ` / ${titles[job.sessionId] ?? t('conversation')}` : ''}`;
    return (
      <HintTooltip content={label} side="top">
        <span className="block max-w-full min-w-0 truncate text-xs text-text-secondary">
          {label}
        </span>
      </HintTooltip>
    );
  };
  return (
    <div
      className="flex h-full min-h-0 flex-col bg-background-primary px-5 pb-5 pt-8 lg:px-8"
      data-testid="jobs-page"
    >
      <header className="mb-5 flex shrink-0 items-center gap-3">
        <HintTooltip content={t('back')} side="bottom">
          <button
            type="button"
            className={actionClass}
            aria-label={t('back')}
            onClick={() => navigate(lastConversationUrl())}
          >
            <ArrowLeft size={18} />
          </button>
        </HintTooltip>
        <h1 className="text-xl font-semibold">{t('title')}</h1>
        <span className="rounded-full bg-background-secondary px-2.5 py-1 text-xs text-text-secondary">
          {intl.formatMessage(m.count, { count: update.active_count })}
          {!!page.unknown_count &&
            ` · ${intl.formatMessage(m.unknownCount, { count: page.unknown_count })}`}
        </span>
        <HintTooltip content={t('refresh')} side="bottom">
          <button
            type="button"
            className={`${actionClass} ml-auto`}
            aria-label={t('refresh')}
            onClick={() => refresh((r) => r + 1)}
          >
            <RefreshCw size={16} />
          </button>
        </HintTooltip>
      </header>
      <GpuPressureNotice />
      <div className="mb-5 flex shrink-0 flex-wrap gap-2">
        <label className={`${control} flex min-w-40 flex-1 items-center gap-2`}>
          <Search size={15} className="text-text-secondary" />
          <input
            aria-label={t('search')}
            placeholder={t('search')}
            className="w-full min-w-0 bg-transparent outline-none"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
        </label>
        <AppSelect
          size="md"
          className="w-auto min-w-[140px] max-w-[220px]"
          aria-label={t('project')}
          value={query.projectId ?? ''}
          onValueChange={(value) => filter({ projectId: value || undefined })}
          options={[
            { value: '', label: t('allProjects') },
            ...projects.map((p) => ({ value: p.id, label: p.name })),
          ]}
        />
        <AppSelect
          size="md"
          className="w-auto min-w-[128px]"
          aria-label={t('solver')}
          value={query.backend ?? ''}
          onValueChange={(value) =>
            filter({ backend: (value as JobQuery['backend']) || undefined })
          }
          options={[
            { value: '', label: t('allSolvers') },
            { value: 'mpm', label: t('mpm') },
            { value: 'compute', label: t('compute') },
          ]}
        />
        <AppSelect
          size="md"
          className="w-auto min-w-[120px]"
          aria-label={t('status')}
          value={query.status ?? ''}
          onValueChange={(value) => filter({ status: value })}
          options={[
            { value: '', label: t('allStates') },
            ...(['paused', 'completed', 'failed', 'cancelled', 'interrupted'] as const).map(
              (s) => ({
                value: s,
                label: t(s),
              })
            ),
          ]}
        />
        <SoftDatePicker
          testId="jobs-date-since"
          className="w-40"
          ariaLabel={t('since')}
          placeholder={t('since')}
          value={localDate(query.since)}
          maxDate={localDate(query.until) || undefined}
          onChange={(nextDate) =>
            filter({
              since: nextDate ? new Date(nextDate + 'T00:00:00').toISOString() : undefined,
            })
          }
        />
        <SoftDatePicker
          testId="jobs-date-until"
          className="w-40"
          ariaLabel={t('until')}
          placeholder={t('until')}
          value={localDate(query.until)}
          minDate={localDate(query.since) || undefined}
          onChange={(nextDate) =>
            filter({
              until: nextDate ? new Date(nextDate + 'T23:59:59.999').toISOString() : undefined,
            })
          }
        />
        <button
          className={`${actionClass} ${query.archived === 'true' ? 'bg-background-secondary font-medium text-text-primary' : ''}`}
          onClick={() => filter({ archived: query.archived === 'true' ? 'false' : 'true' })}
        >
          <Archive size={15} />
          {t('archived')}
        </button>
      </div>
      {(!update.connected || error) && (
        <div
          role="alert"
          className="mb-3 flex items-center justify-between gap-3 rounded-lg bg-background-warning/12 px-3 py-2 text-sm text-text-warning"
        >
          <span className="min-w-0 break-words">{error || t('offline')}</span>
          <button
            type="button"
            className="inline-flex shrink-0 items-center gap-1 rounded-md border border-current/25 px-2.5 py-1 text-xs font-medium transition-colors hover:bg-background-warning/15"
            onClick={() => {
              setError('');
              refresh((r) => r + 1);
            }}
          >
            <RefreshCw size={12} />
            {retryConnectLabel}
          </button>
        </div>
      )}
      <div className="min-h-0 flex-1 space-y-6 overflow-y-auto pr-1">
        <section>
          <h2 className="mb-2.5 text-xs font-medium tracking-wide text-text-secondary">
            {t('active')}
          </h2>
          {visibleActive.length ? (
            <div className="@container space-y-[18px]">
              {visibleActive.map((job) => {
                const live = job.status === 'running';
                const pending = job.status === 'paused' || job.status === 'pause_requested';
                return (
                  <article
                    key={`${job.backend}:${job.job_id}`}
                    className="grid min-w-0 items-center gap-6 rounded-[18px] bg-background-secondary p-6 shadow-[inset_0_1px_#ffffff0f,0_6px_18px_#00000012] @[840px]:grid-cols-[minmax(315px,36fr)_minmax(0,64fr)] @[840px]:gap-[39px] @[840px]:pl-7 dark:bg-[#181a1f]"
                  >
                    <div className="flex min-h-[232px] min-w-0 flex-col justify-between gap-4 py-0.5">
                      <div className="flex items-center">
                        <span
                          data-testid="job-status-badge"
                          title={job.status === 'queued' || job.status === 'cancel_requested'
                            ? lifecycleText({ ...job, progress_diagnostics: { ...job.progress_diagnostics, native_stage: null } }, isZh)
                            : undefined}
                          className={`mr-auto inline-flex min-w-0 items-center gap-2 rounded-full px-[11px] py-1 text-[12.5px] font-medium before:size-1.5 before:shrink-0 before:rounded-full before:bg-current ${
                            live ? 'bg-[#4ce2b8]/10 text-[#08785d] before:shadow-[0_0_0_3px_#55edb918,0_0_8px_#55edb93b] dark:text-[#70e4c0]'
                              : pending ? 'bg-background-warning/15 text-text-warning'
                              : 'bg-background-tertiary text-text-secondary'
                          }`}
                        >
                          <span className="truncate">{status(job)}</span>
                        </span>
                        {supportsJobAction(job, 'pause') && (
                          <button className={taskAction} disabled={isBusy(job) || job.status === 'pause_requested'}
                            onClick={() => void mutate(job, 'pause')}>
                            <Pause size={15} fill="currentColor" />{pauseLabel}
                          </button>
                        )}
                        {supportsJobAction(job, 'resume') && (
                          <button className={taskAction} disabled={isBusy(job)}
                            onClick={() => void mutate(job, 'resume')}>
                            <Play size={15} fill="currentColor" />{resumeLabel}
                          </button>
                        )}
                        {supportsJobAction(job, 'cancel') && (
                          <button className={`${taskAction} -mr-2 hover:text-text-danger`}
                            disabled={isBusy(job) || job.status === 'cancel_requested'}
                            onClick={() => void mutate(job, 'cancel')}>
                            <Square size={14} fill="currentColor" />{t('cancel')}
                          </button>
                        )}
                      </div>
                      <div className="flex items-center gap-[13px]">
                        <div className={`grid size-[54px] shrink-0 place-items-center rounded-[14px] shadow-[inset_0_1px_#ffffff11] ${live ? 'bg-[#6698c4]/15 text-[#5283ab] dark:text-[#a5d6f9]' : 'bg-background-tertiary text-text-secondary'}`}>
                          <Box size={32} strokeWidth={1.4} />
                        </div>
                        <div className="min-w-0 space-y-1 [&>span]:text-[13.5px]">
                          <HintTooltip content={job.title} side="top">
                            <button
                              type="button"
                              className="block max-w-full truncate text-left text-lg font-semibold tracking-[-0.3px] text-text-primary transition-colors hover:text-accent"
                              onClick={() => void detail(job)}
                            >
                              {job.title}
                            </button>
                          </HintTooltip>
                          {affiliation(job)}
                        </div>
                      </div>
                      <JobProgress job={job} elapsedTime={elapsed(job)} />
                    </div>
                    <JobCurves job={job} />
                  </article>
                );
              })}
            </div>
          ) : (
            <p className="py-2 text-sm text-text-secondary">{t('noActive')}</p>
          )}
        </section>
        <section>
          <div className="mb-2.5 flex items-center justify-between">
            <h2 className="text-xs font-medium tracking-wide text-text-secondary">
              {t('history')}
            </h2>
            <AppSelect
              size="sm"
              className="w-auto min-w-[116px]"
              aria-label={t('date')}
              value={query.sort ?? 'created_at'}
              onValueChange={(value) => filter({ sort: value as JobQuery['sort'] })}
              options={[
                { value: 'created_at', label: t('date') },
                { value: 'finished_at', label: t('finished') },
              ]}
            />
          </div>
          <div className="overflow-x-auto border-y border-border-primary/60">
            <table className="w-full table-fixed text-left text-sm">
              <thead className="text-xs text-text-secondary">
                <tr>
                  <th className="w-[30%] py-2.5 pr-4 font-medium">{t('name')}</th>
                  <th className="w-24 font-medium">{t('status')}</th>
                  <th className="hidden w-[23%] font-medium lg:table-cell">{t('project')}</th>
                  <th className="hidden w-40 font-medium md:table-cell">{t('date')}</th>
                  <th className="hidden w-24 font-medium xl:table-cell">{t('elapsed')}</th>
                  <th className="w-28 pl-3 text-right font-medium">{t('operations')}</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border-primary/60 border-t border-border-primary/60">
                {history.map((job) => (
                  <tr
                    key={`${job.backend}:${job.job_id}`}
                    className="transition-colors hover:bg-background-secondary/50"
                  >
                    <td className="py-3 pr-4">
                      <HintTooltip content={job.title} side="top">
                        <button
                          type="button"
                          className="block w-full truncate text-left font-medium hover:text-accent"
                          onClick={() => void detail(job)}
                        >
                          {job.title}
                        </button>
                      </HintTooltip>
                      <span className="text-xs text-text-secondary">{job.solver_name}</span>
                    </td>
                    <td>
                      <span
                        className={`inline-flex items-center rounded-full px-2 py-0.5 text-xs font-medium tabular-nums ${
                          isCompletedJobStatus(job.status)
                            ? 'bg-background-success/12 text-text-success'
                            : job.status === 'failed'
                              ? 'bg-background-danger/12 text-text-danger'
                              : job.status === 'paused' || job.status === 'pause_requested'
                                ? 'bg-background-warning/15 text-text-warning'
                                : 'bg-background-secondary text-text-secondary'
                        }`}
                      >
                        {status(job)}
                      </span>
                    </td>
                    <td className="hidden pr-3 lg:table-cell">
                      <div className="truncate">{affiliation(job)}</div>
                    </td>
                    <td className="hidden text-xs tabular-nums text-text-secondary md:table-cell">
                      {date(job.created_at)}
                    </td>
                    <td className="hidden text-xs tabular-nums text-text-secondary xl:table-cell">
                      {elapsed(job)}
                    </td>
                    <td className="pl-3 text-right">
                      {job.can_open_results ||
                      job.results_available ||
                      isCompletedJobStatus(job.status) ? (
                        <div className="flex justify-end gap-1">
                          <button
                            className={`${actionClass} font-medium text-accent`}
                            onClick={() => open(job)}
                          >
                            {t('view')}
                            <ArrowUpRight size={14} />
                          </button>
                          <button className={actionClass} onClick={() => void detail(job)}>
                            {t('details')}
                          </button>
                        </div>
                      ) : (
                        <button className={actionClass} onClick={() => void detail(job)}>
                          {t('details')}
                        </button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            {!history.length && (
              <p className="p-8 text-center text-sm text-text-secondary">{t('empty')}</p>
            )}
          </div>
          <div className="mt-3 flex items-center justify-between text-xs text-text-secondary">
            <span>
              {intl.formatMessage(m.page, {
                total: page.total,
                page: Math.floor((query.offset ?? 0) / 20) + 1,
              })}
            </span>
            <div className="flex gap-2">
              <button
                className={actionClass}
                disabled={!query.offset}
                onClick={() =>
                  setQuery((q) => ({ ...q, offset: Math.max(0, (q.offset ?? 0) - 20) }))
                }
              >
                {t('previous')}
              </button>
              <button
                className={actionClass}
                disabled={(query.offset ?? 0) + 20 >= page.total}
                onClick={() => setQuery((q) => ({ ...q, offset: (q.offset ?? 0) + 20 }))}
              >
                {t('next')}
              </button>
            </div>
          </div>
        </section>
      </div>
      {selected && (
        <div
          className="absolute inset-0 z-50 flex justify-end bg-black/20"
          onClick={closeDetail}
        >
          <aside
            role="dialog"
            aria-label={t('details')}
            className="flex h-full w-full max-w-lg flex-col border-l border-border-primary bg-background-primary p-6 shadow-xl"
            onClick={(e) => e.stopPropagation()}
          >
            <header className="mb-5 flex items-center justify-between">
              <h2 className="font-semibold">{t('details')}</h2>
              <HintTooltip content={t('close')} side="bottom">
                <button
                  type="button"
                  className={actionClass}
                  aria-label={t('close')}
                  onClick={closeDetail}
                >
                  <X size={18} />
                </button>
              </HintTooltip>
            </header>
            <div className="min-h-0 flex-1 space-y-5 overflow-y-auto">
              {error && (
                <p
                  role="alert"
                  className="rounded-lg bg-background-danger/12 p-3 text-sm text-text-danger"
                >
                  {error}
                </p>
              )}
              {notice && (
                <p
                  role="status"
                  className="rounded-lg bg-background-success/12 p-3 text-sm text-text-success"
                >
                  {notice}
                </p>
              )}
              {supportsJobAction(selected, 'metadata') ? (
                <div className="flex gap-2">
                  <input
                    className={`${control} min-w-0 flex-1`}
                    aria-label={t('name')}
                    value={name}
                    onChange={(e) => setName(e.target.value)}
                    maxLength={160}
                  />
                  <button
                    className={`${actionClass} text-accent`}
                    disabled={isBusy(selected) || !name.trim()}
                    onClick={() => void mutate(selected, 'metadata', { title: name })}
                  >
                    {t('save')}
                  </button>
                </div>
              ) : (
                <h3 className="break-words font-medium">{selected.title}</h3>
              )}
              <JobProgress job={selected} />
              <div className="divide-y divide-border-primary/60 border-y border-border-primary/60 text-sm">
                {[
                  [t('status'), status(selected)],
                  [
                    t('solver'),
                    formatSolverDisplay(selected.solver_name, selected.solver_version),
                  ],
                  [t('project'), selected.projectName ?? t('unlinked')],
                  [t('date'), date(selected.created_at)],
                  ...(selected.started_at ? [[t('start'), date(selected.started_at)]] : []),
                  ...(selected.finished_at ? [[t('finished'), date(selected.finished_at)]] : []),
                  ...(selected.started_at ? [[t('elapsed'), elapsed(selected)]] : []),
                  ...(selected.updated_at ? [[t('lastUpdate'), date(selected.updated_at)]] : []),
                  ...(selected.input_summary?.grid
                    ? [
                        [
                          t('backgroundGridLabel'),
                          intl.formatMessage(m.gridCellsSummary, {
                            dims: selected.input_summary.grid.cells.join(' × '),
                            count: selected.input_summary.grid.cell_count.toLocaleString(),
                          }),
                        ],
                      ]
                    : []),
                  ...(selected.input_summary?.rigid_contact_bodies !== undefined
                    ? [
                        [
                          t('rigidContactBodies'),
                          intl.formatMessage(m.rigidBodyCount, {
                            count: selected.input_summary.rigid_contact_bodies,
                          }),
                        ],
                      ]
                    : []),
                ].map(([label, value]) => (
                  <div key={label} className="flex items-baseline gap-4 py-2 tabular-nums">
                    <span className="w-24 shrink-0 text-xs text-text-secondary">{label}</span>
                    <span className="min-w-0 break-words">{value}</span>
                  </div>
                ))}
              </div>
              {(() => {
                const estimates = resourceEstimates(selected, isZh);
                if (!estimates.length) return null;
                return (
                  <details className="text-xs text-text-secondary">
                    <summary className="cursor-pointer select-none py-1 font-medium text-text-secondary hover:text-text-primary">
                      {isZh ? '资源估算' : 'Resource estimates'}
                    </summary>
                    <div className="mt-1.5 divide-y divide-border-primary/50 tabular-nums">
                      {estimates.map(([label, value]) => (
                        <div key={label} className="flex justify-between gap-4 py-1.5">
                          <span className="text-text-secondary">{label}</span>
                          <span className="text-text-primary">{value}</span>
                        </div>
                      ))}
                    </div>
                  </details>
                );
              })()}
              {jobDiagnostics(selected, isZh) && (
                <p className="break-words text-xs text-text-secondary tabular-nums">
                  {jobDiagnostics(selected, isZh)}
                </p>
              )}
              {!!selected.diagnostic_artifacts?.length && (
                <details className="text-xs">
                  <summary>{isZh ? '诊断文件' : 'Diagnostic artifacts'}</summary>
                  {selected.diagnostic_artifacts.map(item => <p key={item.artifact_id}>{item.artifact_id}</p>)}
                </details>
              )}
              {selected.error?.message && (
                <p className="rounded-lg bg-background-danger/12 p-3 text-sm text-text-danger">
                  {sanitizeClientErrorText(selected.error.message)}
                </p>
              )}
              {selected.message && (
                <p className="text-sm text-text-secondary">
                  {sanitizeClientErrorText(selected.message)}
                </p>
              )}
              <div className="space-y-3">
                {(['source', 'input', 'result'] as const).map((kind) => (
                  <div key={kind}>
                    <span className="text-xs text-text-secondary">{t(kind)}</span>
                    <div className="flex min-w-0 items-center">
                      <HintTooltip content={selected[`${kind}_path`]} side="top">
                        <button
                          type="button"
                          className={`${actionClass} min-w-0 truncate !pl-0 text-accent`}
                          disabled={!selected[`${kind}_path`]}
                          onClick={() => reveal(selected, kind)}
                        >
                          <FolderOpen size={16} className="shrink-0" />
                          <span className="truncate">
                            {!selected[`${kind}_path`]
                              ? t('unavailable')
                              : kind === 'result'
                                ? t('openFolder')
                                : selected[`${kind}_path`]?.split(/[\\/]/).pop()}
                          </span>
                        </button>
                      </HintTooltip>
                      <HintTooltip content={t('copy')} side="top">
                        <button
                          type="button"
                          className={`${actionClass} ml-auto shrink-0`}
                          aria-label={t('copy')}
                          disabled={!selected[`${kind}_path`]}
                          onClick={() =>
                            void navigator.clipboard
                              .writeText(selected[`${kind}_path`]!)
                              .catch((e) => setError(actionError(e)))
                          }
                        >
                          <Copy size={14} />
                        </button>
                      </HintTooltip>
                    </div>
                  </div>
                ))}
              </div>
              {selected.sessionId && (
                <button
                  className={`${actionClass} text-accent`}
                  onClick={() =>
                    navigate(`/pair?resumeSessionId=${encodeURIComponent(selected.sessionId!)}`)
                  }
                >
                  {titles[selected.sessionId] ?? t('conversation')}
                  <ArrowUpRight size={15} />
                </button>
              )}
            </div>
            <footer className="mt-4 flex flex-wrap gap-2 border-t border-border-primary pt-4">
              {(selected.can_open_results ||
                selected.results_available ||
                isCompletedJobStatus(selected.status)) && (
                <button
                  className={`${actionClass} bg-accent font-medium text-accent-contrast shadow-sm hover:bg-accent-hover`}
                  onClick={() => open(selected)}
                >
                  {t('view')}
                </button>
              )}
              {supportsJobAction(selected, 'pause') && (
                <button
                  className={actionClass}
                  disabled={isBusy(selected) || selected.status === 'pause_requested'}
                  onClick={() => void mutate(selected, 'pause')}
                >
                  {pauseLabel}
                </button>
              )}
              {supportsJobAction(selected, 'resume') && (
                <button
                  className={`${actionClass} border-accent/50 bg-accent/10 font-medium text-accent-strong hover:bg-accent/20`}
                  disabled={isBusy(selected)}
                  onClick={() => void mutate(selected, 'resume')}
                >
                  {resumeLabel}
                </button>
              )}
              {supportsJobAction(selected, 'cancel') && (
                <button
                  className={actionClass}
                  disabled={isBusy(selected) || selected.status === 'cancel_requested'}
                  onClick={() => void mutate(selected, 'cancel')}
                >
                  {t('cancel')}
                </button>
              )}
              {supportsJobAction(selected, 'retry') && (
                <button
                  className={actionClass}
                  disabled={isBusy(selected)}
                  onClick={() => void mutate(selected, 'retry')}
                >
                  {t('retry')}
                </button>
              )}
              {!activeStatuses.has(selected.status) && supportsJobAction(selected, 'metadata') && (
                <button
                  className={`${actionClass} ml-auto`}
                  disabled={isBusy(selected)}
                  onClick={() =>
                    void mutate(selected, 'metadata', { archived: !selected.archived })
                  }
                >
                  {t(selected.archived ? 'restore' : 'archive')}
                </button>
              )}
            </footer>
          </aside>
        </div>
      )}
      <CudaRequiredDialog
        open={cudaDialog.open}
        onOpenChange={(open) => setCudaDialog((prev) => ({ ...prev, open }))}
        reason={cudaDialog.reason}
        onReady={
          cudaDialog.pendingJob && cudaDialog.pendingAction
            ? () => mutate(cudaDialog.pendingJob!, cudaDialog.pendingAction!, {}, true)
            : undefined
        }
        onConfigureRemote={() => navigate('/settings?section=compute')}
      />
    </div>
  );
}
