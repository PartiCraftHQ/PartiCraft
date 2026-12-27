import * as THREE from 'three';
import type { GpuRenderState, ViewSettingsPatch } from '../../compute/types';
import { readScreenshotScale } from '../../utils/screenshotSettings';
import {
  isValidRenderQualityPreset,
  type RenderQualityPreset,
} from '../../utils/settings';

export type { RenderQualityPreset };

export interface WebGLCapabilityProfile {
  isWebGL2: boolean;
  supportsFloatColorBuffer: boolean;
  supportsHalfFloatColorBuffer: boolean;
  supportsFragDepth: boolean;
  supportsWater: boolean;
  fluidDepthType: THREE.TextureDataType;
  isSoftwareRenderer: boolean;
  maxTextureSize: number;
}

export interface FluidQualityProfile {
  scale: number;
  blurPasses: number;
}

const SOFTWARE_RENDERER_RE =
  /swiftshader|llvmpipe|softpipe|microsoft basic render|software rasterizer|mesa offscreen/i;

export function readInitialGpuRenderPreferences(): {
  renderQualityPreset: RenderQualityPreset;
  preferHighPerformanceGpu: boolean;
} {
  try {
    const raw =
      typeof window !== 'undefined'
        ? (window.appConfig?.get?.('GPU_RENDER_SETTINGS') as Partial<GpuRenderState> | undefined)
        : undefined;
    return {
      renderQualityPreset: isValidRenderQualityPreset(raw?.renderQualityPreset)
        ? raw.renderQualityPreset
        : 'auto',
      preferHighPerformanceGpu:
        typeof raw?.preferHighPerformanceGpu === 'boolean' ? raw.preferHighPerformanceGpu : true,
    };
  } catch {
    return { renderQualityPreset: 'auto', preferHighPerformanceGpu: true };
  }
}

export function subscribeGpuRenderSettings(
  onChange: (state: GpuRenderState) => void
): () => void {
  if (typeof window === 'undefined') return () => {};
  const api = window.electron?.compute?.onGpuRenderSettingsChanged;
  if (typeof api === 'function') {
    return api(onChange);
  }
  const on = window.electron?.on;
  const off = window.electron?.off;
  if (!on || !off) return () => {};
  const listener = (_event: unknown, payload: unknown) => {
    if (payload && typeof payload === 'object') {
      onChange(payload as GpuRenderState);
    }
  };
  on('gpu-render-settings-changed', listener);
  return () => {
    off('gpu-render-settings-changed', listener);
  };
}

export function subscribeViewSettingsUpdate(
  onPatch: (patch: ViewSettingsPatch) => void
): () => void {
  if (typeof window === 'undefined') return () => {};
  const on = window.electron?.on;
  const off = window.electron?.off;
  if (!on || !off) return () => {};
  const listener = (_event: unknown, payload: unknown) => {
    if (payload && typeof payload === 'object') {
      onPatch(payload as ViewSettingsPatch);
    }
  };
  on('particraft:view-settings-update', listener);
  return () => {
    off('particraft:view-settings-update', listener);
  };
}

/**
 * Probe functional WebGL capabilities without discriminating by GPU brand
 * (AMD / Intel / NVIDIA are treated identically; only true CPU software
 * rasterizers are flagged so no-GPU systems start in a responsive profile).
 */
