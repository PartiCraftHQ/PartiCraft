import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { IntlTestWrapper } from '../../i18n/test-utils';
import { clearJobsPageCache } from '../../jobs/jobsPageCache';
import type { JobQuery, ManagedJob } from '../../jobs/types';
import JobsPage from './JobsPage';

const mocks = vi.hoisted(() => ({
  params: new URLSearchParams(),
  update: { active_count: 0, connected: true, completed: [] },
  navigate: vi.fn(),
}));

vi.mock('react-router', () => ({
  useNavigate: () => mocks.navigate,
  useSearchParams: () => [mocks.params],
}));
vi.mock('../../jobs/useJobUpdates', () => ({ useJobUpdates: () => mocks.update }));
vi.mock('../../acp/sessions', () => ({ acpListSessions: async () => ({ sessions: [] }) }));

const cachedJob: ManagedJob = {
  backend: 'mpm',
  job_id: 'job-swr-1',
  title: 'Cached Dam Break Case',
  status: 'completed',
  solver_name: 'MPM',
  available_actions: ['metadata', 'retry'],
  created_at: '2026-10-06T00:00:00Z',
};

describe('JobsPage SWR instant-open cache', () => {
  beforeEach(() => {
    clearJobsPageCache();
    localStorage.clear();
    mocks.update = { active_count: 0, connected: true, completed: [] };
  });

  afterEach(() => {
    cleanup();
    clearJobsPageCache();
  });

  it('hydrates cached job rows synchronously on remount before IPC resolves', async () => {
    const listMock = vi.fn(async (query: JobQuery) => ({
      jobs: query.status === 'active' ? [] : [cachedJob],
      total: query.status === 'active' ? 0 : 1,
      active_count: 0,
    }));
    Object.assign(window.electron, {
      projects: { list: vi.fn(async () => ({ projects: [] })) },
      jobs: {
        list: listMock,
        detail: vi.fn(async () => cachedJob),
        action: vi.fn(async () => ({})),
      },
    });

    const firstRender = render(<JobsPage />, { wrapper: IntlTestWrapper });
    expect(await screen.findByText('Cached Dam Break Case')).toBeVisible();
    firstRender.unmount();

    // Simulate a slow/pending IPC on remount — cached data must render synchronously on frame 0
    Object.assign(window.electron, {
      projects: { list: vi.fn(() => new Promise(() => {})) },
      jobs: {
        list: vi.fn(() => new Promise(() => {})),
        detail: vi.fn(() => new Promise(() => {})),
        action: vi.fn(async () => ({})),
      },
    });

    render(<JobsPage />, { wrapper: IntlTestWrapper });
    expect(screen.getByText('Cached Dam Break Case')).toBeVisible();
  });
});
