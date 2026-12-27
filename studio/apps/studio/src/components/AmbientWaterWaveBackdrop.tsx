import { useEffect, useLayoutEffect, useRef } from 'react';
import { useUiPreferences } from '../utils/uiPreferences';

const BUF_W = 112;
const BUF_H = 72;
const OUT_W = 336;
const OUT_H = 216;
const PHASE_OFFSET = 2.6;
const FRAME_INTERVAL_MS = 1000 / 30;

type RgbTuple = readonly [number, number, number];

// Calm, low-luminance fluid color lobes (2B diagonal drift, calm intensity = 1.0)
const COLOR_A: RgbTuple = [58, 128, 232];
const COLOR_B: RgbTuple = [32, 178, 158];
const COLOR_C: RgbTuple = [216, 98, 126];
const COLOR_D: RgbTuple = [218, 152, 72];

const THEME_BASE_RGB: Record<'dark' | 'slate' | 'paper' | 'light', RgbTuple> = {
  dark: [27, 29, 34], // #1b1d22
  slate: [23, 26, 31], // #171a1f
  paper: [250, 248, 243], // #faf8f3
  light: [255, 255, 255], // #ffffff
};

function smoothstep(e0: number, e1: number, x: number): number {
  const k = Math.max(0, Math.min(1, (x - e0) / (e1 - e0)));
  return k * k * (3 - 2 * k);
}

function parseHexRgb(raw: string): RgbTuple | null {
  const shortMatch = /^#([0-9a-fA-F]{3})$/.exec(raw);
  if (shortMatch) {
    const hex = shortMatch[1];
    return [
      Number.parseInt(hex[0] + hex[0], 16),
      Number.parseInt(hex[1] + hex[1], 16),
      Number.parseInt(hex[2] + hex[2], 16),
    ];
  }
  const fullMatch = /^#([0-9a-fA-F]{6})$/.exec(raw);
  if (fullMatch) {
    const hex = fullMatch[1];
    return [
      Number.parseInt(hex.slice(0, 2), 16),
      Number.parseInt(hex.slice(2, 4), 16),
      Number.parseInt(hex.slice(4, 6), 16),
    ];
  }
  return null;
}

function rgbLuminance([r, g, b]: RgbTuple): number {
  return 0.299 * r + 0.587 * g + 0.114 * b;
}

export function resolveThemeBackdrop(): { base: RgbTuple; isLight: boolean } {
  if (typeof document === 'undefined') {
    return { base: THEME_BASE_RGB.dark, isLight: false };
  }
  const root = document.documentElement;
  if (typeof window !== 'undefined' && typeof window.getComputedStyle === 'function') {
    const sheetHex = window.getComputedStyle(root).getPropertyValue('--pc-sheet').trim();
    const sheetRgb = parseHexRgb(sheetHex);
    if (sheetRgb) {
      return { base: sheetRgb, isLight: rgbLuminance(sheetRgb) > 128 };
    }
  }

  const themeVariant = (root.dataset.theme || root.dataset.themeVariant || '').trim();
  if (themeVariant === 'dark') {
    return { base: THEME_BASE_RGB.dark, isLight: false };
  }
  if (themeVariant === 'slate') {
    return { base: THEME_BASE_RGB.slate, isLight: false };
  }
  if (themeVariant === 'paper') {
    return { base: THEME_BASE_RGB.paper, isLight: true };
  }
  if (themeVariant === 'light') {
    return { base: THEME_BASE_RGB.light, isLight: true };
  }

  const isLight = !root.classList.contains('dark');
  return isLight
    ? { base: THEME_BASE_RGB.light, isLight: true }
    : { base: THEME_BASE_RGB.dark, isLight: false };
}

function getSafe2dContext(canvas: HTMLCanvasElement): CanvasRenderingContext2D | null {
  try {
    return canvas.getContext('2d');
  } catch {
    return null;
  }
}

