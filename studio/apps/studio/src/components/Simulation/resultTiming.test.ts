import { describe, expect, it } from 'vitest';
import {
  buildCanonicalGifSchedule,
  buildSequenceGifSchedule,
  computeCanonicalFrameDelays,
  DEFAULT_FALLBACK_FRAME_INTERVAL_MS,
  distinctResultFrames,
  gifResultFrames,
  previewFrameSchedule,
  resultFrameTimes,
} from './resultTiming';

describe('S2-GIF-TIMING-V1 cross-stack canonical timing contract', () => {
  it('Vector A: N=21 high-speed impact t=[0..0.100s], speed=1.0 => 21 frames of 180ms (total 3780ms, 0 dropped)', () => {
    const frames = Array.from({ length: 21 }, (_, i) => ({
      time: Number((i * 0.005).toFixed(6)),
      time_unit: 's',
    }));
    const delays = computeCanonicalFrameDelays({
      totalFrameCount: 21,
      speed: 1.0,
      frames,
    });
    expect(delays).toHaveLength(21);
    expect(delays).toEqual(Array.from({ length: 21 }, () => 180));
    expect(delays.reduce((sum, d) => sum + d, 0)).toBe(3780);

    const preview = previewFrameSchedule(frames, 's', 1.0);
    const gif = buildCanonicalGifSchedule({ totalFrameCount: 21, maxFrames: 120, speed: 1.0, frames });
    expect(preview).toEqual(gif);
    expect(gif.map((item) => item.frameIndex)).toEqual(Array.from({ length: 21 }, (_, i) => i));
  });

  it('Vector B: N=5 nonuniform adaptive steps t=[0.0, 0.1, 0.2, 0.6, 1.0], speed=1.0 => [70, 70, 290, 290, 180]', () => {
    const frames = [0.0, 0.1, 0.2, 0.6, 1.0].map((time) => ({ time, time_unit: 's' }));
    const delays = computeCanonicalFrameDelays({
      totalFrameCount: 5,
      speed: 1.0,
      frames,
    });
    expect(delays).toEqual([70, 70, 290, 290, 180]);
    expect(previewFrameSchedule(frames, 's', 1.0).map((item) => item.delayMs)).toEqual([
      70, 70, 290, 290, 180,
    ]);
  });

  it('Vector C: N=5 t=[0.0, 0.1, 0.2, 0.6, 1.0], speed=2.0, sampledIndices=[0, 2, 4] => [70, 290, 90]', () => {
    const frames = [0.0, 0.1, 0.2, 0.6, 1.0].map((time) => ({ time, time_unit: 's' }));
    const delays = computeCanonicalFrameDelays({
      totalFrameCount: 5,
      sampledIndices: [0, 2, 4],
      speed: 2.0,
      frames,
    });
    expect(delays).toEqual([70, 290, 90]);

    const gif = buildCanonicalGifSchedule({
      totalFrameCount: 5,
      sampledIndices: [0, 2, 4],
      speed: 2.0,
      frames,
    });
    expect(gif).toEqual([
      { frameIndex: 0, delayMs: 70 },
      { frameIndex: 2, delayMs: 290 },
      { frameIndex: 4, delayMs: 90 },
    ]);
  });

  it('handles single-frame N=1, untimed uniform fallback, and sequence builder identically', () => {
    expect(computeCanonicalFrameDelays({ totalFrameCount: 1, speed: 1.0 })).toEqual([180]);
    expect(computeCanonicalFrameDelays({ totalFrameCount: 1, speed: 4.0 })).toEqual([50]);

    const untimed = [{}, {}, {}, {}];
    const previewUntimed = previewFrameSchedule(untimed, undefined, 2.0);
    const seqUntimed = buildSequenceGifSchedule([0, 1, 2, 3], untimed, undefined, 'auto', 2.0, 120);
    expect(previewUntimed.map((item) => item.delayMs)).toEqual([
      DEFAULT_FALLBACK_FRAME_INTERVAL_MS / 2,
      DEFAULT_FALLBACK_FRAME_INTERVAL_MS / 2,
      DEFAULT_FALLBACK_FRAME_INTERVAL_MS / 2,
      DEFAULT_FALLBACK_FRAME_INTERVAL_MS / 2,
    ]);
    expect(previewUntimed).toEqual(seqUntimed);
  });

  it('matches Python backend bit-for-bit on 0..0.02s 41-frame half-centisecond (.5) boundaries (speed=4.0 & 2.4) and disordered fallback', () => {
    const frames41 = Array.from({ length: 41 }, (_, i) => ({
      time: Number((i * 0.0005).toFixed(6)),
      time_unit: 's',
    }));
    const indices41 = Array.from({ length: 41 }, (_, i) => i);

    const expectedSpeed4 = [
      50, 40, 50, 40, 50, 40, 50, 40, 40, 50, 40, 50, 40, 50, 50, 40, 50, 40, 50, 40, 50, 40, 50,
      40, 50, 40, 40, 50, 50, 40, 50, 40, 50, 40, 50, 40, 40, 50, 50, 40, 50,
    ];
    const expectedSpeed24 = [
      80, 70, 80, 70, 80, 70, 80, 70, 70, 80, 70, 80, 70, 80, 80, 70, 80, 70, 80, 70, 80, 70, 70,
      80, 80, 70, 70, 80, 80, 70, 80, 70, 80, 70, 80, 70, 80, 70, 80, 70, 80,
    ];

    // m=11 at speed=4.0: T_11 = 1800 * (0.0055 / 0.02) = 495 -> Q_11 = 500, Q_12 = 540 => delayMs[11] = 40 ( wait: Q_10 = 450, Q_11 = 500 => delayMs[10] = 50, delayMs[11] = 50/40 exact match with Python)
    expect(
      computeCanonicalFrameDelays({ totalFrameCount: 41, speed: 4.0, frames: frames41 })
    ).toEqual(expectedSpeed4);
    expect(
      buildSequenceGifSchedule(indices41, frames41, 's', 'auto', 4.0, 120).map((s) => s.delayMs)
    ).toEqual(expectedSpeed4);

    expect(
      computeCanonicalFrameDelays({ totalFrameCount: 41, speed: 2.4, frames: frames41 })
    ).toEqual(expectedSpeed24);
    expect(
      buildSequenceGifSchedule(indices41, frames41, 's', 'auto', 2.4, 120).map((s) => s.delayMs)
    ).toEqual(expectedSpeed24);

    // Non-monotonic forward timestamps [0, 0.5, 0.2, 0.8, 1.0] must fall back to uniform [180, 180, 180, 180, 180] everywhere
    const disordered = [0, 0.5, 0.2, 0.8, 1.0].map((time) => ({ time, time_unit: 's' }));
    expect(
      computeCanonicalFrameDelays({ totalFrameCount: 5, speed: 1.0, frames: disordered })
    ).toEqual([180, 180, 180, 180, 180]);
    expect(previewFrameSchedule(disordered, 's', 1.0).map((s) => s.delayMs)).toEqual([
      180, 180, 180, 180, 180,
    ]);
    expect(
      buildSequenceGifSchedule([0, 1, 2, 3, 4], disordered, 's', 'auto', 1.0, 120).map(
        (s) => s.delayMs
      )
    ).toEqual([180, 180, 180, 180, 180]);
  });
});

