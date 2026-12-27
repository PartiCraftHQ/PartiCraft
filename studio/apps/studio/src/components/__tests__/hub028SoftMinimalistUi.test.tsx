/**
 * @vitest-environment jsdom
 */
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { IntlTestWrapper } from '../../i18n/test-utils';
import Hub from '../Hub';
import { Navigation } from '../Layout/NavigationPanel';
import { applyThemeTokens, themes } from '../../theme/theme-tokens';

const mocks = vi.hoisted(() => ({
  navigate: vi.fn(),
  openSession: vi.fn(),
  fetchSessions: vi.fn(),
  selectProject: vi.fn(),
  refreshProjects: vi.fn(),
  setName: vi.fn(),
  setAppUserModelId: vi.fn(),
  setPath: vi.fn(),
}));

vi.mock('electron', () => ({
  app: {
    isPackaged: false,
    getVersion: () => '1.9.10',
    getAppPath: () => 'C:/workspace/apps/studio',
    getPath: (name: string) => `C:/mock-electron/${name}`,
    setName: mocks.setName,
    setAppUserModelId: mocks.setAppUserModelId,
    setPath: mocks.setPath,
  },
}));

vi.mock('../ChatInput', () => ({
  default: () => <div data-testid="hub028-chat-input" />,
}));

vi.mock('../LoadingIndicator', () => ({ default: () => <div /> }));

vi.mock('../ConfigContext', () => ({
  useConfig: () => ({ extensionsList: [] }),
}));

vi.mock('../../projects/ProjectContext', () => ({
  useProject: () => ({
    activeProject: null,
    projects: [],
    selectProject: mocks.selectProject,
    refreshProjects: mocks.refreshProjects,
  }),
}));

vi.mock('../../projects/projectStore', () => ({
  listTemporaryProjects: () => [],
  ensureProject: vi.fn(),
  saveProjectArchive: vi.fn(),
}));

vi.mock('../Layout/NavigationContext', () => ({
  useNavigationContext: () => ({ isNavExpanded: true }),
}));

vi.mock('../../hooks/useNavigationSessions', () => ({
  useNavigationSessions: () => ({
    recentSessionsByProject: [],
    isLoadingSessions: false,
    activeSessionId: null,
    fetchSessions: mocks.fetchSessions,
    handleNavClick: mocks.navigate,
    handleSessionClick: mocks.openSession,
  }),
}));

vi.mock('../../hooks/useNavigationItems', () => ({
  NAV_ITEMS: [],
  SETTINGS_NAV_ITEM: { id: 'settings', path: '/settings', icon: () => null },
  getNavItemLabel: () => 'Settings',
}));

vi.mock('../../jobs/useJobUpdates', () => ({
  useJobUpdates: () => ({ active_count: 0 }),
}));

vi.mock('../../acp/sessions', () => ({
  acpRenameSession: vi.fn(),
  acpDeleteSession: vi.fn(),
  acpListRecentSessions: vi.fn(async () => []),
}));

vi.mock('../../utils/workingDir', () => ({
  getInitialWorkingDir: () => '/tmp/particraft',
  getEffectiveWorkingDir: () => Promise.resolve('/tmp/particraft'),
}));

vi.mock('../../utils/nextChatExtensions', () => ({
  createNextChatExtensionDraft: () => ({}),
  selectNextChatExtensions: () => [],
}));

vi.mock('../../sessions', () => ({ createSession: vi.fn() }));
vi.mock('../../acp/errors', () => ({ formatAcpError: (err: unknown) => String(err) }));
vi.mock('../../toasts', () => ({ toastError: vi.fn() }));