function renderWaveField(
  data: Uint8ClampedArray,
  t: number,
  base: RgbTuple,
  isLight: boolean
): void {
  const baseStrength = isLight ? 0.115 : 0.195;
  const invW = 1 / (BUF_W - 1);
  const invH = 1 / (BUF_H - 1);

  let ptr = 0;
  for (let j = 0; j < BUF_H; j += 1) {
    const v0 = j * invH;
    for (let i = 0; i < BUF_W; i += 1) {
      const u0 = i * invW;

      const wx =
        Math.sin(v0 * 2.8 + u0 * 1.3 - t * 0.48) * 0.21 +
        Math.cos(v0 * 1.6 + t * 0.35) * 0.11;
      const wy =
        Math.cos(u0 * 2.5 - v0 * 1.2 + t * 0.44) * 0.21 +
        Math.sin(u0 * 1.7 - t * 0.34) * 0.11;
      const u = u0 + wx;
      const v = v0 + wy;

      const diag1 = u * 0.75 + (1.0 - v) * 0.70;
      const w1 = 0.5 + 0.5 * Math.sin(diag1 * 4.2 - t * 0.82);
      const w2 = 0.5 + 0.5 * Math.sin((u * 0.55 - v * 0.82) * 3.6 + t * 0.64 + 1.2);
      const w3 = 0.5 + 0.5 * Math.cos((u * 0.4 + v * 0.9) * 3.2 - t * 0.52);

      let swellMask = 0.30 + 0.70 * (0.48 * w1 + 0.32 * w2 + 0.20 * w3);
      // 2B diagonal fade envelope: calm top-left blends into theme canvas, broad dark-chroma swell below
      const cornerCoord = u0 * 0.62 + v0 * 0.68 + Math.sin((v0 - u0) * 2.6 + t * 0.45) * 0.10;
      const diagEnvelope = smoothstep(0.30, 0.86, cornerCoord);
      swellMask *= diagEnvelope * 1.18;

      const wA = w1 * w2;
      const wB = (1.0 - w1) * w2;
      const wC = w1 * (1.0 - w2);
      const wD = (1.0 - w1) * (1.0 - w2);

      const cr = COLOR_A[0] * wA + COLOR_B[0] * wB + COLOR_C[0] * wC + COLOR_D[0] * wD;
      const cg = COLOR_A[1] * wA + COLOR_B[1] * wB + COLOR_C[1] * wC + COLOR_D[1] * wD;
      const cb = COLOR_A[2] * wA + COLOR_B[2] * wB + COLOR_C[2] * wC + COLOR_D[2] * wD;

      const mixAmt = Math.min(0.45, baseStrength * swellMask);
      const dither = (((i * 73 + j * 151) & 15) / 15.0 - 0.5) * 0.85;

      const outR = base[0] * (1.0 - mixAmt) + cr * mixAmt + dither;
      const outG = base[1] * (1.0 - mixAmt) + cg * mixAmt + dither;
      const outB = base[2] * (1.0 - mixAmt) + cb * mixAmt + dither;

      data[ptr] = outR;
      data[ptr + 1] = outG;
      data[ptr + 2] = outB;
      data[ptr + 3] = 255;
      ptr += 4;
    }
  }
}

