import type { CSSProperties } from 'react';

/** Overlay contrast follows the actual canvas, including custom backgrounds. */
export function viewportPalette(background: string) {
  const color = /^#[0-9a-f]{6}$/i.test(background) ? background : '#ffffff';
  const channels = [1, 3, 5].map((index) => {
    const srgb = Number.parseInt(color.slice(index, index + 2), 16) / 255;
    return srgb <= 0.04045 ? srgb / 12.92 : ((srgb + 0.055) / 1.055) ** 2.4;
  });
  const dark = channels[0] * 0.2126 + channels[1] * 0.7152 + channels[2] * 0.0722 < 0.179;
  const r = Number.parseInt(color.slice(1, 3), 16);
  const g = Number.parseInt(color.slice(3, 5), 16);
  const b = Number.parseInt(color.slice(5, 7), 16);
  return {
    dark,
    background: color,
    text: dark ? '#ffffff' : '#111111',
    muted: dark ? '#bcc3cf' : '#3c404a',
    border: dark ? 'rgba(255,255,255,.16)' : 'rgba(24,24,27,.14)',
    hover: dark ? 'rgba(255,255,255,.09)' : 'rgba(24,24,27,.06)',
    soft: dark ? 'rgba(255,255,255,.06)' : 'rgba(24,24,27,.04)',
    barStroke: dark ? 'rgba(255,255,255,.28)' : 'rgba(24,24,27,.28)',
    tick: dark ? 'rgba(244,244,245,.66)' : 'rgba(24,24,27,.58)',
    tickMinor: dark ? 'rgba(244,244,245,.28)' : 'rgba(24,24,27,.26)',
    accent: dark ? '#e4e4e7' : '#2563eb',
    halo: `0 0 4px rgba(${r},${g},${b},0.96), 0 0 9px rgba(${r},${g},${b},0.88)`,
    surface: dark ? 'rgba(14,14,17,0.92)' : 'rgba(250,252,254,0.90)',
  };
}

export function viewportStyle(background: string): CSSProperties {
  const palette = viewportPalette(background);
  return {
    '--viewport-background': palette.background,
    '--viewport-text': palette.text,
    '--viewport-muted': palette.muted,
    // Custom canvas backgrounds can be the opposite polarity of the application theme.
    '--viewport-contrast-target': palette.dark ? 'white' : 'black',
    '--viewport-ui-text': 'color-mix(in oklab, color-mix(in oklab, var(--viewport-text) var(--appearance-contrast-base), var(--viewport-background)), var(--viewport-contrast-target) var(--appearance-contrast-boost))',
    '--viewport-ui-muted': 'color-mix(in oklab, color-mix(in oklab, var(--viewport-muted) var(--appearance-contrast-base), var(--viewport-background)), var(--viewport-contrast-target) var(--appearance-contrast-boost))',
    '--viewport-ui-border': 'color-mix(in oklab, color-mix(in oklab, var(--viewport-border) var(--appearance-contrast-base), transparent), var(--viewport-text) var(--appearance-contrast-border-boost))',
    '--viewport-border': palette.border,
    '--viewport-hover': palette.hover,
    '--viewport-soft': palette.soft,
    '--viewport-bar-stroke': palette.barStroke,
    '--viewport-tick': palette.tick,
    '--viewport-tick-minor': palette.tickMinor,
    '--viewport-accent': palette.accent,
    '--viewport-accent-fg': palette.dark ? '#09090b' : '#ffffff',
    '--viewport-halo': palette.halo,
    '--viewport-surface': palette.surface,
    colorScheme: palette.dark ? 'dark' : 'light',
  } as CSSProperties;
}
