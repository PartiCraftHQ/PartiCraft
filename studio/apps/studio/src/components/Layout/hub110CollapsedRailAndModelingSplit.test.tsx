import type { ReactNode } from 'react';
import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { createMemoryRouter, RouterProvider } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { IntlTestWrapper } from '../../i18n/test-utils';
import { acpChatSessionActions as actions } from '../../acp/chatSessionStore';
import { ChatState } from '../../types/chatState';
import { AppEvents } from '../../constants/events';
import { NAV_DIMENSIONS } from './constants';
import { useProviderAccounts } from '../../acp/providerAccounts';
import { AppLayout } from './AppLayout';

vi.mock('../../acp/providerAccounts', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../acp/providerAccounts')>()),
  useProviderAccounts: vi.fn(() => ({})),
}));

const mockState = vi.hoisted(() => {
  const project = {
    id: 'proj-dam',
    name: 'Dam Break Study',
    rootPath: 'F:/qa/dam-break',
    createdAt: '2026-12-01T00:00:00Z',
    updatedAt: '2026-12-01T00:00:00Z',
  };
  const tempPath = 'F:/qa/temp-store';
  const projectSessions = [
    {
      id: 'sess-proj-1',
      name: 'Octree mesh setup',
      workingDir: project.rootPath,
      createdAt: '2026-12-01T01:00:00Z',
      updatedAt: '2026-12-01T01:00:00Z',
      messageCount: 3,
    },
    {
      id: 'sess-proj-2',
      name: 'Water column impact',
      workingDir: project.rootPath,
      createdAt: '2026-12-01T02:00:00Z',
      updatedAt: '2026-12-01T02:00:00Z',
      messageCount: 5,
    },
  ];
  const tempSessions = [
    {
      id: 'sess-temp-1',
      name: 'Quick material check',
      workingDir: tempPath,
      createdAt: '2026-12-01T03:00:00Z',
      updatedAt: '2026-12-01T03:00:00Z',
      messageCount: 2,
    },
    {
      id: 'sess-temp-2',
      name: 'Scratch CAD probe',
      workingDir: tempPath,
      createdAt: '2026-12-01T04:00:00Z',
      updatedAt: '2026-12-01T04:00:00Z',
      messageCount: 1,
    },
  ];
  return {
    project,
    tempPath,
    projectSessions,
    tempSessions,
    activeSessionId: 'sess-proj-1',
    activeJobCount: 2,
    openSession: vi.fn(),
    navigate: vi.fn(),
    fetchSessions: vi.fn(),
    selectProject: vi.fn(),
    refreshProjects: vi.fn(),
  };
});

vi.mock('../../contexts/ChatContext', () => ({
  useChatContext: () => ({ setChat: vi.fn() }),
}));
vi.mock('../../jobs/useJobNotifications', () => ({ useJobNotifications: () => {} }));
vi.mock('../../jobs/useJobUpdates', () => ({
  useJobUpdates: () => ({ active_count: mockState.activeJobCount }),
}));
vi.mock('../ConfigContext', () => ({
  useConfig: () => ({ extensionsList: [] }),
}));
vi.mock('../../projects/ProjectContext', () => ({
  ProjectProvider: ({ children }: { children: ReactNode }) => children,
  useProject: () => ({
    projects: [mockState.project],
    activeProject: mockState.project,
    selectProject: mockState.selectProject,
    refreshProjects: mockState.refreshProjects,
  }),
}));
vi.mock('../../projects/projectStore', () => ({
  listTemporaryProjects: () => [{ rootPath: mockState.tempPath }],
  ensureProject: vi.fn(async () => mockState.project),
  saveProjectArchive: vi.fn(),
}));
vi.mock('../../hooks/useNavigationSessions', () => ({
  useNavigationSessions: () => ({
    recentSessionsByProject: [
      {
        path: mockState.project.rootPath,
        label: mockState.project.name,
        sessions: mockState.projectSessions,
        lastActivityAt: mockState.project.updatedAt,
      },
      {
        path: mockState.tempPath,
        label: 'Temporary',
        sessions: mockState.tempSessions,
        lastActivityAt: mockState.project.updatedAt,
      },
    ],
    isLoadingSessions: false,
    activeSessionId: mockState.activeSessionId,
    fetchSessions: mockState.fetchSessions,
    handleNavClick: mockState.navigate,
    handleSessionClick: mockState.openSession,
  }),
}));
vi.mock('../../acp/sessions', () => ({
  acpRenameSession: vi.fn(),
  acpDeleteSession: vi.fn(),
  acpListRecentSessions: vi.fn(async () => []),
  acpGetSessionListItem: vi.fn(async () => null),
}));
vi.mock('../../workflow/useWorkflow', () => ({ useWorkflow: () => ({ state: null }) }));
vi.mock('../ChatSessionsContainer', () => ({ default: () => <div>Chat body</div> }));
vi.mock('../Simulation/ParticlePreview', () => ({ ParticlePreview: () => null }));

