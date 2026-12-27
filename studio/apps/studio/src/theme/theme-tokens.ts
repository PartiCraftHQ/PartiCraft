/**
 * Theme tokens — the single source of truth for all MCP semantic token values.
 *
 * Every key in McpUiStyleVariableKey must be present in both lightTokens and
 * darkTokens. The TypeScript compiler enforces this: if the SDK adds a new key,
 * the build breaks until both maps are updated.
 *
 * Values are applied to :root via style.setProperty() before first paint
 * (see renderer.tsx). main.css only registers the variable names for Tailwind
 * class generation — it does NOT define values.
 *
 * These tokens serve two purposes:
 *  1. PartiCraft desktop — applied to :root per resolved theme.
 *  2. MCP apps — encoded as light-dark() in hostContext.styles.variables.
 */
import type {
  McpUiHostStyles,
  McpUiStyleVariableKey,
  McpUiStyles,
} from '@modelcontextprotocol/ext-apps/app-bridge';
import {
  ACCENT_COLOR_TOKENS,
  isValidAccentColorPreset,
  isValidCodeFontFamily,
  resolveCodeFontStack,
  resolveUiFontStack,
} from '../utils/settings';

type ThemeTokens = Record<McpUiStyleVariableKey, string>;

// Subset of keys that are the same across both themes.
type BaseTokenKey = Extract<
  McpUiStyleVariableKey,
  `--font-${string}` | `--border-radius-${string}` | `--border-width-${string}`
>;

type ColorTokenKey = Exclude<McpUiStyleVariableKey, BaseTokenKey>;

// ---------------------------------------------------------------------------
// Base tokens — shared across light and dark themes
// ---------------------------------------------------------------------------
const baseTokens: Pick<ThemeTokens, BaseTokenKey> = {
  // Typography — families
  '--font-sans':
    "'Segoe UI Variable Text', 'Segoe UI', 'Microsoft YaHei UI', 'Microsoft YaHei', 'PingFang SC', system-ui, sans-serif",
  '--font-mono':
    "'Cascadia Code', 'Cascadia Mono', 'JetBrains Mono', Consolas, 'Microsoft YaHei UI', ui-monospace, monospace",

  // Typography — weights
  '--font-weight-normal': '400',
  '--font-weight-medium': '500',
  '--font-weight-semibold': '600',
  '--font-weight-bold': '700',

  // Typography — text sizes
  '--font-text-xs-size': '0.75rem',
  '--font-text-sm-size': '0.875rem',
  '--font-text-md-size': '1rem',
  '--font-text-lg-size': '1.125rem',

  // Typography — heading sizes
  '--font-heading-xs-size': '1rem',
  '--font-heading-sm-size': '1.125rem',
  '--font-heading-md-size': '1.25rem',
  '--font-heading-lg-size': '1.5rem',
  '--font-heading-xl-size': '1.875rem',
  '--font-heading-2xl-size': '2.25rem',
  '--font-heading-3xl-size': '3rem',

  // Typography — proportional unitless line heights (scale cleanly with font size)
  '--font-text-xs-line-height': '1.45',
  '--font-text-sm-line-height': '1.58',
  '--font-text-md-line-height': '1.62',
  '--font-text-lg-line-height': '1.65',

  // Typography — heading line heights
  '--font-heading-xs-line-height': '1.45',
  '--font-heading-sm-line-height': '1.42',
  '--font-heading-md-line-height': '1.38',
  '--font-heading-lg-line-height': '1.34',
  '--font-heading-xl-line-height': '1.28',
  '--font-heading-2xl-line-height': '1.24',
  '--font-heading-3xl-line-height': '1.2',

  // Border radius
  '--border-radius-xs': '2px',
  '--border-radius-sm': '4px',
  '--border-radius-md': '8px',
  '--border-radius-lg': '12px',
  '--border-radius-xl': '16px',
  '--border-radius-full': '9999px',

  // Border width
  '--border-width-regular': '1px',
};

// Theme-specific color/shadow tokens only.
type ColorTokens = Pick<ThemeTokens, ColorTokenKey>;

