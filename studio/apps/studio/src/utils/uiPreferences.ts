import { useEffect, useState } from 'react';
import {
  ACCENT_COLOR_TOKENS,
  defaultSettings,
  isValidAccentColorPreset,
  isValidBusySendMode,
  isValidChatFontSizePx,
  isValidContrast,
  isValidCodeFontSize,
  isValidFontFamily,
  isValidChatWidthMode,
  isValidCodeFontFamily,
  isValidCompletionSoundMode,
  isValidHomePageBackground,
  isValidSendKeyMode,
  isValidSurfaceRadiusStyle,
  isValidToastDurationMode,
  isValidToolCollapseMode,
  isValidUiDensity,
  isValidUiZoomPercent,
  resolveCodeFontStack,
  resolveUiFontStack,
  resolveSurfaceRadiusPx,
  resolveToastAutoClose,
  UI_ZOOM_PERCENTS,
  type AccentColorPreset,
  type BusySendMode,
  type ChatFontSizePx,
  type ChatWidthMode,
  type CodeFontFamily,
  type CompletionSoundMode,
  type HomePageBackground,
  type SendKeyMode,
  type Settings,
  type SurfaceRadiusStyle,
  type ToastDurationMode,
  type ToolCollapseMode,
  type UiDensity,
  type UiZoomPercent,
  type ViewportBackdropPreset,
} from './settings';

export interface UiAppearancePreferences {
  uiZoomPercent: UiZoomPercent;
  appearanceContrast: number;
  uiFontFamily: string;
  codeFontSizePx: number;
  chatFontSizePx: ChatFontSizePx;
  codeFontFamily: CodeFontFamily;
  codeLigatures: boolean;
  uiDensity: UiDensity;
  chatWidthMode: ChatWidthMode;
  lockViewportWhiteBackground: boolean;
  transparentSidebar: boolean;
  reduceMotion: boolean;
  sendKeyMode: SendKeyMode;
  busySendMode: BusySendMode;
  toolCollapseMode: ToolCollapseMode;
  codeWordWrap: boolean;
  codeShowLineNumbers: boolean;
  autoScrollStreaming: boolean;
  globalCustomInstructions: string;
  showTurnMetadata: boolean;
  completionSoundMode: CompletionSoundMode;
  toastDurationMode: ToastDurationMode;
  toastQuietMode: boolean;
  accentColorPreset: AccentColorPreset;
  homePageBackground: HomePageBackground;
  surfaceRadiusStyle: SurfaceRadiusStyle;
  viewportBackdropPreset: ViewportBackdropPreset;
}

export type UiAppearancePreferenceKey = keyof UiAppearancePreferences;

const UI_APPEARANCE_KEYS: readonly UiAppearancePreferenceKey[] = [
  'uiZoomPercent',
  'appearanceContrast',
  'uiFontFamily',
  'codeFontSizePx',
  'chatFontSizePx',
  'codeFontFamily',
  'codeLigatures',
  'uiDensity',
  'chatWidthMode',
  'lockViewportWhiteBackground',
  'transparentSidebar',
  'reduceMotion',
  'sendKeyMode',
  'busySendMode',
  'toolCollapseMode',
  'codeWordWrap',
  'codeShowLineNumbers',
  'autoScrollStreaming',
  'globalCustomInstructions',
  'showTurnMetadata',
  'completionSoundMode',
  'toastDurationMode',
  'toastQuietMode',
  'accentColorPreset',
  'homePageBackground',
  'surfaceRadiusStyle',
  'viewportBackdropPreset',
];

