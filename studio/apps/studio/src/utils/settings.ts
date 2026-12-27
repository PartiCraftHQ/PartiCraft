export type RecentModel = {
  provider: string;
  model: string;
};

export interface ExternalBackendConfig {
  enabled: boolean;
  url: string;
  secret: string;
  certFingerprint?: string;
  workingDir?: string;
}

export interface KeyboardShortcuts {
  focusWindow: string | null;
  quickLauncher: string | null;
  newChat: string | null;
  newChatWindow: string | null;
  openDirectory: string | null;
  settings: string | null;
  find: string | null;
  findNext: string | null;
  findPrevious: string | null;
  alwaysOnTop: string | null;
  toggleNavigation: string | null;
}

export type DefaultKeyboardShortcuts = {
  [K in keyof KeyboardShortcuts]: string;
};

// prettier-ignore
export type LanguageSetting =
  | 'system' | 'en' | 'es' | 'fr' | 'de' | 'it' | 'pt' | 'id' | 'ms' | 'vi'
  | 'hi' | 'ja' | 'ko' | 'ru' | 'tr' | 'zh-CN' | 'zh-TW';

export type NativeExecutionMode = 'auto' | 'inline';
export type GraphicsBackend = 'auto' | 'd3d11' | 'vulkan' | 'gl' | 'swiftshader';
export type RenderQualityPreset = 'auto' | 'performance' | 'balanced' | 'quality';
export type ThemeSetting = 'dark' | 'slate' | 'light' | 'paper';
export type UiZoomPercent = 85 | 90 | 100 | 110 | 125;
export type ChatFontSizePx = 12 | 13 | 14 | 15 | 16 | 17 | 18 | 19 | 20;
export type CodeFontFamily = 'cascadia' | 'jetbrains' | 'consolas' | 'system' | `local:${string}`;
export type UiDensity = 'compact' | 'default' | 'comfortable';
export type ChatWidthMode = 'centered' | 'fluid';
export type SendKeyMode = 'enter' | 'ctrl_enter';
export type BusySendMode = 'queue' | 'interrupt';
export type ToolCollapseMode = 'auto_collapse_done' | 'collapsed' | 'expanded';
export type CompletionSoundMode = 'off' | 'background_only' | 'always';
export type ToastDurationMode = '3s' | '5s' | 'manual';
export type AccentColorPreset =
  | 'default'
  | 'glacier'
  | 'aurora'
  | 'sage'
  | 'amber'
  | 'terracotta'
  | 'graphite';
export type HomePageBackground = 'blank' | 'ambient' | 'dots' | 'contour' | 'showcase';
export type SurfaceRadiusStyle = 'soft' | 'standard' | 'compact';
export type ViewportBackdropPreset = 'theme_spotlight' | 'studio_light' | 'studio_dark';

export const GRAPHICS_BACKENDS: readonly GraphicsBackend[] = [
  'auto',
  'd3d11',
  'vulkan',
  'gl',
  'swiftshader',
];

export const RENDER_QUALITY_PRESETS: readonly RenderQualityPreset[] = [
  'auto',
  'performance',
  'balanced',
  'quality',
];

export const THEME_SETTINGS: readonly ThemeSetting[] = ['light', 'paper', 'slate', 'dark'];
export const UI_ZOOM_PERCENTS: readonly UiZoomPercent[] = [85, 90, 100, 110, 125];
export const CHAT_FONT_SIZES_PX: readonly ChatFontSizePx[] = [12, 13, 14, 15, 16, 17, 18, 19, 20];
export const CODE_FONT_FAMILIES: readonly CodeFontFamily[] = [
  'cascadia',
  'jetbrains',
  'consolas',
  'system',
];
export const UI_DENSITIES: readonly UiDensity[] = ['compact', 'default', 'comfortable'];
export const CHAT_WIDTH_MODES: readonly ChatWidthMode[] = ['centered', 'fluid'];
export const SEND_KEY_MODES: readonly SendKeyMode[] = ['enter', 'ctrl_enter'];
export const BUSY_SEND_MODES: readonly BusySendMode[] = ['queue', 'interrupt'];
export const TOOL_COLLAPSE_MODES: readonly ToolCollapseMode[] = [
  'auto_collapse_done',
  'collapsed',
  'expanded',
];
export const COMPLETION_SOUND_MODES: readonly CompletionSoundMode[] = [
  'off',
  'background_only',
  'always',
];
export const TOAST_DURATION_MODES: readonly ToastDurationMode[] = ['3s', '5s', 'manual'];
export const ACCENT_COLOR_PRESETS: readonly AccentColorPreset[] = [
  'default',
  'glacier',
  'aurora',
  'sage',
  'amber',
  'terracotta',
  'graphite',
];
export const HOME_PAGE_BACKGROUNDS: readonly HomePageBackground[] = [
  'blank',
  'ambient',
  'dots',
  'contour',
  'showcase',
];
export const SURFACE_RADIUS_STYLES: readonly SurfaceRadiusStyle[] = [
  'soft',
  'standard',
  'compact',
];
export const VIEWPORT_BACKDROP_PRESETS: readonly ViewportBackdropPreset[] = [
  'theme_spotlight',
  'studio_light',
  'studio_dark',
];

