import type { ManagedJob } from './types';

type Snapshot = Pick<
  ManagedJob,
  'job_id' | 'status' | 'progress_diagnostics' | 'event_seq' | 'error'
>;

export function progressLabel(percent: number) {
  if (percent > 0 && percent < 0.001) return '<0.001%';
  return percent.toFixed(percent > 0 && percent < 0.1 ? 3 : 1) + '%';
}

export function newerJob<T extends Snapshot>(prev: T | null | undefined, next: T): T {
  if (!prev || prev.job_id !== next.job_id) return next;
  const before = prev.progress_diagnostics?.attempt;
  const after = next.progress_diagnostics?.attempt;
  if (before != null && after != null && before !== after) return before > after ? prev : next;
  if (prev.event_seq != null && next.event_seq != null && prev.event_seq > next.event_seq)
    return prev;
  if (['failed', 'interrupted'].includes(next.status)) return next;
  if (prev.status === 'failed' && next.status === 'cancelled') return prev;
  if (
    ['cancelled', 'failed', 'completed', 'succeeded'].includes(prev.status) &&
    ['cancel_requested', 'running', 'finalizing', 'preparing', 'queued'].includes(next.status) &&
    before != null &&
    before === after
  )
    return prev;
  if (
    prev.status === 'cancel_requested' &&
    ['running', 'queued', 'preparing', 'pause_requested', 'paused', 'finalizing'].includes(
      next.status
    )
  )
    return prev;
  return next;
}

export function lifecycleText(job: Snapshot, zh: boolean) {
  const d = job.progress_diagnostics;
  const life = d?.lifecycle;
  const text = (cn: string, en: string) => (zh ? cn : en);
  const parts: string[] = [];
  if (job.status === 'queued') {
    const reason = d?.queue_reason;
    parts.push(text('排队中', 'Queued') + (d?.queue_position ? ' #' + d.queue_position : ''));
    if (reason === 'device_busy') parts.push(text('设备忙', 'Device busy'));
    if (reason === 'device_recovery') parts.push(text('设备恢复中', 'Recovering device'));
    if (reason === 'resource_wait') parts.push(text('等待资源', 'Waiting for resources'));
  }
  if (job.status === 'cancel_requested') {
    parts.push(text('正在取消', 'Cancelling'));
    if (life?.drained) parts.push(text('收尾中', 'Draining'));
  }
  if (d?.worker_state === 'reaped' || life?.worker_exit) {
    parts.push(text('进程已回收', 'Worker reaped'));
    if (life?.device_released) {
      parts.push(text('设备已释放', 'Device released'));
    } else {
      parts.push(text('设备释放待确认', 'Device release unconfirmed'));
    }
  } else if (life?.device_released) {
    parts.push(text('设备已释放', 'Device released'));
  }
  if (d?.native_stage && !['queued', 'cancelled', 'completed', 'succeeded'].includes(job.status)) {
    const stageLabels: Record<string, [string, string]> = {
      equilibrating: ['地应力平衡', 'Equilibrating'],
      flushing_results: ['保存结果帧', 'Saving frames'],
      generating_outputs: ['生成曲线与动画', 'Generating outputs'],
      writing_summary: ['写入摘要', 'Writing summary'],
      registering_results: ['注册结果', 'Registering results'],
    };
    const hasStageMetrics =
      (d.stage_fraction != null && Number.isFinite(d.stage_fraction)) ||
      (d.stage_elapsed_seconds != null && Number.isFinite(d.stage_elapsed_seconds));
    const redundantStageHeading =
      !hasStageMetrics &&
      ((job.status === 'running' && d.native_stage === 'equilibrating') ||
        (job.status === 'finalizing' && d.native_stage in stageLabels));
    if (!redundantStageHeading) {
      const mapped = stageLabels[d.native_stage];
      parts.push(mapped ? text(mapped[0], mapped[1]) : d.native_stage);
      if (d.stage_fraction != null && Number.isFinite(d.stage_fraction))
        parts.push(progressLabel(d.stage_fraction * 100));
      if (d.stage_elapsed_seconds != null && Number.isFinite(d.stage_elapsed_seconds))
        parts.push(d.stage_elapsed_seconds.toFixed(1) + ' s');
    }
  }
  return parts.join(' · ');
}