// ---------------------------------------------------------------------------
// Light theme — cloud white outer shell + crisp white inset floating canvas.
// ---------------------------------------------------------------------------
const lightColorTokens: ColorTokens = {
  // Backgrounds — elevated white sheet floating on a calm cloud-white shell.
  '--color-background-primary': '#ffffff',
  '--color-background-secondary': '#f1f2f5',
  '--color-background-tertiary': '#e7e9ee',
  '--color-background-inverse': '#17181c',
  '--color-background-ghost': 'transparent',
  '--color-background-info': '#55697c',
  '--color-background-danger': '#c8432f',
  '--color-background-success': '#2f7d57',
  '--color-background-warning': '#c48a1c',
  '--color-background-disabled': '#e7e9ee',

  // Text — crisp ink hierarchy (dialed back from excessive grayness).
  '--color-text-primary': '#17181c',
  '--color-text-secondary': '#3c404a',
  '--color-text-tertiary': '#616673',
  '--color-text-inverse': '#ffffff',
  '--color-text-ghost': '#3c404a',
  '--color-text-info': '#47596a',
  '--color-text-danger': '#b23a28',
  '--color-text-success': '#28694a',
  '--color-text-warning': '#946711',
  '--color-text-disabled': '#b8bdc8',

  // Borders
  '--color-border-primary': '#e4e6ec',
  '--color-border-secondary': '#d6dae3',
  '--color-border-tertiary': '#c2c7d4',
  '--color-border-inverse': '#17181c',
  '--color-border-ghost': 'transparent',
  '--color-border-info': '#55697c',
  '--color-border-danger': '#c8432f',
  '--color-border-success': '#2f7d57',
  '--color-border-warning': '#c48a1c',
  '--color-border-disabled': '#e4e6ec',

  // Rings
  '--color-ring-primary': '#245bb5',
  '--color-ring-secondary': '#d6dae3',
  '--color-ring-inverse': '#ffffff',
  '--color-ring-info': '#55697c',
  '--color-ring-danger': '#c8432f',
  '--color-ring-success': '#2f7d57',
  '--color-ring-warning': '#c48a1c',

  // Shadows — whisper-soft diffused elevation.
  '--shadow-hairline': '0 0 0 1px rgba(15, 23, 42, 0.055)',
  '--shadow-sm': '0 1px 2px 0 rgba(15, 23, 42, 0.04)',
  '--shadow-md': '0 6px 20px -8px rgba(15, 23, 42, 0.09), 0 1px 3px rgba(15, 23, 42, 0.04)',
  '--shadow-lg': '0 18px 42px -16px rgba(15, 23, 42, 0.14), 0 4px 12px -6px rgba(15, 23, 42, 0.06)',
};

// ---------------------------------------------------------------------------
// Paper theme — warm oat outer shell + elevated ivory vellum sheet.
// ---------------------------------------------------------------------------
const paperColorTokens: ColorTokens = {
  // Backgrounds
  '--color-background-primary': '#faf8f3',
  '--color-background-secondary': '#ece8df',
  '--color-background-tertiary': '#e3ded2',
  '--color-background-inverse': '#1d1c19',
  '--color-background-ghost': 'transparent',
  '--color-background-info': '#4e6362',
  '--color-background-danger': '#b8402e',
  '--color-background-success': '#24574a',
  '--color-background-warning': '#a97518',
  '--color-background-disabled': '#e3ded2',

  // Text — warm graphite ink
  '--color-text-primary': '#1d1c19',
  '--color-text-secondary': '#3e3b35',
  '--color-text-tertiary': '#645f55',
  '--color-text-inverse': '#faf8f3',
  '--color-text-ghost': '#3e3b35',
  '--color-text-info': '#3f5453',
  '--color-text-danger': '#a33524',
  '--color-text-success': '#24574a',
  '--color-text-warning': '#855a0e',
  '--color-text-disabled': '#b7b1a3',

  // Borders
  '--color-border-primary': '#e0dad0',
  '--color-border-secondary': '#d2cbbf',
  '--color-border-tertiary': '#beb5a5',
  '--color-border-inverse': '#1d1c19',
  '--color-border-ghost': 'transparent',
  '--color-border-info': '#4e6362',
  '--color-border-danger': '#b8402e',
  '--color-border-success': '#24574a',
  '--color-border-warning': '#a97518',
  '--color-border-disabled': '#e0dad0',

  // Rings — mineral spruce accent
  '--color-ring-primary': '#24574a',
  '--color-ring-secondary': '#d2cbbf',
  '--color-ring-inverse': '#faf8f3',
  '--color-ring-info': '#4e6362',
  '--color-ring-danger': '#b8402e',
  '--color-ring-success': '#24574a',
  '--color-ring-warning': '#a97518',

  // Shadows — warm muted elevation
  '--shadow-hairline': '0 0 0 1px rgba(29, 28, 25, 0.055)',
  '--shadow-sm': '0 1px 2px 0 rgba(29, 28, 25, 0.04)',
  '--shadow-md': '0 6px 20px -8px rgba(29, 28, 25, 0.09), 0 1px 3px rgba(29, 28, 25, 0.04)',
  '--shadow-lg': '0 18px 42px -16px rgba(29, 28, 25, 0.14), 0 4px 12px -6px rgba(29, 28, 25, 0.06)',
};

