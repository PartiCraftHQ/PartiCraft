import type { ProjectRecord } from '../projects/types';
import type { JobPage, JobQuery, ManagedJob } from './types';

export interface JobsPageSnapshot {
  projects: ProjectRecord[];
  titles: Record<string, string>;
  page?: JobPage;
  active?: ManagedJob[];
}

const MAX_QUERY_CACHE_ENTRIES = 24;

let cachedProjects: ProjectRecord[] = [];
let cachedTitles: Record<string, string> = {};
const cachedPages = new Map<string, JobPage>();
const cachedActive = new Map<string, ManagedJob[]>();

export function jobsQueryCacheKey(query: JobQuery): string {
  return JSON.stringify({
    q: query.q ?? '',
    projectId: query.projectId ?? '',
    backend: query.backend ?? '',
    status: query.status ?? '',
    since: query.since ?? '',
    until: query.until ?? '',
    archived: query.archived ?? '',
    sort: query.sort ?? 'created_at',
    offset: query.offset ?? 0,
  });
}

export function readJobsPageCache(query: JobQuery): JobsPageSnapshot {
  const key = jobsQueryCacheKey(query);
  return {
    projects: cachedProjects,
    titles: cachedTitles,
    page: cachedPages.get(key),
    active: cachedActive.get(key),
  };
}

export function writeJobsPageProjects(projects: ProjectRecord[]): void {
  cachedProjects = projects;
}

export function writeJobsPageTitles(titles: Record<string, string>): void {
  cachedTitles = titles;
}

export function writeJobsPageHistory(query: JobQuery, page: JobPage): void {
  const key = jobsQueryCacheKey(query);
  if (cachedPages.size >= MAX_QUERY_CACHE_ENTRIES && !cachedPages.has(key)) {
    const oldest = cachedPages.keys().next().value;
    if (oldest !== undefined) cachedPages.delete(oldest);
  }
  cachedPages.set(key, page);
}

export function writeJobsPageActive(query: JobQuery, active: ManagedJob[]): void {
  const key = jobsQueryCacheKey(query);
  if (cachedActive.size >= MAX_QUERY_CACHE_ENTRIES && !cachedActive.has(key)) {
    const oldest = cachedActive.keys().next().value;
    if (oldest !== undefined) cachedActive.delete(oldest);
  }
  cachedActive.set(key, active);
}

export function clearJobsPageCache(): void {
  cachedProjects = [];
  cachedTitles = {};
  cachedPages.clear();
  cachedActive.clear();
}
