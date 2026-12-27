import type { JobQuery } from './types';

/** Preferences are untrusted and may outlive projects or older UI versions. */
export function readJobFilters(raw: string | null): JobQuery {
  try {
    const value = JSON.parse(raw ?? '{}');
    if (!value || typeof value !== 'object') return {};
    const query: JobQuery = {};
    for (const name of ['q', 'projectId'] as const)
      if (typeof value[name] === 'string') query[name] = value[name];
    for (const name of ['since', 'until'] as const)
      if (typeof value[name] === 'string' && Number.isFinite(Date.parse(value[name])))
        query[name] = new Date(value[name]).toISOString();
    if (['mpm', 'compute'].includes(value.backend)) query.backend = value.backend;
    if (['paused', 'completed', 'failed', 'cancelled', 'interrupted'].includes(value.status))
      query.status = value.status;
    if (['all', 'true', 'false'].includes(value.archived)) query.archived = value.archived;
    if (['created_at', 'finished_at'].includes(value.sort)) query.sort = value.sort;
    if (Number.isSafeInteger(value.offset) && value.offset >= 0 && value.offset <= 100000)
      query.offset = Math.floor(value.offset / 20) * 20;
    return query;
  } catch {
    return {};
  }
}
