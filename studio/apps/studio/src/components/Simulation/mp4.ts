// ISO BMFF, one AVC track, one contiguous chunk. Baseline AVC has no B
// frames, so decode and presentation times share the same millisecond clock.
function words(values: number[]) {
  const view = new DataView(new ArrayBuffer(values.length * 4));
  values.forEach((value, i) => {
    if (!Number.isSafeInteger(value) || value < 0 || value > 0xffffffff)
      throw new Error('MP4 文件大小或时长超出限制。');
    view.setUint32(i * 4, value);
  });
  return view;
}

function box(type: string, ...parts: BlobPart[]) {
  const body = new Blob(parts);
  return new Blob([words([8 + body.size]), type, body]);
}

function full(type: string, ...parts: BlobPart[]) {
  return box(type, words([0]), ...parts);
}

export interface VideoSample {
  data: Uint8Array<ArrayBuffer>;
  key: boolean;
  duration: number;
}

export function mp4(width: number, height: number, config: Uint8Array<ArrayBuffer>, samples: VideoSample[]) {
  const ftyp = box('ftyp', 'isom', words([512]), 'isomiso2avc1mp41');
  const mdat = box('mdat', new Blob(samples.map(s => s.data)));
  const duration = samples.reduce((sum, s) => sum + s.duration, 0);
  const clock = words([0, 0, 1000, duration]);
  const matrix = words([65536, 0, 0, 0, 65536, 0, 0, 0, 0x40000000]);
  const mvhd = full('mvhd', clock, words([65536, 0x01000000, 0, 0]), matrix, new Uint8Array(24), words([2]));
  const tkhd = box('tkhd', words([7, 0, 0, 1, 0, duration, 0, 0, 0, 0]), matrix,
    words([width * 65536, height * 65536]));
  const mdhd = full('mdhd', clock, words([0x55c40000])); // und
  const hdlr = full('hdlr', words([0]), 'vide', new Uint8Array(12), 'Video\0');
  const vmhd = box('vmhd', words([1, 0, 0]));
  const dinf = box('dinf', full('dref', words([1]), box('url ', words([1]))));
  const avc1 = box('avc1', words([0, 1, 0, 0, 0, 0, width * 65536 + height, 72 * 65536, 72 * 65536, 0]),
    new Uint8Array([0, 1]), new Uint8Array(32), words([0x0018ffff]), box('avcC', config));
  const keys = samples.flatMap((s, i) => s.key ? [i + 1] : []);
  const stbl = box('stbl',
    full('stsd', words([1]), avc1),
    full('stts', words([samples.length, ...samples.flatMap(s => [1, s.duration])])),
    full('stss', words([keys.length, ...keys])),
    full('stsc', words([1, 1, samples.length, 1])),
    full('stsz', words([0, samples.length, ...samples.map(s => s.data.byteLength)])),
    full('stco', words([1, ftyp.size + 8])));
  const mdia = box('mdia', mdhd, hdlr, box('minf', vmhd, dinf, stbl));
  const moov = box('moov', mvhd, box('trak', tkhd, mdia));
  return new Blob([ftyp, mdat, moov], { type: 'video/mp4' });
}
