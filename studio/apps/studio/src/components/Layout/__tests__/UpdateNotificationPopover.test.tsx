import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import type { ReactNode } from 'react';
import { IntlProvider } from 'react-intl';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { IntlTestWrapper } from '../../../i18n/test-utils';
import de from '../../../i18n/messages/de.json';
import zhCN from '../../../i18n/messages/zh-CN.json';
import { getRendererAppVersionTag } from '../../../utils/appVersion';
import { parseReleaseNotesMarkdown } from '../../../utils/appUpdates';
import type {
  AppRelease,
  AppUpdateState,
  AppUpdatesAPI,
  UpdateTransfer,
} from '../../../utils/appUpdates';
import GeneralSettingsSection from '../../settings/general/GeneralSettingsSection';
import { AppLayout } from '../AppLayout';
import { SidebarUpdateNotice, UpdateNotificationPopover } from '../UpdateNotificationPopover';
import { resetStartupUpdatesForTests, UpdateStartupDialog } from '../UpdateStartupDialog';

vi.mock('../../../contexts/ChatContext', () => ({ useChatContext: () => ({ setChat: vi.fn() }) }));
vi.mock('../../../jobs/useJobNotifications', () => ({ useJobNotifications: vi.fn() }));
vi.mock('../../../projects/ProjectContext', () => ({
  useProject: () => ({ projects: [], activeProject: null }),
  ProjectProvider: ({ children }: { children: ReactNode }) => children,
}));
vi.mock('../../ChatSessionsContainer', () => ({ default: () => null }));
vi.mock('../../Simulation/SimulationWorkspace', () => ({ default: () => null }));
vi.mock('../../../jobs/useJobUpdates', () => ({ useJobUpdates: () => ({ active_count: 0 }) }));
vi.mock('../../ConfigContext', () => ({ useConfig: () => ({ extensionsList: [] }) }));
vi.mock('../../../hooks/useNavigationSessions', () => ({
  useNavigationSessions: () => ({
    recentSessionsByProject: [],
    isLoadingSessions: false,
    fetchSessions: vi.fn(),
    handleNavClick: vi.fn(),
    handleSessionClick: vi.fn(),
  }),
}));
vi.mock('../../Geometry/ProjectResources', () => ({ ProjectResources: () => null }));

const release: AppRelease = {
  version: '1.9.21',
  url: 'https://github.com/PartiCraft/PartiCraft/releases/tag/v1.9.21',
  notes: {
    items: [{ lead: 'CAD.', detail: 'Faster imports.' }, { detail: 'Fix export.' }],
    omittedCount: 0,
  },
};
const ready: AppUpdateState = {
  currentVersion: '1.9.19',
  autoCheckUpdates: true,
  checking: false,
  checkedAt: null,
  updateAvailable: false,
  manualCheckError: null,
  release: null,
};
const available = { ...ready, updateAvailable: true, release };
const original = window.electron;
const unsubscribe = vi.fn();
let broadcast: (state: AppUpdateState) => void;
let updates: AppUpdatesAPI;
beforeEach(() => {
  resetStartupUpdatesForTests();
  vi.stubGlobal(
    'ResizeObserver',
    class {
      observe() {}
      unobserve() {}
      disconnect() {}
    }
  );
  updates = {
    getState: vi.fn(async () => ready),
    subscribe: vi.fn((listener) => {
      broadcast = listener;
      return unsubscribe;
    }),
    check: vi.fn(async () => {
      broadcast({ ...ready, checking: true });
      return ready;
    }),
    setAutoCheck: vi.fn(async (autoCheckUpdates) => {
      const state = { ...ready, autoCheckUpdates };
      broadcast(state);
      return state;
    }),
    prepare: vi.fn(),
    apply: vi.fn(),
    openRelease: vi.fn(async () => true),
  };
  window.electron = {
    ...original,
    updates,
    getMenuBarIconState: vi.fn(async () => true),
    getWakelockState: vi.fn(async () => false),
  };
});
afterEach(() => {
  window.electron = original;
  vi.useRealTimers();
  vi.clearAllMocks();
  vi.unstubAllGlobals();
  localStorage.clear();
  window.sessionStorage.clear();
});

const featureList = ['- **CAD**: Faster imports', '- Mesh preview', '- Data export'];
const fixes = Array.from({ length: 14 }, (_, index) => '- Patch ' + (index + 1));
const fullRelease = {
  ...release,
  notes: parseReleaseNotesMarkdown(
    ['## Highlights', ...featureList, '### Bug fixes', ...fixes].join('\n')
  ),
};
const dialogName = 'PartiCraft 1.9.21 is ready';