export function jobDiagnostics(job: Snapshot, zh: boolean) {
  const e = job.error;
  if (!e) return '';
  const details = e.details;
  const rc = details?.returncode;
  const parts: Array<string | undefined> = [
    e.code,
    details?.classification,
    details?.last_stage,
    details?.cuda_status,
    rc != null && Number.isInteger(rc) ? 'rc ' + rc : '',
    e.fault_id ?? details?.fault_id,
  ];
  const budget = details?.memory_budget;
  if (budget && typeof budget === 'object' && !Array.isArray(budget)) {
    const validByte = (value?: number | null): value is number =>
      value != null && Number.isSafeInteger(value) && value >= 0;
    const res =
      budget.resource === 'ram' || budget.resource === 'vram'
        ? budget.resource.toUpperCase()
        : '';
    if (res) parts.push(res);
    if (validByte(budget.required_bytes) && validByte(budget.budget_bytes)) {
      parts.push(
        zh
          ? `需要 ${budget.required_bytes} B / 可用 ${budget.budget_bytes} B`
          : `${budget.required_bytes} B required / ${budget.budget_bytes} B available`
      );
    } else if (validByte(budget.required_bytes)) {
      parts.push(
        zh ? `需要 ${budget.required_bytes} B` : `${budget.required_bytes} B required`
      );
    }
    if (budget.limiting_source === 'pool_limit') {
      parts.push(zh ? '内存池上限' : 'Memory pool limit');
    } else if (budget.limiting_source === 'device_headroom') {
      parts.push(zh ? '设备余量不足' : 'Device headroom');
    }
  }
  return parts.filter(Boolean).join(' · ');
}

export function resourceEstimates(job: ManagedJob, zh: boolean): Array<[string, string]> {
  const resources = job.estimate?.resources;
  if (!resources) return [];
  const labels = {
    host_commit: zh ? '主机内存' : 'Host memory',
    pinned: zh ? '固定页' : 'Pinned',
    device_live: zh ? '显存使用' : 'GPU live',
    device_reserved: zh ? '显存保留' : 'GPU reserved',
    disk: zh ? '磁盘' : 'Disk',
    snapshot_raw: zh ? '原始帧' : 'Raw frame',
  };
  const valid = (bytes?: number | null): bytes is number =>
    bytes != null && Number.isFinite(bytes) && bytes >= 0;
  const formatMiB = (bytes: number) => (bytes / 2 ** 20).toFixed(2) + ' MiB';
  return (Object.keys(labels) as Array<keyof typeof labels>).flatMap((key) => {
    const value = resources[key];
    if (!value) return [];
    const hasExpected = valid(value.expected_bytes);
    const hasLower = valid(value.lower_bytes);
    const hasUpper = valid(value.upper_bytes);
    if (!hasExpected && !hasLower && !hasUpper) return [];
    let summary: string;
    if (hasExpected && hasUpper && value.upper_bytes !== value.expected_bytes) {
      summary = `${formatMiB(value.expected_bytes!)} – ${formatMiB(value.upper_bytes!)}`;
    } else if (hasExpected) {
      summary = formatMiB(value.expected_bytes!);
    } else if (hasLower && hasUpper && value.lower_bytes !== value.upper_bytes) {
      summary = `${formatMiB(value.lower_bytes!)} – ${formatMiB(value.upper_bytes!)}`;
    } else if (hasUpper) {
      summary = formatMiB(value.upper_bytes!);
    } else {
      summary = formatMiB(value.lower_bytes!);
    }
    return [[labels[key], summary]];
  });
}
