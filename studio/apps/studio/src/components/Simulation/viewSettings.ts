export type ParticleShape = 'sphere' | 'disc' | 'cube' | 'square' | 'diamond' | 'ring';
export type ParticleAppearance = 'field' | 'water';
export type BackgroundStyle = 'solid' | 'gradient' | 'studio' | 'grid';
export type SectionAxis = 'x' | 'y' | 'z';

export const PARTICLE_SHAPES: readonly ParticleShape[] = [
  'sphere',
  'disc',
  'cube',
  'square',
  'diamond',
  'ring',
];

export const BACKGROUND_STYLES: readonly BackgroundStyle[] = [
  'solid',
  'gradient',
  'studio',
  'grid',
];

export const SECTION_AXES: readonly SectionAxis[] = ['x', 'y', 'z'];

export interface ViewSettings {
  perspective: boolean;
  dimensions: boolean;
  background: string;
  backgroundStyle: BackgroundStyle;
  lighting: boolean;
  shadows: boolean;
  particleShape: ParticleShape;
  particleScale: number;
  particleOutline: boolean;
  appearance: ParticleAppearance;
  sectionEnabled: boolean;
  sectionAxis: SectionAxis;
  sectionPosition: number;
  sectionInverted: boolean;
}

export const DEFAULT_VIEW_SETTINGS: ViewSettings = {
  perspective: true,
  dimensions: true,
  background: '#f6f8fc',
  backgroundStyle: 'studio',
  lighting: true,
  shadows: false,
  particleShape: 'sphere',
  particleScale: 1,
  particleOutline: false,
  appearance: 'field',
  sectionEnabled: false,
  sectionAxis: 'x',
  sectionPosition: 0.5,
  sectionInverted: false,
};

export const THEME_DISPLAY_DEFAULTS = {
  light: { background: '#f6f8fc', backgroundStyle: 'studio' as BackgroundStyle },
  paper: { background: '#f7f4ec', backgroundStyle: 'studio' as BackgroundStyle },
  slate: { background: '#171a1f', backgroundStyle: 'studio' as BackgroundStyle },
  dark: { background: '#1b1d22', backgroundStyle: 'studio' as BackgroundStyle },
} as const;

export function isDarkDocument(): boolean {
  if (typeof document === 'undefined') return false;
  const root = document.documentElement;
  if (root.classList.contains('dark')) return true;
  if (root.classList.contains('light')) return false;
  return root.dataset.theme === 'dark' || root.dataset.theme === 'slate';
}

/** Legacy white-lock setting was retired; dark themes keep matched spotlight backdrops. */
export function isViewportWhiteLocked(): boolean {
  return false;
}

export function resolveViewportBackground(background: string): string {
  return background;
}

export function themeDefaultDisplay(dark?: boolean): {
  background: string;
  backgroundStyle: BackgroundStyle;
} {
  if (dark === undefined && typeof document !== 'undefined') {
    const themeAttr = document.documentElement.dataset.theme;
    if (themeAttr === 'dark') return { ...THEME_DISPLAY_DEFAULTS.dark };
    if (themeAttr === 'slate') return { ...THEME_DISPLAY_DEFAULTS.slate };
    if (themeAttr === 'paper') return { ...THEME_DISPLAY_DEFAULTS.paper };
    if (themeAttr === 'light') return { ...THEME_DISPLAY_DEFAULTS.light };
  }
  const resolvedDark = dark ?? isDarkDocument();
  return resolvedDark ? { ...THEME_DISPLAY_DEFAULTS.dark } : { ...THEME_DISPLAY_DEFAULTS.light };
}

/** Preferences are presentation only. Never write them into a solver input or result. */
export function normalizeViewSettings(value: unknown): ViewSettings {
  const v = value && typeof value === 'object' ? (value as Partial<ViewSettings>) : {};
  const result = { ...DEFAULT_VIEW_SETTINGS };
  for (const key of [
    'perspective',
    'dimensions',
    'lighting',
    'shadows',
    'particleOutline',
    'sectionEnabled',
    'sectionInverted',
  ] as const)
    if (typeof v[key] === 'boolean') result[key] = v[key];
  if (typeof v.background === 'string' && /^#[0-9a-f]{6}$/i.test(v.background))
    result.background = v.background;
  if (v.backgroundStyle && BACKGROUND_STYLES.includes(v.backgroundStyle))
    result.backgroundStyle = v.backgroundStyle;
  if (v.particleShape && PARTICLE_SHAPES.includes(v.particleShape))
    result.particleShape = v.particleShape;
  if (typeof v.particleScale === 'number' && Number.isFinite(v.particleScale))
    result.particleScale = Math.min(4, Math.max(0.25, v.particleScale));
  if (v.appearance === 'water') result.appearance = 'water';
  if (v.sectionAxis && SECTION_AXES.includes(v.sectionAxis)) result.sectionAxis = v.sectionAxis;
  if (typeof v.sectionPosition === 'number' && Number.isFinite(v.sectionPosition))
    result.sectionPosition = Math.min(1, Math.max(0, v.sectionPosition));
  return result;
}
