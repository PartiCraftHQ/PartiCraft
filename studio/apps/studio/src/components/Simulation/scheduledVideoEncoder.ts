import { mp4, type VideoSample } from './mp4';

// WebM single video track. The clock is the export schedule, independent of
// the speed of the renderer. One cluster per frame avoids signed time offsets.
function unsigned(n: number): Uint8Array<ArrayBuffer> {
  const bytes = [];
  do {
    bytes.unshift(n & 255);
    n = Math.floor(n / 256);
  } while (n);
  return new Uint8Array(bytes);
}

function element(id: number, ...parts: BlobPart[]) {
  const payload = new Blob(parts);
  let marker = 128;
  while (payload.size >= marker - 1) marker *= 128;
  return new Blob([unsigned(id), unsigned(marker + payload.size), payload]);
}

function numberElement(id: number, value: number) {
  return element(id, unsigned(value));
}

function webm(width: number, height: number, durationMs: number, clusters: Blob[]) {
  const duration = new DataView(new ArrayBuffer(8));
  duration.setFloat64(0, durationMs);
  const header = element(0x1a45dfa3,
    numberElement(0x4286, 1), numberElement(0x42f7, 1),
    numberElement(0x42f2, 4), numberElement(0x42f3, 8),
    element(0x4282, 'webm'), numberElement(0x4287, 2), numberElement(0x4285, 2));
  const info = element(0x1549a966, numberElement(0x2ad7b1, 1_000_000),
    element(0x4489, duration), element(0x4d80, 'PartiCraft'), element(0x5741, 'PartiCraft'));
  const video = element(0xe0, numberElement(0xb0, width), numberElement(0xba, height));
  const track = element(0xae, numberElement(0xd7, 1), numberElement(0x73c5, 1),
    numberElement(0x83, 1), element(0x86, 'V_VP9'), video);
  const segment = element(0x18538067, info, element(0x1654ae6b, track), new Blob(clusters));
  return new Blob([header, segment], { type: 'video/webm' });
}

const KEYFRAME_INTERVAL_FRAMES = 30;
const MAX_ENCODE_QUEUE_SIZE = 4;
const H264_LEVEL_5_1_MAX_MACROBLOCKS = 36_864;
const H264_LEVEL_5_1_MAX_DIMENSION = 4_096;

export function selectAvcCodec(width: number, height: number): 'avc1.420033' | 'avc1.420034' {
  const macroblocks = Math.ceil(width / 16) * Math.ceil(height / 16);
  return macroblocks > H264_LEVEL_5_1_MAX_MACROBLOCKS ||
    width > H264_LEVEL_5_1_MAX_DIMENSION ||
    height > H264_LEVEL_5_1_MAX_DIMENSION
    ? 'avc1.420034'
    : 'avc1.420033';
}

type VideoFormat = 'webm' | 'mp4';

class ScheduledEncoderSession<Format extends VideoFormat> {
  private readonly encoder: VideoEncoder;
  private readonly clusters: Blob[] = [];
  private readonly samples: VideoSample[] = [];
  private config?: Uint8Array<ArrayBuffer>;
  private elapsed = 0;
  private failure?: Error;
  private submitted = 0;
  private readonly pending: { start: number; duration: number; key: boolean }[] = [];
  private wakeDequeue?: () => void;
  private closed = false;

  constructor(
    private canvas: HTMLCanvasElement,
    bitrate: number,
    fail: (error: Error) => void,
    protected readonly format: Format
  ) {
    const { width, height } = canvas;
    const reject = (cause: Error) => {
      if (this.failure || this.closed) return;
      this.failure = cause;
      this.wakeDequeue?.();
      fail(cause);
    };
    this.encoder = new VideoEncoder({
      error: reject,
      output: (chunk, metadata) => {
        if (this.failure || this.closed) return;
        const scheduled = this.pending.shift();
        if (!scheduled) {
          reject(new Error('视频编码帧数不匹配。'));
          return;
        }
        if (chunk.timestamp !== scheduled.start * 1000 || (scheduled.key && chunk.type !== 'key') || !chunk.byteLength) {
          reject(new Error('视频编码帧顺序或数据错误。'));
          return;
        }
        const data = new Uint8Array(chunk.byteLength);
        chunk.copyTo(data);
        const key = chunk.type === 'key';
        if (format === 'mp4') {
          const description = metadata?.decoderConfig?.description;
          if (description) {
            const bytes = ArrayBuffer.isView(description)
              ? new Uint8Array(description.buffer, description.byteOffset, description.byteLength)
              : new Uint8Array(description);
            if (this.config && (bytes.length !== this.config.length || bytes.some((b, i) => b !== this.config![i]))) {
              reject(new Error('MP4 编码参数发生变化。'));
              return;
            }
            this.config = bytes.slice();
          }
          if (!this.config?.length) {
            reject(new Error('缺少 MP4 解码参数。'));
            return;
          }
          this.samples.push({ data, key, duration: scheduled.duration });
        } else {
          const block = element(0xa3, new Uint8Array([0x81, 0, 0, key ? 128 : 0]), data);
          this.clusters.push(element(0x1f43b675, numberElement(0xe7, scheduled.start), block));
        }
      },
    });
    try {
      const codec = format === 'mp4'
        ? { codec: selectAvcCodec(width, height), avc: { format: 'avc' as const } }
        : { codec: 'vp09.00.51.08' };
      this.encoder.configure({ ...codec, width, height, bitrate, latencyMode: 'quality' });
    } catch (cause) {
      this.close();
      throw cause;
    }
  }

