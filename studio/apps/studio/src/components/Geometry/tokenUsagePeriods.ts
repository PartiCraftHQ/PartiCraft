export type TokenUsagePeriod = 'hour' | 'day' | 'month';

const buckets = { hour: 24, day: 30, month: 12 } as const;

export function tokenUsageBoundaries(period: TokenUsagePeriod, page: number, now: Date) {
  const start = new Date(now);
  if (period === 'hour') {
    start.setTime(
      now.getTime() - now.getMinutes() * 60_000 - now.getSeconds() * 1_000 - now.getMilliseconds()
    );
  }
  if (period !== 'hour') start.setHours(0, 0, 0, 0);
  if (period === 'month') start.setDate(1);

  return Array.from({ length: buckets[period] + 1 }, (_, index) => {
    const offset = index + 1 - (page + 1) * buckets[period];
    const boundary = new Date(start);
    if (period === 'hour') boundary.setTime(start.getTime() + offset * 3_600_000);
    if (period === 'day') boundary.setDate(start.getDate() + offset);
    if (period === 'month') boundary.setMonth(start.getMonth() + offset);
    return Math.floor(boundary.getTime() / 1000);
  });
}