function layout() {
  return render(
    <MemoryRouter initialEntries={['/pair']}>
      <AppLayout activeSessions={[]} />
    </MemoryRouter>,
    { wrapper: IntlTestWrapper }
  );
}

it('renders the Chinese catalog for the dock, disclosure and actions', async () => {
  const messages = Object.fromEntries(
    Object.entries(zhCN).map(([id, entry]) => [id, entry.defaultMessage])
  );
  vi.mocked(updates.getState).mockResolvedValue({ ...available, release: fullRelease });
  render(
    <IntlProvider locale="zh-CN" messages={messages}>
      <MemoryRouter initialEntries={['/pair']}>
        <AppLayout activeSessions={[]} />
      </MemoryRouter>
    </IntlProvider>
  );
  expect(await screen.findByRole('dialog', { name: 'PartiCraft 1.9.21 已就绪' })).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: '展开查看其余 14 项错误修复' }));
  expect(screen.getByText('主要更新')).toBeVisible();
  expect(screen.getByText('错误修复')).toBeVisible();
  expect(screen.getByText('收起错误修复')).toBeVisible();
  expect(screen.getByText('发行说明')).toBeVisible();
  expect(screen.getByText('立即更新')).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: '稍后' }));
  const card = within(screen.getByTestId('sidebar-update-card'));
  expect(card.getByText('新版本 v1.9.21 已就绪')).toBeVisible();
  expect(card.getByText('3 项新特性 · 14 项修复')).toBeVisible();
  expect(card.getByRole('button', { name: '查看' })).toBeEnabled();
});

it('opens the shared dialog explicitly from the settings trigger and keeps short legacy lists compact', () => {
  render(<UpdateNotificationPopover release={release} />, { wrapper: IntlTestWrapper });
  const trigger = screen.getByRole('button', { name: 'Update v1.9.21 is ready' });
  fireEvent.mouseEnter(trigger);
  expect(screen.queryByRole('dialog')).toBeNull();
  fireEvent.click(trigger);
  const dialog = screen.getByRole('dialog', { name: dialogName });
  expect(within(dialog).getAllByRole('listitem')).toHaveLength(2);
  expect(within(dialog).getByText('CAD.').tagName).toBe('STRONG');
  expect(dialog).toHaveTextContent('Fix export.');
  expect(screen.queryByText(/Show .* more/)).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: 'Release notes' }));
  expect(updates.openRelease).toHaveBeenCalledWith(release.url);
  expect(dialog).toBeVisible();
  fireEvent.keyDown(dialog, { key: 'Escape' });
  expect(screen.queryByRole('dialog')).toBeNull();
});

it('keeps the dialog anchored and controls unchanged when toggling fixes', () => {
  render(<UpdateStartupDialog release={fullRelease} sidebarWidth={240} />, { wrapper: IntlTestWrapper });
  const dialog = screen.getByRole('dialog', { name: dialogName });
  const appearance = () => [
    dialog.style.width, dialog.style.left, dialog.className,
    within(dialog).getByRole('heading', { name: dialogName }).className,
    ...within(dialog).getAllByRole('button').map((button) => button.className),
  ];
  const initial = appearance();
  expect(dialog.style.width).toBe('460px');
  expect(dialog).toHaveClass('top-[clamp(1rem,16vh,9rem)]', 'translate-y-0');
  fireEvent.click(screen.getByRole('button', { name: 'Show 14 more bug fixes' }));
  expect(appearance()).toEqual(initial);
  fireEvent.click(screen.getByRole('button', { name: 'Collapse bug fixes' }));
  expect(appearance()).toEqual(initial);
});

