import { afterEach, expect, it, vi } from 'vitest';
import { ScheduledVideoEncoder, ScheduledVideoStream, selectAvcCodec } from './scheduledVideoEncoder';

afterEach(() => vi.unstubAllGlobals());

function delayedStream(format: 'webm' | 'mp4' = 'webm') {
  const frames: EncodedVideoChunk[] = [];
  const stamps: number[] = [];
  const fail = vi.fn();
  const close = vi.fn();
  let callbacks!: VideoEncoderInit;
  let codec!: EventTarget;
  const emit = () => callbacks.output(frames.shift()!, {
    decoderConfig: { codec: 'avc1.420033', description: new Uint8Array([1, 66, 0, 51]) },
  });
  const flush = vi.fn(async () => { while (frames.length) emit(); });
  vi.stubGlobal('VideoFrame', class {
    constructor(_: unknown, readonly init: VideoFrameInit) {}
    close = close;
  });
  vi.stubGlobal('VideoEncoder', class extends EventTarget {
    constructor(init: VideoEncoderInit) {
      super();
      callbacks = init;
      codec = this;
    }
    configure() {}
    close() {}
    get encodeQueueSize() { return frames.length; }
    flush = flush;
    encode(frame: { init: VideoFrameInit }, options: VideoEncoderEncodeOptions) {
      const timestamp = frame.init.timestamp!;
      stamps.push(timestamp);
      frames.push({ timestamp, type: options.keyFrame ? 'key' : 'delta',
        byteLength: 4, copyTo: vi.fn() } as unknown as EncodedVideoChunk);
    }
  });
  const canvas = document.createElement('canvas');
  const stream = format === 'mp4'
    ? new ScheduledVideoStream(canvas, 1_000_000, fail, format)
    : new ScheduledVideoEncoder(canvas, 1_000_000, fail, format);
  return {
    stream, frames, stamps, close, fail, flush,
    dequeue: () => { emit(); codec.dispatchEvent(new Event('dequeue')); },
    error: () => callbacks.error(new DOMException('Codec failed')),
  };
}

it.each(['webm', 'mp4'] as const)('applies bounded backpressure and drains %s once on finish', async (format) => {
  const { stream, flush, stamps, frames, close, dequeue } = delayedStream(format);
  for (const delay of [20, 45, 100, 35]) await stream.add(delay);
  const blocked = stream.add(150);
  await Promise.resolve();
  expect(frames).toHaveLength(4);
  expect(stamps).toEqual([0, 20_000, 65_000, 165_000]);
  expect(flush).not.toHaveBeenCalled();
  dequeue();
  await blocked;
  expect(stamps.at(-1)).toBe(200_000);
  expect(close).toHaveBeenCalledTimes(5);
  const blob = await stream.finish(5);
  expect(blob.type).toBe('video/' + format);
  expect(flush).toHaveBeenCalledOnce();
  expect(frames).toHaveLength(0);
  stream.close();
});

it.each(['drop', 'duplicate', 'order'])('rejects delayed %s before muxing', async (mode) => {
  const { stream, frames } = delayedStream();
  await stream.add(10);
  await stream.add(20);
  if (mode === 'drop') frames.pop();
  if (mode === 'duplicate') frames.push(frames[1]);
  if (mode === 'order') frames.reverse();
  await expect(stream.finish(2)).rejects.toThrow(/帧数不匹配|帧顺序/);
  stream.close();
});

it.each(['error', 'cancel'])('unblocks an outstanding dequeue on %s', async (mode) => {
  const { stream, error, fail } = delayedStream();
  for (let i = 0; i < 4; i++) await stream.add(40);
  const pending = stream.add(40);
  if (mode === 'error') error();
  else stream.close();
  await expect(pending).rejects.toThrow(mode === 'error' ? 'Codec failed' : 'Aborted');
  expect(fail).toHaveBeenCalledTimes(mode === 'error' ? 1 : 0);
  stream.close();
});

function mockEncoder(mode: 'normal' | 'drop' | 'duplicate' | 'error' | 'pts' | 'config', format: 'webm' | 'mp4' = 'webm') {
  const close = vi.fn();
  const stamps: number[] = [];
  const fail = vi.fn();
  vi.stubGlobal('VideoFrame', class {
    constructor(_: unknown, readonly init: VideoFrameInit) {}
    close = close;
  });
  vi.stubGlobal('VideoEncoder', class {
    constructor(private callbacks: VideoEncoderInit) {}
    configure() {}
    close = close;
    encode(frame: { init: VideoFrameInit }) {
      const timestamp = frame.init.timestamp!;
      stamps.push(timestamp);
      if (mode === 'error') return this.callbacks.error(new DOMException('Codec unavailable'));
      if (mode === 'drop') return;
      const chunk = { timestamp: mode === 'pts' ? timestamp + 1 : timestamp, type: 'key', byteLength: 1, copyTo: vi.fn() } as unknown as EncodedVideoChunk;
      this.callbacks.output(chunk, mode === 'config' ? undefined : {
        decoderConfig: { codec: 'avc1.420033', description: new Uint8Array([1, 66, 0, 51]) },
      });
      if (mode === 'duplicate') this.callbacks.output(chunk);
    }
    async flush() {}
  });
  return { encoder: new ScheduledVideoEncoder(document.createElement('canvas'), 1000000, fail, format), fail, close, stamps };
}

