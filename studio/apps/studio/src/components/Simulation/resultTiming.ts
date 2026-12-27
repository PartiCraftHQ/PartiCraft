export interface TimedResultFrame {
  time?: number;
  time_unit?: string;
}

export interface GifResultFrame {
  frameIndex: number;
  delayMs: number;
}

/**
 * Unified base step interval (ms at 1× speed) defined by S2-GIF-TIMING-V1.
 */
export const DEFAULT_FALLBACK_FRAME_INTERVAL_MS = 180;

const millisecondsPerUnit: Record<string, number> = {
  s: 1000,
  sec: 1000,
  secs: 1000,
  second: 1000,
  seconds: 1000,
  ms: 1,
  msec: 1,
  millisecond: 1,
  milliseconds: 1,
  us: 0.001,
  µs: 0.001,
  μs: 0.001,
  usec: 0.001,
  microsecond: 0.001,
  microseconds: 0.001,
  ns: 0.000001,
  min: 60_000,
  mins: 60_000,
  minute: 60_000,
  minutes: 60_000,
  h: 3_600_000,
  hr: 3_600_000,
  hrs: 3_600_000,
  hour: 3_600_000,
  hours: 3_600_000,
};

function roundHalfUp10(ms: number): number {
  return Math.round(ms / 10) * 10;
}

/**
 * Extract comparable numeric physical timestamps across the requested frame indices.
 * Returns null if any sampled frame lacks a finite numeric time or uses an unknown/inconsistent unit.
 */
function extractComparableTimes(
  frames: readonly TimedResultFrame[] | undefined,
  indices: readonly number[],
  fallbackUnit?: string
): number[] | null {
  if (!frames || indices.length === 0) return null;
  const rawValues: number[] = [];
  const units: Array<string | undefined> = [];

  for (const idx of indices) {
    const frame = frames[idx];
    if (!frame || typeof frame.time !== 'number' || !Number.isFinite(frame.time)) {
      return null;
    }
    rawValues.push(frame.time);
    const unit = (frame.time_unit ?? fallbackUnit)?.trim().toLowerCase() || undefined;
    units.push(unit);
  }

  const firstUnit = units[0];
  const allSameUnit = units.every((u) => u === firstUnit);
  if (allSameUnit) {
    if (firstUnit !== undefined && millisecondsPerUnit[firstUnit] === undefined) {
      return null;
    }
    return rawValues;
  }

  const scaled: number[] = [];
  for (let i = 0; i < rawValues.length; i += 1) {
    const unit = units[i];
    const scale = unit ? millisecondsPerUnit[unit] : undefined;
    if (scale === undefined) return null;
    const value = rawValues[i] * scale;
    if (!Number.isFinite(value)) return null;
    scaled.push(value);
  }
  return scaled;
}

export interface CanonicalTimingInput {
  totalFrameCount: number;
  sampledIndices?: readonly number[];
  speed?: number;
  physicalTimes?: readonly (number | null | undefined)[];
  frames?: readonly TimedResultFrame[];
  fallbackUnit?: string;
}

/**
 * Cross-stack mathematical timing contract `S2-GIF-TIMING-V1`.
 *
 * Guarantees millisecond-identical frame durations across 3D viewport preview,
 * frontend GIF/video export, and backend MCP GIF export:
 *   1. baseStepMs = max(30, 180 / speed)
 *   2. N == 1 => [max(10, round(baseStepMs / 10) * 10)]
 *   3. totalSpanMs = (N - 1) * baseStepMs
 *   4. Ideal cumulative timestamps T_m (m = 0..M-1) normalized to [0, totalSpanMs]
 *      by physical time s_m when finite, non-decreasing, and s_{M-1} > s_0;
 *      otherwise uniform k_m / (N - 1). Final upper bound T_M = totalSpanMs + baseStepMs.
 *   5. Q_m = round(T_m / 10) * 10; delayMs[m] = max(10, Q_{m+1} - Q_m).
 */
