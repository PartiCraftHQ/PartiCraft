import { cleanup, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { IntlTestWrapper } from '../../i18n/test-utils';
import { acpListSessions } from '../../acp/sessions';
import SessionListView from './SessionListView';

vi.mock('../../acp/sessions', async (importOriginal) => ({
  ...await importOriginal<typeof import('../../acp/sessions')>(),
  acpListSessions: vi.fn(),
}));
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  localStorage.clear();
});

it('lists existing conversations together without exposing an ACP filter or badge', async () => {
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} });
  localStorage.setItem('sessions_include_acp', 'false');
  vi.mocked(acpListSessions).mockResolvedValue({
    sessions: (['user', 'acp'] as const).map((sessionType) => ({
      id: sessionType,
      name: `${sessionType} conversation`,
      sessionType,
      createdAt: new Date().toISOString(),
      updatedAt: new Date().toISOString(),
      workingDir: '/qa',
      messageCount: 2,
    })),
    nextCursor: null,
  });
  render(<SessionListView onSelectSession={vi.fn()} />, { wrapper: IntlTestWrapper });
  await waitFor(() => expect(screen.getByText('acp conversation')).toBeVisible());
  expect(screen.getByText('user conversation')).toBeVisible();
  expect(acpListSessions).toHaveBeenCalledWith(undefined, { keyword: '', includeAcp: true });
  expect(screen.queryByRole('switch')).not.toBeInTheDocument();
  expect(screen.queryByText('Include ACP sessions')).not.toBeInTheDocument();
  expect(screen.queryByText('ACP')).not.toBeInTheDocument();
});
