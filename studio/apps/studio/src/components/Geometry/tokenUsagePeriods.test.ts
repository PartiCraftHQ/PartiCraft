import { expect, it } from 'vitest';
import { tokenUsageBoundaries } from './tokenUsagePeriods';

const now = new Date(2026, 10, 14, 16, 48, 11);
const seconds = (date: Date) => date.getTime() / 1000;

it('uses local calendar boundaries and pages without overlap', () => {
  const hours = tokenUsageBoundaries('hour', 0, now);
  expect(hours).toHaveLength(25);
  expect(hours.at(-2)).toBe(seconds(new Date(2026, 10, 14, 16)));
  expect(hours.at(-1)).toBe(seconds(new Date(2026, 10, 14, 17)));
  const days = tokenUsageBoundaries('day', 0, now);
  expect(days).toHaveLength(31);
  expect(days.at(-1)).toBe(seconds(new Date(2026, 10, 15)));
  const months = tokenUsageBoundaries('month', 0, now);
  expect(months).toHaveLength(13);
  expect(months.at(-1)).toBe(seconds(new Date(2026, 11, 1)));
  for (const period of ['hour', 'day', 'month'] as const) {
    expect(tokenUsageBoundaries(period, 1, now).at(-1)).toBe(
      tokenUsageBoundaries(period, 0, now)[0]
    );
  }
});
