import { afterEach, expect, it, vi } from 'vitest';
import { groupSessionsByDate } from './dateUtils';
import type { SessionListItem } from '../acp/sessions';

afterEach(() => vi.useRealTimers());
const session = (id: string, updatedAt: string) => ({
  id, name: id, workingDir: '/qa', createdAt: updatedAt, updatedAt, messageCount: 1,
}) as SessionListItem;

it('uses the selected interface locale for relative days and calendar dates without changing order', () => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date(2026, 10, 6, 12));
  const sessions = [
    session('old', new Date(2025, 10, 4, 12).toISOString()),
    session('today', new Date(2026, 10, 6, 10).toISOString()),
    session('yesterday', new Date(2026, 10, 5, 10).toISOString()),
    session('earlier', new Date(2026, 10, 3, 10).toISOString()),
  ];
  const groups = groupSessionsByDate(sessions, 'zh-CN');
  expect(groups.map((g) => g.sessions[0].id)).toEqual(['today', 'yesterday', 'earlier', 'old']);
  expect(groups.map((g) => g.label)).toEqual([
    '今天', '昨天',
    new Date(2026, 10, 3).toLocaleDateString('zh-CN', { weekday: 'long', month: 'long', day: 'numeric' }),
    new Date(2025, 10, 4).toLocaleDateString('zh-CN', { month: 'long', day: 'numeric', year: 'numeric' }),
  ]);
  expect(groupSessionsByDate(sessions, 'ja')[0].label).toBe('今日');
});
