import fs from 'node:fs';
import path from 'node:path';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { applyThemeTokens, getResolvedTheme, normalizeThemeId, themes } from './theme-tokens';

function hexLuminance(hex: string): number {
  const clean = hex.replace('#', '');
  const [r, g, b] = [0, 2, 4].map((offset) => {
    const srgb = Number.parseInt(clean.slice(offset, offset + 2), 16) / 255;
    return srgb <= 0.04045 ? srgb / 12.92 : ((srgb + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

function contrastRatio(fg: string, bg: string): number {
  const l1 = hexLuminance(fg);
  const l2 = hexLuminance(bg);
  const lighter = Math.max(l1, l2);
  const darker = Math.min(l1, l2);
  return (lighter + 0.05) / (darker + 0.05);
}

afterEach(() => vi.unstubAllGlobals());

describe('supported themes and legacy preferences', () => {
  it('offers the four calibrated industrial themes and migrates unknown palettes', () => {
    expect(Object.keys(themes)).toEqual(['light', 'paper', 'slate', 'dark']);
    expect(normalizeThemeId('aura')).toBe('dark');
    expect(normalizeThemeId('dark')).toBe('dark');
    expect(normalizeThemeId('slate')).toBe('slate');
    expect(normalizeThemeId('paper')).toBe('paper');
    expect(normalizeThemeId('light')).toBe('light');
    expect(normalizeThemeId(undefined)).toBe('dark');
  });

  it('uses dark tokens before paint for a stored Aura preference', () => {
    vi.stubGlobal('localStorage', {
      getItem: (key: string) => (key === 'use_system_theme' ? 'false' : 'aura'),
    });
    expect(getResolvedTheme()).toBe('dark');
  });

  it('starts dark and honors explicit light/paper/slate preferences from Electron', () => {
    vi.stubGlobal('localStorage', { getItem: () => null });
    vi.stubGlobal('appConfig', { get: () => undefined });
    expect(getResolvedTheme()).toBe('dark');
    vi.stubGlobal('appConfig', {
      get: (key: string) => (key === 'STARTUP_THEME' ? 'light' : false),
    });
    expect(getResolvedTheme()).toBe('light');
    vi.stubGlobal('appConfig', {
      get: (key: string) => (key === 'STARTUP_THEME' ? 'paper' : false),
    });
    expect(getResolvedTheme()).toBe('paper');
    vi.stubGlobal('appConfig', {
      get: (key: string) => (key === 'STARTUP_THEME' ? 'slate' : false),
    });
    expect(getResolvedTheme()).toBe('slate');
  });

  it('prefers either startup setting over stale browser preferences', () => {
    vi.stubGlobal('localStorage', { getItem: (key: string) => key === 'theme' ? 'light' : 'true' });
    vi.stubGlobal('matchMedia', () => ({ matches: false }));
    vi.stubGlobal('appConfig', { get: (key: string) => key === 'STARTUP_THEME' ? 'slate' : undefined });
    expect(getResolvedTheme()).toBe('slate');
    vi.stubGlobal('appConfig', { get: (key: string) => key === 'STARTUP_USE_SYSTEM_THEME' ? false : undefined });
    expect(getResolvedTheme()).toBe('dark');
    vi.stubGlobal('appConfig', undefined);
    expect(getResolvedTheme()).toBe('light');
  });

  it('synchronously sets root theme class and data-theme when applying all four presets', () => {
    applyThemeTokens('dark');
    expect(document.documentElement.classList.contains('dark')).toBe(true);
    expect(document.documentElement.classList.contains('light')).toBe(false);
    expect(document.documentElement.dataset.theme).toBe('dark');

    applyThemeTokens('slate');
    expect(document.documentElement.classList.contains('dark')).toBe(true);
    expect(document.documentElement.classList.contains('light')).toBe(false);
    expect(document.documentElement.dataset.theme).toBe('slate');
    expect(document.documentElement.style.getPropertyValue('--color-background-primary')).toBe(
      '#171a1f'
    );

    applyThemeTokens('paper');
    expect(document.documentElement.classList.contains('light')).toBe(true);
    expect(document.documentElement.classList.contains('dark')).toBe(false);
    expect(document.documentElement.dataset.theme).toBe('paper');
    expect(document.documentElement.style.getPropertyValue('--color-background-primary')).toBe(
      '#faf8f3'
    );

    applyThemeTokens('light');
    expect(document.documentElement.classList.contains('light')).toBe(true);
    expect(document.documentElement.classList.contains('dark')).toBe(false);
    expect(document.documentElement.dataset.theme).toBe('light');
  });

  it('maintains calibrated ink contrast across all four themes without excessive grayness', () => {
    const expectedInk = {
      light: { secondary: '#3c404a', tertiary: '#616673' },
      paper: { secondary: '#3e3b35', tertiary: '#645f55' },
      slate: { secondary: '#bcc3cf', tertiary: '#8f98a7' },
      dark: { secondary: '#c1c6d0', tertiary: '#949ba7' },
    } as const;

    for (const [id, expected] of Object.entries(expectedInk) as Array<
      [keyof typeof expectedInk, (typeof expectedInk)[keyof typeof expectedInk]]
    >) {
      const tokens = themes[id].tokens;
      expect(tokens['--color-text-secondary']).toBe(expected.secondary);
      expect(tokens['--color-text-ghost']).toBe(expected.secondary);
      expect(tokens['--color-text-tertiary']).toBe(expected.tertiary);

      applyThemeTokens(id);
      const style = document.documentElement.style;
      expect(style.getPropertyValue('--foreground')).toBe(tokens['--color-text-primary']);
      expect(style.getPropertyValue('--muted-foreground')).toBe(expected.secondary);
      expect(style.getPropertyValue('--tertiary-foreground')).toBe(expected.tertiary);
      expect(style.getPropertyValue('--color-text-secondary')).toBe('var(--contrast-muted-foreground)');
      expect(style.getPropertyValue('--color-text-tertiary')).toBe('var(--contrast-tertiary-foreground)');

      const bgPrimary = tokens['--color-background-primary'];
      const bgSecondary = tokens['--color-background-secondary'];

      expect(contrastRatio(expected.secondary, bgPrimary)).toBeGreaterThanOrEqual(8.0);
      expect(contrastRatio(expected.secondary, bgSecondary)).toBeGreaterThanOrEqual(7.0);
      expect(contrastRatio(expected.tertiary, bgPrimary)).toBeGreaterThanOrEqual(5.0);
      expect(contrastRatio(expected.tertiary, bgSecondary)).toBeGreaterThanOrEqual(4.5);
    }
  });

  it('uses unitless proportional line-heights and em-based markdown typography', () => {
    const lineHeightKeys = Object.keys(themes.dark.tokens).filter((key) =>
      key.endsWith('-line-height')
    ) as Array<keyof typeof themes.dark.tokens>;
    expect(lineHeightKeys.length).toBeGreaterThanOrEqual(10);
    for (const key of lineHeightKeys) {
      expect(themes.dark.tokens[key]).toMatch(/^\d+(?:\.\d+)?$/);
    }

    const mainCss = fs
      .readFileSync(path.resolve(__dirname, '../styles/main.css'), 'utf8')
      .replace(/\r\n/g, '\n');
    expect(mainCss).toContain('.pc-markdown {\n  font-size: var(--pc-chat-font-size, 14px);\n  line-height: 1.72;');
    expect(mainCss).toContain('--tw-prose-body: var(--color-text-primary);');
    expect(mainCss).toContain('--tw-prose-invert-body: var(--color-text-primary);');
    expect(mainCss).toMatch(/\.pc-markdown h1\s*\{[^}]*font-size:\s*1\.32em;[^}]*line-height:\s*1\.38;/s);
    expect(mainCss).toMatch(/\.pc-markdown h2\s*\{[^}]*font-size:\s*1\.18em;[^}]*line-height:\s*1\.42;/s);
    expect(mainCss).toMatch(/\.pc-markdown h3\s*\{[^}]*font-size:\s*1\.08em;[^}]*line-height:\s*1\.48;/s);
    expect(mainCss).toMatch(/\.pc-markdown :not\(pre\) > code\s*\{[^}]*font-size:\s*0\.9em;/s);
    expect(mainCss).toMatch(/\.pc-markdown pre\s*\{[^}]*font-size:\s*var\(--pc-code-font-size\);/s);
    expect(mainCss).toMatch(
      /\.pc-markdown pre:not\(:has\(>\s*code\.bg-inline-code\)\)\s*\{[^}]*font-size:\s*var\(--pc-code-font-size\);[^}]*line-height:\s*1\.62;/s
    );
    expect(mainCss).toMatch(/\.pc-markdown pre code\s*\{[^}]*font-size:\s*inherit;[^}]*padding:\s*0;/s);
    expect(mainCss).toMatch(/\.pc-markdown table\s*\{[^}]*font-size:\s*0\.94em;[^}]*line-height:\s*1\.58;/s);
    expect(mainCss).toMatch(/\.pc-markdown thead th\s*\{[^}]*font-size:\s*1em;/s);
    expect(mainCss).not.toMatch(/\.pc-markdown thead th\s*\{[^}]*font-size:\s*0\.94em;/s);
    expect(mainCss).toMatch(/\.pc-markdown tbody td\s*\{[^}]*font-size:\s*1em;/s);
    expect(mainCss).toMatch(
      /\.pc-markdown table :not\(pre\) > code\s*\{[^}]*font-size:\s*max\(12px,\s*0\.93em\);/s
    );

    const markdownTsx = fs.readFileSync(
      path.resolve(__dirname, '../components/MarkdownContent.tsx'),
      'utf8'
    );
    expect(markdownTsx).not.toContain('prose-sm');
    expect(markdownTsx).not.toContain('prose-h1:text-[16px]');
    expect(markdownTsx).not.toContain('prose-h3:text-[13.5px]');
  });
});