function createDefaultUiAppearancePreferences(): UiAppearancePreferences {
  return {
    uiZoomPercent: defaultSettings.uiZoomPercent,
    appearanceContrast: defaultSettings.appearanceContrast,
    uiFontFamily: defaultSettings.uiFontFamily,
    codeFontSizePx: defaultSettings.codeFontSizePx,
    chatFontSizePx: defaultSettings.chatFontSizePx,
    codeFontFamily: defaultSettings.codeFontFamily,
    codeLigatures: defaultSettings.codeLigatures,
    uiDensity: defaultSettings.uiDensity,
    chatWidthMode: defaultSettings.chatWidthMode,
    lockViewportWhiteBackground: false,
    transparentSidebar: defaultSettings.transparentSidebar,
    reduceMotion: defaultSettings.reduceMotion,
    sendKeyMode: defaultSettings.sendKeyMode,
    busySendMode: defaultSettings.busySendMode,
    toolCollapseMode: defaultSettings.toolCollapseMode,
    codeWordWrap: defaultSettings.codeWordWrap,
    codeShowLineNumbers: defaultSettings.codeShowLineNumbers,
    autoScrollStreaming: defaultSettings.autoScrollStreaming,
    globalCustomInstructions: defaultSettings.globalCustomInstructions,
    showTurnMetadata: defaultSettings.showTurnMetadata,
    completionSoundMode: defaultSettings.completionSoundMode,
    toastDurationMode: defaultSettings.toastDurationMode,
    toastQuietMode: defaultSettings.toastQuietMode,
    accentColorPreset: defaultSettings.accentColorPreset,
    homePageBackground: defaultSettings.homePageBackground,
    surfaceRadiusStyle: defaultSettings.surfaceRadiusStyle,
    viewportBackdropPreset: defaultSettings.viewportBackdropPreset,
  };
}

let currentPreferences: UiAppearancePreferences = createDefaultUiAppearancePreferences();
const listeners = new Set<(prefs: UiAppearancePreferences) => void>();

function notifyListeners(): void {
  const snapshot = { ...currentPreferences };
  for (const listener of listeners) {
    try {
      listener(snapshot);
    } catch (error) {
      console.warn('[uiPreferences] Listener failed:', error);
    }
  }
}

export function getUiAppearancePreferences(): UiAppearancePreferences {
  return { ...currentPreferences };
}

export function subscribeUiAppearancePreferences(
  listener: (prefs: UiAppearancePreferences) => void
): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function useUiPreferences(): UiAppearancePreferences {
  const [prefs, setPrefs] = useState<UiAppearancePreferences>(() => getUiAppearancePreferences());

  useEffect(() => {
    setPrefs(getUiAppearancePreferences());
    return subscribeUiAppearancePreferences(setPrefs);
  }, []);

  return prefs;
}

export function applyAccentColorToDocument(
  preset: AccentColorPreset,
  dark?: boolean
): void {
  if (typeof document === 'undefined') return;
  const root = document.documentElement;
  root.dataset.accent = preset;
  if (preset === 'default') {
    root.style.removeProperty('--pc-accent');
    root.style.removeProperty('--pc-accent-hover');
    root.style.removeProperty('--pc-accent-strong');
    root.style.removeProperty('--pc-accent-soft');
    root.style.removeProperty('--pc-accent-contrast');
    return;
  }
  const resolvedDark =
    dark ??
    (root.classList.contains('dark') ||
      root.dataset.theme === 'dark' ||
      root.dataset.theme === 'slate');
  const tokens = ACCENT_COLOR_TOKENS[preset]?.[resolvedDark ? 'dark' : 'light'];
  if (!tokens) return;
  root.style.setProperty('--pc-accent', tokens.accent);
  root.style.setProperty('--pc-accent-hover', tokens.hover);
  root.style.setProperty('--pc-accent-strong', tokens.strong);
  root.style.setProperty('--pc-accent-soft', tokens.soft);
  root.style.setProperty('--pc-accent-contrast', tokens.contrast);
}