export function AmbientWaterWaveBackdrop() {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const uiPrefs = useUiPreferences();
  const reduceMotionPrefRef = useRef(uiPrefs.reduceMotion);

  useEffect(() => {
    reduceMotionPrefRef.current = uiPrefs.reduceMotion;
  }, [uiPrefs.reduceMotion]);

  useLayoutEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas || typeof document === 'undefined') return;

    const ctx = getSafe2dContext(canvas);
    if (!ctx) return;

    const offscreen = document.createElement('canvas');
    offscreen.width = BUF_W;
    offscreen.height = BUF_H;
    const offCtx = getSafe2dContext(offscreen);
    if (!offCtx || typeof offCtx.createImageData !== 'function') return;

    const imageData = offCtx.createImageData(BUF_W, BUF_H);
    ctx.imageSmoothingEnabled = true;
    ctx.imageSmoothingQuality = 'high';

    const mediaQuery =
      typeof window !== 'undefined' && typeof window.matchMedia === 'function'
        ? window.matchMedia('(prefers-reduced-motion: reduce)')
        : null;

    const shouldReduceMotion = (): boolean => {
      if (reduceMotionPrefRef.current) return true;
      if (document.documentElement.dataset.reduceMotion === 'true') return true;
      return Boolean(mediaQuery?.matches);
    };

    let theme = resolveThemeBackdrop();
    let rafId: number | null = null;
    let disposed = false;
    let simTime = PHASE_OFFSET;
    let lastTickTs: number | null = null;
    let lastDrawTs = 0;

    const drawFrame = (t: number) => {
      renderWaveField(imageData.data, t, theme.base, theme.isLight);
      offCtx.putImageData(imageData, 0, 0);
      ctx.imageSmoothingEnabled = true;
      ctx.imageSmoothingQuality = 'high';
      ctx.drawImage(offscreen, 0, 0, OUT_W, OUT_H);
    };

    const stopLoop = () => {
      if (rafId !== null) {
        cancelAnimationFrame(rafId);
        rafId = null;
      }
      lastTickTs = null;
    };

    const tick = (now: number) => {
      if (disposed) return;
      rafId = null;

      if (document.hidden || shouldReduceMotion()) {
        lastTickTs = null;
        return;
      }

      if (lastTickTs !== null) {
        const dt = Math.min(0.1, Math.max(0, (now - lastTickTs) / 1000));
        simTime += dt;
      }
      lastTickTs = now;

      if (lastDrawTs === 0 || now - lastDrawTs >= FRAME_INTERVAL_MS) {
        lastDrawTs = now;
        drawFrame(simTime);
      }

      rafId = requestAnimationFrame(tick);
    };

    const syncPlayback = (forceStaticRepaint = false) => {
      if (disposed) return;
      theme = resolveThemeBackdrop();

      if (shouldReduceMotion()) {
        stopLoop();
        drawFrame(PHASE_OFFSET);
        return;
      }

      if (document.hidden) {
        stopLoop();
        return;
      }

      if (forceStaticRepaint) {
        lastDrawTs = typeof performance !== 'undefined' ? performance.now() : 0;
        drawFrame(simTime);
      }

      if (rafId === null) {
        lastTickTs = null;
        rafId = requestAnimationFrame(tick);
      }
    };

    // Paint initial frame synchronously so there is zero blank flash on mount
    drawFrame(PHASE_OFFSET);
    if (!shouldReduceMotion() && !document.hidden) {
      rafId = requestAnimationFrame(tick);
    }

    const observer =
      typeof MutationObserver !== 'undefined'
        ? new MutationObserver(() => {
            syncPlayback(true);
          })
        : null;
    observer?.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ['class', 'style', 'data-theme', 'data-theme-variant', 'data-reduce-motion'],
    });

    const handleVisibilityChange = () => {
      syncPlayback(false);
    };
    document.addEventListener('visibilitychange', handleVisibilityChange);

    const handleReducedMotionChange = () => {
      syncPlayback(true);
    };
    if (mediaQuery) {
      if (typeof mediaQuery.addEventListener === 'function') {
        mediaQuery.addEventListener('change', handleReducedMotionChange);
      } else if (typeof mediaQuery.addListener === 'function') {
        mediaQuery.addListener(handleReducedMotionChange);
      }
    }

    return () => {
      disposed = true;
      stopLoop();
      observer?.disconnect();
      document.removeEventListener('visibilitychange', handleVisibilityChange);
      if (mediaQuery) {
        if (typeof mediaQuery.removeEventListener === 'function') {
          mediaQuery.removeEventListener('change', handleReducedMotionChange);
        } else if (typeof mediaQuery.removeListener === 'function') {
          mediaQuery.removeListener(handleReducedMotionChange);
        }
      }
    };
  }, [uiPrefs.reduceMotion]);

  return (
    <div
      aria-hidden="true"
      data-testid="hub-bg-ambient"
      className="pc-home-bg-ambient pointer-events-none absolute inset-0 z-0 overflow-hidden"
    >
      <canvas
        ref={canvasRef}
        width={OUT_W}
        height={OUT_H}
        style={{
          position: 'absolute',
          inset: '-24px',
          width: 'calc(100% + 48px)',
          height: 'calc(100% + 48px)',
          filter: 'blur(18px) saturate(112%)',
          display: 'block',
        }}
      />
    </div>
  );
}

export default AmbientWaterWaveBackdrop;