it('folds 14 fixes, reads the visible fraction, reaches 100% and collapses again', () => {
  render(<UpdateStartupDialog release={fullRelease} />, { wrapper: IntlTestWrapper });
  const dialog = screen.getByRole('dialog', { name: dialogName });
  expect(within(dialog).getAllByRole('listitem')).toHaveLength(3);
  expect(within(dialog).getByText('CAD')).toBeVisible();
  expect(screen.queryByRole('progressbar')).toBeNull();
  const toggle = screen.getByRole('button', { name: 'Show 14 more bug fixes' });
  expect(toggle).toHaveAttribute('aria-expanded', 'false');
  fireEvent.click(toggle);
  expect(toggle).toHaveAttribute('aria-expanded', 'true');
  expect(screen.getByRole('heading', { name: 'Highlights' })).toBeVisible();
  expect(screen.getByRole('heading', { name: 'Bug fixes (14)' })).toBeVisible();
  const viewport = screen.getByRole('region', { name: 'Bug fixes' });
  expect(within(viewport).getAllByRole('listitem')).toHaveLength(14);
  expect(within(viewport).getByText('01')).toBeVisible();
  expect(viewport).toHaveTextContent('Patch 14');
  Object.defineProperties(viewport, {
    clientHeight: { value: 100 },
    scrollHeight: { value: 400 },
  });
  const progress = screen.getByRole('progressbar');
  for (const [scrollTop, expected] of [
    [0, 25],
    [140, 60],
    [300, 100],
    [160, 65],
  ]) {
    fireEvent.scroll(viewport, { target: { scrollTop } });
    expect(progress).toHaveAttribute('aria-valuenow', String(expected));
    expect(progress.firstElementChild).toHaveStyle({ width: expected + '%' });
  }
  fireEvent.click(screen.getByRole('button', { name: 'Collapse bug fixes' }));
  expect(screen.queryByRole('progressbar')).toBeNull();
  expect(screen.queryByText('Patch 14')).toBeNull();
  expect(toggle).toHaveAttribute('aria-expanded', 'false');
});

it.each([
  [2, 2, false],
  [1, 3, true],
  [3, 2, true],
])('applies the compact threshold to %i features and %i fixes', (featureCount, fixCount, fold) => {
  const notes = parseReleaseNotesMarkdown(
    [...featureList.slice(0, featureCount), '## Fixes', ...fixes.slice(0, fixCount)].join('\n')
  );
  render(<UpdateStartupDialog release={{ ...release, notes }} />, { wrapper: IntlTestWrapper });
  expect(screen.getAllByRole('listitem')).toHaveLength(featureCount + (fold ? 0 : fixCount));
  expect(Boolean(screen.queryByRole('button', { name: /more bug fixes/ }))).toBe(fold);
});

it('previews three of twelve patch notes and expands all twelve exactly once', () => {
  const notes = parseReleaseNotesMarkdown(['## 稳定性修复', ...fixes.slice(0, 12)].join('\n'));
  render(<UpdateStartupDialog release={{ ...release, notes }} />, { wrapper: IntlTestWrapper });
  expect(screen.getAllByRole('listitem')).toHaveLength(3);
  expect(screen.getByText('Patch 3')).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: 'Show 9 more bug fixes' }));
  expect(screen.getAllByRole('listitem')).toHaveLength(12);
  expect(screen.queryByText('Highlights')).toBeNull();
  expect(screen.getByText('Patch 1')).toBeVisible();
  expect(screen.getByText('Patch 12')).toBeVisible();
});

it('keeps the remaining features accessible without inventing a fixes section', () => {
  const notes = parseReleaseNotesMarkdown([...featureList, '- Fourth', '- Fifth'].join('\n'));
  render(<UpdateStartupDialog release={{ ...release, notes }} />, { wrapper: IntlTestWrapper });
  expect(screen.getAllByRole('listitem')).toHaveLength(4);
  fireEvent.click(screen.getByRole('button', { name: 'Show 1 more feature' }));
  expect(screen.getByText('Fifth')).toBeVisible();
  expect(screen.queryByRole('progressbar')).toBeNull();
});

