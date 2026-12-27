/** Precomputed finite-value validity mask and finite range for one particle scalar column. */
export interface PointCloudFieldValidity {
  mask: 'empty' | 'full' | 'mixed';
  /** Reference to the exact source Float32Array this validity was computed for (prevents stale reuse on object spread). */
  source?: Float32Array;
  /** Sanitized copy (non-finite values replaced with 0). Only allocated for 'mixed' columns; source column is never mutated. */
  sanitized?: Float32Array;
  /** Per-particle 0/1 validity flags. Only allocated for 'mixed' columns. */
  present?: Uint8Array;
  /** Finite [min, max] range when finiteCount > 0. */
  range?: [number, number];
  finiteCount: number;
}

/**
 * Compute finite-value mask and range for a particle scalar array without mutating the source buffer.
 * Strictly bounded to `[0, activeCount)`.
 */
export function computeFieldValidity(
  values: Float32Array | undefined,
  activeCount: number
): PointCloudFieldValidity {
  const count = Math.max(0, Math.min(activeCount, values ? values.length : 0));
  if (!values || count === 0 || values.length < activeCount) {
    return { mask: 'empty', source: values, finiteCount: 0 };
  }

  let firstNonFinite = -1;
  let min = Infinity;
  let max = -Infinity;
  for (let i = 0; i < count; i++) {
    const v = values[i];
    if (Number.isFinite(v)) {
      if (v < min) min = v;
      if (v > max) max = v;
    } else {
      firstNonFinite = i;
      break;
    }
  }

  if (firstNonFinite === -1) {
    return {
      mask: 'full',
      source: values,
      finiteCount: count,
      range: [min, max],
    };
  }

  // At least one non-finite value found: build sanitized + present buffers from index 0
  const sanitized = new Float32Array(count);
  const present = new Uint8Array(count);
  let finiteCount = firstNonFinite;
  for (let i = 0; i < firstNonFinite; i++) {
    sanitized[i] = values[i];
    present[i] = 1;
  }
  sanitized[firstNonFinite] = 0;
  present[firstNonFinite] = 0;

  for (let i = firstNonFinite + 1; i < count; i++) {
    const v = values[i];
    if (Number.isFinite(v)) {
      sanitized[i] = v;
      present[i] = 1;
      finiteCount += 1;
      if (v < min) min = v;
      if (v > max) max = v;
    } else {
      sanitized[i] = 0;
      present[i] = 0;
    }
  }

  if (finiteCount === 0) {
    return { mask: 'empty', source: values, finiteCount: 0 };
  }
  return {
    mask: 'mixed',
    source: values,
    sanitized,
    present,
    range: [min, max],
    finiteCount,
  };
}
