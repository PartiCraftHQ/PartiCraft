export type ScreenshotScale = 1 | 2 | 3 | 4;
export type ScreenshotFormat = 'png' | 'jpeg' | 'webp' | 'svg';
export type SvgExportMode = 'vector' | 'hybrid';

export interface ViewportCapturePreferences {
  format: ScreenshotFormat;
  scale: ScreenshotScale;
  svgMode: SvgExportMode;
}

export const SCREENSHOT_SCALE_STORAGE_KEY = 'particraft.screenshot.scale';
export const SCREENSHOT_SCALE_EVENT = 'particraft:screenshot-scale-changed';
export const SCREENSHOT_FORMAT_STORAGE_KEY = 'particraft.screenshot.format';
export const SCREENSHOT_SVG_MODE_STORAGE_KEY = 'particraft.screenshot.svgMode';

export const SCREENSHOT_SCALE_OPTIONS: ReadonlyArray<{
  value: ScreenshotScale;
  shortLabel: string;
  zhLabel: string;
  enLabel: string;
}> = [
  { value: 1, shortLabel: '1x', zhLabel: '1x 标准', enLabel: '1x Standard' },
  { value: 2, shortLabel: '2x', zhLabel: '2x 高清 (默认)', enLabel: '2x HD (Default)' },
  { value: 3, shortLabel: '3x', zhLabel: '3x 超清', enLabel: '3x Ultra HD' },
  { value: 4, shortLabel: '4x', zhLabel: '4x 4K 超采样', enLabel: '4x 4K Supersampled' },
];

export const SCREENSHOT_FORMAT_OPTIONS: ReadonlyArray<{
  value: ScreenshotFormat;
  shortLabel: string;
  zhLabel: string;
  enLabel: string;
  extension: string;
  mimeType: string;
  filterName: string;
}> = [
  {
    value: 'png',
    shortLabel: 'PNG',
    zhLabel: 'PNG 无损',
    enLabel: 'PNG Lossless',
    extension: 'png',
    mimeType: 'image/png',
    filterName: 'PNG Image',
  },
  {
    value: 'jpeg',
    shortLabel: 'JPEG',
    zhLabel: 'JPEG 压缩',
    enLabel: 'JPEG Image',
    extension: 'jpg',
    mimeType: 'image/jpeg',
    filterName: 'JPEG Image',
  },
  {
    value: 'webp',
    shortLabel: 'WebP',
    zhLabel: 'WebP 轻量',
    enLabel: 'WebP Image',
    extension: 'webp',
    mimeType: 'image/webp',
    filterName: 'WebP Image',
  },
  {
    value: 'svg',
    shortLabel: 'SVG',
    zhLabel: 'SVG 矢量',
    enLabel: 'SVG Vector',
    extension: 'svg',
    mimeType: 'image/svg+xml',
    filterName: 'SVG Vector Graphic',
  },
];

export function normalizeScreenshotScale(value: unknown): ScreenshotScale {
  const num = typeof value === 'string' ? Number.parseInt(value, 10) : Number(value);
  if (num === 1 || num === 2 || num === 3 || num === 4) {
    return num;
  }
  return 2;
}

export function normalizeScreenshotFormat(value: unknown): ScreenshotFormat {
  if (value === 'png' || value === 'jpeg' || value === 'webp' || value === 'svg') {
    return value;
  }
  return 'png';
}

export function normalizeSvgExportMode(value: unknown): SvgExportMode {
  if (value === 'vector' || value === 'hybrid') {
    return value;
  }
  return 'vector';
}

export function readScreenshotScale(): ScreenshotScale {
  try {
    const raw = globalThis.localStorage?.getItem(SCREENSHOT_SCALE_STORAGE_KEY);
    if (raw != null) {
      return normalizeScreenshotScale(raw);
    }
  } catch {
    // Ignore storage read errors in restricted contexts
  }
  return 2;
}

export function writeScreenshotScale(scale: ScreenshotScale): ScreenshotScale {
  const normalized = normalizeScreenshotScale(scale);
  try {
    globalThis.localStorage?.setItem(SCREENSHOT_SCALE_STORAGE_KEY, String(normalized));
  } catch {
    // Ignore storage write errors
  }
  if (typeof window !== 'undefined') {
    window.dispatchEvent(new CustomEvent(SCREENSHOT_SCALE_EVENT, { detail: normalized }));
  }
  return normalized;
}

export function readScreenshotFormat(): ScreenshotFormat {
  try {
    const raw = globalThis.localStorage?.getItem(SCREENSHOT_FORMAT_STORAGE_KEY);
    if (raw != null) {
      return normalizeScreenshotFormat(raw);
    }
  } catch {
    // Ignore storage read errors
  }
  return 'png';
}

