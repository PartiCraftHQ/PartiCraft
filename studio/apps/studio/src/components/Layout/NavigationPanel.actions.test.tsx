import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router';
import { IntlTestWrapper } from '../../i18n/test-utils';
import { AppEvents } from '../../constants/events';
import { Navigation } from './NavigationPanel';

const mock = vi.hoisted(() => {
  const project = {
    id: 'project-one',
    name: 'Project one',
    rootPath: 'F:/qa/project-one',
    createdAt: '2026-10-27T00:00:00Z',
    updatedAt: '2026-10-27T00:00:00Z',
  };
  const sessions = ['one', 'two'].map((id) => ({
    id: `session-${id}`,
    name: `Conversation ${id}`,
    workingDir: project.rootPath,
    modelId: 'gpt-5.3-codex',
    providerId: 'openai',
    createdAt: project.createdAt,
    updatedAt: project.updatedAt,
    messageCount: 2,
  }));
  return {
    navExpanded: true,
    temporaryProjects: [] as { rootPath: string }[],
    project,
    sessions,
    groups: [
      { path: project.rootPath, label: project.name, sessions, lastActivityAt: project.updatedAt },
    ],
    fetchSessions: vi.fn(),
    navigate: vi.fn(),
    openSession: vi.fn(),
    selectProject: vi.fn(),
    refreshProjects: vi.fn(),
    renameSession: vi.fn(),
    renameProject: vi.fn(),
    revealProject: vi.fn(),
    revealConversation: vi.fn(),
    exportProject: vi.fn(),
    directoryChooser: vi.fn(),
    ensureProject: vi.fn(async () => project),
    toastError: vi.fn(),
  };
});

vi.mock('./NavigationContext', () => ({ useNavigationContext: () => ({ isNavExpanded: mock.navExpanded }) }));
vi.mock('../ConfigContext', () => ({ useConfig: () => ({ extensionsList: [] }) }));
vi.mock('../../projects/ProjectContext', () => ({
  useProject: () => ({
    projects: [mock.project],
    activeProject: mock.project,
    selectProject: mock.selectProject,
    refreshProjects: mock.refreshProjects,
  }),
}));
vi.mock('../../projects/projectStore', () => ({
  listTemporaryProjects: () => mock.temporaryProjects,
  ensureProject: mock.ensureProject,
  saveProjectArchive: async (projectPath: string) => {
    const picked = await window.electron.directoryChooser();
    if (picked?.canceled || !picked?.filePaths?.[0]) return null;
    await window.electron.projects.export(projectPath, picked.filePaths[0]);
    return picked.filePaths[0];
  },
}));
vi.mock('../../hooks/useNavigationSessions', () => ({
  useNavigationSessions: () => ({
    recentSessionsByProject: mock.groups,
    isLoadingSessions: false,
    activeSessionId: 'session-one',
    fetchSessions: mock.fetchSessions,
    handleNavClick: mock.navigate,
    handleSessionClick: mock.openSession,
  }),
}));
vi.mock('../../acp/sessions', () => ({
  acpRenameSession: mock.renameSession,
  acpDeleteSession: vi.fn(),
  acpListRecentSessions: vi.fn(),
}));
vi.mock('../../hooks/useNavigationItems', () => ({
  NAV_ITEMS: [],
  SETTINGS_NAV_ITEM: { id: 'settings', path: '/settings', icon: () => null },
  getNavItemLabel: () => 'Settings',
}));
vi.mock('../../jobs/useJobUpdates', () => ({ useJobUpdates: () => ({ active_count: 0 }) }));
vi.mock('react-toastify', () => ({ toast: { error: mock.toastError } }));

const originalProjects = window.electron.projects;
const originalDirectoryChooser = window.electron.directoryChooser;
function mount(onDrop?: React.DragEventHandler) {
  return render(
    <MemoryRouter>
      <div onDrop={onDrop}>
        <Navigation />
      </div>
    </MemoryRouter>,
    {
      wrapper: IntlTestWrapper,
    }
  );
}
function sessionRow(name = 'Conversation one') {
  return screen.getByText(name, { selector: '[data-inline-edit]' }).parentElement!;
}
function sessionActions(name = 'Conversation one') {
  return within(sessionRow(name)).getByRole('button', { name: 'Session actions' });
}
function menuLabels() {
  return within(screen.getByRole('menu'))
    .getAllByRole('menuitem')
    .map((item) => item.textContent);
}

