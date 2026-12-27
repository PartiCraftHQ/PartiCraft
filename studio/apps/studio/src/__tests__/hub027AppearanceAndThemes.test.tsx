import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ToastContainer, toast } from 'react-toastify';
import { IntlTestWrapper } from '../i18n/test-utils';
import { IntlProvider } from 'react-intl';
import zh from '../i18n/messages/zh-CN.json';
import { ThemeProvider } from '../contexts/ThemeContext';
import ThemeSelector from '../components/Sidebar/ThemeSelector';
import GeneralSettingsSection from '../components/settings/general/GeneralSettingsSection';
import AppearanceSettingsSection from '../components/settings/appearance/AppearanceSettingsSection';
import { ParticlePreview } from '../components/Simulation/ParticlePreview';
import { themeDefaultDisplay } from '../components/Simulation/viewSettings';
import { viewportPalette } from '../components/Simulation/viewportTheme';
import { applyThemeTokens, themes } from '../theme/theme-tokens';
import {
  defaultSettings,
  normalizeUiAndChatPreferences,
  resolveToastAutoClose,
} from '../utils/settings';
import {
  resetUiAppearancePreferencesForTests,
  setUiAppearancePreferencesMemory,
  stepUiZoomPercent,
  updateUiAppearancePreference,
} from '../utils/uiPreferences';
import {
  CHIME_DURATION_SEC,
  CHIME_PEAK_GAIN,
  playTactileCompletionChime,
  resetCompletionAudioContextForTests,
} from '../utils/completionSound';
import { ToastCloseButton, toastError, toastSuccess } from '../toasts';

vi.mock('../components/Simulation/SimulationScene', () => ({
  SimulationScene: class {
    supportsWater = true;
    update = vi.fn();
    setHighlightedFaces = vi.fn();
    cameraState = vi.fn(() => null);
    setDisplaySettings = vi.fn();
    dispose = vi.fn();
  },
}));

vi.mock('../hooks/useNavigation', () => ({
  useNavigation: () => vi.fn(),
}));

vi.mock('../utils/analytics', () => ({
  trackSettingToggled: vi.fn(),
}));

