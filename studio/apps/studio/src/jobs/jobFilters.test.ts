import { expect, it } from 'vitest';
import { readJobFilters } from './jobFilters';

it.each(['null', '[]', 'bad-json', '{"since":"bad date","offset":-1,"backend":"removed"}'])(
  'ignores invalid saved filters: %s',
  (raw) => {
    expect(readJobFilters(raw)).toEqual({});
  }
);
it('normalizes timestamps and restores valid filters without arbitrary API parameters', () => {
  expect(
    readJobFilters(
      JSON.stringify({
        since: '2026-10-06T00:00:00+08:00',
        offset: 41,
        backend: 'mpm',
        projectId: 'project-1',
        sort: 'finished_at',
        limit: 99999,
      })
    )
  ).toEqual({
    since: '2026-10-05T16:00:00.000Z',
    offset: 40,
    backend: 'mpm',
    projectId: 'project-1',
    sort: 'finished_at',
  });
  expect(readJobFilters(JSON.stringify({ status: 'paused' }))).toEqual({ status: 'paused' });
});
