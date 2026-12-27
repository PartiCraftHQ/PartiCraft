import * as THREE from 'three';
import { describe, expect, it, vi } from 'vitest';
import {
  AdaptiveRenderController,
  createResilientWebGLRenderer,
  probeWebGLCapabilities,
  registerCanvasRender,
  renderCanvasNow,
} from './renderCapabilities';
import { ParticleCloudLayer } from './ParticleCloudLayer';
import type { PointCloud } from './pointCloud';

function makeMockRenderer(opts: {
  isWebGL2: boolean;
  extensions: string[];
  rendererString: string;
}) {
  const extSet = new Set(opts.extensions);
  return {
    capabilities: { isWebGL2: opts.isWebGL2, maxTextureSize: 8192 },
    extensions: { has: (name: string) => extSet.has(name) },
    getContext: () => ({
      RENDERER: 0x1f01,
      getExtension: (name: string) =>
        name === 'WEBGL_debug_renderer_info' ? { UNMASKED_RENDERER_WEBGL: 0x9246 } : null,
      getParameter: () => opts.rendererString,
    }),
  } as unknown as THREE.WebGLRenderer;
}

describe('GPU-agnostic WebGL capability probing', () => {
  it('treats AMD, NVIDIA, and Intel GPUs identically with zero vendor discrimination', () => {
    for (const vendorRenderer of [
      'ANGLE (AMD, AMD Radeon RX 7800 XT Direct3D11 vs_5_0 ps_5_0)',
      'ANGLE (NVIDIA, NVIDIA GeForce RTX 4070 Direct3D11 vs_5_0 ps_5_0)',
      'ANGLE (Intel, Intel(R) UHD Graphics 770 Direct3D11 vs_5_0 ps_5_0)',
    ]) {
      const caps = probeWebGLCapabilities(
        makeMockRenderer({
          isWebGL2: true,
          extensions: ['EXT_color_buffer_float', 'EXT_color_buffer_half_float'],
          rendererString: vendorRenderer,
        })
      );
      expect(caps.isSoftwareRenderer).toBe(false);
      expect(caps.supportsWater).toBe(true);
      expect(caps.supportsFragDepth).toBe(true);
      expect(caps.fluidDepthType).toBe(THREE.FloatType);
    }
  });

  it('supports HalfFloat fluid fallback on WebGL2 when only half-float color buffer is available', () => {
    const caps = probeWebGLCapabilities(
      makeMockRenderer({
        isWebGL2: true,
        extensions: ['EXT_color_buffer_half_float'],
        rendererString: 'ANGLE (AMD, Radeon Vega 8)',
      })
    );
    expect(caps.supportsWater).toBe(true);
    expect(caps.fluidDepthType).toBe(THREE.HalfFloatType);
  });

  it('detects CPU software rasterizers (no GPU / SwiftShader) and handles WebGL1 without EXT_frag_depth', () => {
    const caps = probeWebGLCapabilities(
      makeMockRenderer({
        isWebGL2: false,
        extensions: ['OES_texture_half_float'],
        rendererString: 'ANGLE (Google, Vulkan 1.3.0 (SwiftShader Device (Subzero)), SwiftShader driver)',
      })
    );
    expect(caps.isSoftwareRenderer).toBe(true);
    expect(caps.supportsFragDepth).toBe(false);
    expect(caps.supportsWater).toBe(true);
    expect(caps.fluidDepthType).toBe(THREE.HalfFloatType);
  });
});