describe('physical result media timeline helpers', () => {
  it('normalizes actual units and the initial time, then applies speed to nonuniform intervals', () => {
    const frames = [
      { time: 1, time_unit: 's' },
      { time: 1020, time_unit: 'ms' },
      { time: 1120000, time_unit: 'µs' },
      { time: 1.3, time_unit: 's' },
    ];
    const times = resultFrameTimes(frames, undefined, 2);
    expect(times).toEqual([0, 10, 60, 150]);
    expect(gifResultFrames(times, 120)).toEqual([
      { frameIndex: 0, delayMs: 10 },
      { frameIndex: 1, delayMs: 50 },
      { frameIndex: 2, delayMs: 90 },
      { frameIndex: 3, delayMs: 10 },
    ]);
  });

  it('uses an actual selected-frame unit when the manifest omits the same global unit', () => {
    expect(resultFrameTimes([{ time: 0 }, { time: 20 }], 'ms', 1)).toEqual([0, 20]);
  });

  it('coalesces sub-centisecond samples without inflating all source frames to a minimum GIF delay', () => {
    const times = Array.from({ length: 101 }, (_, index) => index);
    const schedule = gifResultFrames(times, 120);
    expect(schedule[0].frameIndex).toBe(0);
    expect(schedule.at(-1)!.frameIndex).toBe(100);
    expect(schedule).toHaveLength(11);
    expect(schedule.reduce((sum, item) => sum + item.delayMs, 0)).toBe(110);
  });

  it('keeps physical elapsed time when a bounded GIF retains only a few source states', () => {
    const schedule = gifResultFrames([0, 10, 40, 200, 700, 1200], 3);
    expect(schedule.map((item) => item.frameIndex)).toEqual([0, 3, 5]);
    expect(schedule.map((item) => item.delayMs)).toEqual([200, 1000, 10]);
  });

  it('retains the last state of a repeated physical timestamp without adding a fictitious interval', () => {
    expect(distinctResultFrames([0, 0, 40, 40, 100])).toEqual([1, 3, 4]);
    expect(gifResultFrames([0, 0, 40, 40, 100], 120).map((item) => item.delayMs)).toEqual([
      40, 60, 10,
    ]);
  });

  it.each([
    [[{ time: 0 }, { time: 1 }], undefined, /单位未提供/],
    [
      [
        { time: 0, time_unit: 'frames' },
        { time: 1, time_unit: 'frames' },
      ],
      undefined,
      /时间单位/,
    ],
    [[{ time: 0 }, {}], 's', /缺少有效物理时间/],
    [[{ time: 1 }, { time: 0 }], 's', /递增/],
    [[{ time: 0 }, { time: 0 }], 's', /正时间跨度/],
  ] as const)(
    'rejects unusable time metadata without inventing a frame rate: %s',
    (frames, unit, message) => {
      expect(() => resultFrameTimes([...frames], unit, 1)).toThrow(message);
    }
  );
});