describe('Soft-minimalist UI & dual-client isolation', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    vi.stubGlobal(
      'ResizeObserver',
      class {
        observe() {}
        unobserve() {}
        disconnect() {}
      }
    );
  });

  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  it('renders blank new-chat canvas with centered tagline, glowing welcome composer, zero below-composer capsules, and zero AI context dots', () => {
    const { container } = render(
      <IntlTestWrapper>
        <Hub setView={vi.fn()} draftRef={{ current: '' }} />
      </IntlTestWrapper>
    );

    // Ambient 2B water-wave canvas backdrop active; no SimulationShowcase video
    expect(screen.getByTestId('project-new-chat')).toHaveAttribute('data-home-background', 'ambient');
    expect(screen.getByTestId('hub-bg-ambient')).toBeInTheDocument();
    expect(container.querySelector('[data-testid="hub-bg-ambient"] canvas')).not.toBeNull();
    expect(container.querySelector('video')).toBeNull();
    expect(container.querySelector('.pc-home-kelvin')).toBeNull();

    // Centered headline + subtitle + welcome halo composer with orbiting ring
    expect(screen.getByRole('heading', { level: 1 })).toBeInTheDocument();
    expect(container.querySelector('.pc-composer')).not.toBeNull();
    expect(container.querySelector('.pc-composer-welcome')).not.toBeNull();
    expect(container.querySelector('.pc-composer-ring')).not.toBeNull();
    expect(screen.getByTestId('hub028-chat-input')).toBeInTheDocument();

    // Zero AI-flavored leading dot on context switcher and popover
    expect(container.querySelector('.pc-chat-context-dot')).toBeNull();
    const trigger = screen.getByTestId('hub-context-trigger');
    expect(trigger.querySelector('svg')).not.toBeNull();
    fireEvent.click(trigger);
    expect(document.querySelector('.pc-chat-context-dot')).toBeNull();

    // below-composer quick-task capsules are retired in favor of in-composer typewriter prompts
    expect(container.querySelector('.pc-home-tasks')).toBeNull();
    expect(container.querySelectorAll('.pc-home-entries button')).toHaveLength(0);
  });

  it('renders the 3-item sidebar footer: Account placeholder + icon-only Dashboard + icon-only Settings', () => {
    render(
      <MemoryRouter initialEntries={['/']}>
        <Navigation />
      </MemoryRouter>,
      { wrapper: IntlTestWrapper }
    );

    const accountSlot = screen.getByTestId('sidebar-account-slot');
    expect(accountSlot).toBeInTheDocument();
    expect(accountSlot).toHaveClass('flex-1');
    expect(within(accountSlot).getByText('Local Account')).toBeInTheDocument();
    expect(within(accountSlot).getByText('Local Workspace')).toBeInTheDocument();

    const dashboardBtn = screen.getByTestId('sidebar-dashboard-button');
    expect(dashboardBtn).toHaveAttribute('aria-label', 'Dashboard');
    expect(dashboardBtn.textContent?.trim()).toBe('');
    expect(dashboardBtn.querySelector('svg')).not.toBeNull();

    const settingsBtn = screen.getByTestId('sidebar-settings-button');
    expect(settingsBtn).toHaveAttribute('aria-label', 'Settings');
    expect(settingsBtn.textContent?.trim()).toBe('');
    expect(settingsBtn.querySelector('svg')).not.toBeNull();

    fireEvent.click(settingsBtn);
    expect(mocks.navigate).toHaveBeenCalledWith('/settings');
  });

  it('calibrates all 4 soft-minimalist themes, inset sheets, pillow composer, and same-polarity frosted toasts', () => {
    expect(Object.keys(themes)).toEqual(['light', 'paper', 'slate', 'dark']);

    applyThemeTokens('dark');
    expect(document.documentElement.style.getPropertyValue('--color-background-secondary')).toBe('#131417');
    expect(document.documentElement.style.getPropertyValue('--color-background-primary')).toBe('#1b1d22');

    applyThemeTokens('slate');
    expect(document.documentElement.style.getPropertyValue('--color-background-secondary')).toBe('#111317');
    expect(document.documentElement.style.getPropertyValue('--color-background-primary')).toBe('#171a1f');

    applyThemeTokens('light');
    expect(document.documentElement.style.getPropertyValue('--color-background-secondary')).toBe('#f1f2f5');
    expect(document.documentElement.style.getPropertyValue('--color-background-primary')).toBe('#ffffff');

    applyThemeTokens('paper');
    expect(document.documentElement.style.getPropertyValue('--color-background-secondary')).toBe('#ece8df');
    expect(document.documentElement.style.getPropertyValue('--color-background-primary')).toBe('#faf8f3');

    const mainCss = fs.readFileSync(path.resolve(__dirname, '../../styles/main.css'), 'utf8');
    expect(mainCss).toContain('.pc-inset-sheet');
    expect(mainCss).toContain('border-radius: var(--pc-sheet-radius, 18px) !important;');
    expect(mainCss).toContain('border-radius: 22px !important;');
    expect(mainCss).toContain('background-color: var(--pc-toast-bg) !important;');
    expect(mainCss).toContain('backdrop-filter: blur(20px) saturate(145%) !important;');
    expect(mainCss).not.toContain('background-color: var(--background-inverse)');
    expect(mainCss).not.toContain('.pc-chat-context-dot');
  });

  it('isolates PARTICRAFT_USER_DATA_DIR with lightweight config seeding while skipping heavy caches', async () => {
    const tmpRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'particraft-hub028-userdata-'));
    try {
      const sourceDir = path.join(tmpRoot, 'baseline-userData');
      const targetDir = path.join(tmpRoot, 'compare-userData');
      fs.mkdirSync(path.join(sourceDir, 'Partitions', 'particraft', 'Local Storage'), {
        recursive: true,
      });
      fs.mkdirSync(path.join(sourceDir, 'Cache'), { recursive: true });
      fs.mkdirSync(path.join(sourceDir, 'GPUCache'), { recursive: true });
      fs.writeFileSync(path.join(sourceDir, 'settings.json'), '{"theme":"dark"}', 'utf8');
      fs.writeFileSync(
        path.join(sourceDir, 'Partitions', 'particraft', 'Local Storage', 'prefs.ldb'),
        'small-state',
        'utf8'
      );
      fs.writeFileSync(path.join(sourceDir, 'Cache', 'heavy.bin'), 'skip-me', 'utf8');
      fs.writeFileSync(path.join(sourceDir, 'GPUCache', 'shader.bin'), 'skip-me', 'utf8');

      const { applyUserDataDirOverride } = await import('../../main/identity');
      const setPathMock = vi.fn();
      const fakeApp = {
        getPath: (name: 'userData' | 'appData') =>
          name === 'userData' ? sourceDir : tmpRoot,
        setPath: setPathMock,
      };

      // Unset env var is a clean no-op
      expect(applyUserDataDirOverride({ env: {}, electronApp: fakeApp })).toBeNull();
      expect(setPathMock).not.toHaveBeenCalled();

      // First run with PARTICRAFT_USER_DATA_DIR seeds lightweight config + Local Storage only
      const applied = applyUserDataDirOverride({
        env: { PARTICRAFT_USER_DATA_DIR: targetDir },
        electronApp: fakeApp,
      });
      expect(applied).toBe(path.resolve(targetDir));
      expect(setPathMock).toHaveBeenCalledWith('userData', path.resolve(targetDir));
      expect(fs.readFileSync(path.join(targetDir, 'settings.json'), 'utf8')).toBe(
        '{"theme":"dark"}'
      );
      expect(
        fs.readFileSync(
          path.join(targetDir, 'Partitions', 'particraft', 'Local Storage', 'prefs.ldb'),
          'utf8'
        )
      ).toBe('small-state');
      expect(fs.existsSync(path.join(targetDir, 'Cache'))).toBe(false);
      expect(fs.existsSync(path.join(targetDir, 'GPUCache'))).toBe(false);
      expect(fs.existsSync(path.join(targetDir, 'PartiCraft-Compare-Seeded.flag'))).toBe(true);

      // Second run respects seeded flag and never overwrites user edits
      fs.writeFileSync(path.join(targetDir, 'settings.json'), '{"theme":"paper"}', 'utf8');
      applyUserDataDirOverride({
        env: { PARTICRAFT_USER_DATA_DIR: targetDir },
        electronApp: fakeApp,
      });
      expect(fs.readFileSync(path.join(targetDir, 'settings.json'), 'utf8')).toBe(
        '{"theme":"paper"}'
      );
    } finally {
      fs.rmSync(tmpRoot, { recursive: true, force: true });
    }
  });
});
