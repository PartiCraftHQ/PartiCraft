export const TARGET_WAV_SAMPLE_RATE = 16000;
export const WAV_HEADER_BYTES = 44;
export const WAV_NUM_CHANNELS = 1;
export const WAV_BITS_PER_SAMPLE = 16;

function writeAscii(view: DataView, offset: number, text: string): void {
  for (let i = 0; i < text.length; i += 1) {
    view.setUint8(offset + i, text.charCodeAt(i));
  }
}

function readAscii(view: DataView, offset: number, length: number): string {
  let out = '';
  for (let i = 0; i < length; i += 1) {
    out += String.fromCharCode(view.getUint8(offset + i));
  }
  return out;
}

/**
 * Deterministic linear-interpolation resampler for mono Float32 PCM buffers.
 * Ensures 16 kHz output even when hardware AudioContext opens at 44.1 kHz or 48 kHz
 * or when OfflineAudioContext is unavailable in a test runtime.
 */
export function resampleMonoLinear(
  samples: Float32Array,
  sourceSampleRate: number,
  targetSampleRate: number = TARGET_WAV_SAMPLE_RATE
): Float32Array {
  if (!Number.isFinite(sourceSampleRate) || sourceSampleRate <= 0) {
    throw new RangeError('sourceSampleRate must be a positive finite number.');
  }
  if (!Number.isFinite(targetSampleRate) || targetSampleRate <= 0) {
    throw new RangeError('targetSampleRate must be a positive finite number.');
  }
  if (samples.length === 0 || Math.abs(sourceSampleRate - targetSampleRate) < 1e-6) {
    return new Float32Array(samples);
  }
  const ratio = sourceSampleRate / targetSampleRate;
  const outputLength = Math.max(1, Math.round(samples.length / ratio));
  const resampled = new Float32Array(outputLength);
  for (let i = 0; i < outputLength; i += 1) {
    const srcPos = i * ratio;
    const leftIndex = Math.floor(srcPos);
    const rightIndex = Math.min(samples.length - 1, leftIndex + 1);
    const frac = srcPos - leftIndex;
    const left = samples[Math.min(samples.length - 1, leftIndex)] ?? 0;
    const right = samples[rightIndex] ?? left;
    resampled[i] = left + (right - left) * frac;
  }
  return resampled;
}

/** Mix an AudioBuffer with 1..N channels down to mono Float32 PCM. */
export function mixDownToMono(
  buffer: Pick<AudioBuffer, 'numberOfChannels' | 'length' | 'getChannelData'>
): Float32Array {
  const channels = Math.max(1, buffer.numberOfChannels);
  if (channels === 1) {
    return new Float32Array(buffer.getChannelData(0));
  }
  const mono = new Float32Array(buffer.length);
  for (let ch = 0; ch < channels; ch += 1) {
    const data = buffer.getChannelData(ch);
    for (let i = 0; i < buffer.length; i += 1) {
      mono[i] += data[i] / channels;
    }
  }
  return mono;
}

/**
 * Encode mono Float32 samples in [-1, 1] into a standard 44-byte RIFF WAVE
 * container with 16-bit Little-Endian PCM at `sampleRate` (default 16000 Hz).
 */
export function encodeMonoPcm16Wav(
  samples: Float32Array,
  sampleRate: number = TARGET_WAV_SAMPLE_RATE
): ArrayBuffer {
  if (!Number.isFinite(sampleRate) || sampleRate <= 0) {
    throw new RangeError('sampleRate must be a positive finite number.');
  }
  const intSampleRate = Math.round(sampleRate);
  const bytesPerSample = WAV_BITS_PER_SAMPLE / 8;
  const blockAlign = WAV_NUM_CHANNELS * bytesPerSample;
  const byteRate = intSampleRate * blockAlign;
  const dataByteLength = samples.length * bytesPerSample;
  const buffer = new ArrayBuffer(WAV_HEADER_BYTES + dataByteLength);
  const view = new DataView(buffer);

  writeAscii(view, 0, 'RIFF');
  view.setUint32(4, 36 + dataByteLength, true);
  writeAscii(view, 8, 'WAVE');
  writeAscii(view, 12, 'fmt ');
  view.setUint32(16, 16, true); // PCM fmt chunk size
  view.setUint16(20, 1, true); // AudioFormat = 1 (PCM)
  view.setUint16(22, WAV_NUM_CHANNELS, true);
  view.setUint32(24, intSampleRate, true);
  view.setUint32(28, byteRate, true);
  view.setUint16(32, blockAlign, true);
  view.setUint16(34, WAV_BITS_PER_SAMPLE, true);
  writeAscii(view, 36, 'data');
  view.setUint32(40, dataByteLength, true);

  let offset = WAV_HEADER_BYTES;
  for (let i = 0; i < samples.length; i += 1) {
    const raw = samples[i];
    const clamped = Number.isFinite(raw) ? Math.max(-1, Math.min(1, raw)) : 0;
    const quantized = clamped < 0 ? Math.round(clamped * 0x8000) : Math.round(clamped * 0x7fff);
    view.setInt16(offset, Math.max(-0x8000, Math.min(0x7fff, quantized)), true);
    offset += bytesPerSample;
  }
  return buffer;
}

