class ByteWriter {
  private buffer: Uint8Array;
  private offset = 0;

  constructor(initialCapacity = 4096) {
    this.buffer = new Uint8Array(Math.max(64, initialCapacity));
  }

  private ensure(extra: number): void {
    const needed = this.offset + extra;
    if (needed <= this.buffer.length) return;
    let nextCap = this.buffer.length;
    while (nextCap < needed) nextCap *= 2;
    const grown = new Uint8Array(nextCap);
    grown.set(this.buffer.subarray(0, this.offset), 0);
    this.buffer = grown;
  }

  push(...values: number[]): void {
    this.ensure(values.length);
    for (let i = 0; i < values.length; i += 1) {
      this.buffer[this.offset++] = values[i] & 0xff;
    }
  }

  pushByte(value: number): void {
    this.ensure(1);
    this.buffer[this.offset++] = value & 0xff;
  }

  pushText(value: string): void {
    this.ensure(value.length);
    for (let i = 0; i < value.length; i += 1) {
      this.buffer[this.offset++] = value.charCodeAt(i) & 0xff;
    }
  }

  pushU16(value: number): void {
    this.ensure(2);
    this.buffer[this.offset++] = value & 0xff;
    this.buffer[this.offset++] = (value >>> 8) & 0xff;
  }

  writeSubBlocks(data: Uint8Array): void {
    for (let pos = 0; pos < data.length; pos += 255) {
      const len = Math.min(255, data.length - pos);
      this.ensure(1 + len);
      this.buffer[this.offset++] = len;
      this.buffer.set(data.subarray(pos, pos + len), this.offset);
      this.offset += len;
    }
    this.pushByte(0);
  }

  toUint8Array(): Uint8Array<ArrayBuffer> {
    return this.buffer.slice(0, this.offset);
  }
}

/**
 * Small, dependency-free GIF89a encoder for deterministic viewer exports.
 * A single adaptive palette is built across all frames so contour gradients
 * retain their important colors without introducing per-frame palette flashes.
 */
export function encodeGif(frames: globalThis.ImageData[], delayMs: number | number[]): Uint8Array {
  if (frames.length === 0) throw new Error('没有可导出的画面');
  const width = frames[0].width;
  const height = frames[0].height;
  if (!width || !height) throw new Error('导出画面尺寸无效');
  if (frames.some((frame) => frame.width !== width || frame.height !== height))
    throw new Error('导出画面尺寸不一致');
  const durations = typeof delayMs === 'number' ? frames.map(() => delayMs) : delayMs;
  if (
    durations.length !== frames.length ||
    durations.some((delay) => !Number.isFinite(delay) || delay <= 0)
  )
    throw new Error('GIF 帧时长必须与画面对应且为正数');

  const encoder = createGifStreamEncoder(buildPalette(frames));
  frames.forEach((frame, index) => encoder.add(frame, durations[index]));
  return encoder.finish();
}

// A capture stream has no access to future pixels. Use the first frame's
// global table, then local tables when a later frame needs different colours.
// Only the encoded sub-blocks, palette and reusable scratch survive add().
export function createGifStreamEncoder(fixedPalette?: PaletteColor[]) {
  const writer = new ByteWriter();
  const lzwTable = new Int32Array(4096 * 256);
  const paletteLookup = new Int16Array(32 * 32 * 32).fill(-1);
  let globalPalette: PaletteColor[] | undefined;
  let indices: Uint8Array;
  let width = 0;
  let height = 0;
  let finished = false;

  function add(frame: globalThis.ImageData, delayMs: number) {
    if (finished) throw new Error('GIF 编码已结束');
    if (!Number.isFinite(delayMs) || delayMs <= 0) throw new Error('GIF 帧时长必须与画面对应且为正数');
    if (!frame.width || !frame.height) throw new Error('导出画面尺寸无效');
    const palette = fixedPalette ?? buildPalette([frame]);
    if (!globalPalette) {
      globalPalette = palette;
      width = frame.width;
      height = frame.height;
      indices = new Uint8Array(width * height);
      writer.pushText('GIF89a');
      writer.pushU16(width);
      writer.pushU16(height);
      writer.push(0xf7, 0, 0);
      for (const color of globalPalette) writer.push(...color);
      writer.push(0x21, 0xff, 0x0b);
      writer.pushText('NETSCAPE2.0');
      writer.push(3, 1, 0, 0, 0);
    } else if (frame.width !== width || frame.height !== height) {
      throw new Error('导出画面尺寸不一致');
    } else if (!fixedPalette) {
      paletteLookup.fill(-1);
    }
    const local = palette !== globalPalette && palette.some((color, index) =>
      color.some((channel, axis) => channel !== globalPalette![index][axis]));
    for (let pixel = 0, source = 0; pixel < indices.length; pixel += 1, source += 4) {
      const red = frame.data[source] >> 3;
      const green = frame.data[source + 1] >> 3;
      const blue = frame.data[source + 2] >> 3;
      const bin = (red << 10) | (green << 5) | blue;
      if (paletteLookup[bin] < 0) {
        paletteLookup[bin] = nearestColor(palette, red * 8 + 4, green * 8 + 4, blue * 8 + 4);
      }
      indices[pixel] = paletteLookup[bin];
    }
    const compressed = lzwEncode(indices, lzwTable);
    let remaining = Math.max(1, Math.round(delayMs / 10));
    while (remaining > 0) {
      const delay = Math.min(65535, remaining);
      writer.push(0x21, 0xf9, 4, 0x04, delay & 0xff, delay >>> 8, 0, 0);
      writer.push(0x2c, 0, 0, 0, 0);
      writer.pushU16(width);
      writer.pushU16(height);
      writer.pushByte(local ? 0x87 : 0);
      if (local) for (const color of palette) writer.push(...color);
      writer.pushByte(8); // minimum code size for a 256-color palette
      writer.writeSubBlocks(compressed);
      remaining -= delay;
    }
  }
  function finish() {
    if (!globalPalette) throw new Error('没有可导出的画面');
    if (finished) throw new Error('GIF 编码已结束');
    finished = true;
    writer.pushByte(0x3b);
    return writer.toUint8Array();
  }
  return { add, finish };
}