// ---------------------------------------------------------------------------
// Slate theme — soft graphite-slate shell + elevated darkroom canvas.
// ---------------------------------------------------------------------------
const slateColorTokens: ColorTokens = {
  // Backgrounds
  '--color-background-primary': '#171a1f',
  '--color-background-secondary': '#111317',
  '--color-background-tertiary': '#21262e',
  '--color-background-inverse': '#e8ecf1',
  '--color-background-ghost': 'transparent',
  '--color-background-info': '#5d7487',
  '--color-background-danger': '#d8614c',
  '--color-background-success': '#4f9a78',
  '--color-background-warning': '#cca047',
  '--color-background-disabled': '#21262e',

  // Text
  '--color-text-primary': '#e8ecf1',
  '--color-text-secondary': '#bcc3cf',
  '--color-text-tertiary': '#8f98a7',
  '--color-text-inverse': '#111317',
  '--color-text-ghost': '#bcc3cf',
  '--color-text-info': '#8ea8bd',
  '--color-text-danger': '#ec8673',
  '--color-text-success': '#7cc09f',
  '--color-text-warning': '#e0b96b',
  '--color-text-disabled': '#4c5360',

  // Borders
  '--color-border-primary': '#252a33',
  '--color-border-secondary': '#313743',
  '--color-border-tertiary': '#434b5a',
  '--color-border-inverse': '#e8ecf1',
  '--color-border-ghost': 'transparent',
  '--color-border-info': '#5d7487',
  '--color-border-danger': '#d8614c',
  '--color-border-success': '#4f9a78',
  '--color-border-warning': '#cca047',
  '--color-border-disabled': '#252a33',

  // Rings — anodized steel-blue
  '--color-ring-primary': '#4c7391',
  '--color-ring-secondary': '#313743',
  '--color-ring-inverse': '#111317',
  '--color-ring-info': '#5d7487',
  '--color-ring-danger': '#d8614c',
  '--color-ring-success': '#4f9a78',
  '--color-ring-warning': '#cca047',

  // Shadows
  '--shadow-hairline': '0 0 0 1px rgba(255, 255, 255, 0.045)',
  '--shadow-sm': '0 1px 2px 0 rgba(0, 0, 0, 0.28)',
  '--shadow-md': '0 10px 26px -10px rgba(0, 0, 0, 0.48), 0 2px 6px -2px rgba(0, 0, 0, 0.28)',
  '--shadow-lg': '0 22px 48px -16px rgba(0, 0, 0, 0.62), 0 4px 12px -4px rgba(0, 0, 0, 0.36)',
};

