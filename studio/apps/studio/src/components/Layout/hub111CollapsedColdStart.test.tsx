import { act, cleanup, fireEvent, render, renderHook, screen, within } from '@testing-library/react';
import { createMemoryRouter, RouterProvider } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ReactNode } from 'react';
import { IntlTestWrapper } from '../../i18n/test-utils';
import { useNavigationSessions } from '../../hooks/useNavigationSessions';
import { CollapsedNavigationRail } from './CollapsedNavigationRail';
import type { SessionListItem } from '../../acp/sessions';

const acpMocks = vi.hoisted(() => ({
  acpListRecentSessions: vi.fn(),
  acpGetSessionListItem: vi.fn(),
}));

vi.mock('../../acp/sessions', () => ({
  acpListRecentSessions: acpMocks.acpListRecentSessions,
  acpGetSessionListItem: acpMocks.acpGetSessionListItem,
}));

vi.mock('../../contexts/ChatContext', () => ({
  useChatContext: () => ({ chat: undefined }),
}));

vi.mock('../../acp/sessionLifecycle', () => ({
  captureSessionLifecycle: () => 1,
  isCurrentSessionLifecycle: () => true,
}));

const sampleSessions: SessionListItem[] = [
  {
    id: 'sess-cold-1',
    name: 'Shield tunnel excavation',
    workingDir: 'F:/qa/tunnel',
    createdAt: '2026-12-20T08:00:00Z',
    updatedAt: '2026-12-20T09:00:00Z',
    messageCount: 4,
  },
];

function makeRouterWrapper() {
  return function Wrapper({ children }: { children: ReactNode }) {
    const router = createMemoryRouter([{ path: '*', element: <>{children}</> }], {
      initialEntries: ['/'],
    });
    return (
      <IntlTestWrapper>
        <RouterProvider router={router} />
      </IntlTestWrapper>
    );
  };
}

describe('HUB-111: Collapsed sidebar cold-start session loading & flyout loading state', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  afterEach(() => {
    vi.useRealTimers();
    cleanup();
  });

  it('fetches sessions unconditionally on mount and retries when cold-start ACP handshake fails initially', async () => {
    vi.useFakeTimers();
    acpMocks.acpListRecentSessions
      .mockRejectedValueOnce(new Error('ACP connecting'))
      .mockResolvedValueOnce(sampleSessions);

    const { result } = renderHook(() => useNavigationSessions(), {
      wrapper: makeRouterWrapper(),
    });

    // Initial mount fires immediately and keeps loading=true while scheduling retry
    expect(acpMocks.acpListRecentSessions).toHaveBeenCalledTimes(1);
    await act(async () => {
      await Promise.resolve();
    });
    expect(result.current.isLoadingSessions).toBe(true);
    expect(result.current.recentSessions).toHaveLength(0);

    // 400ms backoff retry succeeds and populates project sessions
    await act(async () => {
      await vi.advanceTimersByTimeAsync(450);
    });

    expect(acpMocks.acpListRecentSessions).toHaveBeenCalledTimes(2);
    expect(result.current.isLoadingSessions).toBe(false);
    expect(result.current.hasLoadedSessions).toBe(true);
    expect(result.current.recentSessions).toHaveLength(1);
    expect(result.current.recentSessionsByProject[0]?.sessions[0]?.id).toBe('sess-cold-1');
  });

  it('retries on window focus if all initial cold-start retries fail', async () => {
    vi.useFakeTimers();
    acpMocks.acpListRecentSessions
      .mockRejectedValueOnce(new Error('booting 1'))
      .mockRejectedValueOnce(new Error('booting 2'))
      .mockRejectedValueOnce(new Error('booting 3'))
      .mockResolvedValueOnce(sampleSessions);

    const { result } = renderHook(() => useNavigationSessions(), {
      wrapper: makeRouterWrapper(),
    });

    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000);
    });
    expect(acpMocks.acpListRecentSessions).toHaveBeenCalledTimes(3);
    expect(result.current.isLoadingSessions).toBe(false);
    expect(result.current.hasLoadedSessions).toBe(false);

    // Window focus triggers fallback fetch
    await act(async () => {
      window.dispatchEvent(new Event('focus'));
      await Promise.resolve();
    });

    expect(acpMocks.acpListRecentSessions).toHaveBeenCalledTimes(4);
    expect(result.current.hasLoadedSessions).toBe(true);
    expect(result.current.recentSessions).toHaveLength(1);
  });

  it('shows shimmer loading state instead of emptyProject when hovering collapsed project capsule before sessions load', () => {
    const onRequestSessionsLoad = vi.fn();
    const baseProps = {
      visibleItems: [],
      isActive: () => false,
      onNavClick: vi.fn(),
      projectGroups: [
        {
          path: 'F:/qa/tunnel',
          label: 'Tunnel Study',
          sessions: [],
          lastActivityAt: '2026-12-20T09:00:00Z',
        },
      ],
      temporarySessions: [],
      collapsedProjects: new Set<string>(),
      onToggleProjectCollapsed: vi.fn(),
      isTemporaryExpanded: true,
      onToggleTemporaryExpanded: vi.fn(),
      sessionStatuses: new Map(),
      sessionOrg: { pinnedIds: [], archivedIds: [], unreadIds: [] },
      onSelectProjectSession: vi.fn(),
      onSelectTemporarySession: vi.fn(),
      activeJobCount: 0,
      onOpenSettings: vi.fn(),
      isSettingsActive: false,
      onRequestSessionsLoad,
      labels: {
        untitledSession: 'Untitled session',
        statusStreaming: 'Streaming',
        statusError: 'Error',
        statusUnread: 'Unread',
        statusIdle: 'Idle',
        temporaryChats: 'Temporary chats',
        emptyProject: 'No chats in this project',
        loadingChats: 'Loading chats…',
        noChats: 'No recent chats',
        accountTitle: 'Account',
        accountSubtitle: 'Local',
        dashboard: 'Dashboard',
        settings: 'Settings',
      },
    };

    const { rerender } = render(
      <IntlTestWrapper>
        <CollapsedNavigationRail {...baseProps} isLoadingSessions={true} />
      </IntlTestWrapper>
    );

    const folderBtn = screen.getByTestId('rail-project-folder-button');
    fireEvent.mouseEnter(folderBtn);
    expect(onRequestSessionsLoad).toHaveBeenCalledTimes(1);

    const flyout = screen.getByTestId('rail-flyout');
    const loadingEl = within(flyout).getByTestId('rail-flyout-loading');
    expect(loadingEl).toHaveTextContent('Loading chats…');
    expect(loadingEl.querySelector('.pc-text-shimmer')).not.toBeNull();
    expect(within(flyout).queryByText('No chats in this project')).not.toBeInTheDocument();

    // Once sessions finish loading with actual chats, flyout displays them
    rerender(
      <IntlTestWrapper>
        <CollapsedNavigationRail
          {...baseProps}
          isLoadingSessions={false}
          projectGroups={[
            {
              ...baseProps.projectGroups[0]!,
              sessions: sampleSessions,
            },
          ]}
        />
      </IntlTestWrapper>
    );
    expect(within(screen.getByTestId('rail-flyout')).getByText('Shield tunnel excavation')).toBeVisible();
  });
});