it('keeps the latest broadcast ahead of a slow snapshot and opens from the rail after dismissal', async () => {
  let resolve!: (state: AppUpdateState) => void;
  vi.mocked(updates.getState).mockReturnValue(
    new Promise((done) => {
      resolve = done;
    })
  );
  const { unmount } = layout();
  expect(screen.queryByTestId('sidebar-update-card')).toBeNull();
  act(() => broadcast({ ...available, release: fullRelease }));
  await act(async () => resolve(ready));
  expect(screen.getByRole('dialog', { name: dialogName })).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: 'Later' }));
  expect(updates.openRelease).not.toHaveBeenCalled();
  const card = screen.getByTestId('sidebar-update-card');
  expect(card).toHaveTextContent('Update v1.9.21 is ready');
  expect(card).toHaveTextContent('3 new features · 14 fixes');
  expect(card.nextElementSibling).toContainElement(screen.getByTestId('sidebar-account-slot'));
  fireEvent.click(within(card).getByRole('button', { name: 'View' }));
  expect(screen.getByRole('dialog', { name: dialogName })).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: 'Close' }));
  fireEvent.click(within(card).getByRole('button', { name: 'Hide update card' }));
  act(() => broadcast({ ...available }));
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(screen.queryByTestId('sidebar-update-card')).toBeNull();
  fireEvent.click(screen.getByTestId('sidebar-version-dot'));
  expect(screen.getByRole('dialog', { name: dialogName })).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: 'Later' }));
  fireEvent.click(screen.getByRole('button', { name: 'Collapse navigation' }));
  const rail = screen.getByTestId('sidebar-rail-expand-button');
  expect(within(rail).getByTestId('sidebar-update-dot')).toHaveClass('bg-accent');
  const footer = screen.getByTestId('sidebar-collapsed-footer');
  fireEvent.click(within(footer).getByRole('button', { name: 'Update v1.9.21 is ready' }));
  fireEvent.click(screen.getByRole('button', { name: 'Later' }));
  fireEvent.click(rail);
  expect(screen.queryByTestId('sidebar-update-card')).toBeNull();
  act(() => broadcast(ready));
  expect(screen.queryByTestId('sidebar-version-dot')).toBeNull();
  act(() => broadcast({ ...available, release: { ...release, version: '1.9.22' } }));
  expect(screen.getByTestId('sidebar-update-card')).toHaveTextContent('v1.9.22');
  unmount();
  expect(unsubscribe).toHaveBeenCalledTimes(1);
});

it.each([160, 235, 240, 340])(
  'preserves the logo, Beta, installed version and clickable dot at %i px',
  async (width) => {
    localStorage.setItem('navigation_width', String(width));
    vi.mocked(updates.getState).mockResolvedValue(available);
    layout();
    fireEvent.click(await screen.findByRole('button', { name: 'Later' }));
    const header = screen.getByTestId('sidebar-app-version');
    expect(screen.getByRole('img', { name: 'PartiCraft' })).toBeVisible();
    expect(within(header).getByTestId('sidebar-beta-badge')).toBeVisible();
    const button = within(header).getByRole('button');
    expect(button.textContent).toBe(getRendererAppVersionTag());
    expect(button).not.toHaveClass('underline');
    expect(within(button).getByTestId('sidebar-version-dot')).toHaveClass(
      'h-1.5',
      'w-1.5',
      'bg-accent'
    );
    expect(screen.getByRole('button', { name: 'Collapse navigation' })).toBeEnabled();
    fireEvent.click(button);
    expect(screen.getByRole('dialog', { name: dialogName })).toBeVisible();
  }
);

it.each([
  ['- New mesh', '1 new feature'],
  ['- Fix export', '1 fix'],
  ['Notes only', 'v1.9.21'],
])('omits zero counts in the summary for %s', async (body, expected) => {
  vi.mocked(updates.getState).mockResolvedValue({
    ...available,
    release: { ...release, notes: parseReleaseNotesMarkdown(body) },
  });
  layout();
  fireEvent.click(await screen.findByRole('button', { name: 'Later' }));
  const card = screen.getByTestId('sidebar-update-card');
  expect(within(card).getByText(expected)).toBeVisible();
  expect(card).not.toHaveTextContent(' · ');
});

it('lets the German summary take the full narrow row and wraps View to the right', () => {
  const messages = Object.fromEntries(Object.entries(de).map(([id, entry]) => [id, entry.defaultMessage]));
  render(
    <IntlProvider locale="de" messages={messages}>
      <div style={{ width: 160, fontSize: 17 }}>
        <SidebarUpdateNotice release={release} compact={false} onOpen={vi.fn()} onDismiss={vi.fn()} />
      </div>
    </IntlProvider>
  );
  const view = screen.getByRole('button', { name: messages['appUpdate.view'] });
  expect(view.parentElement).toHaveClass('flex-wrap', 'gap-y-1.5');
  expect(view.previousElementSibling).toHaveClass('min-w-0', 'flex-[1_1_7.5rem]');
  expect(view).toHaveClass('ml-auto', 'shrink-0');
});