// ---------------------------------------------------------------------------
// Dark theme — velvet charcoal shell (#131417) + inset elevated canvas (#1B1D22).
// ---------------------------------------------------------------------------
const darkColorTokens: ColorTokens = {
  // Backgrounds
  '--color-background-primary': '#1b1d22',
  '--color-background-secondary': '#131417',
  '--color-background-tertiary': '#262a33',
  '--color-background-inverse': '#eceef2',
  '--color-background-ghost': 'transparent',
  '--color-background-info': '#717886',
  '--color-background-danger': '#e0634d',
  '--color-background-success': '#5aa47e',
  '--color-background-warning': '#d9a541',
  '--color-background-disabled': '#262a33',

  // Text
  '--color-text-primary': '#eceef2',
  '--color-text-secondary': '#c1c6d0',
  '--color-text-tertiary': '#949ba7',
  '--color-text-inverse': '#131417',
  '--color-text-ghost': '#c1c6d0',
  '--color-text-info': '#a1a7b3',
  '--color-text-danger': '#f08672',
  '--color-text-success': '#82c4a1',
  '--color-text-warning': '#e8bf6a',
  '--color-text-disabled': '#4c515c',

  // Borders
  '--color-border-primary': '#262932',
  '--color-border-secondary': '#313642',
  '--color-border-tertiary': '#424857',
  '--color-border-inverse': '#eceef2',
  '--color-border-ghost': 'transparent',
  '--color-border-info': '#717886',
  '--color-border-danger': '#e0634d',
  '--color-border-success': '#5aa47e',
  '--color-border-warning': '#d9a541',
  '--color-border-disabled': '#262932',

  // Rings
  '--color-ring-primary': '#6e84a3',
  '--color-ring-secondary': '#313642',
  '--color-ring-inverse': '#131417',
  '--color-ring-info': '#717886',
  '--color-ring-danger': '#e0634d',
  '--color-ring-success': '#5aa47e',
  '--color-ring-warning': '#d9a541',

  // Shadows (soft, velvet elevation for dark mode)
  '--shadow-hairline': '0 0 0 1px rgba(255, 255, 255, 0.045)',
  '--shadow-sm': '0 1px 2px 0 rgba(0, 0, 0, 0.30)',
  '--shadow-md': '0 10px 26px -10px rgba(0, 0, 0, 0.50), 0 2px 6px -2px rgba(0, 0, 0, 0.30)',
  '--shadow-lg': '0 22px 48px -16px rgba(0, 0, 0, 0.65), 0 4px 12px -4px rgba(0, 0, 0, 0.38)',
};

// ---------------------------------------------------------------------------
// Merged token maps — used by applyThemeTokens() and buildMcpHostStyles()
// ---------------------------------------------------------------------------
export const lightTokens: ThemeTokens = { ...baseTokens, ...lightColorTokens };
export const paperTokens: ThemeTokens = { ...baseTokens, ...paperColorTokens };
export const slateTokens: ThemeTokens = { ...baseTokens, ...slateColorTokens };
export const darkTokens: ThemeTokens = { ...baseTokens, ...darkColorTokens };

// ---------------------------------------------------------------------------
// Theme registry — the set of selectable named themes.
// `variant` drives the .dark/.light class and colorScheme for anything outside
// the token system; `tokens` is the map applied to :root. Adding a future theme
// is a single entry here plus its token map above.
// ---------------------------------------------------------------------------
export type ThemeId = 'light' | 'paper' | 'slate' | 'dark';
export type ThemeVariant = 'light' | 'dark';

interface ThemeDefinition {
  variant: ThemeVariant;
  tokens: ThemeTokens;
}

export const themes: Record<ThemeId, ThemeDefinition> = {
  light: { variant: 'light', tokens: lightTokens },
  paper: { variant: 'light', tokens: paperTokens },
  slate: { variant: 'dark', tokens: slateTokens },
  dark: { variant: 'dark', tokens: darkTokens },
};

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

// @font-face rules passed to MCP apps so sandboxed iframes can load host fonts.
// Fonts are local system faces, so sandboxed apps need no remote @font-face.
// Keeping the field empty also keeps the desktop fully usable offline.
const HOST_FONT_CSS = '';

/**
 * Build the McpUiHostStyles object for MCP apps.
 *
 * Color keys use light-dark() to follow the guest color scheme.
 * css.fonts provides @font-face rules so sandboxed apps can load host fonts.
 */