export function isValidGraphicsBackend(value: unknown): value is GraphicsBackend {
  return typeof value === 'string' && GRAPHICS_BACKENDS.includes(value as GraphicsBackend);
}

export function isValidRenderQualityPreset(value: unknown): value is RenderQualityPreset {
  return typeof value === 'string' && RENDER_QUALITY_PRESETS.includes(value as RenderQualityPreset);
}

export function isValidThemeSetting(value: unknown): value is ThemeSetting {
  return typeof value === 'string' && THEME_SETTINGS.includes(value as ThemeSetting);
}

export function isValidUiZoomPercent(value: unknown): value is UiZoomPercent {
  return typeof value === 'number' && UI_ZOOM_PERCENTS.includes(value as UiZoomPercent);
}

export function isValidChatFontSizePx(value: unknown): value is ChatFontSizePx {
  return typeof value === 'number' && CHAT_FONT_SIZES_PX.includes(value as ChatFontSizePx);
}

export function isValidFontFamily(value: unknown): value is string {
  return typeof value === 'string' && value.trim() === value &&
    /^[\p{L}\p{N}\p{M} ._()+-]{1,100}$/u.test(value);
}

export function isValidContrast(value: unknown): value is number {
  return typeof value === 'number' && value >= 50 && value <= 200 && value % 5 === 0;
}

export function isValidCodeFontSize(value: unknown): value is number {
  return typeof value === 'number' && Number.isInteger(value) && value >= 11 && value <= 18;
}

export function isValidCodeFontFamily(value: unknown): value is CodeFontFamily {
  return typeof value === 'string' && (CODE_FONT_FAMILIES.includes(value as CodeFontFamily)
    || (value.startsWith('local:') && isValidFontFamily(value.slice(6))));
}

export function isValidUiDensity(value: unknown): value is UiDensity {
  return typeof value === 'string' && UI_DENSITIES.includes(value as UiDensity);
}

export function isValidChatWidthMode(value: unknown): value is ChatWidthMode {
  return typeof value === 'string' && CHAT_WIDTH_MODES.includes(value as ChatWidthMode);
}

export function isValidSendKeyMode(value: unknown): value is SendKeyMode {
  return typeof value === 'string' && SEND_KEY_MODES.includes(value as SendKeyMode);
}

export function isValidBusySendMode(value: unknown): value is BusySendMode {
  return typeof value === 'string' && BUSY_SEND_MODES.includes(value as BusySendMode);
}

export function isValidToolCollapseMode(value: unknown): value is ToolCollapseMode {
  return typeof value === 'string' && TOOL_COLLAPSE_MODES.includes(value as ToolCollapseMode);
}

export function isValidCompletionSoundMode(value: unknown): value is CompletionSoundMode {
  return typeof value === 'string' && COMPLETION_SOUND_MODES.includes(value as CompletionSoundMode);
}

export function isValidToastDurationMode(value: unknown): value is ToastDurationMode {
  return typeof value === 'string' && TOAST_DURATION_MODES.includes(value as ToastDurationMode);
}

export function isValidAccentColorPreset(value: unknown): value is AccentColorPreset {
  return typeof value === 'string' && ACCENT_COLOR_PRESETS.includes(value as AccentColorPreset);
}

export function isValidHomePageBackground(value: unknown): value is HomePageBackground {
  return typeof value === 'string' && HOME_PAGE_BACKGROUNDS.includes(value as HomePageBackground);
}

export function isValidSurfaceRadiusStyle(value: unknown): value is SurfaceRadiusStyle {
  return typeof value === 'string' && SURFACE_RADIUS_STYLES.includes(value as SurfaceRadiusStyle);
}