function installMatchMedia(dark = false) {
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

describe('HUB-027 Part 1: industrial themes, appearance/zoom/viewport controls, chime & toast quiet mode', () => {
  beforeEach(() => {
    localStorage.clear();
    installMatchMedia(false);
    resetUiAppearancePreferencesForTests();
    resetCompletionAudioContextForTests();
    document.documentElement.classList.remove('dark', 'light');
    delete document.documentElement.dataset.theme;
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
      isWindowFocused: vi.fn(async () => true),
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
    resetCompletionAudioContextForTests();
    vi.restoreAllMocks();
  });

  it('normalizes legacy settings.json payloads with complete HUB-027 defaults', () => {
    const normalized = normalizeUiAndChatPreferences({
      theme: 'aura' as never,
      uiZoomPercent: 200 as never,
      chatFontSizePx: 22 as never,
      codeFontFamily: 'comic' as never,
      uiDensity: 'tiny' as never,
      chatWidthMode: 'wide' as never,
      sendKeyMode: 'shift_enter' as never,
      toolCollapseMode: 'never' as never,
      completionSoundMode: 'loud' as never,
      toastDurationMode: '99s' as never,
    });

    expect(normalized).toEqual({
      theme: 'dark',
      uiZoomPercent: 100,
      appearanceContrast: 100,
      codeFontSizePx: 13,
      uiFontFamily: 'system',
      chatFontSizePx: 14,
      codeFontFamily: 'cascadia',
      codeLigatures: false,
      uiDensity: 'default',
      chatWidthMode: 'centered',
      lockViewportWhiteBackground: false,
      transparentSidebar: true,
      reduceMotion: false,
      sendKeyMode: 'enter',
      busySendMode: 'queue',
      toolCollapseMode: 'auto_collapse_done',
      codeWordWrap: false,
      codeShowLineNumbers: false,
      autoScrollStreaming: true,
      globalCustomInstructions: '',
      showTurnMetadata: true,
      completionSoundMode: 'background_only',
      toastDurationMode: '3s',
      toastQuietMode: false,
      accentColorPreset: 'default',
      homePageBackground: 'ambient',
      surfaceRadiusStyle: 'soft',
      viewportBackdropPreset: 'theme_spotlight',
    });
    expect(resolveToastAutoClose('3s')).toBe(3000);
    expect(resolveToastAutoClose('5s')).toBe(5000);
    expect(resolveToastAutoClose('manual')).toBe(false);
  });

  it('persists the sidebar switch across a fresh preference load and locale change', async () => {
    const saved = { ...defaultSettings };
    Object.assign(window.electron, {
      getSetting: vi.fn(async (key: keyof typeof saved) => saved[key]),
      setSetting: vi.fn(async (key: string, value: boolean) => {
        if (key === 'transparentSidebar') saved.transparentSidebar = value;
      }),
    });
    const appearance = <ThemeProvider><AppearanceSettingsSection /></ThemeProvider>;
    const english = render(<IntlTestWrapper>{appearance}</IntlTestWrapper>);
    const toggle = screen.getByRole('switch', { name: 'Transparent sidebar' });
    expect(toggle).toBeChecked();
    fireEvent.click(toggle);
    expect(window.electron.setSetting).toHaveBeenCalledWith('transparentSidebar', false);
    english.unmount();
    resetUiAppearancePreferencesForTests();

    const id = 'settings.display.transparentSidebar.title';
    render(
      <IntlProvider locale="zh-CN" messages={{ [id]: zh[id].defaultMessage }} onError={() => {}}>
        {appearance}
      </IntlProvider>
    );
    const localized = screen.getByRole('switch', { name: '透明侧栏' });
    await waitFor(() => expect(localized).not.toBeChecked());
    fireEvent.click(localized);
    expect(saved.transparentSidebar).toBe(true);
    expect(saved.homePageBackground).toBe('ambient');
  });

  it('switches across all 4 calibrated industrial drafting themes and preserves custom monospace font', async () => {
    setUiAppearancePreferencesMemory({ codeFontFamily: 'jetbrains' });

    render(
      <IntlTestWrapper>
        <ThemeProvider>
          <ThemeSelector horizontal />
        </ThemeProvider>
      </IntlTestWrapper>
    );

    expect(screen.getByTestId('light-mode-button')).toBeInTheDocument();
    expect(screen.getByTestId('paper-mode-button')).toBeInTheDocument();
    expect(screen.getByTestId('slate-mode-button')).toBeInTheDocument();
    expect(screen.getByTestId('dark-mode-button')).toBeInTheDocument();
    expect(screen.getByTestId('system-mode-button')).toBeInTheDocument();

    fireEvent.click(screen.getByTestId('paper-mode-button'));
    await waitFor(() => {
      expect(document.documentElement.dataset.theme).toBe('paper');
      expect(document.documentElement.classList.contains('light')).toBe(true);
      expect(document.documentElement.style.getPropertyValue('--color-background-primary')).toBe(
        '#faf8f3'
      );
      expect(document.documentElement.style.getPropertyValue('--color-ring-primary')).toBe(
        '#24574a'
      );
    });

    fireEvent.click(screen.getByTestId('slate-mode-button'));
    await waitFor(() => {
      expect(document.documentElement.dataset.theme).toBe('slate');
      expect(document.documentElement.classList.contains('dark')).toBe(true);
      expect(document.documentElement.style.getPropertyValue('--color-background-primary')).toBe(
        '#171a1f'
      );
      expect(document.documentElement.style.getPropertyValue('--color-ring-primary')).toBe(
        '#4c7391'
      );
    });

    // Switching themes must not clobber user-chosen monospace font family.
    expect(document.documentElement.style.getPropertyValue('--font-mono')).toContain(
      'JetBrains Mono'
    );
    expect(themes.light.tokens['--color-ring-primary']).toBe('#245bb5');
  });

  it('applies UI zoom, chat font size, ligatures, density, chat width, and reduce-motion to document root and preload', async () => {
    expect(stepUiZoomPercent(100, 'in')).toBe(110);
    expect(stepUiZoomPercent(125, 'in')).toBe(125);
    expect(stepUiZoomPercent(100, 'out')).toBe(90);
    expect(stepUiZoomPercent(85, 'out')).toBe(85);
    expect(stepUiZoomPercent(125, 'reset')).toBe(100);

    await updateUiAppearancePreference('uiZoomPercent', 110);
    await updateUiAppearancePreference('chatFontSizePx', 16);
    await updateUiAppearancePreference('codeFontFamily', 'consolas');
    await updateUiAppearancePreference('codeLigatures', true);
    await updateUiAppearancePreference('uiDensity', 'compact');
    await updateUiAppearancePreference('chatWidthMode', 'fluid');
    await updateUiAppearancePreference('reduceMotion', true);

    const root = document.documentElement;
    expect(window.electron.setZoomFactor).toHaveBeenLastCalledWith(1.1);
    expect(root.style.getPropertyValue('--pc-chat-font-size')).toBe('16px');
    expect(root.style.getPropertyValue('--font-mono')).toContain('Consolas');
    expect(root.style.getPropertyValue('--pc-code-ligatures')).toBe('normal');
    expect(root.dataset.density).toBe('compact');
    expect(root.dataset.chatWidth).toBe('fluid');
    expect(root.dataset.reduceMotion).toBe('true');
  });

  it('matches 3D simulation viewport canvas to active theme and ignores retired white-lock flag', async () => {
    applyThemeTokens('slate');
    expect(themeDefaultDisplay()).toEqual({ background: '#171a1f', backgroundStyle: 'studio' });

    const onBackgroundChange = vi.fn();
    const { container } = render(
      <IntlTestWrapper>
        <ParticlePreview frame={null} onBackgroundChange={onBackgroundChange} />
      </IntlTestWrapper>
    );

    const viewport = container.querySelector('.particle-viewport') as HTMLElement;
    expect(viewport.style.getPropertyValue('--viewport-background')).toBe('#171a1f');
    expect(viewport.style.getPropertyValue('--viewport-text')).toBe('#ffffff');

    await act(async () => {
      await updateUiAppearancePreference('lockViewportWhiteBackground', true);
    });

    await waitFor(() => {
      expect(themeDefaultDisplay().background).toBe('#171a1f');
      expect(viewport.style.getPropertyValue('--viewport-background')).toBe('#171a1f');
      expect(viewport.style.getPropertyValue('--viewport-text')).toBe('#ffffff');
    });

    expect(viewportPalette('#ffffff').text).toBe('#111111');
  });

  it('synthesizes a restrained (<180ms, gain<=0.12) Web Audio tactile chime honoring mode and preview', async () => {
    const startSpy = vi.fn();
    const stopSpy = vi.fn();
    const rampSpy = vi.fn();
    class MockAudioContext {
      state = 'running';
      currentTime = 1.0;
      destination = {};
      resume = vi.fn(async () => {});
      close = vi.fn(async () => {});
      createOscillator = vi.fn(() => ({
        type: 'sine',
        frequency: { setValueAtTime: vi.fn() },
        connect: vi.fn(),
        start: startSpy,
        stop: stopSpy,
      }));
      createGain = vi.fn(() => ({
        gain: {
          setValueAtTime: vi.fn(),
          linearRampToValueAtTime: rampSpy,
          exponentialRampToValueAtTime: vi.fn(),
        },
        connect: vi.fn(),
      }));
    }
    vi.stubGlobal('AudioContext', MockAudioContext);

    expect(CHIME_DURATION_SEC).toBeLessThan(0.18);
    expect(CHIME_PEAK_GAIN).toBeLessThanOrEqual(0.12);

    // Mode 'off' suppresses playback unless preview=true.
    setUiAppearancePreferencesMemory({ completionSoundMode: 'off' });
    expect(await playTactileCompletionChime({ isBackground: true })).toBe(false);
    expect(startSpy).not.toHaveBeenCalled();

    // Mode 'background_only' suppresses when foreground, plays when background.
    setUiAppearancePreferencesMemory({ completionSoundMode: 'background_only' });
    expect(await playTactileCompletionChime({ isBackground: false })).toBe(false);
    expect(await playTactileCompletionChime({ isBackground: true })).toBe(true);
    expect(startSpy).toHaveBeenCalledTimes(2);
    expect(rampSpy).toHaveBeenCalledWith(CHIME_PEAK_GAIN, expect.any(Number));

    // Preview always plays even when mode is 'off'.
    startSpy.mockClear();
    setUiAppearancePreferencesMemory({ completionSoundMode: 'off' });
    expect(await playTactileCompletionChime({ preview: true })).toBe(true);
    expect(startSpy).toHaveBeenCalledTimes(2);

    vi.unstubAllGlobals();
  });

  it('suppresses routine toastSuccess in quiet mode while preserving errors and important notices', async () => {
    render(
      <IntlTestWrapper>
        <ToastContainer
          aria-label="Toast notifications"
          closeButton={ToastCloseButton}
          position="top-right"
          autoClose={false}
        />
      </IntlTestWrapper>
    );

    setUiAppearancePreferencesMemory({ toastQuietMode: true, toastDurationMode: 'manual' });

    act(() => {
      const routineId = toastSuccess({ title: '已复制到剪贴板' });
      expect(routineId).toBeUndefined();
      toastSuccess({ title: '本地求解完成', priority: 'important' });
      toastError({ title: '算例校验失败', msg: '缺少时间步参数' });
    });

    await waitFor(() => {
      expect(screen.queryByText('已复制到剪贴板')).toBeNull();
      expect(screen.getByText('本地求解完成')).toBeInTheDocument();
      expect(screen.getByText('算例校验失败')).toBeInTheDocument();
    });
  });

  it('searches local fonts, previews the selected family and resets contrast', async () => {
    vi.stubGlobal('queryLocalFonts', vi.fn(async () => [
      { family: 'Local Lab Sans' }, { family: 'Local Lab Sans' }, { family: 'Other Typeface' },
    ]));
    try {
      render(
        <IntlTestWrapper>
          <ThemeProvider><AppearanceSettingsSection /></ThemeProvider>
        </IntlTestWrapper>
      );
      const contrast = screen.getByRole('slider', { name: 'Contrast' });
      fireEvent.change(contrast, { target: { value: '150' } });
      expect(await screen.findByText('150%')).toBeVisible();
      expect(document.documentElement.style.getPropertyValue('--appearance-contrast-boost')).toBe('50%');
      fireEvent.click(screen.getByRole('button', { name: 'Reset contrast' }));
      expect(contrast).toHaveValue('100');
      expect(screen.queryByRole('button', { name: 'Reset contrast' })).toBeNull();
      fireEvent.click(screen.getByRole('button', { name: 'Interface font' }));
      const search = await screen.findByRole('searchbox', { name: 'Search fonts' });
      fireEvent.change(search, { target: { value: 'lab' } });
      fireEvent.click(await screen.findByRole('button', { name: 'Local Lab Sans' }));
      await waitFor(() => {
        expect(window.electron.setSetting).toHaveBeenCalledWith('uiFontFamily', 'Local Lab Sans');
        expect(screen.getByTestId('chat-font-live-preview').style.fontFamily).toContain('Local Lab Sans');
        expect(document.documentElement.style.getPropertyValue('--font-sans')).toContain('Local Lab Sans');
      });
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it('wires General and Appearance settings controls to persist display and notification settings', async () => {
    render(
      <IntlTestWrapper>
        <ThemeProvider>
          <GeneralSettingsSection />
          <AppearanceSettingsSection />
        </ThemeProvider>
      </IntlTestWrapper>
    );

    fireEvent.click(screen.getByTestId('ui-zoom-125'));
    const sizes = screen.getAllByRole('combobox');
    fireEvent.keyDown(sizes.find((el) => el.textContent?.includes('14 px'))!, { key: 'Enter' });
    fireEvent.click(await screen.findByRole('option', { name: '15 px' }));
    fireEvent.click(screen.getByTestId('ui-density-comfortable'));
    fireEvent.click(screen.getByTestId('chat-width-fluid'));
    fireEvent.click(screen.getByTestId('toast-duration-manual'));
    fireEvent.click(screen.getByTestId('completion-sound-always'));

    await waitFor(() => {
      expect(window.electron.setSetting).toHaveBeenCalledWith('uiZoomPercent', 125);
      expect(window.electron.setSetting).toHaveBeenCalledWith('chatFontSizePx', 15);
      expect(window.electron.setSetting).toHaveBeenCalledWith('uiDensity', 'comfortable');
      expect(window.electron.setSetting).toHaveBeenCalledWith('chatWidthMode', 'fluid');
      expect(window.electron.setSetting).toHaveBeenCalledWith('toastDurationMode', 'manual');
      expect(window.electron.setSetting).toHaveBeenCalledWith('completionSoundMode', 'always');
    });
  });
});
