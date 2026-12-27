import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { MemoryRouter } from 'react-router';
import { ToastContainer, toast } from 'react-toastify';
import { IntlTestWrapper } from '../../i18n/test-utils';
import { ThemeProvider } from '../../contexts/ThemeContext';
import { NavigationProvider } from '../Layout/NavigationContext';
import { TooltipProvider } from '../ui/Tooltip';
import SettingsView from '../settings/SettingsView';
import ThemeSelector from '../Sidebar/ThemeSelector';
import AppearanceSettingsSection from '../settings/appearance/AppearanceSettingsSection';
import Hub from '../Hub';
import { resolveThemeBackdrop } from '../AmbientWaterWaveBackdrop';
import { SoftDatePicker } from '../ui/SoftDatePicker';
import { CuteModelingTreeIcon } from '../Geometry/ModelTreeIcons';
import { PrecisionCadModelTree } from '../Geometry/PrecisionCadModelTree';
import { ToastCloseButton, ToastTypeIcon, toastError, toastSuccess } from '../../toasts';
import { themeDefaultDisplay, isViewportWhiteLocked } from '../Simulation/viewSettings';
import { applyThemeTokens } from '../../theme/theme-tokens';
import { defaultSettings } from '../../utils/settings';
import {
  resetUiAppearancePreferencesForTests,
  updateUiAppearancePreference,
} from '../../utils/uiPreferences';
import type { CadDocument } from '../../geometry/precisionCad';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';

vi.mock('../../contexts/FeaturesContext', () => ({
  useFeatures: () => ({ localInference: false }),
}));

vi.mock('../../utils/analytics', () => ({
  trackSettingsTabViewed: vi.fn(),
  trackSettingToggled: vi.fn(),
}));

vi.mock('../settings/models/ModelsSection', () => ({
  default: () => <div data-testid="mock-models-section">ModelsSection</div>,
}));

vi.mock('../settings/compute/ComputeEnvironmentSettings', () => ({
  ComputeEnvironmentSettings: () => <div data-testid="mock-compute-section">ComputeSection</div>,
}));

vi.mock('../settings/keyboard/KeyboardShortcutsSection', () => ({
  default: () => <div data-testid="mock-keyboard-section">KeyboardSection</div>,
}));

vi.mock('../settings/mode/ModeSection', () => ({
  ModeSection: () => <div data-testid="mock-mode-section">ModeSection</div>,
}));

vi.mock('../settings/security/SecurityToggle', () => ({
  SecurityToggle: () => <div data-testid="mock-security-toggle">SecurityToggle</div>,
}));

vi.mock('../settings/response_styles/ResponseStylesSection', () => ({
  ResponseStylesSection: () => <div data-testid="mock-response-styles">ResponseStyles</div>,
}));

vi.mock('../settings/dictation/DictationSettings', () => ({
  DictationSettings: () => <div data-testid="mock-dictation">Dictation</div>,
}));

vi.mock('../settings/AgentLoopSettings', () => ({
  default: () => <div data-testid="mock-agent-loop-settings">AgentLoopSettings</div>,
}));

vi.mock('../ConfigContext', () => ({
  useConfig: () => ({
    read: vi.fn(async () => undefined),
    upsert: vi.fn(async () => undefined),
    extensionsList: [],
  }),
}));

vi.mock('../ChatInput', () => ({
  default: () => <div data-testid="mock-hub-chat-input" />,
}));

vi.mock('../LoadingIndicator', () => ({
  default: () => <div />,
}));

vi.mock('../../projects/ProjectContext', () => ({
  useProject: () => ({
    activeProject: null,
    projects: [],
    refreshProjects: vi.fn(),
    selectProject: vi.fn(),
  }),
}));

vi.mock('../../utils/workingDir', () => ({
  getInitialWorkingDir: () => '/tmp/particraft',
  getEffectiveWorkingDir: () => Promise.resolve('/tmp/particraft'),
}));

function installMatchMedia(dark = true) {
  Object.defineProperty(window, 'matchMedia', {
    writable: true,
    configurable: true,
    value: vi.fn().mockImplementation((query: string) => ({
      matches: query.includes('dark') ? dark : false,
      media: query,
      onchange: null,
      addListener: vi.fn(),
      removeListener: vi.fn(),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      dispatchEvent: vi.fn(),
    })),
  });
}