export function applyUiAppearanceToDocument(prefs: UiAppearancePreferences): void {
  if (typeof document !== 'undefined') {
    const root = document.documentElement;
    const boost = Math.max(prefs.appearanceContrast - 100, 0);
    root.style.setProperty('--appearance-contrast-base', `${Math.min(prefs.appearanceContrast, 100)}%`);
    root.style.setProperty('--appearance-contrast-boost', `${boost}%`);
    root.style.setProperty('--appearance-contrast-border-boost', `${boost / 4}%`);
    root.dataset.uiFontFamily = prefs.uiFontFamily;
    root.style.setProperty('--font-sans', resolveUiFontStack(prefs.uiFontFamily));
    root.style.setProperty('--pc-code-font-size', `${prefs.codeFontSizePx}px`);
    root.style.setProperty('--pc-ui-font-size', `${prefs.chatFontSizePx}px`);
    root.style.setProperty('--pc-chat-font-size', `${prefs.chatFontSizePx}px`);
    root.dataset.codeFontFamily = prefs.codeFontFamily;
    root.style.setProperty('--font-mono', resolveCodeFontStack(prefs.codeFontFamily));
    root.style.setProperty('--pc-code-ligatures', prefs.codeLigatures ? 'normal' : 'none');
    root.dataset.codeLigatures = String(prefs.codeLigatures);
    root.dataset.density = prefs.uiDensity;
    root.dataset.chatWidth = prefs.chatWidthMode;
    // Legacy white-lock retired: never enforce viewport white lock.
    delete root.dataset.viewportWhiteLock;
    root.dataset.reduceMotion = prefs.reduceMotion ? 'true' : 'false';
    root.dataset.uiZoom = String(prefs.uiZoomPercent);
    root.dataset.homeBackground = prefs.homePageBackground;
    root.dataset.surfaceRadius = prefs.surfaceRadiusStyle;
    root.style.setProperty('--pc-sheet-radius', `${resolveSurfaceRadiusPx(prefs.surfaceRadiusStyle)}px`);
    // Viewport backdrop mood selector retired: always follow active theme spotlight.
    delete root.dataset.viewportBackdrop;
    applyAccentColorToDocument(prefs.accentColorPreset);
  }

  if (typeof window !== 'undefined' && typeof window.electron?.setZoomFactor === 'function') {
    window.electron.setZoomFactor(prefs.uiZoomPercent / 100);
  }
}

function normalizeSinglePreference<K extends UiAppearancePreferenceKey>(
  key: K,
  value: unknown
): UiAppearancePreferences[K] {
  switch (key) {
    case 'uiZoomPercent':
      return (
        isValidUiZoomPercent(value) ? value : defaultSettings.uiZoomPercent
      ) as UiAppearancePreferences[K];
    case 'appearanceContrast':
      return (isValidContrast(value) ? value : defaultSettings.appearanceContrast) as UiAppearancePreferences[K];
    case 'uiFontFamily':
      return (isValidFontFamily(value) ? value : defaultSettings.uiFontFamily) as UiAppearancePreferences[K];
    case 'codeFontSizePx':
      return (isValidCodeFontSize(value) ? value : defaultSettings.codeFontSizePx) as UiAppearancePreferences[K];
    case 'chatFontSizePx':
      return (
        isValidChatFontSizePx(value) ? value : defaultSettings.chatFontSizePx
      ) as UiAppearancePreferences[K];
    case 'codeFontFamily':
      return (
        isValidCodeFontFamily(value) ? value : defaultSettings.codeFontFamily
      ) as UiAppearancePreferences[K];
    case 'uiDensity':
      return (
        isValidUiDensity(value) ? value : defaultSettings.uiDensity
      ) as UiAppearancePreferences[K];
    case 'chatWidthMode':
      return (
        isValidChatWidthMode(value) ? value : defaultSettings.chatWidthMode
      ) as UiAppearancePreferences[K];
    case 'sendKeyMode':
      return (
        isValidSendKeyMode(value) ? value : defaultSettings.sendKeyMode
      ) as UiAppearancePreferences[K];
    case 'busySendMode':
      return (
        isValidBusySendMode(value) ? value : defaultSettings.busySendMode
      ) as UiAppearancePreferences[K];
    case 'toolCollapseMode':
      return (
        isValidToolCollapseMode(value) ? value : defaultSettings.toolCollapseMode
      ) as UiAppearancePreferences[K];
    case 'completionSoundMode':
      return (
        isValidCompletionSoundMode(value) ? value : defaultSettings.completionSoundMode
      ) as UiAppearancePreferences[K];
    case 'toastDurationMode':
      return (
        isValidToastDurationMode(value) ? value : defaultSettings.toastDurationMode
      ) as UiAppearancePreferences[K];
    case 'accentColorPreset':
      return (
        isValidAccentColorPreset(value) ? value : defaultSettings.accentColorPreset
      ) as UiAppearancePreferences[K];
    case 'homePageBackground':
      return (
        isValidHomePageBackground(value) ? value : defaultSettings.homePageBackground
      ) as UiAppearancePreferences[K];
    case 'surfaceRadiusStyle':
      return (
        isValidSurfaceRadiusStyle(value) ? value : defaultSettings.surfaceRadiusStyle
      ) as UiAppearancePreferences[K];
    case 'viewportBackdropPreset':
      return 'theme_spotlight' as UiAppearancePreferences[K];
    case 'globalCustomInstructions':
      return (
        typeof value === 'string' ? value : defaultSettings.globalCustomInstructions
      ) as UiAppearancePreferences[K];
    case 'lockViewportWhiteBackground':
      return false as UiAppearancePreferences[K];
    case 'codeLigatures':
    case 'transparentSidebar':
    case 'reduceMotion':
    case 'codeWordWrap':
    case 'codeShowLineNumbers':
    case 'autoScrollStreaming':
    case 'showTurnMetadata':
    case 'toastQuietMode':
      return (
        typeof value === 'boolean' ? value : defaultSettings[key]
      ) as UiAppearancePreferences[K];
    default:
      return defaultSettings[key] as UiAppearancePreferences[K];
  }
}

