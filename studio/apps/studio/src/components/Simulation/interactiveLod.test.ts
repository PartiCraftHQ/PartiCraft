import { describe, expect, it } from 'vitest';
import {
  INTERACTIVE_PARTICLE_THRESHOLD,
  allocatePhaseBudgets,
  buildStratifiedPointIndex,
  computeInteractiveParticleBudget,
  interactiveRadiusScale,
} from './interactiveLod';
import { ParticleCloudLayer } from './ParticleCloudLayer';
import { AdaptiveRenderController } from './renderCapabilities';
import { DEFAULT_VIEW_SETTINGS } from './viewSettings';
import type { PointCloud } from './pointCloud';

function makeGridCloud(count: number): PointCloud {
  const positions = new Float32Array(count * 3);
  const ids = new Uint32Array(count);
  for (let i = 0; i < count; i++) {
    ids[i] = i;
    positions[i * 3] = i * 0.01;
    positions[i * 3 + 1] = (i % 100) * 0.01;
    positions[i * 3 + 2] = Math.floor(i / 100) * 0.01;
  }
  return {
    positions,
    ids,
    fields: {},
    ranges: {},
    count,
    totalCount: count,
    bounds: [
      [0, 0, 0],
      [count * 0.01, 1, Math.floor(count / 100) * 0.01],
    ],
  };
}