export function isValidViewportBackdropPreset(value: unknown): value is ViewportBackdropPreset {
  return (
    typeof value === 'string' && VIEWPORT_BACKDROP_PRESETS.includes(value as ViewportBackdropPreset)
  );
}

export function resolveSurfaceRadiusPx(style: SurfaceRadiusStyle): number {
  switch (style) {
    case 'standard':
      return 12;
    case 'compact':
      return 6;
    case 'soft':
    default:
      return 18;
  }
}

export interface AccentPaletteTokens {
  accent: string;
  hover: string;
  strong: string;
  soft: string;
  contrast: string;
  swatchLight: string;
  swatchDark: string;
}

export const ACCENT_COLOR_TOKENS: Record<
  Exclude<AccentColorPreset, 'default'>,
  { light: Omit<AccentPaletteTokens, 'swatchLight' | 'swatchDark'>; dark: Omit<AccentPaletteTokens, 'swatchLight' | 'swatchDark'>; swatch: string }
> = {
  glacier: {
    swatch: '#245bb5',
    light: {
      accent: '#245bb5',
      hover: '#1e4d9b',
      strong: '#173f82',
      soft: 'rgba(36, 91, 181, 0.10)',
      contrast: '#ffffff',
    },
    dark: {
      accent: '#6089c4',
      hover: '#739ad2',
      strong: '#bdd4f5',
      soft: 'rgba(96, 137, 196, 0.18)',
      contrast: '#ffffff',
    },
  },
  aurora: {
    swatch: '#0f766e',
    light: {
      accent: '#0f766e',
      hover: '#115e59',
      strong: '#134e4a',
      soft: 'rgba(15, 118, 110, 0.10)',
      contrast: '#ffffff',
    },
    dark: {
      accent: '#2f9e95',
      hover: '#3cb3a9',
      strong: '#95e3dc',
      soft: 'rgba(47, 158, 149, 0.18)',
      contrast: '#ffffff',
    },
  },
  sage: {
    swatch: '#2f7255',
    light: {
      accent: '#2f7255',
      hover: '#255d45',
      strong: '#1b4634',
      soft: 'rgba(47, 114, 85, 0.10)',
      contrast: '#ffffff',
    },
    dark: {
      accent: '#529b78',
      hover: '#62ad89',
      strong: '#a7dbc2',
      soft: 'rgba(82, 155, 120, 0.18)',
      contrast: '#ffffff',
    },
  },
  amber: {
    swatch: '#b46914',
    light: {
      accent: '#b46914',
      hover: '#96550e',
      strong: '#78420a',
      soft: 'rgba(180, 105, 20, 0.11)',
      contrast: '#ffffff',
    },
    dark: {
      accent: '#c98a32',
      hover: '#d99a42',
      strong: '#f2cf94',
      soft: 'rgba(201, 138, 50, 0.18)',
      contrast: '#17181c',
    },
  },
  terracotta: {
    swatch: '#b85035',
    light: {
      accent: '#b85035',
      hover: '#9b412a',
      strong: '#7d3320',
      soft: 'rgba(184, 80, 53, 0.10)',
      contrast: '#ffffff',
    },
    dark: {
      accent: '#ce6d52',
      hover: '#dc7e64',
      strong: '#f3b6a4',
      soft: 'rgba(206, 109, 82, 0.18)',
      contrast: '#ffffff',
    },
  },
  graphite: {
    swatch: '#525b6b',
    light: {
      accent: '#3f4654',
      hover: '#2f3540',
      strong: '#1f242c',
      soft: 'rgba(63, 70, 84, 0.10)',
      contrast: '#ffffff',
    },
    dark: {
      accent: '#8892a4',
      hover: '#9aa4b5',
      strong: '#d2d8e3',
      soft: 'rgba(136, 146, 164, 0.18)',
      contrast: '#131417',
    },
  },
};

export function resolveUiFontStack(family: string): string {
  const fallback = "'Segoe UI Variable Text', 'Segoe UI', 'Microsoft YaHei UI', 'PingFang SC', system-ui, sans-serif";
  return family !== 'system' && isValidFontFamily(family) ? `"${family}", ${fallback}` : fallback;
}

