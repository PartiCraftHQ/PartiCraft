import type { ScheduledJobDto } from '@tianix/agent-client';

/** Keep generated identifiers and filesystem details out of visible schedule names. */
export function displayScheduleName(job: ScheduledJobDto, fallback: string): string {
  if (job.title?.trim()) return job.title.trim();
  const source = typeof job.source === 'string' ? job.source.trim() : '';
  if (
    source &&
    !/[\\/]/.test(source) &&
    !/^[a-z]+:\/\//i.test(source) &&
    !/^[a-f0-9-]{12,}$/i.test(source) &&
    !/\.(yaml|yml|json)$/i.test(source)
  ) {
    return source;
  }
  return fallback;
}