type PaletteColor = [number, number, number];

function buildPalette(frames: globalThis.ImageData[]): PaletteColor[] {
  const bins = new Map<number, { count: number; red: number; green: number; blue: number }>();
  const totalPixels = frames.reduce((sum, frame) => sum + frame.width * frame.height, 0);
  // Keep palette analysis bounded for million-particle exports while still
  // sampling enough pixels to retain narrow contour bands.
  const sampleStep = Math.max(1, Math.ceil(totalPixels / 250_000));
  for (const frame of frames) {
    for (let source = 0; source < frame.data.length; source += 4 * sampleStep) {
      const red = frame.data[source];
      const green = frame.data[source + 1];
      const blue = frame.data[source + 2];
      const key = ((red >> 3) << 10) | ((green >> 3) << 5) | (blue >> 3);
      const bin = bins.get(key);
      if (bin) {
        bin.count += 1;
        bin.red += red;
        bin.green += green;
        bin.blue += blue;
      } else {
        bins.set(key, { count: 1, red, green, blue });
      }
    }
  }
  const colors = Array.from(bins.values())
    .sort((left, right) => right.count - left.count)
    .slice(0, 256)
    .map(
      (bin) =>
        [
          Math.round(bin.red / bin.count),
          Math.round(bin.green / bin.count),
          Math.round(bin.blue / bin.count),
        ] as PaletteColor
    );
  while (colors.length < 256) colors.push(colors[colors.length - 1] ?? [0, 0, 0]);
  return colors;
}

function nearestColor(palette: PaletteColor[], r: number, g: number, b: number): number {
  let best = 0;
  let bestDistance = Infinity;
  for (let index = 0; index < palette.length; index++) {
    const color = palette[index];
    const dr = r - color[0], dg = g - color[1], db = b - color[2];
    const distance = dr * dr + dg * dg + db * db;
    if (distance < bestDistance) {
      bestDistance = distance;
      best = index;
      if (!distance) break;
    }
  }
  return best;
}

export function lzwEncode(
  indices: Uint8Array,
  sharedTable?: Int32Array
): Uint8Array {
  const CLEAR_CODE = 1 << 8; // 256
  const EOI_CODE = CLEAR_CODE + 1; // 257
  const FIRST_CODE = CLEAR_CODE + 2; // 258
  const MAX_DICT_CODE = 1 << 12; // 4096

  const out = new ByteWriter(Math.max(256, Math.min(indices.length + 64, 65536)));
  const table = sharedTable && sharedTable.length >= MAX_DICT_CODE * 256
    ? sharedTable
    : new Int32Array(MAX_DICT_CODE * 256);
  table.fill(-1);

  let codeSize = 9;
  let nextCode = FIRST_CODE;
  let bitBuffer = 0;
  let bitCount = 0;

  const writeCode = (code: number, width: number) => {
    bitBuffer |= code << bitCount;
    bitCount += width;
    while (bitCount >= 8) {
      out.pushByte(bitBuffer & 0xff);
      bitBuffer >>>= 8;
      bitCount -= 8;
    }
  };

  writeCode(CLEAR_CODE, codeSize);
  if (indices.length === 0) {
    writeCode(EOI_CODE, codeSize);
    if (bitCount > 0) out.pushByte(bitBuffer & 0xff);
    return out.toUint8Array();
  }

  const emitPrefix = (code: number) => {
    writeCode(code, codeSize);
    if (nextCode === (1 << codeSize) && codeSize < 12) {
      codeSize += 1;
    }
  };

  let prefix = indices[0];
  for (let i = 1; i < indices.length; i += 1) {
    const k = indices[i];
    const slot = (prefix << 8) | k;
    const hit = table[slot];
    if (hit !== -1) {
      prefix = hit;
      continue;
    }
    emitPrefix(prefix);
    if (nextCode < MAX_DICT_CODE) {
      table[slot] = nextCode;
      nextCode += 1;
    } else {
      writeCode(CLEAR_CODE, codeSize);
      table.fill(-1);
      nextCode = FIRST_CODE;
      codeSize = 9;
    }
    prefix = k;
  }

  emitPrefix(prefix);
  writeCode(EOI_CODE, codeSize);
  if (bitCount > 0) {
    out.pushByte(bitBuffer & 0xff);
  }
  return out.toUint8Array();
}
