const MiB = 1024 * 1024;
export const previewLimit = MiB;
export const envelopeLimit = 48 * MiB;

// Inspect intrinsic dimensions before handing untrusted compressed data to Chromium.
function dimensions(bytes: Uint8Array, mime: string) {
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.length);
  const tag = (i: number, n = 4) => String.fromCharCode(...bytes.subarray(i, i + n));
  const word = (i: number) => view.getUint16(i, true);
  const triple = (i: number) => word(i) + 65536 * view.getUint8(i + 2);
  if (
    mime === 'image/png' &&
    view.getUint32(0) === 0x89504e47 &&
    view.getUint32(4) === 0x0d0a1a0a &&
    view.getUint32(8) === 13 &&
    tag(12) === 'IHDR'
  )
    return [view.getUint32(16), view.getUint32(20)];
  if (mime === 'image/gif' && ['GIF87a', 'GIF89a'].includes(tag(0, 6))) return [word(6), word(8)];
  if (mime === 'image/webp' && tag(0) === 'RIFF' && tag(8) === 'WEBP') {
    if (tag(12) === 'VP8X') return [1 + triple(24), 1 + triple(27)];
    if (tag(12) === 'VP8L' && bytes[20] === 47)
      return [1 + (word(21) & 16383), 1 + ((view.getUint32(21, true) >>> 14) & 16383)];
    if (tag(12) === 'VP8 ' && triple(23) === 0x2a019d) return [word(26) & 16383, word(28) & 16383];
  }
  if (mime === 'image/jpeg' && view.getUint16(0) === 0xffd8) {
    let i = 2;
    while (bytes[i++] === 255) {
      while (bytes[i] === 255) i++;
      const marker = bytes[i++];
      const size = view.getUint16(i);
      if (size < 2 || i + size > bytes.length || marker === 0xda || marker === 0xd9) break;
      if ([0xc0, 0xc1, 0xc2].includes(marker) && size >= 8)
        return [view.getUint16(i + 5), view.getUint16(i + 3)];
      i += size;
    }
  }
  throw new Error();
}

export async function verifiedImage(
  text: string,
  item: { handle: string; byte_length: number },
  current: () => boolean
) {
  const bytes = new TextEncoder().encode(text);
  if (bytes.length !== item.byte_length || bytes.length > envelopeLimit) throw new Error();
  const hash = new Uint8Array(await crypto.subtle.digest('SHA-256', bytes));
  const digest = Array.from(hash, (b) => b.toString(16).padStart(2, '0')).join('');
  if (!current() || !item.handle.endsWith('/' + digest)) throw new Error();
  const { data, mimeType } = JSON.parse(text);
  if (typeof data !== 'string' || data.length > 4 * Math.ceil((32 * MiB) / 3) || data.length % 4)
    throw new Error();
  const raw = atob(data);
  if (raw.length > 32 * MiB || btoa(raw) !== data) throw new Error();
  const buffer = new Uint8Array(raw.length);
  for (let i = 0; i < raw.length; i++) buffer[i] = raw.charCodeAt(i);
  const [width, height] = dimensions(buffer, mimeType);
  if (!width || !height || width > 16384 || height > 16384 || width * height > 32 * MiB)
    throw new Error();
  const blob = new Blob([buffer], { type: mimeType });
  const bitmap = await createImageBitmap(blob);
  try {
    if (!current() || bitmap.width * bitmap.height !== width * height) throw new Error();
    return blob;
  } finally {
    bitmap.close();
  }
}