it('keeps late updates on the dot and card until explicitly opened', () => {
  vi.useFakeTimers({ toFake: ['Date'] });
  layout();
  vi.setSystemTime(Date.now() + 30_001);
  const notes = parseReleaseNotesMarkdown(
    '## 求解器更新\n- 接触\n## 客户端更新\n- 视口\n### 错误修复\n- 导出'
  );
  const transfer: UpdateTransfer = { layer: 'L1+L2', phase: 'available', size: 5_000_000 };
  act(() => broadcast({ ...available, release: { ...release, notes, transfer } }));
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(screen.getByTestId('sidebar-version-dot')).toBeVisible();
  const card = screen.getByTestId('sidebar-update-card');
  expect(card).toHaveTextContent('1 new feature · Solver (1) · 1 fix');
  fireEvent.click(within(card).getByRole('button', { name: 'View' }));
  const dialog = within(screen.getByRole('dialog'));
  expect(dialog.getAllByRole('heading', { level: 3 })[0]).toHaveTextContent(
    'Solver update'
  );
  expect(dialog.getByText('Interface and solver update')).toBeVisible();
  expect(dialog.getByText('视口')).toBeVisible();
  expect(dialog.getByText('接触')).toBeVisible();
  expect(dialog.getByText('导出')).toBeVisible();
  fireEvent.click(dialog.getByRole('button', { name: 'Later' }));
  act(() => broadcast({ ...available, release: { ...release, version: '1.9.22' } }));
  expect(screen.queryByRole('dialog')).toBeNull();
  fireEvent.click(screen.getByTestId('sidebar-version-dot'));
  expect(screen.getByRole('dialog')).toHaveTextContent('1.9.22');
});

it('shows solver-only releases as a notice without download or restart actions', () => {
  const transfer: UpdateTransfer = { layer: 'L2', phase: 'available', size: 5_000_000 };
  render(<UpdateStartupDialog release={{ ...release, transfer }} />, { wrapper: IntlTestWrapper });
  expect(screen.getByRole('heading', { name: /Solver update/ })).toBeVisible();
  expect(screen.getByText('CAD.')).toBeVisible();
  expect(screen.queryByRole('status')).toBeNull();
  expect(screen.getAllByRole('button')).toHaveLength(2);
  const close = screen.getAllByRole('button', { name: 'Close' });
  expect(close).toHaveLength(2);
  fireEvent.click(close[0]);
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(updates.prepare).not.toHaveBeenCalled();
  expect(updates.apply).not.toHaveBeenCalled();
});

it.each(['L1+L2', 'full'] as const)('always lets users defer a %s desktop update', (layer) => {
  const view = (phase: UpdateTransfer['phase']) => (
    <UpdateStartupDialog release={{ ...release, transfer: { layer, phase, size: 5_000_000 } }} />
  );
  const { rerender } = render(view('available'), { wrapper: IntlTestWrapper });
  if (layer === 'L1+L2') expect(screen.getByRole('heading', { name: /Solver update/ })).toBeVisible();
  expect(screen.getByRole('button', { name: 'Later' })).toBeEnabled();
  fireEvent.click(screen.getByRole('button', { name: 'Download update' }));
  expect(updates.prepare).toHaveBeenCalledWith(release.version);
  for (const phase of ['ready', 'busy', 'failed', 'invalid'] as const) {
    rerender(view(phase));
    expect(screen.getByRole('button', { name: 'Later' })).toBeEnabled();
    expect(screen.getByRole('button', { name: 'Close' })).toBeEnabled();
  }
  fireEvent.keyDown(screen.getByRole('dialog'), { key: 'Escape' });
  expect(screen.queryByRole('dialog')).toBeNull();
});

it('prompts once per startup across remounts and opens the installer or release page', async () => {
  const downloadUrl = release.url + '/installer.exe';
  const start = () =>
    render(<UpdateStartupDialog release={{ ...release, downloadUrl }} />, {
      wrapper: IntlTestWrapper,
    });
  const first = start();
  fireEvent.click(screen.getByRole('button', { name: 'Update now' }));
  expect(updates.openRelease).toHaveBeenCalledWith(downloadUrl);
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  first.unmount();
  const remount = start();
  remount.rerender(<UpdateStartupDialog release={{ ...release, version: 'V1.9.21' }} />);
  expect(screen.queryByRole('dialog')).toBeNull();
  remount.rerender(<UpdateStartupDialog release={{ ...release, version: '1.9.22' }} />);
  expect(screen.queryByRole('dialog')).toBeNull();
  remount.rerender(
    <UpdateStartupDialog
      requested
      release={{ ...release, version: '1.9.22', notes: parseReleaseNotesMarkdown('Intro only') }}
    />
  );
  expect(screen.getByText('Intro only')).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: 'Update now' }));
  expect(updates.openRelease).toHaveBeenLastCalledWith(release.url);
  remount.unmount();
  resetStartupUpdatesForTests();
  start();
  expect(screen.getByRole('dialog')).toBeVisible();
});