/** Return true when `buffer` already has a canonical 44-byte mono PCM16 WAV header at `expectedSampleRate`. */
export function isPcm16MonoWav(
  buffer: ArrayBuffer,
  expectedSampleRate: number = TARGET_WAV_SAMPLE_RATE
): boolean {
  if (buffer.byteLength < WAV_HEADER_BYTES) return false;
  const view = new DataView(buffer);
  return (
    readAscii(view, 0, 4) === 'RIFF' &&
    readAscii(view, 8, 4) === 'WAVE' &&
    readAscii(view, 12, 4) === 'fmt ' &&
    view.getUint32(16, true) === 16 &&
    view.getUint16(20, true) === 1 &&
    view.getUint16(22, true) === WAV_NUM_CHANNELS &&
    view.getUint32(24, true) === Math.round(expectedSampleRate) &&
    view.getUint16(34, true) === WAV_BITS_PER_SAMPLE &&
    readAscii(view, 36, 4) === 'data'
  );
}

/**
 * Convert any browser-recorded audio Blob (e.g. `audio/webm`, `audio/ogg`, `audio/wav`)
 * into a standard 16 kHz, 16-bit Little-Endian mono PCM WAV Blob (`audio/wav`) using
 * Web Audio API without requiring external ffmpeg binaries.
 */
export async function convertRecordedBlobToWav16kMono(
  blob: Blob,
  targetSampleRate: number = TARGET_WAV_SAMPLE_RATE
): Promise<Blob> {
  const rawBuffer = await blob.arrayBuffer();
  if (rawBuffer.byteLength === 0) {
    throw new Error('Recorded audio buffer is empty.');
  }
  if (isPcm16MonoWav(rawBuffer, targetSampleRate)) {
    return new Blob([rawBuffer], { type: 'audio/wav' });
  }

  const AudioCtx =
    globalThis.AudioContext ??
    (globalThis as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
  if (typeof AudioCtx !== 'function') {
    throw new Error('Web Audio API AudioContext is unavailable in this environment.');
  }

  const decodeContext = new AudioCtx();
  let decoded: AudioBuffer;
  try {
    decoded = await decodeContext.decodeAudioData(rawBuffer.slice(0));
  } finally {
    await decodeContext.close().catch(() => {});
  }

  let monoSamples: Float32Array;
  const OfflineCtx =
    globalThis.OfflineAudioContext ??
    (globalThis as unknown as { webkitOfflineAudioContext?: typeof OfflineAudioContext })
      .webkitOfflineAudioContext;

  if (typeof OfflineCtx === 'function') {
    const duration =
      Number.isFinite(decoded.duration) && decoded.duration > 0
        ? decoded.duration
        : decoded.length / Math.max(1, decoded.sampleRate);
    const frameCount = Math.max(1, Math.ceil(duration * targetSampleRate));
    const offline = new OfflineCtx(WAV_NUM_CHANNELS, frameCount, targetSampleRate);
    const source = offline.createBufferSource();
    source.buffer = decoded;
    source.connect(offline.destination);
    source.start(0);
    const rendered = await offline.startRendering();
    monoSamples = new Float32Array(rendered.getChannelData(0));
  } else {
    monoSamples = resampleMonoLinear(mixDownToMono(decoded), decoded.sampleRate, targetSampleRate);
  }

  const wavBuffer = encodeMonoPcm16Wav(monoSamples, targetSampleRate);
  return new Blob([wavBuffer], { type: 'audio/wav' });
}