export function probeWebGLCapabilities(renderer: THREE.WebGLRenderer): WebGLCapabilityProfile {
  const isWebGL2 = Boolean(renderer.capabilities?.isWebGL2);
  const ext = renderer.extensions;
  const has = (name: string) => {
    try {
      return Boolean(ext?.has?.(name));
    } catch {
      return false;
    }
  };

  const supportsFloatColorBuffer = isWebGL2
    ? has('EXT_color_buffer_float')
    : has('OES_texture_float');
  const supportsHalfFloatColorBuffer = isWebGL2
    ? has('EXT_color_buffer_half_float') || has('EXT_color_buffer_float')
    : has('OES_texture_half_float');
  const supportsFragDepth = isWebGL2 || has('EXT_frag_depth');
  const supportsWater = supportsFloatColorBuffer || supportsHalfFloatColorBuffer;
  const fluidDepthType = supportsFloatColorBuffer ? THREE.FloatType : THREE.HalfFloatType;

  let isSoftwareRenderer = false;
  try {
    const gl = renderer.getContext?.();
    if (gl) {
      const debugInfo = gl.getExtension('WEBGL_debug_renderer_info');
      const rawRenderer = debugInfo
        ? String(gl.getParameter(debugInfo.UNMASKED_RENDERER_WEBGL) ?? '')
        : String(gl.getParameter(gl.RENDERER) ?? '');
      isSoftwareRenderer = SOFTWARE_RENDERER_RE.test(rawRenderer);
    }
  } catch {
    isSoftwareRenderer = false;
  }

  return {
    isWebGL2,
    supportsFloatColorBuffer,
    supportsHalfFloatColorBuffer,
    supportsFragDepth,
    supportsWater,
    fluidDepthType,
    isSoftwareRenderer,
    maxTextureSize: renderer.capabilities?.maxTextureSize ?? 4096,
  };
}

/**
 * Create a WebGLRenderer with cross-driver resilience across discrete GPUs,
 * integrated graphics, and software fallback contexts.
 */
export function createResilientWebGLRenderer(
  canvas: HTMLCanvasElement,
  options: {
    preserveDrawingBuffer?: boolean;
    preferAntialias?: boolean;
    powerPreference?: 'high-performance' | 'low-power' | 'default';
  } = {}
): THREE.WebGLRenderer {
  const preserveDrawingBuffer = options.preserveDrawingBuffer === true;
  const preferAntialias = options.preferAntialias !== false;
  const powerPreference =
    options.powerPreference ??
    (readInitialGpuRenderPreferences().preferHighPerformanceGpu ? 'high-performance' : 'default');
  try {
    return new THREE.WebGLRenderer({
      canvas,
      antialias: preferAntialias,
      alpha: false,
      stencil: true,
      powerPreference,
      preserveDrawingBuffer,
    });
  } catch {
    return new THREE.WebGLRenderer({
      canvas,
      antialias: false,
      alpha: false,
      stencil: true,
      powerPreference: 'default',
      preserveDrawingBuffer,
    });
  }
}

/**
 * Adaptive frame-time controller that preserves 100% of displayed particles
 * and adjusts only pixel fill ratio / post-pass resolution during interaction
 * or on low-throughput (no-GPU / integrated) devices.
 */
export class AdaptiveRenderController {
  private emaMs: number;
  private sampleCount = 0;
  private preset: RenderQualityPreset;

  constructor(
    private readonly isSoftwareRenderer: boolean,
    private getDevicePixelRatio: () => number = () =>
      typeof window !== 'undefined' ? window.devicePixelRatio || 1 : 1,
    initialPreset: RenderQualityPreset = readInitialGpuRenderPreferences().renderQualityPreset
  ) {
    this.emaMs = isSoftwareRenderer ? 30 : 10;
    this.preset = isValidRenderQualityPreset(initialPreset) ? initialPreset : 'auto';
  }

  get frameTimeEmaMs(): number {
    return this.emaMs;
  }

  get isSoftware(): boolean {
    return this.isSoftwareRenderer;
  }

  getPreset(): RenderQualityPreset {
    return this.preset;
  }

  setPreset(next: RenderQualityPreset): void {
    if (isValidRenderQualityPreset(next)) {
      this.preset = next;
    }
  }

  recordFrameDuration(durationMs: number): void {
    if (!Number.isFinite(durationMs) || durationMs <= 0) return;
    const bounded = Math.min(250, Math.max(1, durationMs));
    if (this.sampleCount === 0) {
      this.emaMs = bounded;
    } else {
      const alpha = bounded > this.emaMs ? 0.3 : 0.18;
      this.emaMs = this.emaMs * (1 - alpha) + bounded * alpha;
    }
    this.sampleCount += 1;
  }