  private get count() {
    return this.samples.length + this.clusters.length;
  }

  private check() {
    if (this.failure) throw this.failure;
    if (this.closed) throw new DOMException('Aborted', 'AbortError');
  }

  protected async submit(delayMs: number) {
    this.check();
    while (this.encoder.encodeQueueSize >= MAX_ENCODE_QUEUE_SIZE) {
      if (typeof this.encoder.addEventListener !== 'function') {
        await this.drain();
        break;
      }
      await new Promise<void>((resolve) => {
        const resume = () => {
          this.encoder.removeEventListener?.('dequeue', resume);
          this.wakeDequeue = undefined;
          resolve();
        };
        this.wakeDequeue = resume;
        this.encoder.addEventListener('dequeue', resume, { once: true });
      });
      this.check();
    }
    // The codec may dequeue inputs without producing output (lookahead).
    // Bound that ledger too, without waiting indefinitely for a delayed GOP.
    if (this.pending.length >= KEYFRAME_INTERVAL_FRAMES) await this.drain();
    const duration = Math.max(1, Math.round(delayMs));
    if (!Number.isSafeInteger((this.elapsed + duration) * 1000) || delayMs <= 0) {
      throw new Error('视频编码帧顺序或数据错误。');
    }
    const key = this.submitted % KEYFRAME_INTERVAL_FRAMES === 0;
    const frame = new VideoFrame(this.canvas, { timestamp: this.elapsed * 1000, duration: duration * 1000 });
    // Register before encode: some implementations deliver output synchronously.
    this.pending.push({ start: this.elapsed, duration, key });
    this.elapsed += duration;
    this.submitted++;
    try {
      this.encoder.encode(frame, { keyFrame: key });
      this.check();
    } finally {
      frame.close();
    }
  }

  protected async drain() {
    this.check();
    await this.encoder.flush();
    this.check();
    if (this.pending.length || this.count !== this.submitted) throw new Error('视频编码帧数不匹配。');
  }

  protected async finishStream(expected: number) {
    await this.drain();
    return this.mux(expected);
  }

  protected mux(expected: number) {
    this.check();
    if (!expected || this.submitted !== expected || this.count !== expected) throw new Error('视频编码帧数不匹配。');
    if (this.format === 'mp4') {
      if (!this.config) throw new Error('缺少 MP4 解码参数。');
      return mp4(this.canvas.width, this.canvas.height, this.config, this.samples);
    }
    return webm(this.canvas.width, this.canvas.height, this.elapsed, this.clusters);
  }

  close() {
    if (this.closed) return;
    this.closed = true;
    this.wakeDequeue?.();
    this.pending.length = 0;
    if (this.encoder.state !== 'closed') this.encoder.close();
  }
}

export class ScheduledVideoStream extends ScheduledEncoderSession<VideoFormat> {
  add(delayMs: number) {
    return this.submit(delayMs);
  }

  finish(expected: number) {
    return this.finishStream(expected);
  }
}

/** The workspace's MP4 caller still consumes a synchronous Blob. */
export class ScheduledVideoEncoder<Format extends VideoFormat = 'mp4'> extends ScheduledEncoderSession<Format> {
  async add(delayMs: number) {
    await this.submit(delayMs);
    if (this.format === 'mp4') await this.drain();
  }

  finish(expected: number): Format extends 'mp4' ? Blob : Promise<Blob>;
  finish(expected: number) {
    return this.format === 'mp4' ? this.mux(expected) : this.finishStream(expected);
  }
}
