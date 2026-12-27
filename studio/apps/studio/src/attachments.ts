import fs from 'node:fs/promises';
import path from 'node:path';

/** A renderer may supply file bytes, never a destination or an executable command. */
export async function storeAttachment(
  root: string,
  name: string,
  bytes: Uint8Array
): Promise<string> {
  if (
    !(bytes instanceof Uint8Array) ||
    bytes.byteLength === 0 ||
    bytes.byteLength > 50 * 1024 * 1024
  ) {
    throw new Error('附件为空或超过 50 MB');
  }
  if (typeof name !== 'string' || !name.trim()) throw new Error('附件缺少文件名');
  const filename = Array.from(path.basename(name.replaceAll('\\', '/')))
    .map((character) =>
      character.charCodeAt(0) < 32 || '<>:"|?*'.includes(character) ? '_' : character
    )
    .join('');
  if (
    !filename ||
    filename === '.' ||
    filename === '..' ||
    /^(con|prn|aux|nul|com\d|lpt\d)(\.|$)/i.test(filename)
  ) {
    throw new Error('附件文件名无效');
  }
  await fs.mkdir(root, { recursive: true });
  const directory = await fs.mkdtemp(path.join(root, 'file-'));
  const destination = path.join(directory, filename);
  await fs.writeFile(destination, bytes, { flag: 'wx' });
  return destination;
}

/** The paired reader accepts only immutable files inside this application's attachment store. */
export async function readStoredAttachmentImage(
  root: string,
  filePath: string
): Promise<{ filePath: string; dataUrl: string }> {
  if (typeof filePath !== 'string' || !filePath.trim()) throw new Error('图片附件路径无效。');
  const realRoot = await fs.realpath(root);
  const target = await fs.realpath(filePath);
  const relative = path.relative(realRoot, target);
  if (!relative || path.isAbsolute(relative) || relative.split(path.sep).includes('..'))
    throw new Error('图片不属于应用已保存的附件。');
  const types: Record<string, string> = {
    '.png': 'image/png',
    '.jpg': 'image/jpeg',
    '.jpeg': 'image/jpeg',
    '.gif': 'image/gif',
    '.webp': 'image/webp',
    '.bmp': 'image/bmp',
    '.svg': 'image/svg+xml',
  };
  const type = types[path.extname(target).toLowerCase()];
  if (!type) throw new Error('此附件不是支持的图片。');
  const info = await fs.lstat(target);
  if (!info.isFile() || info.size === 0 || info.size > 50 * 1024 * 1024)
    throw new Error('图片不存在、为空或超过50MB。');
  const handle = await fs.open(target, 'r');
  try {
    const opened = await handle.stat();
    if (
      opened.dev !== info.dev ||
      opened.ino !== info.ino ||
      (await fs.realpath(filePath)) !== target
    )
      throw new Error('图片附件来源已变化，请重新选择。');
    const bytes = await handle.readFile();
    if (bytes.length > 50 * 1024 * 1024) throw new Error('图片超过50MB。');
    return { filePath: target, dataUrl: `data:${type};base64,${bytes.toString('base64')}` };
  } finally {
    await handle.close();
  }
}