export function computeCanonicalFrameDelays({
  totalFrameCount,
  sampledIndices,
  speed = 1.0,
  physicalTimes,
  frames,
  fallbackUnit,
}: CanonicalTimingInput): number[] {
  const n = Math.max(0, Math.floor(totalFrameCount));
  if (n === 0) return [];

  const safeSpeed = typeof speed === 'number' && Number.isFinite(speed) && speed > 0 ? speed : 1.0;
  const baseStepMs = Math.max(30, DEFAULT_FALLBACK_FRAME_INTERVAL_MS / safeSpeed);

  if (n === 1) {
    return [Math.max(10, roundHalfUp10(baseStepMs))];
  }

  const indices: readonly number[] =
    sampledIndices && sampledIndices.length > 0
      ? sampledIndices
      : Array.from({ length: n }, (_, i) => i);

  const mCount = indices.length;
  if (mCount === 0) return [];
  if (mCount === 1) {
    return [Math.max(10, roundHalfUp10(baseStepMs))];
  }

  const totalSpanMs = (n - 1) * baseStepMs;

  let sampledPhysical: number[] | null = null;
  if (physicalTimes) {
    const candidate: number[] = [];
    let valid = true;
    for (const k of indices) {
      const val = physicalTimes[k];
      if (typeof val !== 'number' || !Number.isFinite(val)) {
        valid = false;
        break;
      }
      candidate.push(val);
    }
    if (valid) sampledPhysical = candidate;
  } else if (frames) {
    sampledPhysical = extractComparableTimes(frames, indices, fallbackUnit);
  }

  const hasValidPhysicalSpan =
    sampledPhysical !== null &&
    sampledPhysical.length === mCount &&
    sampledPhysical.every((val, idx) => idx === 0 || val >= sampledPhysical![idx - 1]) &&
    sampledPhysical[mCount - 1] - sampledPhysical[0] > 0;

  const idealTimes: number[] = new Array(mCount + 1);
  if (hasValidPhysicalSpan && sampledPhysical) {
    const s0 = sampledPhysical[0];
    const span = sampledPhysical[mCount - 1] - s0;
    for (let m = 0; m < mCount; m += 1) {
      idealTimes[m] = totalSpanMs * ((sampledPhysical[m] - s0) / span);
    }
  } else {
    for (let m = 0; m < mCount; m += 1) {
      idealTimes[m] = totalSpanMs * (indices[m] / (n - 1));
    }
  }
  idealTimes[mCount] = totalSpanMs + baseStepMs;

  const quantized = idealTimes.map((t) => roundHalfUp10(t));
  const delays: number[] = new Array(mCount);
  for (let m = 0; m < mCount; m += 1) {
    delays[m] = Math.max(10, quantized[m + 1] - quantized[m]);
  }
  return delays;
}

/**
 * Select strictly ascending frame indices k_0 = 0 < k_1 < ... < k_{M-1} = N - 1
 * bounded by maxFrames.
 */
export function sampleCanonicalFrameIndices(totalFrameCount: number, maxFrames: number): number[] {
  const n = Math.max(0, Math.floor(totalFrameCount));
  if (n === 0) return [];
  if (n === 1) return [0];
  const limit = Math.max(2, Math.floor(maxFrames));
  if (n <= limit) {
    return Array.from({ length: n }, (_, i) => i);
  }
  const indices: number[] = [];
  for (let m = 0; m < limit; m += 1) {
    const idx = Math.round((m * (n - 1)) / (limit - 1));
    if (indices.length === 0 || idx > indices[indices.length - 1]) {
      indices.push(idx);
    }
  }
  if (indices[indices.length - 1] !== n - 1) {
    indices[indices.length - 1] = n - 1;
  }
  return indices;
}

export interface CanonicalGifScheduleOptions extends CanonicalTimingInput {
  maxFrames?: number;
}

/**
 * Build the canonical `{ frameIndex, delayMs }[]` schedule under S2-GIF-TIMING-V1.
 */