it('uses the scheduled clock and releases every input, including the final frame', async () => {
  const { encoder, stamps, close, fail } = mockEncoder('normal');
  for (const duration of [160, 200, 180]) await encoder.add(duration);
  expect(stamps).toEqual([0, 160000, 360000]);
  expect((await encoder.finish(3)).type).toBe('video/webm');
  encoder.close();
  expect(close).toHaveBeenCalledTimes(4);
  expect(fail).not.toHaveBeenCalled();
});

it.each(['duplicate', 'error'] as const)('rejects %s before capture advances', async mode => {
  const { encoder, close, fail } = mockEncoder(mode);
  await expect(encoder.add(180)).rejects.toThrow(mode === 'error' ? 'Codec unavailable' : '帧数不匹配');
  if (mode === 'error') expect(fail).toHaveBeenCalledOnce();
  encoder.close();
  expect(close).toHaveBeenCalledTimes(2);
});

it('detects a missing final WebM frame when the pending queue drains', async () => {
  const { encoder, close } = mockEncoder('drop');
  await encoder.add(180);
  await expect(encoder.finish(1)).rejects.toThrow('帧数不匹配');
  encoder.close();
  expect(close).toHaveBeenCalledTimes(2);
});

it('writes the MP4 sample table including the final hold', async () => {
  const { encoder, stamps } = mockEncoder('normal', 'mp4');
  for (const delay of [100, 210, 130]) await encoder.add(delay);
  expect(stamps).toEqual([0, 100000, 310000]);
  expect(() => encoder.finish(4)).toThrow('帧数不匹配');
  const blob = await encoder.finish(3);
  expect(blob.type).toBe('video/mp4');
  const reader = new FileReader();
  const data = await new Promise<ArrayBuffer>(resolve => {
    reader.onload = () => resolve(reader.result as ArrayBuffer);
    reader.readAsArrayBuffer(blob);
  });
  const index = new TextDecoder('latin1').decode(data).indexOf('stts');
  const view = new DataView(data);
  expect(Array.from({ length: 7 }, (_, i) => view.getUint32(index + 8 + 4 * i)))
    .toEqual([3, 1, 100, 1, 210, 1, 130]);
  encoder.close();
});

it.each(['drop', 'duplicate', 'error', 'pts', 'config'] as const)('MP4 rejects %s', async mode => {
  const { encoder, close } = mockEncoder(mode, 'mp4');
  await expect(encoder.add(180)).rejects.toThrow();
  encoder.close();
  expect(close).toHaveBeenCalledTimes(2);
});

it('inserts periodic keyframes every 30 frames, adapts H.264 Level 5.2 above 36,864 macroblocks, and applies dequeue backpressure', async () => {
  expect(selectAvcCodec(1920, 1080)).toBe('avc1.420033');
  expect(selectAvcCodec(3840, 2160)).toBe('avc1.420033');
  expect(selectAvcCodec(4096, 2320)).toBe('avc1.420034');
  expect(selectAvcCodec(5120, 2880)).toBe('avc1.420034');

  const configuredCodecs: string[] = [];
  const keyFrameFlags: boolean[] = [];
  let simulatedQueueSize = 9;
  let dequeueListener: (() => void) | null = null;

  vi.stubGlobal(
    'VideoFrame',
    class {
      constructor(_: unknown, readonly init: VideoFrameInit) {}
      close = vi.fn();
    }
  );
  vi.stubGlobal(
    'VideoEncoder',
    class {
      state = 'configured';
      get encodeQueueSize() {
        return simulatedQueueSize;
      }
      constructor(private callbacks: VideoEncoderInit) {}
      configure(cfg: { codec: string }) {
        configuredCodecs.push(cfg.codec);
      }
      addEventListener(type: string, cb: () => void) {
        if (type === 'dequeue') {
          dequeueListener = cb;
          queueMicrotask(() => {
            simulatedQueueSize = 0;
            cb();
          });
        }
      }
      removeEventListener() {}
      encode(frame: { init: VideoFrameInit }, opts?: { keyFrame?: boolean }) {
        const isKey = Boolean(opts?.keyFrame);
        keyFrameFlags.push(isKey);
        const chunk = {
          timestamp: frame.init.timestamp!,
          type: isKey ? 'key' : 'delta',
          byteLength: 4,
          copyTo: vi.fn(),
        } as unknown as EncodedVideoChunk;
        this.callbacks.output(chunk, {
          decoderConfig: { codec: 'avc1.420034', description: new Uint8Array([1, 66, 0, 52]) },
        });
      }
      async flush() {}
      close = vi.fn();
    }
  );

  const canvas = document.createElement('canvas');
  canvas.width = 4096;
  canvas.height = 2320;
  const encoder = new ScheduledVideoEncoder(canvas, 8_000_000, vi.fn(), 'mp4');
  expect(configuredCodecs).toEqual(['avc1.420034']);

  for (let i = 0; i < 35; i += 1) {
    await encoder.add(40);
  }
  expect(dequeueListener).not.toBeNull();
  expect(keyFrameFlags[0]).toBe(true);
  expect(keyFrameFlags[1]).toBe(false);
  expect(keyFrameFlags[29]).toBe(false);
  expect(keyFrameFlags[30]).toBe(true);
  expect(keyFrameFlags[31]).toBe(false);
  expect(encoder.finish(35).type).toBe('video/mp4');
  encoder.close();
});