export function writeScreenshotFormat(format: ScreenshotFormat): ScreenshotFormat {
  const normalized = normalizeScreenshotFormat(format);
  try {
    globalThis.localStorage?.setItem(SCREENSHOT_FORMAT_STORAGE_KEY, normalized);
  } catch {
    // Ignore storage write errors
  }
  return normalized;
}

export function readSvgExportMode(): SvgExportMode {
  try {
    const raw = globalThis.localStorage?.getItem(SCREENSHOT_SVG_MODE_STORAGE_KEY);
    if (raw != null) {
      return normalizeSvgExportMode(raw);
    }
  } catch {
    // Ignore storage read errors
  }
  return 'vector';
}

export function writeSvgExportMode(mode: SvgExportMode): SvgExportMode {
  const normalized = normalizeSvgExportMode(mode);
  try {
    globalThis.localStorage?.setItem(SCREENSHOT_SVG_MODE_STORAGE_KEY, normalized);
  } catch {
    // Ignore storage write errors
  }
  return normalized;
}

export function readViewportCapturePreferences(): ViewportCapturePreferences {
  return {
    format: readScreenshotFormat(),
    scale: readScreenshotScale(),
    svgMode: readSvgExportMode(),
  };
}

export function writeViewportCapturePreferences(
  prefs: Partial<ViewportCapturePreferences>
): ViewportCapturePreferences {
  const format =
    prefs.format !== undefined ? writeScreenshotFormat(prefs.format) : readScreenshotFormat();
  const scale =
    prefs.scale !== undefined ? writeScreenshotScale(prefs.scale) : readScreenshotScale();
  const svgMode =
    prefs.svgMode !== undefined ? writeSvgExportMode(prefs.svgMode) : readSvgExportMode();
  return { format, scale, svgMode };
}

export function getScreenshotFormatMeta(format: ScreenshotFormat) {
  return (
    SCREENSHOT_FORMAT_OPTIONS.find((item) => item.value === format) ?? SCREENSHOT_FORMAT_OPTIONS[0]
  );
}

export function subscribeScreenshotScale(
  listener: (scale: ScreenshotScale) => void
): () => void {
  if (typeof window === 'undefined') return () => {};
  const onCustom = (event: Event) => {
    const detail = (event as CustomEvent<unknown>).detail;
    listener(normalizeScreenshotScale(detail));
  };
  const onStorage = (event: StorageEvent) => {
    if (event.key === SCREENSHOT_SCALE_STORAGE_KEY) {
      listener(readScreenshotScale());
    }
  };
  window.addEventListener(SCREENSHOT_SCALE_EVENT, onCustom);
  window.addEventListener('storage', onStorage);
  return () => {
    window.removeEventListener(SCREENSHOT_SCALE_EVENT, onCustom);
    window.removeEventListener('storage', onStorage);
  };
}

export function computeSafeCapturePixelRatio(
  cssWidth: number,
  cssHeight: number,
  scale: number,
  maxDimension = 6144
): number {
  const w = Math.max(1, cssWidth);
  const h = Math.max(1, cssHeight);
  const dpr =
    typeof window !== 'undefined' && Number.isFinite(window.devicePixelRatio)
      ? Math.max(1, Math.min(2, window.devicePixelRatio))
      : 1;
  const desired = Math.max(1, scale) * (scale === 1 ? dpr : Math.max(1, dpr * 0.85));
  const limitRatio = maxDimension / Math.max(w, h);
  return Math.max(1, Math.min(desired, limitRatio));
}

export async function exportCanvasToFormatBlob(
  sourceCanvas: HTMLCanvasElement,
  format: Exclude<ScreenshotFormat, 'svg'>,
  backgroundColor = '#ffffff'
): Promise<Blob | null> {
  const meta = getScreenshotFormatMeta(format);
  let targetCanvas = sourceCanvas;
  if (format === 'jpeg') {
    const flattened = document.createElement('canvas');
    flattened.width = Math.max(1, sourceCanvas.width);
    flattened.height = Math.max(1, sourceCanvas.height);
    const ctx = flattened.getContext('2d');
    if (ctx) {
      ctx.fillStyle = backgroundColor || '#ffffff';
      ctx.fillRect(0, 0, flattened.width, flattened.height);
      ctx.drawImage(sourceCanvas, 0, 0);
      targetCanvas = flattened;
    }
  }
  const quality = format === 'jpeg' || format === 'webp' ? 0.94 : undefined;
  return new Promise<Blob | null>((resolve) =>
    targetCanvas.toBlob((blob) => resolve(blob), meta.mimeType, quality)
  );
}
