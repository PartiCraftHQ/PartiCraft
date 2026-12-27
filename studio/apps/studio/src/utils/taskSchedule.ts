import cronstrue from 'cronstrue/i18n';

export const ONCE_SCHEDULE_PREFIX = '@once ';

export function onceScheduleDate(value: string): Date | null {
  if (!value.startsWith(ONCE_SCHEDULE_PREFIX)) return null;
  const date = new Date(value.slice(ONCE_SCHEDULE_PREFIX.length));
  return Number.isNaN(date.getTime()) ? null : date;
}

export function dateTimeInputValue(date: Date): string {
  const part = (value: number) => String(value).padStart(2, '0');
  return `${date.getFullYear()}-${part(date.getMonth() + 1)}-${part(date.getDate())}T${part(date.getHours())}:${part(date.getMinutes())}`;
}

/** Reject nonexistent local times, including daylight-saving clock jumps. */
export function localScheduleDate(value: string): Date | null {
  if (!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/.test(value)) return null;
  const date = new Date(value);
  return !Number.isNaN(date.getTime()) && dateTimeInputValue(date) === value ? date : null;
}

export function oneTimeSchedule(value: string, now = Date.now()): string | null {
  const date = localScheduleDate(value);
  return date && date.getTime() > now ? `${ONCE_SCHEDULE_PREFIX}${date.toISOString()}` : null;
}

export function describeTaskSchedule(value: string, locale: string): string {
  const once = onceScheduleDate(value);
  if (once) return formatTaskDateTime(once, locale);
  const language = locale.toLowerCase().startsWith('zh')
    ? /tw|hk|hant/i.test(locale)
      ? 'zh_TW'
      : 'zh_CN'
    : locale.split('-')[0];
  try {
    return cronstrue.toString(value, { locale: language, use24HourTimeFormat: true });
  } catch {
    return '';
  }
}

export function hasAttemptedOnce(job: { cron: string; lastRun?: string | null }): boolean {
  return onceScheduleDate(job.cron) !== null && !!job.lastRun;
}

export function formatTaskDateTime(
  value: string | Date | null | undefined,
  locale: string
): string {
  const date = typeof value === 'string' ? new Date(value) : value;
  return date && !Number.isNaN(date.getTime())
    ? new Intl.DateTimeFormat(locale, { dateStyle: 'medium', timeStyle: 'short' }).format(date)
    : '—';
}