  getEffectivePixelRatio(interacting: boolean, heavyScene = false): number {
    const rawDpr = Math.max(1, this.getDevicePixelRatio());
    if (this.preset === 'quality') {
      return Math.min(rawDpr, this.isSoftwareRenderer ? 1.85 : 2.5);
    }
    if (interacting && heavyScene) {
      return Math.max(0.75, Math.min(rawDpr * 0.65, 1.0));
    }
    if (this.preset === 'performance') {
      return interacting ? Math.max(0.75, Math.min(rawDpr * 0.65, 1.0)) : Math.min(rawDpr, 1.35);
    }
    if (this.preset === 'balanced') {
      return interacting
        ? Math.max(0.85, Math.min(rawDpr * 0.8, this.isSoftwareRenderer ? 1.15 : 1.5))
        : Math.min(rawDpr, this.isSoftwareRenderer ? 1.5 : 1.75);
    }

    const maxIdle = this.isSoftwareRenderer ? 1.5 : 2;
    if (!interacting) {
      return Math.min(rawDpr, maxIdle);
    }
    if (this.isSoftwareRenderer || this.emaMs > 28) {
      return Math.max(0.75, Math.min(rawDpr * 0.62, 1.0));
    }
    if (this.emaMs > 18) {
      return Math.max(1.0, Math.min(rawDpr * 0.78, 1.35));
    }
    return Math.min(rawDpr, 2);
  }

  getFluidQuality(interacting: boolean, heavyScene = false): FluidQualityProfile {
    if (this.preset === 'quality') {
      return { scale: 1.0, blurPasses: 4 };
    }
    if (interacting && heavyScene) {
      return { scale: 0.5, blurPasses: 1 };
    }
    if (this.preset === 'performance') {
      return { scale: interacting ? 0.5 : 0.65, blurPasses: 2 };
    }
    if (this.preset === 'balanced') {
      return { scale: interacting ? 0.72 : 0.85, blurPasses: 3 };
    }
    if (this.isSoftwareRenderer || this.emaMs > 28) {
      return { scale: interacting ? 0.5 : 0.65, blurPasses: 2 };
    }
    if (interacting || this.emaMs > 18) {
      return { scale: 0.72, blurPasses: 3 };
    }
    return { scale: 1.0, blurPasses: 4 };
  }

  shouldSuspendShadowUpdates(interacting: boolean, heavyScene = false): boolean {
    if (this.preset === 'quality') return false;
    if (interacting && heavyScene) return true;
    if (this.preset === 'performance') return interacting;
    if (this.preset === 'balanced') {
      return interacting && (this.isSoftwareRenderer || this.emaMs > 24);
    }
    return interacting && (this.isSoftwareRenderer || this.emaMs > 26);
  }
}

export type CanvasRenderCallback = (scaleOverride?: number) => (() => void) | void;

const canvasRenderRegistry = new WeakMap<HTMLCanvasElement, CanvasRenderCallback>();

type CaptureCapableCanvas = HTMLCanvasElement & {
  __particraftRenderNow?: CanvasRenderCallback;
  __particraftCapturePng?: () => string | null;
};

/** Register a synchronous render callback for screenshot/video capture with preserveDrawingBuffer: false. */
export function registerCanvasRender(
  canvas: HTMLCanvasElement,
  renderNow: CanvasRenderCallback
): () => void {
  canvasRenderRegistry.set(canvas, renderNow);
  const target = canvas as CaptureCapableCanvas;
  const capturePng = () => {
    const restore = renderNow(readScreenshotScale());
    try {
      if (!canvas.width || !canvas.height) return null;
      return canvas.toDataURL('image/png');
    } catch {
      return null;
    } finally {
      restore?.();
    }
  };
  target.__particraftRenderNow = renderNow;
  target.__particraftCapturePng = capturePng;
  return () => {
    if (canvasRenderRegistry.get(canvas) === renderNow) {
      canvasRenderRegistry.delete(canvas);
    }
    if (target.__particraftRenderNow === renderNow) {
      delete target.__particraftRenderNow;
    }
    if (target.__particraftCapturePng === capturePng) {
      delete target.__particraftCapturePng;
    }
  };
}

/** Flush a fresh frame onto the WebGL back buffer immediately before readback/compositing. */
export function renderCanvasNow(
  canvas: HTMLCanvasElement | null | undefined,
  scaleOverride?: number
): (() => void) | void {
  if (!canvas) return undefined;
  return canvasRenderRegistry.get(canvas)?.(scaleOverride);
}