export function resolveCodeFontStack(family: CodeFontFamily): string {
  if (family.startsWith('local:') && isValidCodeFontFamily(family))
    return `"${family.slice(6)}", ui-monospace, Consolas, monospace`;
  switch (family) {
    case 'jetbrains':
      return "'JetBrains Mono', 'Cascadia Code', Consolas, 'Microsoft YaHei UI', ui-monospace, monospace";
    case 'consolas':
      return "Consolas, 'Cascadia Mono', 'Courier New', 'Microsoft YaHei UI', ui-monospace, monospace";
    case 'system':
      return "ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, 'Liberation Mono', monospace";
    case 'cascadia':
    default:
      return "'Cascadia Code', 'Cascadia Mono', 'JetBrains Mono', Consolas, 'Microsoft YaHei UI', ui-monospace, monospace";
  }
}

export function resolveToastAutoClose(mode: ToastDurationMode): number | false {
  switch (mode) {
    case '5s':
      return 5000;
    case 'manual':
      return false;
    case '3s':
    default:
      return 3000;
  }
}

export interface GpuRenderPreferences {
  graphicsBackend: GraphicsBackend;
  renderQualityPreset: RenderQualityPreset;
  preferHighPerformanceGpu: boolean;
}

export function normalizeGpuRenderPreferences(
  value: Partial<GpuRenderPreferences> | null | undefined
): GpuRenderPreferences {
  const input = value && typeof value === 'object' ? value : {};
  return {
    graphicsBackend: isValidGraphicsBackend(input.graphicsBackend)
      ? input.graphicsBackend
      : 'auto',
    renderQualityPreset: isValidRenderQualityPreset(input.renderQualityPreset)
      ? input.renderQualityPreset
      : 'auto',
    preferHighPerformanceGpu:
      typeof input.preferHighPerformanceGpu === 'boolean' ? input.preferHighPerformanceGpu : true,
  };
}

export interface UiAndChatPreferences {
  theme: ThemeSetting;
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

export function normalizeUiAndChatPreferences(
  value: Partial<UiAndChatPreferences> | null | undefined
): UiAndChatPreferences {
  const input = value && typeof value === 'object' ? value : {};
  return {
    theme: isValidThemeSetting(input.theme) ? input.theme : 'dark',
    uiZoomPercent: isValidUiZoomPercent(input.uiZoomPercent) ? input.uiZoomPercent : 100,
    appearanceContrast: isValidContrast(input.appearanceContrast) ? input.appearanceContrast : 100,
    uiFontFamily: isValidFontFamily(input.uiFontFamily) ? input.uiFontFamily : 'system',
    codeFontSizePx: isValidCodeFontSize(input.codeFontSizePx) ? input.codeFontSizePx : 13,
    chatFontSizePx: isValidChatFontSizePx(input.chatFontSizePx) ? input.chatFontSizePx : 14,
    codeFontFamily: isValidCodeFontFamily(input.codeFontFamily) ? input.codeFontFamily : 'cascadia',
    codeLigatures: typeof input.codeLigatures === 'boolean' ? input.codeLigatures : false,
    uiDensity: isValidUiDensity(input.uiDensity) ? input.uiDensity : 'default',
    chatWidthMode: isValidChatWidthMode(input.chatWidthMode) ? input.chatWidthMode : 'centered',
    // Retired legacy white-lock option: always normalize to false so dark themes stay matched.
    lockViewportWhiteBackground: false,
    transparentSidebar:
      typeof input.transparentSidebar === 'boolean' ? input.transparentSidebar : true,
    reduceMotion: typeof input.reduceMotion === 'boolean' ? input.reduceMotion : false,
    sendKeyMode: isValidSendKeyMode(input.sendKeyMode) ? input.sendKeyMode : 'enter',
    busySendMode: isValidBusySendMode(input.busySendMode) ? input.busySendMode : 'queue',
    toolCollapseMode: isValidToolCollapseMode(input.toolCollapseMode)
      ? input.toolCollapseMode
      : 'auto_collapse_done',
    codeWordWrap: typeof input.codeWordWrap === 'boolean' ? input.codeWordWrap : false,
    codeShowLineNumbers:
      typeof input.codeShowLineNumbers === 'boolean' ? input.codeShowLineNumbers : false,
    autoScrollStreaming:
      typeof input.autoScrollStreaming === 'boolean' ? input.autoScrollStreaming : true,
    globalCustomInstructions:
      typeof input.globalCustomInstructions === 'string' ? input.globalCustomInstructions : '',
    showTurnMetadata: typeof input.showTurnMetadata === 'boolean' ? input.showTurnMetadata : true,
    completionSoundMode: isValidCompletionSoundMode(input.completionSoundMode)
      ? input.completionSoundMode
      : 'background_only',
    toastDurationMode: isValidToastDurationMode(input.toastDurationMode)
      ? input.toastDurationMode
      : '3s',
    toastQuietMode: typeof input.toastQuietMode === 'boolean' ? input.toastQuietMode : false,
    accentColorPreset: isValidAccentColorPreset(input.accentColorPreset)
      ? input.accentColorPreset
      : 'default',
    homePageBackground: isValidHomePageBackground(input.homePageBackground)
      ? input.homePageBackground
      : 'ambient',
    surfaceRadiusStyle: isValidSurfaceRadiusStyle(input.surfaceRadiusStyle)
      ? input.surfaceRadiusStyle
      : 'soft',
    // Retired viewport backdrop mood override: always follow active theme spotlight.
    viewportBackdropPreset: 'theme_spotlight',
  };
}

export interface Settings {
  // Desktop app settings
  showMenuBarIcon: boolean;
  autoCheckUpdates: boolean;
  disableAutoDownload: boolean;
  showDockIcon: boolean;
  enableWakelock: boolean;
  enableNotifications: boolean;
  spellcheckEnabled: boolean;
  native_execution_mode: NativeExecutionMode;
  graphicsBackend: GraphicsBackend;
  renderQualityPreset: RenderQualityPreset;
  preferHighPerformanceGpu: boolean;
  externalAgent: ExternalBackendConfig;
  globalShortcut?: string | null;
  keyboardShortcuts: KeyboardShortcuts;

