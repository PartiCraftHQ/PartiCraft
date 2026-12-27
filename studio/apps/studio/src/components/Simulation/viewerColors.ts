import type { ParticlePoint } from './simulationClient';

export const FIELD_COLORS = ['#2563eb', '#f8fafc', '#dc2626'] as const;

export type PaletteId =
  | 'rainbow'
  | 'cool_warm'
  | 'fast'
  | 'viridis'
  | 'ochre'
  | 'abyssal'
  | 'inferno'
  | 'turbo'
  | 'plasma'
  | 'copper'
  | 'cerulean'
  | 'cividis'
  | 'mako'
  | 'spectral';

export interface ScientificPalette {
  id: PaletteId;
  defaultLabel: string;
  stops: readonly [string, string, string, string, string];
  uniformHex: string;
  phaseHint?: 'solid' | 'water';
}

export const PALETTES: Record<PaletteId, ScientificPalette> = {
  rainbow: {
    id: 'rainbow',
    defaultLabel: 'Rainbow',
    stops: ['#0000ff', '#00ffff', '#00ff00', '#ffff00', '#ff0000'],
    uniformHex: '#2563eb',
    phaseHint: 'solid',
  },
  cool_warm: {
    id: 'cool_warm',
    defaultLabel: 'CoolWarm',
    stops: ['#2563eb', '#60a5fa', '#f8fafc', '#f87171', '#dc2626'],
    uniformHex: '#3b82f6',
    phaseHint: 'water',
  },
  fast: {
    id: 'fast',
    defaultLabel: 'Fast',
    stops: ['#0e0e78', '#4ea2e6', '#e5f1c4', '#e38844', '#96141e'],
    uniformHex: '#4ea2e6',
  },
  viridis: {
    id: 'viridis',
    defaultLabel: 'Viridis',
    stops: ['#440154', '#3b528b', '#21918c', '#5ec962', '#fde725'],
    uniformHex: '#21918c',
  },
  ochre: {
    id: 'ochre',
    defaultLabel: 'Ochre',
    stops: ['#5c2410', '#a84316', '#de7322', '#f4ad42', '#fde68a'],
    uniformHex: '#d97706',
    phaseHint: 'solid',
  },
  abyssal: {
    id: 'abyssal',
    defaultLabel: 'Abyssal',
    stops: ['#0f2d5e', '#0e6296', '#129cc0', '#52d3e8', '#caf8ff'],
    uniformHex: '#0891b2',
    phaseHint: 'water',
  },
  inferno: {
    id: 'inferno',
    defaultLabel: 'Inferno',
    stops: ['#1e0c3a', '#781c6d', '#bc3754', '#f98e09', '#fcffa4'],
    uniformHex: '#bc3754',
    phaseHint: 'solid',
  },
  turbo: {
    id: 'turbo',
    defaultLabel: 'Turbo',
    stops: ['#30123b', '#28bbec', '#a2fc3c', '#fb8022', '#7a0403'],
    uniformHex: '#28bbec',
  },
  plasma: {
    id: 'plasma',
    defaultLabel: 'Plasma',
    stops: ['#0d0887', '#7e03a8', '#cc4778', '#f89540', '#f0f921'],
    uniformHex: '#cc4778',
  },
  copper: {
    id: 'copper',
    defaultLabel: 'Copper',
    stops: ['#431407', '#9a3412', '#d97706', '#fbbf24', '#fef3c7'],
    uniformHex: '#b45309',
    phaseHint: 'solid',
  },
  cerulean: {
    id: 'cerulean',
    defaultLabel: 'Cerulean',
    stops: ['#123576', '#0369a1', '#0ea5e9', '#7dd3fc', '#e0f2fe'],
    uniformHex: '#0284c7',
    phaseHint: 'water',
  },
  cividis: {
    id: 'cividis',
    defaultLabel: 'Cividis',
    stops: ['#002051', '#414d6b', '#7c7b78', '#baac6f', '#fdea45'],
    uniformHex: '#7c7b78',
  },
  mako: {
    id: 'mako',
    defaultLabel: 'Mako',
    stops: ['#0b0405', '#3e356b', '#357ba2', '#49c1ad', '#def5e5'],
    uniformHex: '#357ba2',
    phaseHint: 'water',
  },
  spectral: {
    id: 'spectral',
    defaultLabel: 'Spectral',
    stops: ['#5e4fa2', '#3288bd', '#abdda4', '#fdae61', '#d53e4f'],
    uniformHex: '#3288bd',
  },
};

