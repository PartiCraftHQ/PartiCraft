import { createHash, randomUUID } from 'node:crypto';
import { createReadStream, existsSync, renameSync, rmSync, writeFileSync } from 'node:fs';
import { lstat, mkdir, open, rename, rm } from 'node:fs/promises';
import path from 'node:path';
import { type Component, VerificationError } from './updateManifest';

export function atomicWrite(file: string, data: string | Buffer) {
  const temp = file + '.' + randomUUID() + '.tmp';
  try {
    writeFileSync(temp, data, { flag: 'wx' });
    renameSync(temp, file);
  } finally {
    rmSync(temp, { force: true });
  }
}

export type AssetRequest = (name: string, offset?: number) => Promise<Response | null>;

export function assetRequest(
  bases: string[],
  trustedCDN: ReadonlySet<string>,
  request: typeof fetch = globalThis.fetch
): AssetRequest {
  return async (name, offset) => {
    let failed = false;
    for (const base of bases) {
      const signal = AbortSignal.timeout(offset === undefined ? 12000 : 15 * 60 * 1000);
      const initial = new URL(name, base);
      let url = initial;
      try {
        for (let redirects = 0; redirects <= 5; redirects++) {
          if (
            url.protocol !== 'https:' ||
            url.username ||
            url.password ||
            (url.href !== initial.href && !trustedCDN.has(url.origin))
          ) {
            throw new VerificationError();
          }
          const response = await request(url.href, {
            redirect: 'manual',
            signal,
            credentials: 'omit',
            headers: offset ? { Range: 'bytes=' + offset + '-' } : {},
          });
          if (response.url && response.url !== url.href) {
            await response.body?.cancel();
            throw new VerificationError();
          }
          if (response.status === 200 || (offset && response.status === 206)) return response;
          await response.body?.cancel();
          if (response.status === 404) break;
          const location = response.headers.get('location');
          if (
            ![301, 302, 303, 307, 308].includes(response.status) ||
            !location ||
            redirects === 5
          ) {
            throw new Error('Update asset unavailable');
          }
          url = new URL(location, url);
        }
      } catch (error) {
        if (error instanceof VerificationError) throw error;
        failed = true;
      }
    }
    if (failed) throw new Error('Update asset unavailable');
    return null;
  };
}

async function stream(
  response: Response,
  limit: number,
  consume: (chunk: Uint8Array) => Promise<void>
) {
  const reader = response.body?.getReader();
  if (!reader) throw new Error('Missing body');
  try {
    if (Number(response.headers.get('content-length')) > limit) throw new VerificationError();
    for (;;) {
      const { value, done } = await reader.read();
      if (done) return;
      limit -= value.byteLength;
      if (limit < 0) throw new VerificationError();
      await consume(value);
    }
  } finally {
    await reader.cancel().catch(() => {});
  }
}

export async function metadata(request: AssetRequest, name: string, limit: number) {
  const response = await request(name);
  if (!response) return undefined;
  const chunks: Uint8Array[] = [];
  await stream(response, limit, async (chunk) => {
    chunks.push(chunk);
  });
  return Buffer.concat(chunks);
}

export async function verifyFile(file: string, component: Component) {
  const info = await lstat(file);
  if (!info.isFile() || info.size !== component.size) throw new VerificationError();
  const hash = createHash('sha256');
  for await (const chunk of createReadStream(file)) hash.update(chunk);
  if (hash.digest('hex') !== component.sha256.toLowerCase()) throw new VerificationError();
}

export async function downloadComponent(
  dir: string,
  component: Component,
  request: AssetRequest,
  progress: (bytes: number) => void
) {
  await mkdir(dir, { recursive: true });
  const file = path.join(dir, component.name);
  if (existsSync(file)) {
    try {
      await verifyFile(file, component);
      progress(component.size);
      return file;
    } catch (error) {
      if (!(error instanceof VerificationError)) throw error;
      await rm(file);
    }
  }
  const part = file + '.part';
  const info = existsSync(part) ? await lstat(part) : null;
  if (info && (!info.isFile() || info.nlink !== 1)) throw new VerificationError();
  let received = info?.size ?? 0;
  if (received > component.size) {
    await rm(part);
    received = 0;
  }
  try {
    if (received < component.size) {
      const response = await request(component.name, received);
      if (!response) throw new Error('Missing update asset');
      if (response.status === 200) received = 0;
      else if (
        response.status !== 206 ||
        !received ||
        response.headers.get('content-range') !==
          'bytes ' + received + '-' + (component.size - 1) + '/' + component.size
      ) {
        await response.body?.cancel();
        throw new VerificationError();
      }
      const handle = await open(part, received ? 'a' : 'w');
      try {
        await stream(response, component.size - received, async (chunk) => {
          await handle.writeFile(chunk);
          received += chunk.byteLength;
          progress(received);
        });
      } finally {
        await handle.close();
      }
    }
    if (received !== component.size) throw new Error('Interrupted download');
    await verifyFile(part, component);
    await rename(part, file);
    return file;
  } catch (error) {
    // Keep only interrupted transfers for a subsequent Range request.
    if (error instanceof VerificationError) await rm(part, { force: true });
    throw error;
  }
}