describe('AdaptiveRenderController without reducing particles', () => {
  it('scales pixel ratio and fluid blur smoothly during interaction and restores crisp DPR when idle', () => {
    const gpuCtrl = new AdaptiveRenderController(false, () => 2);
    expect(gpuCtrl.getEffectivePixelRatio(false)).toBe(2);
    expect(gpuCtrl.getEffectivePixelRatio(true)).toBe(2);
    expect(gpuCtrl.getFluidQuality(false)).toEqual({ scale: 1.0, blurPasses: 4 });
    expect(gpuCtrl.shouldSuspendShadowUpdates(true)).toBe(false);

    // Simulate sustained slow frame times -> automatically adapts DPR and fluid blur
    for (let i = 0; i < 8; i++) gpuCtrl.recordFrameDuration(36);
    expect(gpuCtrl.getEffectivePixelRatio(true)).toBeLessThan(1.5);
    expect(gpuCtrl.getEffectivePixelRatio(false)).toBe(2);
    expect(gpuCtrl.getFluidQuality(true)).toEqual({ scale: 0.5, blurPasses: 2 });
    expect(gpuCtrl.shouldSuspendShadowUpdates(true)).toBe(true);

    // No-GPU software renderer starts already tuned for smooth interactive panning
    const swCtrl = new AdaptiveRenderController(true, () => 2);
    expect(swCtrl.getEffectivePixelRatio(true)).toBeLessThanOrEqual(1.0);
    expect(swCtrl.getEffectivePixelRatio(false)).toBe(1.5);
    expect(swCtrl.shouldSuspendShadowUpdates(true)).toBe(true);
  });

  it('registers and invokes synchronous canvas render hooks for preserveDrawingBuffer: false capture', () => {
    const canvas = document.createElement('canvas');
    const renderFn = vi.fn();
    const unregister = registerCanvasRender(canvas, renderFn);
    renderCanvasNow(canvas);
    expect(renderFn).toHaveBeenCalledTimes(1);
    unregister();
    renderCanvasNow(canvas);
    expect(renderFn).toHaveBeenCalledTimes(1);
  });

  it('supports switching RenderQualityPreset dynamically (performance, balanced, quality, auto)', () => {
    const ctrl = new AdaptiveRenderController(false, () => 2, 'performance');
    expect(ctrl.getPreset()).toBe('performance');
    expect(ctrl.getEffectivePixelRatio(true)).toBe(1.0);
    expect(ctrl.shouldSuspendShadowUpdates(true)).toBe(true);
    expect(ctrl.getFluidQuality(true)).toEqual({ scale: 0.5, blurPasses: 2 });

    ctrl.setPreset('quality');
    expect(ctrl.getPreset()).toBe('quality');
    expect(ctrl.getEffectivePixelRatio(true)).toBe(2.0);
    expect(ctrl.shouldSuspendShadowUpdates(true)).toBe(false);
    expect(ctrl.getFluidQuality(true)).toEqual({ scale: 1.0, blurPasses: 4 });

    ctrl.setPreset('balanced');
    expect(ctrl.getFluidQuality(false)).toEqual({ scale: 0.85, blurPasses: 3 });

    ctrl.setPreset('auto');
    expect(ctrl.getPreset()).toBe('auto');
  });
});

describe('ParticleCloudLayer zero-decimation & field upload caching', () => {
  it('retains 100% drawRange particles and skips redundant GPU buffer uploads on unchanged field+cloud', () => {
    const cloud: PointCloud = {
      positions: new Float32Array([0, 0, 0, 1, 0, 0, 0, 1, 0]),
      ids: new Uint32Array([1, 2, 3]),
      fields: { pressure: new Float32Array([10, 20, 30]) },
      ranges: { pressure: [10, 30] },
      bounds: [
        [0, 0, 0],
        [1, 1, 0],
      ],
      count: 3,
      totalCount: 3,
      sampled: false,
      fieldRangeScope: 'full',
    };
    const layer = new ParticleCloudLayer(cloud, 0.1, false);
    expect(layer.mesh.geometry.drawRange.count).toBe(3);

    const valAttr = layer.mesh.geometry.getAttribute('value') as THREE.BufferAttribute & {
      version: number;
    };
    const initialVersion = valAttr.version;

    layer.setField('pressure', [10, 30]);
    const afterFirstVersion = valAttr.version;
    expect(afterFirstVersion).toBe(initialVersion + 1);

    // Calling setField again with same field key on same cloud only updates range uniform, no buffer upload
    layer.setField('pressure', [5, 35]);
    expect(valAttr.version).toBe(afterFirstVersion);

    // Updating cloud positions/fields invalidates the field upload cache
    expect(layer.updateCloud({ ...cloud })).toBe(true);
    layer.setField('pressure', [10, 30]);
    expect(valAttr.version).toBe(afterFirstVersion + 1);

    // Opacity toggling avoids redundant material.needsUpdate when translucency does not flip
    const mat = layer.mesh.material as THREE.ShaderMaterial & { version: number };
    layer.setOpacity(0.8);
    const matVerTranslucent = mat.version;
    layer.setOpacity(0.6);
    expect(mat.version).toBe(matVerTranslucent);

    layer.mesh.geometry.dispose();
    mat.dispose();
  });

  it('enables hardware stencil buffer on both primary and fallback WebGLRenderer creation', () => {
    const captured: Array<WebGLContextAttributes | undefined> = [];
    const canvas = {
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      style: {},
      getContext: vi.fn((_contextId: string, attrs?: WebGLContextAttributes) => {
        captured.push(attrs);
        throw new Error('simulated context creation failure');
      }),
    } as unknown as HTMLCanvasElement;

    expect(() => createResilientWebGLRenderer(canvas, { preferAntialias: true })).toThrow();
    expect(captured.length).toBeGreaterThanOrEqual(2);
    expect(captured[0]?.antialias).toBe(true);
    expect(captured[0]?.stencil).toBe(true);
    const fallbackAttrs = captured[captured.length - 1];
    expect(fallbackAttrs?.antialias).toBe(false);
    expect(fallbackAttrs?.stencil).toBe(true);
  });
});
