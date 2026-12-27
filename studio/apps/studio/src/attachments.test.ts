import fs from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { storeAttachment, readStoredAttachmentImage } from './attachments';

describe('file attachment staging', () => {
  let root: string;
  beforeEach(async () => {
    root = await fs.mkdtemp(path.join(os.tmpdir(), 'mpm-attachment-test-'));
  });
  afterEach(async () => {
    const resolved = path.resolve(root);
    if (
      path.dirname(resolved) !== path.resolve(os.tmpdir()) ||
      !path.basename(resolved).startsWith('mpm-attachment-test-')
    )
      throw new Error('Unexpected attachment test cleanup target');
    await fs.rm(root, { recursive: true, force: true });
  });
  it('preserves binary bytes and Chinese names without allowing a destination path', async () => {
    const bytes = new Uint8Array([0, 255, 128, 42]);
    const stored = await storeAttachment(root, '../外部/山地 模型.stl', bytes);
    expect(path.relative(root, stored)).not.toMatch(/^\.\./);
    expect(path.basename(stored)).toBe('山地 模型.stl');
    expect(new Uint8Array(await fs.readFile(stored))).toEqual(bytes);
  });
  it('does not overwrite attachments with the same name', async () => {
    const a = await storeAttachment(root, 'model.obj', new Uint8Array([1]));
    const b = await storeAttachment(root, 'model.obj', new Uint8Array([2]));
    expect(a).not.toBe(b);
    expect((await fs.readFile(a))[0]).toBe(1);
  });
  it('rejects empty content and reserved paths', async () => {
    await expect(storeAttachment(root, 'model.obj', new Uint8Array())).rejects.toThrow();
    await expect(storeAttachment(root, 'NUL.stl', new Uint8Array([1]))).rejects.toThrow();
  });
  it('reads exactly the stored image bytes with the existing supported media type', async () => {
    const bytes = new Uint8Array([137, 80, 78, 71, 13, 10, 26, 10]);
    const stored = await storeAttachment(root, '预览.png', bytes);
    expect(await readStoredAttachmentImage(root, stored)).toEqual({
      filePath: await fs.realpath(stored),
      dataUrl: `data:image/png;base64,${Buffer.from(bytes).toString('base64')}`,
    });
  });
  it('rejects other stores and non-image own attachments', async () => {
    const image = await storeAttachment(root, 'source.png', new Uint8Array([1]));
    const otherRoot = path.join(root, 'different-store');
    await fs.mkdir(otherRoot);
    await expect(readStoredAttachmentImage(otherRoot, image)).rejects.toThrow('不属于');
    const text = await storeAttachment(root, 'secret.txt', new Uint8Array([1]));
    await expect(readStoredAttachmentImage(root, text)).rejects.toThrow('不是支持');
  });
  it('rejects missing, emptied, and oversized stored images before reading their bytes', async () => {
    const stored = await storeAttachment(root, 'large.png', new Uint8Array([1]));
    await fs.truncate(stored, 50 * 1024 * 1024 + 1);
    await expect(readStoredAttachmentImage(root, stored)).rejects.toThrow('50MB');
    await fs.truncate(stored, 0);
    await expect(readStoredAttachmentImage(root, stored)).rejects.toThrow('为空');
    await expect(readStoredAttachmentImage(root, path.join(root, 'missing.png'))).rejects.toThrow();
  });
});