  // UI preferences (migrated from localStorage)
  theme: ThemeSetting;
  useSystemTheme: boolean;
  language: LanguageSetting;
  responseStyle: string;
  showPricing: boolean;
  seenAnnouncementIds: string[];
  recentModels: RecentModel[];
  useLegacyAgentLoop: boolean;

  // Appearance, typography, chat & notification preferences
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

export type SettingKey = keyof Settings;

export const defaultKeyboardShortcuts: DefaultKeyboardShortcuts = {
  focusWindow: 'CommandOrControl+Alt+G',
  quickLauncher: 'CommandOrControl+Alt+Shift+G',
  newChat: 'CommandOrControl+T',
  newChatWindow: 'CommandOrControl+N',
  openDirectory: 'CommandOrControl+O',
  settings: 'CommandOrControl+,',
  find: 'CommandOrControl+F',
  findNext: 'CommandOrControl+G',
  findPrevious: 'CommandOrControl+Shift+G',
  alwaysOnTop: 'CommandOrControl+Shift+T',
  toggleNavigation: 'CommandOrControl+/',
};

export const defaultSettings: Settings = {
  // Desktop app settings
  showMenuBarIcon: true,
  autoCheckUpdates: true,
  disableAutoDownload: false,
  showDockIcon: true,
  enableWakelock: false,
  enableNotifications: true,
  spellcheckEnabled: true,
  native_execution_mode: 'auto',
  graphicsBackend: 'auto',
  renderQualityPreset: 'auto',
  preferHighPerformanceGpu: true,
  keyboardShortcuts: defaultKeyboardShortcuts,
  externalAgent: {
    enabled: false,
    url: '',
    secret: '',
  },

  // UI preferences
  theme: 'dark',
  useSystemTheme: false,
  language: 'system',
  responseStyle: 'concise',
  showPricing: true,
  seenAnnouncementIds: [],
  recentModels: [],
  useLegacyAgentLoop: false,

  // Appearance, typography, chat & notification preferences
  uiZoomPercent: 100,
  appearanceContrast: 100,
  uiFontFamily: 'system',
  codeFontSizePx: 13,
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
};

export function getKeyboardShortcuts(settings: Settings): KeyboardShortcuts {
  if (!settings.keyboardShortcuts && settings.globalShortcut !== undefined) {
    const focusShortcut = settings.globalShortcut;
    let launcherShortcut: string | null = null;

    if (focusShortcut) {
      if (focusShortcut.includes('Shift')) {
        launcherShortcut = focusShortcut;
      } else {
        launcherShortcut = focusShortcut.replace(/\+([Gg])$/, '+Shift+$1');
      }
    }

    return {
      ...defaultKeyboardShortcuts,
      focusWindow: focusShortcut,
      quickLauncher: launcherShortcut,
    };
  }
  return { ...defaultKeyboardShortcuts, ...settings.keyboardShortcuts };
}