export function buildCanonicalGifSchedule(options: CanonicalGifScheduleOptions): GifResultFrame[] {
  const n = Math.max(0, Math.floor(options.totalFrameCount));
  if (n === 0) return [];
  const indices =
    options.sampledIndices && options.sampledIndices.length > 0
      ? [...options.sampledIndices]
      : sampleCanonicalFrameIndices(n, options.maxFrames ?? n);
  const delays = computeCanonicalFrameDelays({
    ...options,
    totalFrameCount: n,
    sampledIndices: indices,
  });
  return indices.map((frameIndex, m) => ({
    frameIndex,
    delayMs: delays[m],
  }));
}

/**
 * Canonical playback schedule for in-software 3D preview (`ResultPlayback.tsx`).
 * Evaluates S2-GIF-TIMING-V1 with M = N so every frame transition and loop hold
 * match GIF export millisecond-for-millisecond without dropping any frames.
 */
export function previewFrameSchedule(
  frames: readonly TimedResultFrame[] | undefined,
  fallbackUnit: string | undefined,
  speed: number,
  count?: number
): GifResultFrame[] {
  const n = Math.max(0, Math.floor(count ?? frames?.length ?? 0));
  return buildCanonicalGifSchedule({
    totalFrameCount: n,
    maxFrames: n,
    speed,
    frames,
    fallbackUnit,
  });
}

/**
 * Build a GIF/video export schedule for an arbitrary sequence (full, sub-range,
 * reverse, ping-pong) and FPS setting ('auto' uses S2-GIF-TIMING-V1; numeric FPS
 * uses explicit fixed frame rate quantized on the 10 ms grid).
 */
export function buildSequenceGifSchedule(
  sequenceIndices: readonly number[],
  frames: readonly TimedResultFrame[] | undefined,
  fallbackUnit: string | undefined,
  fps: 'auto' | number,
  speed: number,
  maxFrames: number
): GifResultFrame[] {
  const seqLen = sequenceIndices.length;
  if (seqLen === 0) return [];
  const safeSpeed = typeof speed === 'number' && Number.isFinite(speed) && speed > 0 ? speed : 1.0;

  if (seqLen === 1) {
    const [delayMs] = computeCanonicalFrameDelays({ totalFrameCount: 1, speed: safeSpeed });
    return [{ frameIndex: sequenceIndices[0], delayMs }];
  }

  const posIndices = sampleCanonicalFrameIndices(seqLen, maxFrames);

  if (fps === 'auto') {
    const isForwardSequence = sequenceIndices.every(
      (idx, i) => i === 0 || idx >= sequenceIndices[i - 1]
    );
    let sequencePhysicalTimes: number[] | undefined;

    if (isForwardSequence) {
      const rawComparable = extractComparableTimes(frames, sequenceIndices, fallbackUnit);
      const isMonotonic =
        rawComparable !== null &&
        rawComparable.length === seqLen &&
        rawComparable.every((val, i) => i === 0 || val >= rawComparable[i - 1]) &&
        rawComparable[seqLen - 1] - rawComparable[0] > 0;
      if (isMonotonic && rawComparable) {
        sequencePhysicalTimes = rawComparable;
      }
    } else {
      const uniqueAscending = Array.from(new Set(sequenceIndices)).sort((a, b) => a - b);
      const baseComparable = extractComparableTimes(frames, uniqueAscending, fallbackUnit);
      const isBaseMonotonic =
        baseComparable !== null &&
        baseComparable.length === uniqueAscending.length &&
        baseComparable.length >= 2 &&
        baseComparable.every((val, i) => i === 0 || val >= baseComparable[i - 1]) &&
        baseComparable[baseComparable.length - 1] - baseComparable[0] > 0;
      if (isBaseMonotonic && baseComparable) {
        const timeByIndex = new Map<number, number>();
        uniqueAscending.forEach((idx, i) => {
          timeByIndex.set(idx, baseComparable[i]);
        });
        const monotonicArc = [0];
        for (let i = 1; i < seqLen; i += 1) {
          const prevT = timeByIndex.get(sequenceIndices[i - 1])!;
          const curT = timeByIndex.get(sequenceIndices[i])!;
          monotonicArc.push(monotonicArc[i - 1] + Math.abs(curT - prevT));
        }
        sequencePhysicalTimes = monotonicArc;
      }
    }

    const delays = computeCanonicalFrameDelays({
      totalFrameCount: seqLen,
      sampledIndices: posIndices,
      speed: safeSpeed,
      physicalTimes: sequencePhysicalTimes,
    });
    return posIndices.map((pos, m) => ({
      frameIndex: sequenceIndices[pos],
      delayMs: delays[m],
    }));
  }

  const stepMs = 1000 / Math.max(1, fps * safeSpeed);
  const quantized = [
    ...posIndices.map((pos) => roundHalfUp10(pos * stepMs)),
    roundHalfUp10(seqLen * stepMs),
  ];
  return posIndices.map((pos, m) => ({
    frameIndex: sequenceIndices[pos],
    delayMs: Math.max(10, quantized[m + 1] - quantized[m]),
  }));
}