describe('interactiveLod', () => {
  it('builds a bijective stratified permutation with uniform spatial prefix coverage', () => {
    for (const n of [0, 1, 7, 64, 257, 10_000]) {
      const idx = buildStratifiedPointIndex(n);
      expect(idx.length).toBe(n);
      const seen = new Uint8Array(n);
      for (let i = 0; i < n; i++) {
        const v = idx[i];
        expect(v).toBeGreaterThanOrEqual(0);
        expect(v).toBeLessThan(n);
        expect(seen[v]).toBe(0);
        seen[v] = 1;
      }
    }

    // Taking the first 10% of a 10,000-point spatially ordered cloud must cover every decile evenly
    const total = 10_000;
    const prefix = 1_000;
    const idx = buildStratifiedPointIndex(total);
    const deciles = new Array(10).fill(0);
    for (let i = 0; i < prefix; i++) {
      deciles[Math.floor((idx[i] * 10) / total)] += 1;
    }
    for (const bucketCount of deciles) {
      expect(bucketCount).toBeGreaterThanOrEqual(85);
      expect(bucketCount).toBeLessThanOrEqual(115);
    }
  });

  it('computes interactive particle budgets respecting threshold, presets, and frame time', () => {
    expect(computeInteractiveParticleBudget(4_000, 'auto', false, 10)).toBe(4_000);
    expect(computeInteractiveParticleBudget(INTERACTIVE_PARTICLE_THRESHOLD, 'auto', false, 10)).toBe(
      INTERACTIVE_PARTICLE_THRESHOLD
    );
    expect(computeInteractiveParticleBudget(50_000, 'auto', false, 10)).toBe(12_000);
    expect(computeInteractiveParticleBudget(50_000, 'auto', false, 22)).toBe(9_000);
    expect(computeInteractiveParticleBudget(50_000, 'auto', false, 35)).toBe(6_000);
    expect(computeInteractiveParticleBudget(50_000, 'performance', false, 10)).toBe(6_000);
    expect(computeInteractiveParticleBudget(50_000, 'auto', true, 12)).toBe(6_000);
    expect(computeInteractiveParticleBudget(50_000, 'auto', true, 35)).toBe(4_000);
    expect(computeInteractiveParticleBudget(20_000, 'quality', false, 10)).toBe(20_000);
    expect(computeInteractiveParticleBudget(50_000, 'quality', false, 10)).toBe(24_000);
  });

  it('allocates phase budgets proportionally while preserving minor phase visibility', () => {
    const budgets = allocatePhaseBudgets([50_000, 1_200, 30_000], 12_000);
    expect(budgets.reduce((a, b) => a + b, 0)).toBe(12_000);
    expect(budgets[1]).toBe(1_200);
    expect(budgets[0]).toBeGreaterThan(budgets[2]);
    expect(budgets[0]).toBeLessThanOrEqual(50_000);
    expect(budgets[2]).toBeLessThanOrEqual(30_000);

    // Fits entirely under budget -> unchanged
    expect(allocatePhaseBudgets([2_000, 3_000], 10_000)).toEqual([2_000, 3_000]);
  });

  it('compensates particle radius subtly when decimated and resets at full detail', () => {
    expect(interactiveRadiusScale(10_000, 10_000)).toBe(1);
    const scale4x = interactiveRadiusScale(40_000, 10_000);
    expect(scale4x).toBeGreaterThan(1.3);
    expect(scale4x).toBeLessThanOrEqual(1.45);
    expect(interactiveRadiusScale(1_000_000, 1_000)).toBe(1.45);
  });

  it('decimates and cleanly restores ParticleCloudLayer without mutating positions', () => {
    const cloud = makeGridCloud(12_000);
    const layer = new ParticleCloudLayer(cloud, 0.05);
    layer.setDisplaySettings({
      ...DEFAULT_VIEW_SETTINGS,
      particleScale: 1,
      particleOutline: true,
      shadows: true,
      lighting: true,
    });

    expect(layer.mesh.geometry.getAttribute('position').array).toBe(cloud.positions);
    expect(layer.mesh.geometry.getIndex()).toBeNull();
    expect(layer.mesh.geometry.drawRange.count).toBe(12_000);
    expect(layer.displayRadius).toBeCloseTo(0.05, 6);
    expect(layer.mesh.castShadow).toBe(true);

    // Enter interactive simplification
    layer.setInteractiveDetail(3_000, true);
    expect(layer.mesh.geometry.getIndex()?.count).toBe(12_000);
    expect(layer.mesh.geometry.drawRange.count).toBe(3_000);
    expect(layer.displayRadius).toBeGreaterThan(0.05);
    expect(layer.displayRadius).toBeLessThanOrEqual(0.05 * 1.45 + 1e-6);
    expect(layer.mesh.castShadow).toBe(false);

    // Display setting update during interaction preserves simplification until cleared
    layer.setDisplaySettings({
      ...DEFAULT_VIEW_SETTINGS,
      particleScale: 1.5,
      particleOutline: true,
      shadows: true,
      lighting: true,
    });
    expect(layer.mesh.geometry.drawRange.count).toBe(3_000);
    expect(layer.mesh.castShadow).toBe(false);

    // Restore full fidelity -> detaches sampling index and restores 100% drawRange
    layer.setInteractiveDetail(null, false);
    expect(layer.mesh.geometry.getIndex()).toBeNull();
    expect(layer.mesh.geometry.drawRange.count).toBe(12_000);
    expect(layer.displayRadius).toBeCloseTo(0.075, 6);
    expect(layer.mesh.castShadow).toBe(true);
    expect(layer.mesh.geometry.getAttribute('position').array).toBe(cloud.positions);
  });

  it('activates AdaptiveRenderController heavy-scene fast-path without breaking 1-arg behavior', () => {
    const ctrl = new AdaptiveRenderController(false, () => 2, 'auto');
    expect(ctrl.getEffectivePixelRatio(true)).toBe(2);
    expect(ctrl.shouldSuspendShadowUpdates(true)).toBe(false);

    expect(ctrl.getEffectivePixelRatio(true, true)).toBeLessThanOrEqual(1.0);
    expect(ctrl.shouldSuspendShadowUpdates(true, true)).toBe(true);
    expect(ctrl.getFluidQuality(true, true)).toEqual({ scale: 0.5, blurPasses: 1 });
    expect(ctrl.getEffectivePixelRatio(false, false)).toBe(2);
  });

  it('bounds buildStratifiedPointIndex(20_000_000) to 24,000 samples (<= 96 KB) with uniform domain coverage while keeping small clouds exact', () => {
    const total = 20_000_000;
    const bounded = buildStratifiedPointIndex(total);
    expect(bounded.length).toBe(24_000);
    expect(bounded.byteLength).toBe(96_000);
    expect(bounded.byteLength).toBeLessThanOrEqual(96 * 1024);

    // Every index is valid, unique, and uniformly distributed across all 10 deciles of [0, 20M)
    const unique = new Set<number>();
    const deciles = new Array(10).fill(0);
    for (let i = 0; i < bounded.length; i++) {
      const idx = bounded[i];
      expect(idx).toBeGreaterThanOrEqual(0);
      expect(idx).toBeLessThan(total);
      unique.add(idx);
      deciles[Math.floor((idx * 10) / total)] += 1;
    }
    expect(unique.size).toBe(24_000);
    for (const count of deciles) {
      expect(count).toBeGreaterThanOrEqual(2_200);
      expect(count).toBeLessThanOrEqual(2_600);
    }

    // ParticleCloudLayer with > 24,000 particles uses bounded index buffer and does not rebuild per frame
    const largeCloud = makeGridCloud(30_000);
    const layer = new ParticleCloudLayer(largeCloud, 0.04);
    layer.setInteractiveDetail(12_000, true);
    const firstIndexAttr = layer.mesh.geometry.getIndex();
    expect(firstIndexAttr?.count).toBe(24_000);
    expect(layer.mesh.geometry.drawRange.count).toBe(12_000);

    layer.setInteractiveDetail(24_000, true);
    expect(layer.mesh.geometry.getIndex()).toBe(firstIndexAttr);
    expect(layer.mesh.geometry.drawRange.count).toBe(24_000);
  });
});