const sampleCadModel: CadDocument = {
  id: 'doc-tree-1',
  revision: 1,
  unit: 'mm',
  model_type: 'feature_model',
  parameters: {
    features: [
      {
        id: 'box-1',
        kind: 'box',
        label: 'Water column',
        width_mm: 100,
        depth_mm: 50,
        height_mm: 80,
      },
    ],
  },
};

describe('HUB-029: 13-item UI polish & Settings Center IA overhaul', () => {
  beforeEach(() => {
    localStorage.clear();
    installMatchMedia(true);
    resetUiAppearancePreferencesForTests();
    document.documentElement.classList.remove('dark', 'light');
    delete document.documentElement.dataset.theme;
    delete document.documentElement.dataset.viewportBackdrop;
    delete document.documentElement.dataset.accent;
    delete document.documentElement.dataset.homeBackground;
    delete document.documentElement.dataset.surfaceRadius;
    Object.assign(window.electron, {
      getSetting: vi.fn(async (key: keyof typeof defaultSettings) => defaultSettings[key]),
      setSetting: vi.fn(async () => undefined),
      broadcastThemeChange: vi.fn(),
      setZoomFactor: vi.fn(),
      getZoomFactor: vi.fn(() => 1),
      getMenuBarIconState: vi.fn(async () => true),
      getWakelockState: vi.fn(async () => false),
      getSpellcheckState: vi.fn(async () => true),
      setSpellcheck: vi.fn(async () => true),
      setMenuBarIcon: vi.fn(async () => true),
      setWakelock: vi.fn(async () => true),
      on: vi.fn(),
      off: vi.fn(),
    });
  });

  afterEach(() => {
    act(() => {
      toast.dismiss();
    });
    cleanup();
    resetUiAppearancePreferencesForTests();
    vi.restoreAllMocks();
  });

  it('① & ⑤ upgrades sidebar dashboard/settings buttons to h-9 w-9 rounded-xl and adds hover pin button left of menu button', () => {
    const navSrc = readFileSync(
      resolve(__dirname, '../Layout/NavigationPanel.tsx'),
      'utf-8'
    );
    const resSrc = readFileSync(
      resolve(__dirname, '../Geometry/ProjectResources.tsx'),
      'utf-8'
    );

    expect(navSrc).toContain('h-9 w-9 shrink-0 items-center justify-center rounded-xl');
    expect(navSrc).toContain('h-[18px] w-[18px]');
    expect(resSrc).toContain('relative h-9 w-9 shrink-0 rounded-xl');
    expect(resSrc).toContain('h-[18px] w-[18px]');

    const pinIdx = navSrc.indexOf('data-testid="session-hover-pin-button"');
    const menuIdx = navSrc.indexOf('<SidebarMenuButton', pinIdx);
    expect(pinIdx).toBeGreaterThan(-1);
    expect(menuIdx).toBeGreaterThan(pinIdx);
  });

  it('② uses soft 16px frosted capsule toasts with custom soft icons and no 3px left bar or 2px buttons', async () => {
    const cssSrc = readFileSync(resolve(__dirname, '../../styles/main.css'), 'utf-8');
    expect(cssSrc).not.toContain('border-left-width: 3px');
    expect(cssSrc).toContain('border-radius: 16px !important');

    render(
      <IntlTestWrapper>
        <MemoryRouter>
          <ToastContainer
            aria-label="Toast notifications"
            closeButton={ToastCloseButton}
            icon={ToastTypeIcon}
            position="top-right"
            autoClose={false}
          />
        </MemoryRouter>
      </IntlTestWrapper>
    );

    act(() => {
      toastSuccess({ title: 'Model switched', msg: 'Gemini 4 Neon' });
      toastError({ title: 'Error', msg: 'Failed', traceback: 'trace' });
    });

    await waitFor(() => {
      const icons = screen.getAllByTestId('pc-toast-icon');
      expect(icons.length).toBeGreaterThanOrEqual(2);
      expect(icons[0]).toHaveAttribute('data-toast-icon-type', 'success');
      expect(icons[1]).toHaveAttribute('data-toast-icon-type', 'error');
    });
  });

  it('③ embeds each thinking label in its selectable segment', () => {
    const modalSrc = readFileSync(
      resolve(__dirname, '../settings/models/subcomponents/SwitchModelModal.tsx'), 'utf-8'
    );
    expect(modalSrc).toContain('id="thinking-depth"');
    expect(modalSrc).toContain('aria-pressed=');
    expect(modalSrc).not.toContain('type="range"');
  });

  it('④ & ⑨ matches 3D viewport background per theme with studio spotlight and retires white-lock', async () => {
    applyThemeTokens('dark');
    expect(themeDefaultDisplay()).toEqual({ background: '#1b1d22', backgroundStyle: 'studio' });

    applyThemeTokens('slate');
    expect(themeDefaultDisplay()).toEqual({ background: '#171a1f', backgroundStyle: 'studio' });

    applyThemeTokens('light');
    expect(themeDefaultDisplay()).toEqual({ background: '#f6f8fc', backgroundStyle: 'studio' });

    applyThemeTokens('paper');
    expect(themeDefaultDisplay()).toEqual({ background: '#f7f4ec', backgroundStyle: 'studio' });

    await updateUiAppearancePreference('lockViewportWhiteBackground', true);
    expect(isViewportWhiteLocked()).toBe(false);
    applyThemeTokens('dark');
    expect(themeDefaultDisplay().background).toBe('#1b1d22');

    // retired viewport backdrop overrides are ignored and always follow active theme spotlight.
    await updateUiAppearancePreference('viewportBackdropPreset', 'studio_light');
    expect(themeDefaultDisplay()).toEqual({ background: '#1b1d22', backgroundStyle: 'studio' });

    await updateUiAppearancePreference('viewportBackdropPreset', 'studio_dark');
    applyThemeTokens('light');
    expect(themeDefaultDisplay()).toEqual({ background: '#f6f8fc', backgroundStyle: 'studio' });

    document.documentElement.dataset.viewportBackdrop = 'dark-studio';
    expect(themeDefaultDisplay()).toEqual({ background: '#f6f8fc', backgroundStyle: 'studio' });
  });

  it('⑥ & ⑬ re-architects SettingsView with General first, standalone Appearance, no External Backend tab, and deep-link compat', async () => {
    const { rerender } = render(
      <IntlTestWrapper>
        <MemoryRouter>
          <ThemeProvider>
            <NavigationProvider>
              <SettingsView onClose={vi.fn()} setView={vi.fn()} viewOptions={{}} />
            </NavigationProvider>
          </ThemeProvider>
        </MemoryRouter>
      </IntlTestWrapper>
    );

    const tabs = screen.getAllByRole('tab');
    expect(tabs.map((tab) => tab.getAttribute('data-testid'))).toEqual([
      'settings-general-tab',
      'settings-appearance-tab',
      'settings-models-tab',
      'settings-chat-tab',
      'settings-compute-tab',
      'settings-keyboard-tab',
    ]);

    // General tab is active by default, External Backend tab is completely removed
    expect(screen.getByTestId('settings-general-tab')).toHaveAttribute('aria-selected', 'true');
    expect(screen.queryByTestId('settings-sharing-tab')).toBeNull();
    expect(screen.getByTestId('general-settings-section')).toBeInTheDocument();

    // Deep-link 'sharing' / 'agent' routes into Chat & Agent where AgentLoopSettings lives
    rerender(
      <IntlTestWrapper>
        <MemoryRouter>
          <ThemeProvider>
            <NavigationProvider>
              <SettingsView
                onClose={vi.fn()}
                setView={vi.fn()}
                viewOptions={{ section: 'sharing' }}
              />
            </NavigationProvider>
          </ThemeProvider>
        </MemoryRouter>
      </IntlTestWrapper>
    );
    await waitFor(() => {
      expect(screen.getByTestId('settings-chat-tab')).toHaveAttribute('aria-selected', 'true');
      expect(screen.getByTestId('mock-agent-loop-settings')).toBeInTheDocument();
    });

    // Deep-link 'styles' routes into Appearance
    rerender(
      <IntlTestWrapper>
        <MemoryRouter>
          <ThemeProvider>
            <NavigationProvider>
              <SettingsView
                onClose={vi.fn()}
                setView={vi.fn()}
                viewOptions={{ section: 'styles' }}
              />
            </NavigationProvider>
          </ThemeProvider>
        </MemoryRouter>
      </IntlTestWrapper>
    );
    await waitFor(() => {
      expect(screen.getByTestId('settings-appearance-tab')).toHaveAttribute('aria-selected', 'true');
      expect(screen.getByTestId('appearance-settings-section')).toBeInTheDocument();
    });
  });

  it('⑦ renders large theme preview cards with clean natural labels', () => {
    render(
      <IntlTestWrapper>
        <ThemeProvider>
          <ThemeSelector horizontal />
        </ThemeProvider>
      </IntlTestWrapper>
    );

    expect(screen.getByTestId('theme-card-grid')).toBeInTheDocument();
    expect(screen.getByTestId('light-mode-button')).toHaveTextContent('Light');
    expect(screen.getByTestId('paper-mode-button')).toHaveTextContent('Warm');
    expect(screen.getByTestId('slate-mode-button')).toHaveTextContent('Slate');
    expect(screen.getByTestId('dark-mode-button')).toHaveTextContent('Dark');
    expect(screen.getByTestId('system-mode-button')).toHaveTextContent('System');
  });

  it('⑧ & ⑨ & ⑬ provides live code/font/accent/radius previews in AppearanceSettingsSection, removes home-bg selector, and renders ambient water-wave Hub backdrop', async () => {
    render(
      <IntlTestWrapper>
        <ThemeProvider>
          <AppearanceSettingsSection />
        </ThemeProvider>
      </IntlTestWrapper>
    );

    expect(screen.queryByTestId('lock-viewport-white-switch')).toBeNull();
    expect(screen.queryByTestId('viewport-backdrop-theme_spotlight')).toBeNull();
    expect(screen.queryByTestId('viewport-backdrop-studio_light')).toBeNull();
    expect(screen.queryByTestId('viewport-backdrop-studio_dark')).toBeNull();
    // Home page background selector card is removed from Appearance settings.
    expect(screen.queryByTestId('home-bg-blank')).toBeNull();
    expect(screen.queryByTestId('home-bg-ambient')).toBeNull();
    expect(screen.queryByTestId('home-bg-dots')).toBeNull();
    expect(screen.queryByTestId('home-bg-contour')).toBeNull();
    expect(screen.queryByTestId('home-bg-showcase')).toBeNull();
    expect(screen.getByTestId('reduce-motion-switch')).toBeInTheDocument();
    expect(screen.getByTestId('chat-font-live-preview')).not.toHaveClass('truncate');
    expect(screen.getByText('return cells[0]').parentElement).toHaveClass('border-l-2', 'border-text-danger');
    expect(screen.getByText(/return cells\.reduce/).parentElement).toHaveClass('border-l-2', 'border-text-success');

    // accent color swatches have zero color names in visible text or title attributes.
    const defaultAccentBtn = screen.getByTestId('accent-color-default');
    const auroraAccentBtn = screen.getByTestId('accent-color-aurora');
    expect(defaultAccentBtn).toHaveTextContent('');
    expect(defaultAccentBtn).toHaveAttribute('aria-label', 'Default');
    expect(defaultAccentBtn).not.toHaveAttribute('title');
    expect(auroraAccentBtn).toHaveTextContent('');
    expect(auroraAccentBtn).toHaveAttribute('aria-label', 'Accent 2');
    expect(auroraAccentBtn).not.toHaveAttribute('title');

    const codePreview = screen.getByTestId('code-style-live-preview');
    expect(codePreview).toHaveAttribute('data-line-numbers', 'false');
    expect(codePreview).toHaveAttribute('data-word-wrap', 'false');
    expect(codePreview).toHaveAttribute('data-ligatures', 'false');

    fireEvent.click(screen.getByRole('button', { name: 'Monospace font' }));
    fireEvent.click(await screen.findByRole('button', { name: 'JetBrains Mono' }));
    expect(codePreview.style.fontFamily).toContain('JetBrains Mono');
    fireEvent.click(screen.getByTestId('code-ligatures-switch'));
    fireEvent.click(screen.getByTestId('code-line-numbers-switch'));
    fireEvent.click(screen.getByTestId('code-word-wrap-switch'));
    fireEvent.click(screen.getByTestId('accent-color-aurora'));
    fireEvent.click(screen.getByTestId('surface-radius-standard'));

    await waitFor(() => {
      expect(codePreview).toHaveAttribute('data-line-numbers', 'true');
      expect(codePreview).toHaveAttribute('data-word-wrap', 'true');
      expect(codePreview).toHaveAttribute('data-ligatures', 'true');
      expect(screen.getAllByTestId('code-preview-line-number').length).toBeGreaterThan(0);
      expect(document.documentElement.dataset.accent).toBe('aurora');
      expect(document.documentElement.dataset.surfaceRadius).toBe('standard');
      expect(document.documentElement.style.getPropertyValue('--pc-sheet-radius')).toBe('12px');
    });

    cleanup();

    // Hub always renders the 2B ambient water-wave backdrop pinned to outer overflow-hidden frame,
    // separated from the inner overflow-y-auto scroll container so scrolling never truncates the backdrop.
    const { rerender } = render(
      <IntlTestWrapper>
        <Hub setView={vi.fn()} draftRef={{ current: '' }} />
      </IntlTestWrapper>
    );
    const homeRoot = screen.getByTestId('project-new-chat');
    expect(homeRoot).toHaveAttribute('data-home-background', 'ambient');
    expect(homeRoot).toHaveClass('overflow-hidden');
    expect(homeRoot).not.toHaveClass('overflow-y-auto');
    const ambientBackdrop = screen.getByTestId('hub-bg-ambient');
    const scrollContainer = screen.getByTestId('hub-scroll-container');
    expect(ambientBackdrop).toBeInTheDocument();
    expect(scrollContainer).toHaveClass('overflow-y-auto');
    expect(ambientBackdrop.parentElement).toBe(homeRoot);
    expect(scrollContainer.contains(ambientBackdrop)).toBe(false);
    expect(scrollContainer.querySelector('.pc-home-layout')).not.toBeNull();
    const waveCanvas = ambientBackdrop.querySelector('canvas');
    expect(waveCanvas).not.toBeNull();
    expect(waveCanvas).toHaveAttribute('width', '336');
    expect(waveCanvas).toHaveAttribute('height', '216');

    // Project-scoped Hub also keeps the unified ambient water-wave backdrop.
    rerender(
      <IntlTestWrapper>
        <Hub setView={vi.fn()} draftRef={{ current: '' }} projectScoped />
      </IntlTestWrapper>
    );
    expect(screen.getByTestId('project-new-chat')).toHaveAttribute('data-home-background', 'ambient');
    expect(screen.getByTestId('hub-bg-ambient')).toBeInTheDocument();
  });

  it('HUB-033 aligns all 4 theme backdrops with --pc-sheet RGB, honors reduce-motion static frame, and pauses when hidden', async () => {
    const drawImage = vi.fn();
    const putImageData = vi.fn();
    const latestFrames: Uint8ClampedArray[] = [];

    const origGetContext = HTMLCanvasElement.prototype.getContext;
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockImplementation(function (
      this: HTMLCanvasElement,
      type: string
    ) {
      if (type !== '2d') return null;
      return {
        imageSmoothingEnabled: false,
        imageSmoothingQuality: 'low',
        createImageData: (w: number, h: number) => ({
          width: w,
          height: h,
          data: new Uint8ClampedArray(w * h * 4),
        }),
        putImageData: (img: ImageData) => {
          latestFrames.push(new Uint8ClampedArray(img.data));
          putImageData(img);
        },
        drawImage,
      } as unknown as CanvasRenderingContext2D;
    });

    const rafCallbacks: FrameRequestCallback[] = [];
    const rafSpy = vi
      .spyOn(window, 'requestAnimationFrame')
      .mockImplementation((cb: FrameRequestCallback) => {
        rafCallbacks.push(cb);
        return rafCallbacks.length;
      });
    const cancelRafSpy = vi.spyOn(window, 'cancelAnimationFrame').mockImplementation(() => {});

    try {
      document.documentElement.style.removeProperty('--pc-sheet');
      document.documentElement.classList.add('dark');
      document.documentElement.dataset.theme = 'dark';
      document.documentElement.dataset.reduceMotion = 'true';
      expect(resolveThemeBackdrop()).toEqual({ base: [27, 29, 34], isLight: false });

      render(
        <IntlTestWrapper>
          <Hub setView={vi.fn()} draftRef={{ current: '' }} />
        </IntlTestWrapper>
      );

      // Static single frame painted at t=2.6 with zero rAF loop for ambient canvas when reduceMotion=true
      expect(putImageData).toHaveBeenCalledTimes(1);
      expect(drawImage).toHaveBeenCalledWith(expect.any(HTMLCanvasElement), 0, 0, 336, 216);
      // 1. dark (#1b1d22 -> [27, 29, 34])
      const darkFrame = latestFrames[latestFrames.length - 1];
      expect(Math.abs(darkFrame[0] - 27)).toBeLessThanOrEqual(1);
      expect(Math.abs(darkFrame[1] - 29)).toBeLessThanOrEqual(1);
      expect(Math.abs(darkFrame[2] - 34)).toBeLessThanOrEqual(1);
      expect(darkFrame[3]).toBe(255);

      // 2. slate (#171a1f -> [23, 26, 31])
      let prevPaints = putImageData.mock.calls.length;
      act(() => {
        document.documentElement.dataset.theme = 'slate';
      });
      expect(resolveThemeBackdrop()).toEqual({ base: [23, 26, 31], isLight: false });
      await waitFor(() => {
        expect(putImageData.mock.calls.length).toBeGreaterThan(prevPaints);
      });
      const slateFrame = latestFrames[latestFrames.length - 1];
      expect(Math.abs(slateFrame[0] - 23)).toBeLessThanOrEqual(1);
      expect(Math.abs(slateFrame[1] - 26)).toBeLessThanOrEqual(1);
      expect(Math.abs(slateFrame[2] - 31)).toBeLessThanOrEqual(1);

      // 3. paper (#faf8f3 -> [250, 248, 243])
      prevPaints = putImageData.mock.calls.length;
      act(() => {
        document.documentElement.classList.remove('dark');
        document.documentElement.classList.add('light');
        document.documentElement.dataset.theme = 'paper';
      });
      expect(resolveThemeBackdrop()).toEqual({ base: [250, 248, 243], isLight: true });
      await waitFor(() => {
        expect(putImageData.mock.calls.length).toBeGreaterThan(prevPaints);
      });
      const paperFrame = latestFrames[latestFrames.length - 1];
      expect(Math.abs(paperFrame[0] - 250)).toBeLessThanOrEqual(1);
      expect(Math.abs(paperFrame[1] - 248)).toBeLessThanOrEqual(1);
      expect(Math.abs(paperFrame[2] - 243)).toBeLessThanOrEqual(1);

      // 4. light (#ffffff -> [255, 255, 255])
      prevPaints = putImageData.mock.calls.length;
      act(() => {
        document.documentElement.dataset.theme = 'light';
      });
      expect(resolveThemeBackdrop()).toEqual({ base: [255, 255, 255], isLight: true });
      await waitFor(() => {
        expect(putImageData.mock.calls.length).toBeGreaterThan(prevPaints);
      });
      const lightFrame = latestFrames[latestFrames.length - 1];
      expect(Math.abs(lightFrame[0] - 255)).toBeLessThanOrEqual(1);
      expect(Math.abs(lightFrame[1] - 255)).toBeLessThanOrEqual(1);
      expect(Math.abs(lightFrame[2] - 255)).toBeLessThanOrEqual(1);

      // Single-source CSS variable priority: --pc-sheet overrides fallback (#rrggbb and #rgb)
      prevPaints = putImageData.mock.calls.length;
      act(() => {
        document.documentElement.style.setProperty('--pc-sheet', '#171a1f');
      });
      expect(resolveThemeBackdrop()).toEqual({ base: [23, 26, 31], isLight: false });
      await waitFor(() => {
        expect(putImageData.mock.calls.length).toBeGreaterThan(prevPaints);
      });
      const cssVarFrame = latestFrames[latestFrames.length - 1];
      expect(Math.abs(cssVarFrame[0] - 23)).toBeLessThanOrEqual(1);
      expect(Math.abs(cssVarFrame[1] - 26)).toBeLessThanOrEqual(1);
      expect(Math.abs(cssVarFrame[2] - 31)).toBeLessThanOrEqual(1);

      act(() => {
        document.documentElement.style.setProperty('--pc-sheet', '#fff');
      });
      expect(resolveThemeBackdrop()).toEqual({ base: [255, 255, 255], isLight: true });
      act(() => {
        document.documentElement.style.removeProperty('--pc-sheet');
      });

      // Disabling reduce-motion schedules animation rAF; hiding document cancels it
      const rafBefore = rafSpy.mock.calls.length;
      act(() => {
        document.documentElement.dataset.reduceMotion = 'false';
      });
      await waitFor(() => {
        expect(rafSpy.mock.calls.length).toBeGreaterThan(rafBefore);
      });

      const cancelBefore = cancelRafSpy.mock.calls.length;
      Object.defineProperty(document, 'hidden', { configurable: true, value: true });
      act(() => {
        document.dispatchEvent(new Event('visibilitychange'));
      });
      expect(cancelRafSpy.mock.calls.length).toBeGreaterThan(cancelBefore);
    } finally {
      Object.defineProperty(document, 'hidden', { configurable: true, value: false });
      document.documentElement.style.removeProperty('--pc-sheet');
      delete document.documentElement.dataset.reduceMotion;
      HTMLCanvasElement.prototype.getContext = origGetContext;
    }
  });

  it('⑩ eliminates dark skeleton blotches in SessionListView & MainPanelLayout', () => {
    const listSrc = readFileSync(
      resolve(__dirname, '../sessions/SessionListView.tsx'),
      'utf-8'
    );
    const layoutSrc = readFileSync(
      resolve(__dirname, '../Layout/MainPanelLayout.tsx'),
      'utf-8'
    );
    const skelSrc = readFileSync(resolve(__dirname, '../ui/skeleton.tsx'), 'utf-8');

    expect(layoutSrc).toContain("backgroundColor = 'bg-transparent'");
    expect(listSrc).toContain('bg-[var(--pc-canvas)]/92');
    expect(listSrc).toContain('(isLoading || showSkeleton) && !showContent');
    expect(skelSrc).not.toContain('bg-background-secondary');
  });

  it('⑪ replaces native date inputs in JobsPage with custom SoftDatePicker supporting calendar selection and quick actions', async () => {
    const jobsSrc = readFileSync(resolve(__dirname, '../Jobs/JobsPage.tsx'), 'utf-8');
    expect(jobsSrc).not.toContain('type="date"');
    expect(jobsSrc).toContain('SoftDatePicker');

    const handleChange = vi.fn();
    render(
      <IntlTestWrapper>
        <SoftDatePicker
          value=""
          onChange={handleChange}
          ariaLabel="Since"
          testId="test-date-picker"
        />
      </IntlTestWrapper>
    );

    fireEvent.click(screen.getByTestId('test-date-picker'));
    const popover = await screen.findByTestId('test-date-picker-popover');
    expect(popover).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Today' }));
    expect(handleChange).toHaveBeenCalledWith(expect.stringMatching(/^\d{4}-\d{2}-\d{2}$/));
  });

  it('⑫ renders CuteModelingTreeIcon in both the floating Modeling Tree trigger and drawer header', () => {
    render(
      <IntlTestWrapper>
        <TooltipProvider>
          <PrecisionCadModelTree
            documents={[sampleCadModel]}
            document={sampleCadModel}
            volumeMm3={400000}
            working={false}
            datasets={[]}
            selectedDatasetPath=""
            layers={null}
            showBody={true}
            onSelectDocument={vi.fn()}
            onToggleBody={vi.fn()}
            onToggleGrid={vi.fn()}
            onToggleSolidParticles={vi.fn()}
            onToggleFluidParticles={vi.fn()}
            onIsolatePhase={vi.fn()}
            onShowAllLayers={vi.fn()}
            onParticlesOnly={vi.fn()}
          />
          <CuteModelingTreeIcon />
        </TooltipProvider>
      </IntlTestWrapper>
    );

    const treeIcons = screen.getAllByTestId('cute-modeling-tree-icon');
    expect(treeIcons.length).toBeGreaterThanOrEqual(2);
    const trigger = screen.getByRole('combobox', { name: 'Model tree' });
    expect(trigger.querySelector('[data-testid="cute-modeling-tree-icon"]')).not.toBeNull();
  });
});
