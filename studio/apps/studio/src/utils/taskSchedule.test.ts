import { describe, it, expect } from 'vitest';
import {
  dateTimeInputValue,
  localScheduleDate,
  oneTimeSchedule,
  onceScheduleDate,
  describeTaskSchedule,
  formatTaskDateTime,
  hasAttemptedOnce,
} from './taskSchedule';

describe('scheduled task time boundaries', () => {
  it('roundtrips the selected local wall time into an absolute once-only timestamp', () => {
    const value = '2098-11-06T09:35';
    const schedule = oneTimeSchedule(value)!;
    expect(schedule).toBe(`@once ${new Date(value).toISOString()}`);
    expect(dateTimeInputValue(onceScheduleDate(schedule)!)).toBe(value);
  });
  it('rejects impossible dates, missing times and past timestamps', () => {
    expect(localScheduleDate('2030-02-30T10:00')).toBeNull();
    expect(localScheduleDate('2030-02-20')).toBeNull();
    expect(oneTimeSchedule('2000-01-01T00:00')).toBeNull();
  });
  it('interprets an explicit timezone without converting it to a recurring local clock time', () => {
    expect(onceScheduleDate('@once 2098-11-06T09:35:00+08:00')?.toISOString()).toBe(
      '2098-11-06T01:35:00.000Z'
    );
    expect(onceScheduleDate('0 35 9 * * *')).toBeNull();
    expect(onceScheduleDate('@once invalid')).toBeNull();
  });
  it('describes recurrence in the UI locale and never displays an unparsed expression', () => {
    expect(describeTaskSchedule('0 0 9 * * *', 'zh-CN')).not.toMatch(/[A-Za-z]/);
    expect(describeTaskSchedule('invalid schedule', 'zh-CN')).toBe('');
    expect(describeTaskSchedule('0 0 9 * * *', 'en-US')).toContain('09:00');
  });
  it('distinguishes a consumed single task from an ordinary recurring task', () => {
    expect(
      hasAttemptedOnce({ cron: '@once 2098-11-06T01:35:00Z', lastRun: '2098-11-06T01:35:00Z' })
    ).toBe(true);
    expect(hasAttemptedOnce({ cron: '0 0 9 * * *', lastRun: '2098-11-06T01:35:00Z' })).toBe(false);
  });
  it('formats task history dates in the UI language with a neutral missing value', () => {
    expect(formatTaskDateTime('2098-11-06T01:35:00Z', 'zh-CN')).not.toMatch(/[A-Za-z]/);
    expect(formatTaskDateTime(undefined, 'zh-CN')).toBe('—');
    expect(formatTaskDateTime('invalid', 'en-US')).toBe('—');
  });
});
