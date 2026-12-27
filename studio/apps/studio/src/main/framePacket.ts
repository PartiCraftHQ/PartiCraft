import type { CadReply } from '../geometry/precisionCad';

// Exactly one response per request. Never retain pipe chunks or concatenate a
// whole packet. The payload starts at offset zero, independent of JSON padding.
export class FramePacket {
  private readonly header = Buffer.alloc(12);
  private meta?: Buffer;
  private payload?: Uint8Array<ArrayBuffer>;
  private received = 0;

  constructor(private readonly limit: number) {}

  push(chunk: Buffer): CadReply | undefined {
    let offset = 0;
    if (!this.meta) {
      offset = chunk.copy(this.header, this.received);
      this.received += offset;
      if (this.received < 12) return;
      if (this.header.toString('ascii', 0, 4) !== 'MPB1') throw new Error('结果帧协议头无效。');
      const meta = this.header.readUInt32LE(4);
      const size = this.header.readUInt32LE(8);
      if (!meta || meta > 16 * 1024 * 1024 || 12 + meta + size > this.limit) {
        throw new Error('结果帧体积超出限制。');
      }
      this.meta = Buffer.allocUnsafe(meta);
      this.payload = new Uint8Array(size);
    }
    const start = 12 + this.meta.length;
    if (this.received < start) {
      const count = chunk.copy(this.meta, this.received - 12, offset);
      this.received += count;
      offset += count;
      if (this.received < start) return;
    }
    const payload = this.payload!;
    payload.set(chunk.subarray(offset), this.received - start);
    this.received += chunk.length - offset;
    if (this.received < start + payload.length) return;
    const reply = JSON.parse(this.meta.toString('utf8')) as CadReply;
    if (reply.ok) {
      reply.binary = payload.buffer;
      reply.binaryMetadataBytes = this.meta.length;
    }
    return reply;
  }
}
