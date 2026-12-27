import { describe, expect, it } from 'vitest';
import { createGifStreamEncoder, encodeGif } from './gifEncoder';

function frameDelays(bytes: Uint8Array): number[] {
  let offset = 13 + (bytes[10] & 128 ? 3 * (1 << ((bytes[10] & 7) + 1)) : 0);
  const delays: number[] = [];
  const blocks = () => {
    while (bytes[offset]) offset += bytes[offset] + 1;
    offset++;
  };
  while (offset < bytes.length) {
    const marker = bytes[offset++];
    if (marker === 0x3b) return delays;
    if (marker === 0x21) {
      if (bytes[offset++] === 0xf9) {
        delays.push(bytes[offset + 2] + 256 * bytes[offset + 3]);
        offset += 6;
      } else blocks();
    } else if (marker === 0x2c) {
      const packed = bytes[offset + 8];
      offset += 9;
      if (packed & 128) offset += 3 * (1 << ((packed & 7) + 1));
      offset++;
      blocks();
    } else throw new Error('Invalid GIF block');
  }
  throw new Error('Missing GIF trailer');
}

describe('GIF export encoder', () => {
  it('writes a looping GIF with a stable palette and frame timing', () => {
    const image = (data: number[]) =>
      ({ width: 2, height: 1, data: new Uint8ClampedArray(data) }) as globalThis.ImageData;
    const first = image([255, 0, 0, 255, 0, 255, 0, 255]);
    const second = image([0, 0, 255, 255, 255, 255, 255, 255]);
    const output = encodeGif([first, second], 100);
    expect(new TextDecoder().decode(output.slice(0, 6))).toBe('GIF89a');
    expect(new TextDecoder().decode(output)).toContain('NETSCAPE2.0');
    expect(output[output.length - 1]).toBe(0x3b);
    expect(frameDelays(output)).toEqual([10, 10]);
  });

  it('writes distinct physical frame durations and preserves long holds across the GIF16-bit limit', () => {
    const image = {
      width: 1,
      height: 1,
      data: new Uint8ClampedArray([255, 0, 0, 255]),
    } as ImageData;
    expect(frameDelays(encodeGif([image, image, image], [20, 100, 180]))).toEqual([2, 10, 18]);
    const long = frameDelays(encodeGif([image], [700_000]));
    expect(long).toEqual([65535, 4465]);
    expect(long.reduce((sum, delay) => sum + delay, 0) * 10).toBe(700_000);
  });

  it('rejects mismatched or invalid durations rather than corrupting the container', () => {
    const image = { width: 1, height: 1, data: new Uint8ClampedArray(4) } as ImageData;
    expect(() => encodeGif([image], [])).toThrow('帧时长');
    expect(() => encodeGif([image], [Number.POSITIVE_INFINITY])).toThrow('帧时长');
    const stream = createGifStreamEncoder();
    expect(() => stream.finish()).toThrow('没有可导出的画面');
    expect(() => stream.add(image, 0)).toThrow('帧时长');
    stream.add(image, 40);
    expect(() => stream.add({ ...image, width: 2 }, 40)).toThrow('尺寸不一致');
    stream.finish();
    expect(() => stream.add(image, 40)).toThrow('结束');
  });

  it('compresses with 9..12-bit variable-length LZW + 4096 Clear Code reset and decodes pixel-for-pixel losslessly', () => {
    // Independent standard GIF89a LZW + container decoder for full round-trip verification
    function decodeGifFrames(gif: Uint8Array): {
      width: number;
      height: number;
      framesRgba: Uint8Array[];
    } {
      const view = new DataView(gif.buffer, gif.byteOffset, gif.byteLength);
      const width = view.getUint16(6, true);
      const height = view.getUint16(8, true);
      const gctFlag = (gif[10] & 0x80) !== 0;
      const gctSize = gctFlag ? 1 << ((gif[10] & 0x07) + 1) : 0;
      const palette: Array<[number, number, number]> = [];
      let offset = 13;
      for (let i = 0; i < gctSize; i += 1) {
        palette.push([gif[offset], gif[offset + 1], gif[offset + 2]]);
        offset += 3;
      }

      const decodeLzw = (minCodeSize: number, stream: Uint8Array, pixelCount: number): Uint8Array => {
        const clearCode = 1 << minCodeSize;
        const eoiCode = clearCode + 1;
        let codeSize = minCodeSize + 1;
        let dict: Uint8Array[] = [];
        const resetDict = () => {
          dict = Array.from({ length: clearCode + 2 }, (_, i) =>
            i < clearCode ? new Uint8Array([i]) : new Uint8Array(0)
          );
          codeSize = minCodeSize + 1;
        };
        resetDict();

        let bitPos = 0;
        const readCode = (): number | null => {
          if (bitPos + codeSize > stream.length * 8) return null;
          let value = 0;
          for (let b = 0; b < codeSize; b += 1) {
            const byteIdx = (bitPos + b) >> 3;
            const bitIdx = (bitPos + b) & 7;
            if ((stream[byteIdx] & (1 << bitIdx)) !== 0) {
              value |= 1 << b;
            }
          }
          bitPos += codeSize;
          return value;
        };

        const out = new Uint8Array(pixelCount);
        let outPos = 0;
        let prevEntry: Uint8Array | null = null;

        while (true) {
          const code = readCode();
          if (code === null || code === eoiCode) break;
          if (code === clearCode) {
            resetDict();
            prevEntry = null;
            continue;
          }
          let entry: Uint8Array;
          if (code < dict.length) {
            entry = dict[code];
          } else if (code === dict.length && prevEntry !== null) {
            entry = new Uint8Array(prevEntry.length + 1);
            entry.set(prevEntry, 0);
            entry[prevEntry.length] = prevEntry[0];
          } else {
            throw new Error(`Invalid LZW code ${code} (dict=${dict.length}, codeSize=${codeSize})`);
          }

          out.set(entry, outPos);
          outPos += entry.length;

          if (prevEntry !== null && dict.length < 4096) {
            const combined = new Uint8Array(prevEntry.length + 1);
            combined.set(prevEntry, 0);
            combined[prevEntry.length] = entry[0];
            dict.push(combined);
            if (dict.length === (1 << codeSize) && codeSize < 12) {
              codeSize += 1;
            }
          }
          prevEntry = entry;
        }
        expect(outPos).toBe(pixelCount);
        return out;
      };

      const framesRgba: Uint8Array[] = [];
      while (offset < gif.length) {
        const marker = gif[offset++];
        if (marker === 0x3b) break;
        if (marker === 0x21) {
          offset += 1; // extension label
          while (gif[offset] > 0) offset += gif[offset] + 1;
          offset += 1;
        } else if (marker === 0x2c) {
          const fw = view.getUint16(offset + 4, true);
          const fh = view.getUint16(offset + 6, true);
          const packed = gif[offset + 8];
          offset += 9;
          const colors = packed & 128 ? [] : palette;
          if (packed & 0x80) {
            const localCount = 1 << ((packed & 7) + 1);
            for (let i = 0; i < localCount; i++) {
              colors.push([gif[offset], gif[offset + 1], gif[offset + 2]]);
              offset += 3;
            }
          }
          const minCodeSize = gif[offset++];
          const chunks: Uint8Array[] = [];
          let totalBytes = 0;
          while (gif[offset] > 0) {
            const len = gif[offset];
            chunks.push(gif.subarray(offset + 1, offset + 1 + len));
            totalBytes += len;
            offset += 1 + len;
          }
          offset += 1;
          const merged = new Uint8Array(totalBytes);
          let cursor = 0;
          for (const c of chunks) {
            merged.set(c, cursor);
            cursor += c.length;
          }
          const indices = decodeLzw(minCodeSize, merged, fw * fh);
          const rgba = new Uint8Array(fw * fh * 4);
          for (let p = 0; p < indices.length; p += 1) {
            const [r, g, b] = colors[indices[p]];
            rgba[p * 4] = r;
            rgba[p * 4 + 1] = g;
            rgba[p * 4 + 2] = b;
            rgba[p * 4 + 3] = 255;
          }
          framesRgba.push(rgba);
        }
      }
      return { width, height, framesRgba };
    }

    // 1. Solid-color large canvas (320x240 = 76,800 pixels): high compression ratio + exact round-trip
    const solidW = 320;
    const solidH = 240;
    const solidData = new Uint8ClampedArray(solidW * solidH * 4);
    for (let i = 0; i < solidData.length; i += 4) {
      solidData[i] = 24;
      solidData[i + 1] = 116;
      solidData[i + 2] = 205;
      solidData[i + 3] = 255;
    }
    const solidGif = encodeGif([{ width: solidW, height: solidH, data: solidData } as ImageData], 80);
    // 76,800 raw pixels must compress below 2.5 KB (including 768-byte global palette!)
    expect(solidGif.byteLength).toBeLessThan(2500);
    const decodedSolid = decodeGifFrames(solidGif);
    expect(decodedSolid.width).toBe(solidW);
    expect(decodedSolid.height).toBe(solidH);
    expect(Array.from(decodedSolid.framesRgba[0])).toEqual(Array.from(solidData));

    // 2. High-entropy multi-color pattern exceeding 4096 LZW dictionary entries (forces 12-bit Clear Code reset)
    const richW = 200;
    const richH = 120; // 24,000 pixels with 64 distinct exact RGB colors
    const richData = new Uint8ClampedArray(richW * richH * 4);
    for (let p = 0; p < richW * richH; p += 1) {
      // Pseudo-random sequence over 64 5-bit-quantization-aligned colors so palette lookup is 1:1 exact
      const c = ((p * 73 + ((p >> 3) * 19) + ((p >> 7) * 41)) & 63);
      const r = ((c & 3) * 64) + 20;
      const g = (((c >> 2) & 3) * 64) + 20;
      const b = (((c >> 4) & 3) * 64) + 20;
      richData[p * 4] = r;
      richData[p * 4 + 1] = g;
      richData[p * 4 + 2] = b;
      richData[p * 4 + 3] = 255;
    }
    const richGif = encodeGif([{ width: richW, height: richH, data: richData } as ImageData], 100);
    const decodedRich = decodeGifFrames(richGif);
    expect(decodedRich.framesRgba).toHaveLength(1);
    expect(Buffer.from(decodedRich.framesRgba[0]).equals(Buffer.from(richData))).toBe(true);

    // Reusing a single readback allocation must not change earlier frames.
    const stream = createGifStreamEncoder();
    const image = { width: richW, height: richH, data: richData } as ImageData;
    const first = Buffer.from(richData);
    stream.add(image, 70);
    richData.fill(255);
    stream.add(image, 700_000);
    richData.fill(0);
    const encoded = stream.finish();
    expect(frameDelays(encoded)).toEqual([7, 65535, 4465]);
    const decoded = decodeGifFrames(encoded);
    expect(first.equals(decoded.framesRgba[0])).toBe(true);
    expect(decoded.framesRgba[1].every((v) => v === 255)).toBe(true);
    expect(Buffer.from(decoded.framesRgba[2]).equals(decoded.framesRgba[1])).toBe(true);
  });
});
