import type { ManagedJob } from './types';

type JobProgressLike = Pick<ManagedJob, 'status' | 'progress' | 'progress_phase' | 'progress_diagnostics'>;

export function isEquilibrating(
  job: Pick<ManagedJob, 'status' | 'progress_phase' | 'progress_diagnostics'>
): boolean {
  return (
    job.status === 'running' &&
    (job.progress_phase === 'equilibrating' ||
      job.progress_diagnostics?.native_stage === 'equilibrating')
  );
}

export function equilibriumTimeQuantity(
  d?: ManagedJob['progress_diagnostics'] | null
): { value: number; unit: string } | null {
  if (!d) return null;
  if (d.equilibrium_time && Number.isFinite(d.equilibrium_time.value)) return d.equilibrium_time;
  if (typeof d.equilibrium_time_s === 'number' && Number.isFinite(d.equilibrium_time_s)) {
    return { value: d.equilibrium_time_s, unit: 's' };
  }
  return null;
}

export function equilibriumTotalTimeQuantity(
  d?: ManagedJob['progress_diagnostics'] | null
): { value: number; unit: string } | null {
  if (!d) return null;
  if (d.equilibrium_total_time && Number.isFinite(d.equilibrium_total_time.value)) {
    return d.equilibrium_total_time;
  }
  if (typeof d.equilibrium_end_s === 'number' && Number.isFinite(d.equilibrium_end_s)) {
    return { value: d.equilibrium_end_s, unit: 's' };
  }
  return null;
}

export function equilibriumTimeStepQuantity(
  d?: ManagedJob['progress_diagnostics'] | null
): { value: number; unit: string } | null {
  if (!d) return null;
  if (d.equilibrium_time_step && Number.isFinite(d.equilibrium_time_step.value)) {
    return d.equilibrium_time_step;
  }
  if (typeof d.equilibrium_dt_s === 'number' && Number.isFinite(d.equilibrium_dt_s)) {
    return { value: d.equilibrium_dt_s, unit: 's' };
  }
  return null;
}

export function equilibriumMaxRmsSpeed(
  d?: ManagedJob['progress_diagnostics'] | null
): number | undefined {
  if (!d) return undefined;
  if (
    typeof d.equilibrium_max_rms_speed_m_s === 'number' &&
    Number.isFinite(d.equilibrium_max_rms_speed_m_s)
  ) {
    return d.equilibrium_max_rms_speed_m_s;
  }
  const raw = d.equilibrium_rms_speeds_m_s;
  if (!raw) return undefined;
  const values: number[] = Array.isArray(raw)
    ? raw.filter((v): v is number => typeof v === 'number' && Number.isFinite(v))
    : typeof raw === 'object'
      ? Object.values(raw).filter((v): v is number => typeof v === 'number' && Number.isFinite(v))
      : [];
  if (values.length === 0) return undefined;
  return Math.max(...values);
}

export function formatRmsSpeed(
  value?: number | number[] | Record<string, number> | ManagedJob['progress_diagnostics'] | null
): string {
  let speed: number | undefined;
  if (typeof value === 'number') {
    speed = Number.isFinite(value) ? value : undefined;
  } else if (Array.isArray(value)) {
    const nums = value.filter((v): v is number => typeof v === 'number' && Number.isFinite(v));
    speed = nums.length > 0 ? Math.max(...nums) : undefined;
  } else if (value && typeof value === 'object') {
    if (
      'equilibrium_max_rms_speed_m_s' in value ||
      'equilibrium_rms_speeds_m_s' in value ||
      'native_stage' in value ||
      'equilibrium_step' in value ||
      'equilibrium_time_s' in value ||
      'equilibrium_time' in value
    ) {
      speed = equilibriumMaxRmsSpeed(value as ManagedJob['progress_diagnostics']);
    } else {
      const nums = Object.values(value).filter(
        (v): v is number => typeof v === 'number' && Number.isFinite(v)
      );
      speed = nums.length > 0 ? Math.max(...nums) : undefined;
    }
  }
  if (speed === undefined) return '—';
  if (speed === 0) return '0 m/s';
  if (Math.abs(speed) >= 1e-2 && Math.abs(speed) < 1e4) {
    return `${Number(speed.toPrecision(3))} m/s`;
  }
  return `${speed.toExponential(2)} m/s`;
}

export function progressPercent(job: JobProgressLike): number | undefined {
  if (job.status === 'completed' || job.status === 'succeeded') return 100;
  if (job.status === 'finalizing' || job.progress_phase === 'finalizing') return undefined;
  if (isEquilibrating(job)) {
    const d = job.progress_diagnostics;
    const eqTime = equilibriumTimeQuantity(d);
    const eqTotal = equilibriumTotalTimeQuantity(d);
    const rawFrac =
      typeof d?.equilibrium_fraction === 'number' && Number.isFinite(d.equilibrium_fraction)
        ? d.equilibrium_fraction
        : typeof d?.equilibrium_progress_fraction === 'number' &&
            Number.isFinite(d.equilibrium_progress_fraction)
          ? d.equilibrium_progress_fraction
          : eqTime && eqTotal && eqTotal.value > 0
            ? eqTime.value / eqTotal.value
            : undefined;
    if (rawFrac === undefined) return undefined;
    if (rawFrac > 0 && rawFrac < 0.001) return rawFrac * 100;
    return Math.min(99.9, Math.max(0, Math.round(rawFrac * 1000) / 10));
  }
  if (job.progress == null || !Number.isFinite(job.progress)) return undefined;
  if (job.progress > 0 && job.progress < 0.001) return job.progress * 100;
  return Math.min(99.9, Math.max(0, Math.round(job.progress * 1000) / 10));
}

export function duration(seconds?: number | null): string {
  if (seconds == null || !Number.isFinite(seconds) || seconds < 0) return '—';
  const s = Math.floor(seconds);
  return [Math.floor(s / 3600), Math.floor(s / 60) % 60, s % 60]
    .map((n) => String(n).padStart(2, '0'))
    .join(':');
}

export function quantity(value?: { value: number; unit: string } | null): string {
  if (!value || !Number.isFinite(value.value)) return '—';
  return `${Number(value.value.toPrecision(5))} ${value.unit}`;
}