beforeEach(() => {
  mock.navExpanded = true;
  localStorage.clear();
  vi.clearAllMocks();
  // Real Radix tooltips measure their trigger when keyboard focus returns to
  // it. jsdom has no layout observer; do not replace the production tooltip.
  vi.stubGlobal(
    'ResizeObserver',
    class {
      observe() {}
      unobserve() {}
      disconnect() {}
    }
  );
  window.electron.projects = {
    ...originalProjects,
    rename: mock.renameProject,
    reveal: mock.revealProject,
    revealConversation: mock.revealConversation,
    export: mock.exportProject,
  };
  window.electron.directoryChooser = mock.directoryChooser;
  mock.directoryChooser.mockResolvedValue({ canceled: false, filePaths: ['F:/qa/export'] });
});
afterEach(() => {
  cleanup();
  window.electron.projects = originalProjects;
  window.electron.directoryChooser = originalDirectoryChooser;
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

it('shows the formatted model and provider in the session tooltip', async () => {
  mount();
  fireEvent.focus(sessionRow('Conversation one'));
  expect(await screen.findByRole('tooltip')).toHaveTextContent('GPT-5.3 Codex (openai)');
});

describe('sidebar item action menus', () => {
  it('keeps a narrow rename inside the sidebar and closes it permanently when navigation is hidden', async () => {
    const measure = HTMLElement.prototype.getBoundingClientRect;
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
      if (this.tabIndex === -1 && this.classList.contains('outline-none'))
        return new window.DOMRect(8, 40, 160, 360);
      return measure.call(this);
    });
    const user = userEvent.setup();
    const view = mount();
    await user.click(sessionActions());
    await user.click(screen.getByRole('menuitem', { name: 'Rename' }));
    const dialog = screen.getByRole('dialog');
    expect(dialog).toHaveStyle({ left: '20px', width: '136px' });
    expect(within(dialog).getByRole('button', { name: 'Save' }).parentElement).toHaveClass('flex-wrap');
    mock.navExpanded = false;
    view.rerender(<MemoryRouter><div><Navigation /></div></MemoryRouter>);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    mock.navExpanded = true;
    view.rerender(<MemoryRouter><div><Navigation /></div></MemoryRouter>);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(mock.renameSession).not.toHaveBeenCalled();
  });
  it('keeps renaming inside the sidebar without hiding the modeling area or adding a full-window backdrop', async () => {
    const measure = HTMLElement.prototype.getBoundingClientRect;
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
      if (this.tabIndex === -1 && this.classList.contains('outline-none'))
        return new window.DOMRect(8, 40, 320, 800);
      return measure.call(this);
    });
    const user = userEvent.setup();
    mount();
    await user.click(sessionActions());
    await user.click(screen.getByRole('menuitem', { name: 'Rename' }));
    const dialog = screen.getByRole('dialog');
    expect(dialog).toHaveStyle({ left: '20px', top: '160px', width: '296px', transform: 'none' });
    expect(document.querySelector('[data-slot="dialog-overlay"]')).toBeNull();
    expect(sessionRow().closest('[aria-hidden="true"]')).toBeNull();
    fireEvent.focusIn(document.body);
    expect(dialog).toBeInTheDocument();
    await user.click(within(dialog).getByRole('textbox', { name: 'Name' }));
    await user.keyboard('{Escape}');
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(mock.renameSession).not.toHaveBeenCalled();
    expect(mock.openSession).not.toHaveBeenCalled();
  });
  it('retains the edit and real error on failure, then saves the same target on retry', async () => {
    const user = userEvent.setup();
    mock.renameSession.mockRejectedValueOnce(new Error('rename denied')).mockResolvedValueOnce(undefined);
    mount();
    await user.click(sessionActions());
    await user.click(screen.getByRole('menuitem', { name: 'Rename' }));
    const name = within(screen.getByRole('dialog')).getByRole('textbox', { name: 'Name' });
    await user.clear(name);
    await user.type(name, '保留输入{Enter}');
    expect(await screen.findByRole('alert')).toHaveTextContent('rename denied');
    expect(name).toHaveValue('保留输入');
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(mock.renameSession.mock.calls).toEqual([['session-one', '保留输入'], ['session-one', '保留输入']]);
    expect(mock.openSession).not.toHaveBeenCalled();
  });
  it('opens the same conversation menu from ellipsis or right click without navigating', async () => {
    const user = userEvent.setup();
    mount();
    const trigger = sessionActions();
    await user.click(trigger);
    const labels = menuLabels();
    expect(labels).toEqual(['Pin', 'Rename', 'Open Folder', 'Archive', 'Delete Chat']);
    expect(trigger).toHaveAttribute('aria-expanded', 'true');
    expect(trigger.parentElement).toHaveClass('opacity-100', 'pointer-events-auto');
    expect(sessionActions('Conversation two')).toHaveAttribute('aria-expanded', 'false');
    expect(sessionActions('Conversation two').parentElement).not.toHaveClass('opacity-100');
    expect(mock.openSession).not.toHaveBeenCalled();
    expect(mock.selectProject).not.toHaveBeenCalled();
    await user.keyboard('{Escape}');
    expect(trigger).toHaveFocus();
    fireEvent.contextMenu(sessionRow(), { clientX: 40, clientY: 60 });
    expect(menuLabels()).toEqual(labels);
    expect(mock.openSession).not.toHaveBeenCalled();
    await user.click(screen.getByRole('menuitem', { name: 'Open Folder' }));
    expect(mock.revealConversation).toHaveBeenCalledExactlyOnceWith(mock.project.rootPath);
    expect(screen.queryByRole('menu')).not.toBeInTheDocument();
  });

  it('supports keyboard opening, menu navigation, closing and reopening the trigger', async () => {
    const user = userEvent.setup();
    mount();
    await act(async () => {
      await new Promise((resolve) => requestAnimationFrame(resolve));
    });
    const trigger = sessionActions();
    trigger.focus();
    await user.keyboard('{Enter}');
    const items = screen.getAllByRole('menuitem');
    expect(items[0]).toHaveFocus();
    await user.keyboard('{ArrowUp}');
    expect(items[items.length - 1]).toHaveFocus();
    await user.keyboard('{Home}{ArrowDown}');
    expect(items[1]).toHaveFocus();
    await user.keyboard('{End}');
    expect(items[items.length - 1]).toHaveFocus();
    await user.keyboard('{Escape}');
    expect(trigger).toHaveFocus();
    expect(screen.queryByRole('menu')).not.toBeInTheDocument();
    await user.keyboard(' ');
    expect(screen.getAllByRole('menuitem')[0]).toHaveFocus();
    await user.click(trigger);
    expect(screen.queryByRole('menu')).not.toBeInTheDocument();
    await user.keyboard('{ArrowDown}');
    expect(screen.getByRole('menu')).toBeInTheDocument();
    expect(mock.openSession).not.toHaveBeenCalled();
  });

  it('keeps menu items clickable and dismisses outside without stealing the next row click', async () => {
    const user = userEvent.setup();
    mount();
    await user.click(sessionActions());
    fireEvent.pointerDown(screen.getByRole('menuitem', { name: 'Delete Chat' }));
    expect(screen.getByRole('menu')).toBeInTheDocument();
    await user.click(screen.getByRole('menuitem', { name: 'Delete Chat' }));
    expect(screen.getByRole('dialog')).toHaveTextContent('Conversation one');
    await user.click(screen.getByRole('button', { name: 'Cancel' }));
    await user.click(sessionActions());
    await user.click(screen.getByText('Conversation two'));
    expect(screen.queryByRole('menu')).not.toBeInTheDocument();
    expect(mock.openSession).toHaveBeenCalledExactlyOnceWith('session-two');
  });

  it('preserves inline double-click rename and uses the same conversation rename target in the menu', async () => {
    const user = userEvent.setup();
    const renamedEvents: Array<{ sessionId: string; newName: string; userInitiated?: boolean }> = [];
    const onRenamed = (event: Event) => {
      renamedEvents.push(
        (event as CustomEvent<{ sessionId: string; newName: string; userInitiated?: boolean }>).detail
      );
    };
    window.addEventListener(AppEvents.SESSION_RENAMED, onRenamed);
    try {
      mount();
      fireEvent.doubleClick(screen.getByText('Conversation one'));
      const input = screen.getByRole('textbox');
      fireEvent.change(input, { target: { value: 'Inline name' } });
      fireEvent.keyDown(input, { key: 'Enter' });
      await waitFor(() =>
        expect(mock.renameSession).toHaveBeenCalledWith('session-one', 'Inline name')
      );
      await waitFor(() => expect(screen.queryByRole('textbox')).not.toBeInTheDocument());
      const prompt = vi.spyOn(window, 'prompt');
      await user.click(sessionActions());
      await user.click(screen.getByRole('menuitem', { name: 'Rename' }));
      const dialog = screen.getByRole('dialog');
      const name = within(dialog).getByRole('textbox', { name: 'Name' });
      expect(name).toHaveValue('Conversation one');
      await user.clear(name);
      await user.type(name, 'Menu name{Enter}');
      await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
      expect(mock.renameSession).toHaveBeenLastCalledWith('session-one', 'Menu name');
      expect(renamedEvents).toContainEqual({
        sessionId: 'session-one',
        newName: 'Menu name',
        userInitiated: true,
      });
      expect(prompt).not.toHaveBeenCalled();
      expect(mock.openSession).not.toHaveBeenCalled();
    } finally {
      window.removeEventListener(AppEvents.SESSION_RENAMED, onRenamed);
    }
  });

  it('opens the same project menu without collapsing and keeps project actions together', async () => {
    const user = userEvent.setup();
    mount();
    const heading = screen.getByRole('button', { name: 'Project one' });
    const trigger = screen.getByRole('button', { name: 'Project actions' });
    const newChat = screen.getByRole('button', { name: 'New conversation in this project' });
    expect(trigger.parentElement).toBe(newChat.parentElement);
    expect(trigger.parentElement).toHaveClass('opacity-0', 'pointer-events-none');
    await user.click(trigger);
    expect(trigger.parentElement).toHaveClass('opacity-100', 'pointer-events-auto');
    expect(heading).toHaveAttribute('aria-expanded', 'true');
    expect(mock.selectProject).not.toHaveBeenCalled();
    const labels = menuLabels();
    expect(labels).toEqual([
      'Rename',
      'Open Folder',
      'Save Project',
      'Save a Project Copy',
      'Delete Project',
    ]);
    await user.keyboard('{Escape}');
    fireEvent.contextMenu(heading, { clientX: 30, clientY: 50 });
    expect(menuLabels()).toEqual(labels);
    await user.click(screen.getByRole('menuitem', { name: 'Save Project' }));
    expect(mock.exportProject).toHaveBeenCalledExactlyOnceWith(
      mock.project.rootPath,
      'F:/qa/export'
    );
    expect(heading).toHaveAttribute('aria-expanded', 'true');
    await user.click(newChat);
    expect(mock.selectProject).toHaveBeenCalledWith(mock.project);
    expect(mock.navigate).toHaveBeenCalledExactlyOnceWith('/?projectChat=1');
    expect(heading).toHaveAttribute('aria-expanded', 'true');
  });

  it('retains project rename, delete confirmation defaults and the section new-project action', async () => {
    const user = userEvent.setup();
    mount();
    await user.click(screen.getByRole('button', { name: 'Project actions' }));
    await user.click(screen.getByRole('menuitem', { name: 'Rename' }));
    const name = within(screen.getByRole('dialog')).getByRole('textbox', { name: 'Name' });
    await user.clear(name);
    await user.type(name, 'Renamed project{Enter}');
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(mock.renameProject).toHaveBeenCalledExactlyOnceWith(
      mock.project.rootPath,
      'Renamed project'
    );
    expect(mock.refreshProjects).toHaveBeenCalledOnce();
    await user.click(screen.getByRole('button', { name: 'Project actions' }));
    await user.click(screen.getByRole('menuitem', { name: 'Delete Project' }));
    expect(screen.getByRole('dialog')).toHaveTextContent('Project one');
    expect(screen.getByRole('checkbox')).not.toBeChecked();
    await user.click(screen.getByRole('button', { name: 'Cancel' }));
    await user.click(screen.getByRole('button', { name: 'New project' }));
    expect(screen.getByRole('dialog')).toHaveTextContent('Project name');
  });

  it('surfaces error toasts and closes the menu when reveal or ensureProject fails', async () => {
    const consoleError = vi.spyOn(console, 'error').mockImplementation(() => undefined);
    const user = userEvent.setup();
    mock.revealProject.mockRejectedValueOnce(new Error('folder unavailable'));
    mock.ensureProject.mockRejectedValueOnce(new Error('manifest missing'));
    mount();

    await user.click(screen.getByRole('button', { name: 'Project actions' }));
    await user.click(screen.getByRole('menuitem', { name: 'Open Folder' }));
    await waitFor(() => expect(screen.queryByRole('menu')).not.toBeInTheDocument());
    expect(mock.toastError).toHaveBeenCalledWith(expect.stringContaining('folder unavailable'));

    await user.click(screen.getByRole('button', { name: 'New conversation in this project' }));
    await waitFor(() =>
      expect(mock.toastError).toHaveBeenCalledWith(expect.stringContaining('manifest missing'))
    );
    consoleError.mockRestore();
  });

  it('does not consume file drops on project and conversation rows', () => {
    const onDrop = vi.fn();
    mount(onDrop);
    const dataTransfer = { files: [new File(['fixture'], 'part.step')] };
    fireEvent.drop(screen.getByText('Conversation one'), { dataTransfer });
    fireEvent.drop(screen.getByText('Project one'), { dataTransfer });
    expect(onDrop).toHaveBeenCalledTimes(2);
    expect(onDrop.mock.calls.every(([event]) => !event.defaultPrevented)).toBe(true);
    expect(mock.openSession).not.toHaveBeenCalled();
    expect(mock.navigate).not.toHaveBeenCalled();
  });

  it('keeps an edge-anchored menu within the viewport and allows its own scrolling', () => {
    const measure = HTMLElement.prototype.getBoundingClientRect;
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (
      this: HTMLElement
    ) {
      if (this.getAttribute('role') === 'menu') return new window.DOMRect(0, 0, 176, 128);
      if (this.getAttribute('aria-haspopup') === 'menu')
        return new window.DOMRect(window.innerWidth - 12, window.innerHeight - 12, 12, 12);
      return measure.call(this);
    });
    mount();
    fireEvent.click(sessionActions());
    const menu = screen.getByRole('menu');
    expect(menu).toHaveStyle({
      left: `${window.innerWidth - 184}px`,
      top: `${window.innerHeight - 136}px`,
    });
    fireEvent.scroll(menu);
    expect(screen.getByRole('menu')).toBe(menu);
    fireEvent.scroll(sessionRow());
    expect(screen.queryByRole('menu')).not.toBeInTheDocument();
  });
});

it('lists temporary conversations separately without project actions or project selection', () => {
  const path = 'F:/default/temporary-store';
  mock.temporaryProjects.push({ rootPath: path });
  mock.groups.push({ path, label: 'Temporary storage', sessions: [{ ...mock.sessions[0], id: 'temp-one', name: 'My temporary chat', workingDir: path }], lastActivityAt: mock.project.updatedAt });
  try {
    mount();
    const temporary = screen.getByRole('region', { name: 'Temporary chats' });
    expect(within(temporary).getByText('My temporary chat')).toBeTruthy();
    expect(screen.queryByText('Temporary storage')).toBeNull();
    expect(within(temporary).queryByRole('button', { name: 'Project actions' })).toBeNull();
    fireEvent.click(within(temporary).getByText('My temporary chat'));
    expect(mock.openSession).toHaveBeenCalledWith('temp-one');
    expect(mock.selectProject).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: /^Projects$/ }));
    expect(within(temporary).getByText('My temporary chat')).toBeTruthy();
    fireEvent.click(within(temporary).getByRole('button', { name: 'Temporary chats' }));
    expect(within(temporary).queryByText('My temporary chat')).toBeNull();
  } finally {
    mock.groups.pop();
    mock.temporaryProjects.length = 0;
  }
});