/** Relative media time; retained for unit-conversion helpers and existing unit tests. */
export function resultFrameTimes(
  frames: TimedResultFrame[],
  fallbackUnit: string | undefined,
  speed: number
): number[] {
  if (!Number.isFinite(speed) || speed <= 0) throw new Error('播放倍速无效');
  const times = frames.map((frame, index) => {
    if (typeof frame.time !== 'number' || !Number.isFinite(frame.time))
      throw new Error(`第 ${index + 1} 个结果帧缺少有效物理时间，无法按真实时序导出`);
    const unit = (frame.time_unit ?? fallbackUnit)?.trim().toLowerCase();
    const scale = unit ? millisecondsPerUnit[unit] : undefined;
    if (scale === undefined)
      throw new Error(
        `第 ${index + 1} 个结果帧的时间单位${unit ? `“${unit}”` : '未提供'}，无法按真实时序导出`
      );
    const milliseconds = frame.time * scale;
    if (!Number.isFinite(milliseconds)) throw new Error('结果物理时间超出可导出范围');
    return milliseconds;
  });
  if (times.length < 2 || times.some((time, index) => index > 0 && time < times[index - 1]))
    throw new Error('结果采样时间必须按物理时间递增排列');
  if (!(times[times.length - 1] > times[0])) throw new Error('结果采样没有可导出的正时间跨度');
  return times.map((time) => {
    const relative = (time - times[0]) / speed;
    if (!Number.isFinite(relative)) throw new Error('结果物理时间超出可导出范围');
    return relative;
  });
}

/** Keep the final state at a repeated timestamp; zero-duration intermediate states add no movie time. */
export function distinctResultFrames(times: number[]): number[] {
  const result: number[] = [];
  times.forEach((time, index) => {
    if (result.length && times[result[result.length - 1]] === time)
      result[result.length - 1] = index;
    else result.push(index);
  });
  return result;
}

/** GIF has a 10 ms time base. Quantize cumulative timestamps, never independently round every delta. */
export function gifResultFrames(times: number[], maxFrames: number): GifResultFrame[] {
  const available = distinctResultFrames(times);
  const limit = Math.max(2, Math.floor(maxFrames));
  const selected =
    available.length <= limit
      ? available
      : Array.from(
          { length: limit },
          (_, index) => available[Math.round((index * (available.length - 1)) / (limit - 1))]
        );
  const ticks: Array<{ frameIndex: number; tick: number }> = [];
  selected.forEach((frameIndex) => {
    const tick = Math.round(times[frameIndex] / 10);
    const previous = ticks[ticks.length - 1];
    if (previous && previous.tick === tick) {
      // Keep the initial state where representable, and always deliver the final state.
      if (previous.frameIndex !== 0 || frameIndex === times.length - 1)
        previous.frameIndex = frameIndex;
    } else ticks.push({ frameIndex, tick });
  });
  return ticks.map(({ frameIndex, tick }, index) => ({
    frameIndex,
    delayMs: index + 1 < ticks.length ? (ticks[index + 1].tick - tick) * 10 : 10,
  }));
}