it('switches auto-check and shows progress, success, failure and release in the About row', async () => {
  render(<GeneralSettingsSection />, { wrapper: IntlTestWrapper });
  const toggle = screen.getByRole('switch', { name: 'Automatically check for updates' });
  await waitFor(() => expect(toggle).toBeEnabled());
  expect(toggle).toBeChecked();
  fireEvent.click(toggle);
  expect(updates.setAutoCheck).toHaveBeenCalledWith(false);
  expect(toggle).not.toBeChecked();
  const button = screen.getByRole('button', { name: 'Check for updates' });
  fireEvent.click(button);
  expect(updates.check).toHaveBeenCalledOnce();
  expect(button).toBeDisabled();
  expect(button.querySelector('svg')).toHaveClass('animate-spin');
  act(() => broadcast({ ...ready, checkedAt: Date.now() }));
  expect(screen.getByRole('status')).toHaveTextContent('Up to date');
  act(() => broadcast({ ...ready, manualCheckError: 'failed' }));
  expect(screen.getByRole('status')).toHaveTextContent('Check failed');
  vi.mocked(updates.check).mockImplementation(async () => {
    broadcast(available);
    return available;
  });
  fireEvent.click(button);
  expect(await screen.findByRole('dialog', { name: dialogName })).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: 'Later' }));
  fireEvent.click(screen.getByText('Update v1.9.21 is ready'));
  fireEvent.click(screen.getByRole('button', { name: 'Update now' }));
  expect(updates.openRelease).toHaveBeenCalledWith(release.url);
  expect(document.querySelector('[data-slot="card-description"]')).toBeNull();
  expect(screen.queryByText(/Help us improve PartiCraft/)).toBeNull();
});

it('keeps the update dialog open when the verified link cannot be opened', async () => {
  vi.mocked(updates.openRelease).mockResolvedValue(false);
  render(<UpdateStartupDialog release={release} />, { wrapper: IntlTestWrapper });
  fireEvent.click(screen.getByRole('button', { name: 'Update now' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('Could not open link');
  expect(screen.getByRole('dialog')).toBeVisible();
});

it('explains a missing signed manifest and offers a fresh check only', () => {
  render(
    <UpdateStartupDialog release={{ ...release, transfer: { phase: 'invalid', missingManifest: true } }} />,
    { wrapper: IntlTestWrapper }
  );
  expect(screen.getByRole('alert')).toHaveTextContent('Signed update manifest missing');
  fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
  expect(updates.check).toHaveBeenCalledOnce();
  expect(updates.openRelease).not.toHaveBeenCalled();
  expect(updates.prepare).not.toHaveBeenCalled();
});

it('labels the manual verification link for installations without a key', async () => {
  render(<UpdateStartupDialog release={{ ...release, manualOnly: true }} />, { wrapper: IntlTestWrapper });
  await act(async () => {
    fireEvent.click(screen.getByRole('button', { name: 'Verify on GitHub' }));
  });
  expect(updates.openRelease).toHaveBeenCalledWith(release.url);
  expect(updates.prepare).not.toHaveBeenCalled();
});

it('shows transfer progress and retries restart after an active calculation', () => {
  const view = (phase: 'available' | 'downloading' | 'busy') => (
    <UpdateStartupDialog release={{ ...release, transfer: { phase, layer: 'L1', size: 4900000, percent: 42 } }} />
  );
  const { rerender } = render(view('available'), { wrapper: IntlTestWrapper });
  expect(screen.getByText('4.9 MB')).toBeVisible();
  expect(screen.getByRole('status')).toHaveTextContent('Interface update');
  expect(screen.getByRole('button', { name: 'Later' })).toBeEnabled();
  expect(screen.getByRole('button', { name: 'Close' })).toBeEnabled();
  fireEvent.click(screen.getByRole('button', { name: 'Download update' }));
  expect(updates.prepare).toHaveBeenCalledWith(release.version);
  rerender(view('downloading'));
  expect(screen.getByText('42%')).toBeVisible();
  rerender(view('busy'));
  expect(screen.getByRole('alert')).toHaveTextContent('Calculation in progress');
  fireEvent.click(screen.getByRole('button', { name: 'Restart to update' }));
  expect(updates.apply).toHaveBeenCalledWith(release.version);
});
