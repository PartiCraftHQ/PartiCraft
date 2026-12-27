import type { RenderQualityPreset } from './renderCapabilities';

/**
 * Visible particle count above which interactive orbit/pan/zoom automatically
 * activates spatial decimation, shadow suspension, and interactive DPR scaling.
 */
export const INTERACTIVE_PARTICLE_THRESHOLD = 6_000;

const STRATA_BITS = 6;
const STRATA_COUNT = 1 << STRATA_BITS; // 64 strata

/** Bit-reversed order in [0, 63]: 0, 32, 16, 48, 8, 40, ... */
const STRATA_ORDER: readonly number[] = Array.from({ length: STRATA_COUNT }, (_, i) => {
  let reversed = 0;
  for (let b = 0; b < STRATA_BITS; b++) {
    reversed = (reversed << 1) | ((i >> b) & 1);
  }
  return reversed;
});

export const DEFAULT_MAX_STRATIFIED_INDEX_COUNT = 24_000;

/**
 * Build a deterministic 64-stratum bit-reversed index table for a point cloud.
 *
 * When `count <= maxCount`, returns the exact full permutation `[0, count)`.
 * When `count > maxCount`, returns a bounded `Uint32Array` of length `maxCount`
 * (`96 KB` at `24,000`) uniformly spanning all 64 strata across `[0, count)`
 * with strictly ascending indices within each stratum for GPU cache locality.
 */
export function buildStratifiedPointIndex(
  count: number,
  maxCount = DEFAULT_MAX_STRATIFIED_INDEX_COUNT
): Uint32Array {
  const n = Math.max(0, Math.floor(count));
  const cap = Math.max(0, Math.floor(maxCount));
  if (n === 0 || cap === 0) return new Uint32Array(0);
  if (n <= cap) {
    const out = new Uint32Array(n);
    let cursor = 0;
    for (let s = 0; s < STRATA_COUNT; s++) {
      const start = STRATA_ORDER[s];
      for (let idx = start; idx < n; idx += STRATA_COUNT) {
        out[cursor++] = idx;
      }
    }
    return out;
  }

  const out = new Uint32Array(cap);
  const basePerStratum = Math.floor(cap / STRATA_COUNT);
  const extraStrata = cap % STRATA_COUNT;
  let cursor = 0;
  for (let s = 0; s < STRATA_COUNT; s++) {
    const stratumId = STRATA_ORDER[s];
    const stratumTotal =
      stratumId < n ? Math.floor((n - 1 - stratumId) / STRATA_COUNT) + 1 : 0;
    const take = Math.min(
      stratumTotal,
      basePerStratum + (s < extraStrata ? 1 : 0)
    );
    if (take <= 0) continue;
    if (take === 1) {
      out[cursor++] = stratumId;
      continue;
    }
    let prevIdx = -1;
    for (let k = 0; k < take; k++) {
      const rank = Math.floor((k * (stratumTotal - 1)) / (take - 1));
      let idx = stratumId + rank * STRATA_COUNT;
      if (idx <= prevIdx) {
        idx = prevIdx + STRATA_COUNT;
      }
      out[cursor++] = idx;
      prevIdx = idx;
    }
  }
  return cursor === cap ? out : out.slice(0, cursor);
}

/**
 * Determine the total particle draw budget during active camera orbit/pan/zoom.
 * Returns `totalParticles` unchanged when no simplification is needed.
 */
export function computeInteractiveParticleBudget(
  totalParticles: number,
  preset: RenderQualityPreset,
  isSoftwareRenderer: boolean,
  frameTimeEmaMs: number
): number {
  const total = Math.max(0, Math.floor(totalParticles));
  if (total === 0) return 0;

  if (
    total <= INTERACTIVE_PARTICLE_THRESHOLD &&
    !isSoftwareRenderer &&
    frameTimeEmaMs <= 24 &&
    preset !== 'performance'
  ) {
    return total;
  }

  if (preset === 'quality') {
    return total > 24_000 ? 24_000 : total;
  }

  if (preset === 'performance' || isSoftwareRenderer) {
    const cap = frameTimeEmaMs > 30 ? 4_000 : 6_000;
    return Math.min(total, cap);
  }

  // 'auto' and 'balanced': keep orbit/zoom snappy on moderate & large clouds
  const cap = frameTimeEmaMs > 28 ? 6_000 : frameTimeEmaMs > 18 ? 9_000 : 12_000;
  return Math.min(total, cap);
}

/**
 * Distribute a total interactive draw budget across multiple visible particle layers
 * proportionally while reserving a small visibility floor for minor phases (e.g., a
 * rigid pile alongside a large soil/fluid domain).
 */
export function allocatePhaseBudgets(counts: readonly number[], totalBudget: number): number[] {
  const safeCounts = counts.map((c) => Math.max(0, Math.floor(c)));
  const total = safeCounts.reduce((acc, c) => acc + c, 0);
  const budget = Math.max(0, Math.floor(totalBudget));
  if (total === 0 || budget >= total) {
    return safeCounts;
  }
  if (budget === 0) {
    return safeCounts.map(() => 0);
  }

  const activeIndices: number[] = [];
  for (let i = 0; i < safeCounts.length; i++) {
    if (safeCounts[i] > 0) activeIndices.push(i);
  }

  const allocations = safeCounts.map(() => 0);
  const floorCap = Math.min(1_500, Math.max(1, Math.floor(budget / Math.max(1, activeIndices.length * 2))));
  let used = 0;
  for (const idx of activeIndices) {
    const share = Math.min(safeCounts[idx], floorCap, Math.max(0, budget - used));
    allocations[idx] = share;
    used += share;
  }

  const remainingBudget = Math.max(0, budget - used);
  let remainingCapacity = 0;
  for (const idx of activeIndices) {
    remainingCapacity += safeCounts[idx] - allocations[idx];
  }

  if (remainingBudget > 0 && remainingCapacity > 0) {
    let distributed = 0;
    const remainders: Array<{ idx: number; frac: number; cap: number }> = [];
    for (const idx of activeIndices) {
      const cap = safeCounts[idx] - allocations[idx];
      if (cap <= 0) continue;
      const exact = (remainingBudget * cap) / remainingCapacity;
      const whole = Math.min(cap, Math.floor(exact));
      allocations[idx] += whole;
      distributed += whole;
      remainders.push({ idx, frac: exact - whole, cap: cap - whole });
    }
    let leftover = remainingBudget - distributed;
    remainders.sort((a, b) => b.frac - a.frac);
    for (const item of remainders) {
      if (leftover <= 0) break;
      if (item.cap <= 0) continue;
      allocations[item.idx] += 1;
      leftover -= 1;
    }
  }

  return allocations;
}

/**
 * Subtle radius compensation during interactive decimation so the decimated cloud
 * maintains coherent visual silhouette and volume density without looking sparse.
 */
export function interactiveRadiusScale(fullCount: number, drawCount: number): number {
  if (fullCount <= 0 || drawCount <= 0 || drawCount >= fullCount) return 1;
  return Math.min(1.45, Math.pow(fullCount / drawCount, 0.25));
}