export function setUiAppearancePreferencesMemory(
  patch: Partial<UiAppearancePreferences>
): UiAppearancePreferences {
  const next = { ...currentPreferences };
  for (const key of UI_APPEARANCE_KEYS) {
    if (key in patch) {
      // eslint-disable-next-line @typescript-eslint/no-explicit-any
      (next as any)[key] = normalizeSinglePreference(key, patch[key]);
    }
  }
  currentPreferences = next;
  applyUiAppearanceToDocument(currentPreferences);
  notifyListeners();
  return getUiAppearancePreferences();
}

export async function hydrateUiAppearancePreferences(): Promise<UiAppearancePreferences> {
  if (typeof window === 'undefined' || typeof window.electron?.getSetting !== 'function') {
    applyUiAppearanceToDocument(currentPreferences);
    return getUiAppearancePreferences();
  }

  // A user may change individual controls while the initial IPC reads are pending.
  const beforeRead = currentPreferences;
  const results = await Promise.all(
    UI_APPEARANCE_KEYS.map(async (key) => {
      try {
        const value = await window.electron.getSetting(key as keyof Settings);
        return [key, value] as const;
      } catch {
        return [key, undefined] as const;
      }
    })
  );

  const patch: Partial<UiAppearancePreferences> = {};
  for (const [key, value] of results) {
    if (value !== undefined && currentPreferences[key] === beforeRead[key]) {
      // eslint-disable-next-line @typescript-eslint/no-explicit-any
      (patch as any)[key] = normalizeSinglePreference(key, value);
    }
  }
  return setUiAppearancePreferencesMemory(patch);
}

export async function updateUiAppearancePreference<K extends UiAppearancePreferenceKey>(
  key: K,
  value: UiAppearancePreferences[K]
): Promise<UiAppearancePreferences> {
  const normalized = normalizeSinglePreference(key, value);
  const updated = setUiAppearancePreferencesMemory({
    [key]: normalized,
  } as Partial<UiAppearancePreferences>);

  if (typeof window !== 'undefined' && typeof window.electron?.setSetting === 'function') {
    try {
      await window.electron.setSetting(key as keyof Settings, normalized as never);
    } catch (error) {
      console.warn(`[uiPreferences] Failed to persist '${key}':`, error);
    }
  }

  return updated;
}

export function stepUiZoomPercent(
  current: UiZoomPercent,
  direction: 'in' | 'out' | 'reset'
): UiZoomPercent {
  if (direction === 'reset') return 100;
  const idx = UI_ZOOM_PERCENTS.indexOf(current);
  const safeIdx = idx === -1 ? UI_ZOOM_PERCENTS.indexOf(100) : idx;
  const nextIdx =
    direction === 'in'
      ? Math.min(UI_ZOOM_PERCENTS.length - 1, safeIdx + 1)
      : Math.max(0, safeIdx - 1);
  return UI_ZOOM_PERCENTS[nextIdx] ?? 100;
}

export function getToastPreferences(): {
  toastDurationMode: ToastDurationMode;
  toastQuietMode: boolean;
  autoClose: number | false;
} {
  return {
    toastDurationMode: currentPreferences.toastDurationMode,
    toastQuietMode: currentPreferences.toastQuietMode,
    autoClose: resolveToastAutoClose(currentPreferences.toastDurationMode),
  };
}

export function getCompletionSoundMode(): CompletionSoundMode {
  return currentPreferences.completionSoundMode;
}

export function getGlobalCustomInstructions(): string {
  return currentPreferences.globalCustomInstructions;
}

/** Test-only helper to restore clean defaults between specs. */
export function resetUiAppearancePreferencesForTests(): void {
  currentPreferences = createDefaultUiAppearancePreferences();
  applyUiAppearanceToDocument(currentPreferences);
  notifyListeners();
}