export function buildMcpHostStyles(themeId: ThemeId = 'light'): McpUiHostStyles {
  const activeDef = themes[themeId] ?? themes.light;
  const tokens = activeDef.tokens;
  const lightPair = activeDef.variant === 'light' ? tokens : lightTokens;
  const darkPair = activeDef.variant === 'dark' ? tokens : darkTokens;
  const variables: McpUiStyles = {} as McpUiStyles;
  for (const key of Object.keys(lightTokens) as McpUiStyleVariableKey[]) {
    if (key.startsWith('--color-')) {
      variables[key] = `light-dark(${lightPair[key]}, ${darkPair[key]})`;
    } else {
      variables[key] = tokens[key];
    }
  }
  return { variables, css: { fonts: HOST_FONT_CSS } };
}

export function normalizeThemeId(value: unknown): ThemeId {
  if (value === 'light' || value === 'paper' || value === 'slate' || value === 'dark') {
    return value;
  }
  return 'dark';
}

export function getResolvedTheme(): ThemeId {
  const system = window.appConfig?.get('STARTUP_USE_SYSTEM_THEME');
  const theme = window.appConfig?.get('STARTUP_THEME');
  const legacy = system === undefined && theme === undefined;
  const useSystem = legacy ? localStorage.getItem('use_system_theme') === 'true' : system === true;
  if (useSystem) {
    return window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
  }
  return normalizeThemeId(legacy ? localStorage.getItem('theme') : theme);
}

/**
 * Apply a theme's tokens to the document root as CSS custom properties.
 * When called without an argument, resolves the startup theme.
 */
export function applyThemeTokens(theme?: ThemeId): void {
  const resolved = theme ?? getResolvedTheme();
  const { variant, tokens } = themes[resolved] ?? themes.dark;
  const root = document.documentElement;
  root.classList.add(variant);
  root.classList.remove(variant === 'dark' ? 'light' : 'dark');
  root.style.colorScheme = variant;
  root.dataset.theme = resolved;
  const customMonoFamily = root.dataset.codeFontFamily;
  for (const [key, value] of Object.entries(tokens)) {
    if (key === '--font-sans' && root.dataset.uiFontFamily) {
      root.style.setProperty(key, resolveUiFontStack(root.dataset.uiFontFamily));
      continue;
    }
    if (key === '--font-mono' && isValidCodeFontFamily(customMonoFamily)) {
      root.style.setProperty(key, resolveCodeFontStack(customMonoFamily));
      continue;
    }
    root.style.setProperty(key, value);
  }
  root.style.setProperty('--foreground', tokens['--color-text-primary']);
  root.style.setProperty('--muted-foreground', tokens['--color-text-secondary']);
  root.style.setProperty('--tertiary-foreground', tokens['--color-text-tertiary']);
  root.style.setProperty('--background', tokens['--color-background-primary']);
  root.style.setProperty('--appearance-contrast-target', variant === 'dark' ? 'white' : 'black');
  root.style.setProperty('--color-text-primary', 'var(--contrast-foreground)');
  root.style.setProperty('--color-text-secondary', 'var(--contrast-muted-foreground)');
  root.style.setProperty('--color-text-tertiary', 'var(--contrast-tertiary-foreground)');
  for (const key of ['--color-border-primary', '--color-border-secondary', '--color-border-tertiary'] as const) {
    root.style.setProperty(key,
      `color-mix(in oklab, color-mix(in oklab, ${tokens[key]} var(--appearance-contrast-base), transparent), var(--foreground) var(--appearance-contrast-border-boost))`);
  }
  const customAccent = root.dataset.accent;
  if (isValidAccentColorPreset(customAccent) && customAccent !== 'default') {
    const accentTokens = ACCENT_COLOR_TOKENS[customAccent][variant];
    root.style.setProperty('--pc-accent', accentTokens.accent);
    root.style.setProperty('--pc-accent-hover', accentTokens.hover);
    root.style.setProperty('--pc-accent-strong', accentTokens.strong);
    root.style.setProperty('--pc-accent-soft', accentTokens.soft);
    root.style.setProperty('--pc-accent-contrast', accentTokens.contrast);
  }
}