describe('HUB-110: 42px equal-diameter collapsed rail & Agent 3D modeling auto-layout', () => {
  let rowWidth = 1280;
  let navMeasuredWidth = NAV_DIMENSIONS.NAV_WIDTH;
  const observers: Array<{ callback: () => void }> = [];
  const originalGeometry = window.electron.geometry;

  beforeEach(() => {
    localStorage.clear();
    window.sessionStorage.clear();
    vi.clearAllMocks();
    mockState.activeSessionId = 'sess-proj-1';
    mockState.activeJobCount = 2;
    rowWidth = 1280;
    navMeasuredWidth = NAV_DIMENSIONS.NAV_WIDTH;
    observers.length = 0;

    Object.defineProperty(window, 'innerWidth', {
      configurable: true,
      writable: true,
      value: 1280,
    });

    vi.stubGlobal(
      'ResizeObserver',
      class {
        callback: () => void;
        constructor(callback: () => void) {
          this.callback = callback;
          observers.push({ callback });
        }
        observe() {}
        unobserve() {}
        disconnect() {}
      }
    );

    vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockImplementation(function (
      this: HTMLElement
    ) {
      return this.classList.contains('contents') ? 0 : rowWidth;
    });

    const originalRect = HTMLElement.prototype.getBoundingClientRect;
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (
      this: HTMLElement
    ) {
      if (this.hasAttribute('data-nav-expanded')) {
        const expanded = this.getAttribute('data-nav-expanded') === 'true';
        const width = expanded ? navMeasuredWidth : NAV_DIMENSIONS.RAIL_WIDTH;
        return new window.DOMRect(0, 0, width, 800);
      }
      return originalRect.call(this);
    });

    Object.assign(window.electron, {
      platform: 'win32',
      geometry: {
        resourceHealth: vi.fn(async () => ({
          observed_at: Date.now() / 1000,
          memory: { total_bytes: 64 * 1024 ** 3, available_bytes: 32 * 1024 ** 3 },
          gpus: [
            {
              index: 0,
              used_bytes: 2 * 1024 ** 3,
              available_bytes: 14 * 1024 ** 3,
              total_bytes: 16 * 1024 ** 3,
              utilization: 12,
            },
          ],
          disk: { total_bytes: 500 * 1024 ** 3, available_bytes: 120 * 1024 ** 3, volume: 'F:\\' },
        })),
        cancelTasks: vi.fn(async () => ({ ok: true })),
        resources: vi.fn(),
      },
    });
  });

  afterEach(() => {
    cleanup();
    Object.assign(window.electron, { geometry: originalGeometry });
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  function mountAppLayout(initialEntry = '/pair?resumeSessionId=sess-proj-1') {
    const router = createMemoryRouter(
      [
        {
          element: <AppLayout activeSessions={[]} />,
          children: [
            { path: '/', element: <div>Home</div> },
            { path: '/pair', element: <div>Pair</div> },
            { path: '/jobs', element: <div>Jobs</div> },
            { path: '/sessions', element: <div>Sessions</div> },
            { path: '/schedules', element: <div>Schedules</div> },
            { path: '/settings', element: <div>Settings</div> },
          ],
        },
      ],
      { initialEntries: [initialEntry] }
    );
    const rendered = render(
      <IntlTestWrapper>
        <RouterProvider router={router} />
      </IntlTestWrapper>
    );
    act(() => {
      observers.forEach(({ callback }) => callback());
    });
    return { router, ...rendered };
  }

  it('pairs the signed-in email with its plan in the sidebar', () => {
    vi.mocked(useProviderAccounts).mockReturnValue({
      chatgpt_codex: { email: 'cad@example.org', planBadge: 'pro max' },
    });
    try {
      mountAppLayout();
      const slot = screen.getByTestId('sidebar-account-slot');
      expect(slot).toHaveTextContent('cad@example.org');
      expect(slot).toHaveTextContent('PRO MAX');
    } finally {
      vi.mocked(useProviderAccounts).mockReturnValue({});
    }
  });

  it('starts expanded despite a legacy collapse and keeps manual collapse across sessions', async () => {
    localStorage.setItem('navigation_expanded', 'false');
    localStorage.setItem('navigation_width', '280');
    const { router, unmount } = mountAppLayout();
    expect(screen.queryByTestId('sidebar-collapsed-rail')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Collapse navigation' }));
    await act(async () => {
      await router.navigate('/pair?resumeSessionId=sess-proj-2');
    });
    expect(screen.getByTestId('sidebar-collapsed-rail')).toBeInTheDocument();
    unmount();
    mountAppLayout();
    expect(document.querySelector('[data-nav-expanded]')).toHaveAttribute('data-nav-expanded', 'true');
    expect(localStorage.getItem('navigation_width')).toBe('280');
  });

  it('collapses to a 42px rail with cropped top vortex emblem that expands only on click', () => {
    mountAppLayout();

    const navShell = document.querySelector<HTMLElement>('[data-nav-expanded]')!;
    expect(navShell).toHaveAttribute('data-nav-expanded', 'true');

    // Collapse via top-left toggle
    fireEvent.click(screen.getByRole('button', { name: 'Collapse navigation' }));
    expect(navShell).toHaveAttribute('data-nav-expanded', 'false');
    expect(screen.getByTestId('sidebar-collapsed-rail')).toBeInTheDocument();

    // Top logo mark is cropped cleanly at 22x22 without aspect distortion
    const expandBtn = screen.getByTestId('sidebar-rail-expand-button');
    expect(expandBtn).toHaveAttribute('aria-label', 'Open navigation');
    expect(expandBtn).toHaveAttribute('aria-expanded', 'false');
    const logoMark = within(expandBtn).getByTestId('sidebar-collapsed-logo-mark');
    expect(logoMark).toHaveStyle({ width: '22px', height: '22px' });
    expect(logoMark).toHaveAttribute('viewBox', '0 0 398 381');
    expect(logoMark).toHaveAttribute('preserveAspectRatio', 'xMidYMid meet');
    expect(logoMark.querySelectorAll('path')).toHaveLength(2);

    // Hovering the logo or any rail item must NEVER auto-expand the sidebar
    fireEvent.mouseEnter(expandBtn);
    expect(navShell).toHaveAttribute('data-nav-expanded', 'false');

    // Only clicking the top expand button persistently expands navigation
    fireEvent.click(expandBtn);
    expect(navShell).toHaveAttribute('data-nav-expanded', 'true');
    expect(screen.queryByTestId('sidebar-collapsed-rail')).not.toBeInTheDocument();
  });

  it('renders A1 24px foldable project & dashed temporary capsules with compact active brightness, hover flyouts, and stacked footer', async () => {
    mountAppLayout();
    fireEvent.click(screen.getByRole('button', { name: 'Collapse navigation' }));

    const rail = screen.getByTestId('sidebar-collapsed-rail');
    expect(rail).toBeInTheDocument();

    // Top 4 nav icons + monochrome jobs indicator
    expect(screen.getByTestId('rail-nav-item-home')).toBeInTheDocument();
    expect(screen.getByTestId('rail-nav-item-sessions')).toBeInTheDocument();
    expect(screen.getByTestId('rail-nav-item-jobs')).toBeInTheDocument();
    expect(screen.getByTestId('rail-nav-item-scheduler')).toBeInTheDocument();
    expect(screen.getByTestId('rail-jobs-active-indicator')).toBeInTheDocument();

    // Hovering a nav icon opens right flyout and leaving hides it immediately
    const jobsBtn = screen.getByTestId('rail-nav-item-jobs');
    fireEvent.mouseEnter(jobsBtn);
    expect(screen.getByTestId('rail-flyout')).toHaveAttribute('data-flyout-kind', 'nav');
    fireEvent.mouseLeave(jobsBtn);
    expect(screen.queryByTestId('rail-flyout')).not.toBeInTheDocument();

    // 24px project capsule (w-6 rounded-full) with active dot brighter but NOT oversized
    const projectCapsule = screen.getByTestId('rail-project-capsule');
    expect(projectCapsule).toHaveClass('w-6', 'rounded-full');
    const sessionDots = within(projectCapsule).getAllByTestId('rail-session-dot');
    expect(sessionDots).toHaveLength(2);
    expect(sessionDots[0]).toHaveAttribute('data-active', 'true');
    expect(sessionDots[1]).toHaveAttribute('data-active', 'false');

    const activeGlyph = within(sessionDots[0]).getByTestId('rail-session-dot-glyph');
    const inactiveGlyph = within(sessionDots[1]).getByTestId('rail-session-dot-glyph');
    expect(activeGlyph).toHaveClass('h-[5px]', 'w-[5px]', 'bg-text-primary');
    expect(inactiveGlyph).toHaveClass('h-[4.5px]', 'w-[4.5px]', 'bg-text-primary/25');
    // No white outer card/pill background on the active dot button
    expect(sessionDots[0].className).not.toContain('bg-background-primary');

    const transitions = vi.fn();
    window.addEventListener(AppEvents.SESSION_STATUS_UPDATE, transitions);
    try {
      act(() => {
        actions.setChatState('sess-proj-1', ChatState.Thinking);
        actions.startPromptAttempt('sess-proj-2', 'background');
        for (let i = 0; i < 100; i++) actions.setChatState('sess-proj-2', ChatState.Streaming);
      });
      expect(transitions).toHaveBeenCalledTimes(2);
      expect(activeGlyph).toHaveClass('pc-rail-reply');
      expect(inactiveGlyph).toHaveClass('pc-rail-reply');
      expect(sessionDots[0]).toHaveAttribute('aria-current', 'page');
      expect(sessionDots[1]).not.toHaveAttribute('aria-current');
      act(() => { actions.setChatState('sess-proj-1', ChatState.Idle); });
      expect(activeGlyph).not.toHaveClass('pc-rail-reply');
      expect(inactiveGlyph).toHaveClass('pc-rail-reply');
      expect(sessionDots[0]).toHaveAttribute('aria-current', 'page');
      act(() => { actions.startPromptCancellation('sess-proj-2', 'background'); });
      expect(inactiveGlyph).not.toHaveClass('pc-rail-reply');
    } finally {
      window.removeEventListener(AppEvents.SESSION_STATUS_UPDATE, transitions);
      actions.deleteSnapshot('sess-proj-1');
      actions.deleteSnapshot('sess-proj-2');
    }

    // Hovering a session dot shows session preview flyout; clicking hides it immediately & switches session
    fireEvent.mouseEnter(sessionDots[1]);
    const sessionFlyout = screen.getByTestId('rail-flyout');
    expect(sessionFlyout).toHaveAttribute('data-flyout-kind', 'session');
    expect(sessionFlyout).toHaveTextContent('Dam Break Study');
    expect(sessionFlyout).toHaveTextContent('Water column impact');
    fireEvent.click(sessionDots[1]);
    expect(screen.queryByTestId('rail-flyout')).not.toBeInTheDocument();
    expect(mockState.openSession).toHaveBeenCalledWith('sess-proj-2');

    // Folding the project folder persists to mpm.project-collapse, shows micro-dots & highlights active folder
    act(() => {
      window.dispatchEvent(
        new CustomEvent(AppEvents.SESSION_STATUS_UPDATE, {
          detail: { sessionId: 'sess-proj-2', streamState: 'streaming' },
        })
      );
    });
    const folderBtn = within(projectCapsule).getByTestId('rail-project-folder-button');
    fireEvent.click(folderBtn);
    expect(projectCapsule).toHaveAttribute('data-collapsed', 'true');
    expect(projectCapsule).toHaveClass('bg-background-primary', 'border-border-secondary');
    expect(within(projectCapsule).getByTestId('rail-collapsed-micro-dots')).toBeInTheDocument();
    expect(within(projectCapsule).getByTestId('rail-collapsed-streaming-dot')).toBeInTheDocument();
    expect(JSON.parse(localStorage.getItem('mpm.project-collapse') ?? '[]')).toContain(
      mockState.project.rootPath
    );

    // Hovering folded project folder opens interactive flyout; clicking a session inside switches & hides flyout
    fireEvent.mouseEnter(folderBtn);
    const projectFlyout = screen.getByTestId('rail-flyout');
    expect(projectFlyout).toHaveAttribute('data-flyout-kind', 'project');
    expect(projectFlyout).toHaveTextContent('Dam Break Study');
    const flyoutItems = within(projectFlyout).getAllByTestId('rail-flyout-session-item');
    expect(flyoutItems).toHaveLength(2);
    fireEvent.click(flyoutItems[1]);
    expect(screen.queryByTestId('rail-flyout')).not.toBeInTheDocument();
    expect(mockState.openSession).toHaveBeenLastCalledWith('sess-proj-2');

    // 24px dashed temporary capsule with hollow monochrome ring dots
    const tempCapsule = screen.getByTestId('rail-temporary-capsule');
    expect(tempCapsule).toHaveClass('w-6', 'rounded-full', 'border-dashed');
    const tempDots = within(tempCapsule).getAllByTestId('rail-temp-session-dot');
    expect(tempDots).toHaveLength(2);
    const tempGlyph = within(tempDots[0]).getByTestId('rail-session-dot-glyph');
    expect(tempGlyph).toHaveClass('bg-transparent', 'border-[1.35px]');

    // Bottom 3 icons stacked strictly top-to-bottom: Dashboard -> Settings -> Account (24px circle)
    const footer = screen.getByTestId('sidebar-collapsed-footer');
    const dashboardBtn = within(footer).getByTestId('sidebar-dashboard-button');
    const settingsBtn = within(footer).getByTestId('sidebar-settings-button');
    const accountSlot = within(footer).getByTestId('sidebar-account-slot');
    expect(accountSlot).toHaveClass('h-6', 'w-6', 'rounded-full');

    // Verify strict vertical DOM order: dashboard < settings < account
    expect(
      dashboardBtn.compareDocumentPosition(settingsBtn) & Node.DOCUMENT_POSITION_FOLLOWING
    ).toBeTruthy();
    expect(
      settingsBtn.compareDocumentPosition(accountSlot) & Node.DOCUMENT_POSITION_FOLLOWING
    ).toBeTruthy();

    // Hovering Dashboard opens resources popover to the RIGHT (side="right")
    await act(async () => {
      fireEvent.pointerEnter(dashboardBtn);
    });
    const resourcesDialog = screen.getByRole('dialog', { name: 'Resources' });
    expect(resourcesDialog).toHaveAttribute('data-popover-side', 'right');
  });

  it('auto-collapses sidebar to 42px and adjusts 3D viewport to ~56%:44% when Agent starts 3D modeling, while respecting later manual re-expand', () => {
    mountAppLayout('/pair?resumeSessionId=sess-modeling-1');

    const navShell = document.querySelector<HTMLElement>('[data-nav-expanded]')!;
    const workspace = screen.getByRole('complementary');
    expect(navShell).toHaveAttribute('data-nav-expanded', 'true');
    expect(workspace).toHaveStyle({ width: '0px' });

    // Agent invokes a 3D modeling tool -> auto-collapse sidebar + set workspace to ~56% of post-rail row (1280 - 42 = 1238 -> 693px)
    act(() => {
      window.dispatchEvent(
        new CustomEvent(AppEvents.SESSION_TOOL_STARTED, {
          detail: {
            sessionId: 'sess-modeling-1',
            toolName: 'create_precision_cad_model',
            title: 'Create dam geometry',
          },
        })
      );
    });
    // Simulate ResizeObserver reporting the new 42px rail width
    act(() => {
      observers.forEach(({ callback }) => callback());
    });

    expect(navShell).toHaveAttribute('data-nav-expanded', 'false');
    expect(screen.getByTestId('sidebar-collapsed-rail')).toBeInTheDocument();
    const expectedWidth = Math.round((rowWidth - NAV_DIMENSIONS.RAIL_WIDTH) * 0.56);
    expect(workspace).toHaveStyle({ width: `${expectedWidth}px` });
    expect(expectedWidth).toBeGreaterThan((rowWidth - NAV_DIMENSIONS.RAIL_WIDTH) / 2);

    // User manually re-expands sidebar
    fireEvent.click(screen.getByTestId('sidebar-rail-expand-button'));
    expect(navShell).toHaveAttribute('data-nav-expanded', 'true');

    // Subsequent modeling tool call in the SAME session must NOT hijack user's manual sidebar expansion
    act(() => {
      window.dispatchEvent(
        new CustomEvent(AppEvents.SESSION_TOOL_STARTED, {
          detail: {
            sessionId: 'sess-modeling-1',
            toolName: 'append_precision_cad_feature',
            title: 'Add spillway cut',
          },
        })
      );
    });
    expect(navShell).toHaveAttribute('data-nav-expanded', 'true');
  });

  it('collapses only on a new opening and once per reply across route remounts', () => {
    const sessionId = 'modeling-remount';
    const path = '/pair?resumeSessionId=' + sessionId;
    const emit = (type: AppEvents) => act(() => {
      window.dispatchEvent(new CustomEvent(type, {
        detail: { sessionId, toolName: 'create_precision_cad_model' },
      }));
    });
    const nav = () => document.querySelector('[data-nav-expanded]')!;
    const close = () => fireEvent.click(screen.getByRole('button', { name: 'Collapse simulation workspace' }));
    const first = mountAppLayout(path);
    fireEvent.click(screen.getByRole('button', { name: 'Open simulation workspace' }));
    emit(AppEvents.SESSION_PROMPT_STARTED);
    emit(AppEvents.SESSION_TOOL_STARTED);
    expect(nav()).toHaveAttribute('data-nav-expanded', 'true');
    close();
    emit(AppEvents.SESSION_TOOL_STARTED);
    expect(nav()).toHaveAttribute('data-nav-expanded', 'false');
    fireEvent.click(screen.getByTestId('sidebar-rail-expand-button'));
    close();
    first.unmount();
    mountAppLayout(path);
    emit(AppEvents.SESSION_TOOL_STARTED);
    expect(nav()).toHaveAttribute('data-nav-expanded', 'true');
    close();
    emit(AppEvents.SESSION_PROMPT_FINISHED);
    emit(AppEvents.SESSION_TOOL_STARTED);
    expect(nav()).toHaveAttribute('data-nav-expanded', 'false');
    fireEvent.click(screen.getByTestId('sidebar-rail-expand-button'));
    close();
    emit(AppEvents.SESSION_PROMPT_STARTED);
    emit(AppEvents.SESSION_TOOL_STARTED);
    expect(nav()).toHaveAttribute('data-nav-expanded', 'false');
  });

  it('keeps manual Open simulation workspace behavior unchanged at 600px without collapsing sidebar', () => {
    mountAppLayout('/pair?resumeSessionId=sess-manual-1');

    const navShell = document.querySelector<HTMLElement>('[data-nav-expanded]')!;
    const workspace = screen.getByRole('complementary');
    fireEvent.click(screen.getByRole('button', { name: 'Open simulation workspace' }));

    expect(navShell).toHaveAttribute('data-nav-expanded', 'true');
    expect(workspace).toHaveStyle({ width: '600px' });
  });

  it('renders an active temporary session as a solid bright 5px ink dot without enlarging', () => {
    mockState.activeSessionId = 'sess-temp-1';

    mountAppLayout('/pair?resumeSessionId=sess-temp-1');
    fireEvent.click(screen.getByRole('button', { name: 'Collapse navigation' }));

    const tempCapsule = screen.getByTestId('rail-temporary-capsule');
    const activeTempDot = tempCapsule.querySelector<HTMLElement>('[data-rail-session-id="sess-temp-1"]')!;
    const inactiveTempDot = tempCapsule.querySelector<HTMLElement>('[data-rail-session-id="sess-temp-2"]')!;
    const activeGlyph = within(activeTempDot).getByTestId('rail-session-dot-glyph');
    const inactiveGlyph = within(inactiveTempDot).getByTestId('rail-session-dot-glyph');
    expect(activeGlyph).toHaveClass('h-[5px]', 'w-[5px]', 'bg-text-primary');
    expect(inactiveGlyph).toHaveClass('h-[4.5px]', 'w-[4.5px]', 'bg-transparent');
  });
});
