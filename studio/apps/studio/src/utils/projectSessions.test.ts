import { expect, it } from 'vitest';
import type { SessionListItem } from '../acp/sessions';
import { groupSessionsByProject } from './projectSessions';

const session = (
  id: string,
  createdAt: string,
  updatedAt: string,
  root = 'F:/projects/model'
): SessionListItem => ({
  id,
  name: id,
  workingDir: `${root}/conversations/${id}`,
  createdAt,
  updatedAt,
  messageCount: 1,
});

it('keeps sidebar rows and projects fixed when background tasks update their activity', () => {
  const sessions = [
    session('older', '2026-10-27', '2026-10-29'),
    session('newer', '2026-10-28', '2026-10-28'),
    session('elsewhere', '2026-10-26', '2026-10-30', 'F:/projects/other'),
  ];
  const before = groupSessionsByProject(sessions, 'created');
  const after = groupSessionsByProject(
    sessions.map((s) => ({ ...s, updatedAt: s.id === 'older' ? '2026-11-01' : s.updatedAt })),
    'created'
  );
  expect(before.map((g) => g.path)).toEqual(['F:/projects/model', 'F:/projects/other']);
  expect(before[0].sessions.map((s) => s.id)).toEqual(['newer', 'older']);
  expect(after.map((g) => [g.path, g.sessions.map((s) => s.id)])).toEqual(
    before.map((g) => [g.path, g.sessions.map((s) => s.id)])
  );
  expect(after[0].lastActivityAt).toBe('2026-11-01');
});

it('retains activity order by default for the separate history view', () => {
  const groups = groupSessionsByProject([
    session('newer', '2026-10-28', '2026-10-28'),
    session('older', '2026-10-27', '2026-10-29'),
  ]);
  expect(groups[0].sessions.map((s) => s.id)).toEqual(['older', 'newer']);
});