export const ALL_PALETTES: readonly PaletteId[] = [
  'rainbow',
  'cool_warm',
  'fast',
  'viridis',
  'ochre',
  'abyssal',
  'inferno',
  'turbo',
  'plasma',
  'copper',
  'cerulean',
  'cividis',
  'mako',
  'spectral',
];
export const PRIMARY_PALETTES: readonly PaletteId[] = ['rainbow', 'cool_warm', 'fast', 'viridis'];
export const SOLID_PALETTES: readonly PaletteId[] = ALL_PALETTES;
export const WATER_PALETTES: readonly PaletteId[] = ALL_PALETTES;

export function getPalette(id?: PaletteId | string): ScientificPalette {
  if (id && id in PALETTES) return PALETTES[id as PaletteId];
  return PALETTES.cool_warm;
}

export function paletteGradientCss(id?: PaletteId | string, direction: 'right' | 'top' = 'right'): string {
  const { stops } = getPalette(id);
  const dir = direction === 'top' ? 'to top' : 'to right';
  return `linear-gradient(${dir}, ${stops.join(', ')})`;
}

/** Clamp floating-point noise like 1.235e-16 cleanly to 0 for scientific tick readouts. */
export function clampNearZero(value: number, span = 1): number {
  if (!Number.isFinite(value)) return 0;
  const absSpan = Number.isFinite(span) ? Math.abs(span) : 0;
  const threshold =
    absSpan > 0 && absSpan < 1e-6 ? absSpan * 1e-6 : Math.max(1e-12, absSpan * 1e-6);
  return Math.abs(value) < threshold ? 0 : value;
}

export function formatScaleNumber(value: number, span = 1): string {
  const absSpan = Number.isFinite(span) ? Math.abs(span) : 0;
  const clean = clampNearZero(value, absSpan > 0 ? absSpan : 1);
  if (clean === 0) return '0';
  const abs = Math.abs(clean);
  if (absSpan > 0 && abs / absSpan > 500) {
    const sigDigits = Math.min(8, Math.max(4, Math.ceil(Math.log10(abs / absSpan)) + 2));
    if (abs >= 1e8 || (abs > 0 && abs < 1e-3)) {
      return clean
        .toExponential(sigDigits - 1)
        .replace(/\.?0+e/, 'e')
        .replace('e+', 'e');
    }
    return Number(clean.toPrecision(sigDigits)).toString();
  }
  if (abs >= 1e5 || (abs > 0 && abs < 1e-3)) {
    return clean.toExponential(2).replace(/\.?0+e/, 'e').replace('e+', 'e');
  }
  return Number(clean.toPrecision(4)).toString();
}

export function fieldRange(points: ParticlePoint[], field?: string): [number, number] | null {
  let low = Infinity,
    high = -Infinity;
  for (const point of points) {
    const value = point[field as keyof ParticlePoint];
    if (
      typeof value === 'number' &&
      Number.isFinite(value) &&
      point.position.every(Number.isFinite)
    ) {
      low = Math.min(low, value);
      high = Math.max(high, value);
    }
  }
  return low === Infinity ? null : [low, high];
}

export function normalizeField(value: unknown, range: [number, number] | null): number | null {
  if (typeof value !== 'number' || !Number.isFinite(value) || !range) return null;
  return range[1] === range[0]
    ? 0.5
    : Math.max(0, Math.min(1, (value - range[0]) / (range[1] - range[0])));
}
