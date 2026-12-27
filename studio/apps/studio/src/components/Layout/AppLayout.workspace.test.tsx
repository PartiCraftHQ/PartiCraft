import type { ReactNode } from 'react';
import { act, fireEvent, render, screen } from '@testing-library/react';
import { createMemoryRouter, RouterProvider } from 'react-router';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { AppLayout } from './AppLayout';
import { acpGetSessionListItem } from '../../acp/sessions';

vi.mock('../../acp/sessions', () => ({ acpGetSessionListItem: vi.fn() }));

vi.mock('../../i18n', () => ({
  defineMessages: (messages: unknown) => messages,
  useIntl: () => ({
    formatMessage: ({ defaultMessage }: { defaultMessage: string }) => defaultMessage,
  }),
}));
vi.mock('../../contexts/ChatContext', () => ({ useChatContext: () => ({ setChat: vi.fn() }) }));
vi.mock('../../jobs/useJobNotifications', () => ({ useJobNotifications: () => {} }));
vi.mock('../../projects/ProjectContext', () => ({
  ProjectProvider: ({ children }: { children: ReactNode }) => children,
  useProject: () => ({ selectProject: vi.fn() }),
}));
vi.mock('../../workflow/useWorkflow', () => ({ useWorkflow: () => ({ state: null }) }));
vi.mock('../ChatSessionsContainer', () => ({ default: () => <div>Chat content</div> }));
vi.mock('./NavigationPanel', () => ({ Navigation: () => <nav>Project navigation</nav> }));
vi.mock('../Simulation/ParticlePreview', () => ({ ParticlePreview: () => null }));
vi.mock('./NavigationContext', () => ({
  NavigationProvider: ({ children }: { children: ReactNode }) => children,
  useNavigationContext: () => ({
    isNavExpanded: true,
    navWidth: 240,
    setIsNavExpanded: vi.fn(),
    setNavWidth: vi.fn(),
  }),
}));

let available = 1280;
const originalProjects = window.electron.projects;
const observers: Array<{ callback: () => void; elements: Element[] }> = [];
beforeEach(() => {
  localStorage.clear();
  window.sessionStorage.clear();
  available = 1280;
  observers.length = 0;
  vi.stubGlobal(
    'ResizeObserver',
    class {
      entry: (typeof observers)[number];
      constructor(callback: () => void) {
        this.entry = { callback, elements: [] };
        observers.push(this.entry);
      }
      observe(element: Element) {
        this.entry.elements.push(element);
      }
      disconnect() {}
    }
  );
  vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockImplementation(function (
    this: HTMLElement
  ) {
    // display:contents has no box, even though its children remain visible.
    return this.classList.contains('contents') ? 0 : available;
  });
  vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue({
    width: 240,
  } as ReturnType<typeof document.body.getBoundingClientRect>);
});
afterEach(() => {
  Object.assign(window.electron, { projects: originalProjects });
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

function setup() {
  const router = createMemoryRouter(
    [
      {
        element: <AppLayout activeSessions={[]} />,
        children: [{ path: '/pair' }, { path: '/jobs' }, { path: '/sessions' }, { path: '/schedules' }],
      },
    ],
    { initialEntries: ['/pair'] }
  );
  render(<RouterProvider router={router} />);
  act(() => observers.forEach(({ callback }) => callback()));
  return router;
}

it('returns from history/schedules to the last conversation instead of the previous utility page', async () => {
  const router = setup();
  await act(() => router.navigate('/pair?resumeSessionId=last-viewed-chat'));
  await act(() => router.navigate('/sessions'));
  expect(screen.getByRole('button', { name: 'Return to last conversation' })).toBeVisible();
  await act(() => router.navigate('/schedules'));
  fireEvent.click(screen.getByRole('button', { name: 'Return to last conversation' }));
  expect(router.state.location.pathname).toBe('/pair');
  expect(router.state.location.search).toBe('?resumeSessionId=last-viewed-chat');
});

it('measures the chat row and restores an open workspace after visiting jobs', async () => {
  const router = setup();
  const workspace = screen.getByRole('complementary');
  expect(workspace.parentElement?.children).toHaveLength(3);
  fireEvent.click(screen.getByRole('button', { name: 'Open simulation workspace' }));
  expect(screen.getByRole('tab', { name: 'Pre-processing' })).toBeVisible();
  expect(workspace).toHaveStyle({ width: '600px' });
  await act(() => router.navigate('/jobs'));
  expect(workspace).not.toBeVisible();
  await act(() => router.navigate('/pair'));
  expect(workspace).toBeVisible();
  expect(screen.getByRole('button', { name: 'Collapse simulation workspace' })).toHaveAttribute(
    'aria-expanded',
    'true'
  );
});

it('reserves chat space when resizing the workspace and survives failed preference writes', () => {
  available = 950;
  setup();
  fireEvent.click(screen.getByRole('button', { name: 'Open simulation workspace' }));
  const workspace = screen.getByRole('complementary');
  expect(workspace).toHaveStyle({ width: '390px' });
  vi.spyOn(window.Storage.prototype, 'setItem').mockImplementation(() => {
    throw new Error('Quota exceeded');
  });
  fireEvent.mouseDown(screen.getByRole('separator'), { clientX: 600 });
  fireEvent.mouseMove(window, { clientX: 100 });
  fireEvent.mouseUp(window);
  expect(workspace).toHaveStyle({ width: '390px' });
  fireEvent.click(screen.getByRole('button', { name: 'Collapse simulation workspace' }));
  expect(workspace).toHaveStyle({ width: '0px' });
});

it('explains an unbound historical conversation without selecting another model', async () => {
  const resolve = vi.fn(async () => null);
  Object.assign(window.electron, { projects: { resolve } });
  vi.mocked(acpGetSessionListItem).mockResolvedValue({
    workingDir: '/shared/old-project',
  } as never);
  const router = setup();
  await act(() => router.navigate('/pair?resumeSessionId=old-session'));
  act(() => observers.forEach(({ callback }) => callback()));
  fireEvent.click(screen.getByRole('button', { name: 'Open simulation workspace' }));
  expect(
    await screen.findByText(/This older conversation has no separate model folder/)
  ).toBeVisible();
  expect(resolve).toHaveBeenCalledWith('/shared/old-project');
});

it('renders the refined bold Beta plate and dynamic single-source version tag in the top-left sidebar header', () => {
  const originalAppConfig = window.appConfig;
  Object.defineProperty(window, 'appConfig', {
    configurable: true,
    value: {
      get: (key: string) => (key === 'PARTICRAFT_VERSION' ? '1.9.3' : undefined),
    },
  });
  try {
    setup();
    const versionWrap = screen.getByTestId('sidebar-app-version');
    const betaBadge = screen.getByTestId('sidebar-beta-badge');
    expect(betaBadge).toHaveTextContent('Beta');
    expect(betaBadge).toHaveClass('pc-beta-badge');
    expect(versionWrap).toContainElement(betaBadge);
    expect(versionWrap).toHaveTextContent('Betav1.9.3');
  } finally {
    Object.defineProperty(window, 'appConfig', {
      configurable: true,
      value: originalAppConfig,
    });
  }
});
