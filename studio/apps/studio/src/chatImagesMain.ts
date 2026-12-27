import { app, ipcMain, Menu, protocol, shell, type BrowserWindow, type IpcMainInvokeEvent } from 'electron';
import { randomUUID } from 'node:crypto';
import { createReadStream } from 'node:fs';
import fs from 'node:fs/promises';
import path from 'node:path';
import { Readable } from 'node:stream';
import type { ChatImageFile } from './chatImages';

export const MEDIA_PROTOCOL_SCHEME = 'particraft-media';

const imageTypes: Record<string, string> = {
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.jpeg': 'image/jpeg',
  '.gif': 'image/gif',
  '.webp': 'image/webp',
  '.bmp': 'image/bmp',
  '.svg': 'image/svg+xml',
};

const videoTypes: Record<string, string> = {
  '.mp4': 'video/mp4',
  '.m4v': 'video/mp4',
  '.webm': 'video/webm',
  '.mov': 'video/quicktime',
  '.ogv': 'video/ogg',
  '.ogg': 'video/ogg',
};

const mediaTypes: Record<string, string> = {
  ...imageTypes,
  ...videoTypes,
};

const MAX_MEDIA_TOKENS = 512;
const MEDIA_TOKEN_TTL_MS = 24 * 60 * 60 * 1000;
const mediaTokens = new Map<string, { target: string; mimeType: string; expiresAt: number }>();
let mediaProtocolRegistered = false;

export function registerMediaProtocolScheme() {
  try {
    protocol.registerSchemesAsPrivileged([
      {
        scheme: MEDIA_PROTOCOL_SCHEME,
        privileges: {
          standard: true,
          secure: true,
          supportFetchAPI: true,
          stream: true,
        },
      },
    ]);
  } catch {
    // Scheme may already be registered in tests or re-entrancy.
  }
}

function issueMediaToken(target: string, mimeType: string): string {
  const now = Date.now();
  for (const [key, entry] of mediaTokens.entries()) {
    if (entry.expiresAt <= now) mediaTokens.delete(key);
  }
  while (mediaTokens.size >= MAX_MEDIA_TOKENS) {
    const oldest = mediaTokens.keys().next().value;
    if (oldest === undefined) break;
    mediaTokens.delete(oldest);
  }
  const token = randomUUID();
  mediaTokens.set(token, { target, mimeType, expiresAt: now + MEDIA_TOKEN_TTL_MS });
  return `${MEDIA_PROTOCOL_SCHEME}://artifact/${token}`;
}

function parseRangeHeader(
  rangeHeader: string | null,
  fileSize: number
): { start: number; end: number } | 'invalid' | null {
  if (!rangeHeader) return null;
  const match = /^bytes=(\d*)-(\d*)$/i.exec(rangeHeader.trim());
  if (!match) return 'invalid';
  const [, rawStart, rawEnd] = match;
  if (!rawStart && !rawEnd) return 'invalid';
  let start: number;
  let end: number;
  if (!rawStart) {
    const suffixLength = Number.parseInt(rawEnd, 10);
    if (!Number.isFinite(suffixLength) || suffixLength <= 0) return 'invalid';
    start = Math.max(0, fileSize - suffixLength);
    end = fileSize - 1;
  } else {
    start = Number.parseInt(rawStart, 10);
    end = rawEnd ? Number.parseInt(rawEnd, 10) : fileSize - 1;
  }
  if (
    !Number.isFinite(start) ||
    !Number.isFinite(end) ||
    start < 0 ||
    start >= fileSize ||
    end < start
  ) {
    return 'invalid';
  }
  return { start, end: Math.min(end, fileSize - 1) };
}

function ensureMediaProtocolHandler() {
  if (mediaProtocolRegistered || typeof protocol?.handle !== 'function') return;
  mediaProtocolRegistered = true;
  const install = () => {
    try {
      protocol.handle(MEDIA_PROTOCOL_SCHEME, async (request) => {
        try {
          const parsed = new URL(request.url);
          if (parsed.hostname !== 'artifact') {
            return new Response('Not Found', { status: 404 });
          }
          const token = parsed.pathname.replace(/^\/+/, '');
          const entry = mediaTokens.get(token);
          if (!entry || entry.expiresAt <= Date.now()) {
            if (entry) mediaTokens.delete(token);
            return new Response('Not Found', { status: 404 });
          }
          const info = await fs.lstat(entry.target);
          if (!info.isFile()) {
            return new Response('Not Found', { status: 404 });
          }
          const fileSize = info.size;
          const range = parseRangeHeader(request.headers.get('range'), fileSize);
          if (range === 'invalid') {
            return new Response('Range Not Satisfiable', {
              status: 416,
              headers: { 'Content-Range': `bytes */${fileSize}` },
            });
          }
          const baseHeaders: Record<string, string> = {
            'Content-Type': entry.mimeType,
            'Accept-Ranges': 'bytes',
            'Cache-Control': 'private, max-age=300',
          };
          if (range) {
            const chunkSize = range.end - range.start + 1;
            const stream = createReadStream(entry.target, { start: range.start, end: range.end });
            return new Response(Readable.toWeb(stream) as ReadableStream, {
              status: 206,
              headers: {
                ...baseHeaders,
                'Content-Range': `bytes ${range.start}-${range.end}/${fileSize}`,
                'Content-Length': String(chunkSize),
              },
            });
          }
          const stream = createReadStream(entry.target);
          return new Response(Readable.toWeb(stream) as ReadableStream, {
            status: 200,
            headers: {
              ...baseHeaders,
              'Content-Length': String(fileSize),
            },
          });
        } catch {
          return new Response('Not Found', { status: 404 });
        }
      });
    } catch {
      // Ignore if already registered.
    }
  };
  if (app?.isReady?.()) {
    install();
  } else if (typeof app?.whenReady === 'function') {
    void app.whenReady().then(install);
  }
}

/** Local image/video bytes share the existing conversation-artifact authority. */
export function registerChatImages(
  resolveArtifact: (directory: string, sessionId: string, filePath: string) => string,
  authorize: (event: IpcMainInvokeEvent) => BrowserWindow,
  locale: () => string
) {
  ensureMediaProtocolHandler();
  const resolveWithMap = (
    file: ChatImageFile,
    allowed: Record<string, string>,
    unsupportedMessage: string
  ) => {
    if (
      !file ||
      ['directory', 'sessionId', 'filePath'].some(
        (key) =>
          typeof file[key as keyof ChatImageFile] !== 'string' || !file[key as keyof ChatImageFile]
      )
    )
      throw new Error('媒体文件不属于当前对话。');
    const target = resolveArtifact(file.directory, file.sessionId, file.filePath);
    const mimeType = allowed[path.extname(target).toLowerCase()];
    if (!mimeType) throw new Error(unsupportedMessage);
    return { target, mimeType };
  };
  const resolve = (file: ChatImageFile) =>
    resolveWithMap(file, imageTypes, '此文件不是支持的图片。');
  const resolveMedia = (file: ChatImageFile) =>
    resolveWithMap(file, mediaTypes, '此文件不是支持的图片或视频。');

  ipcMain.handle('chat-image:media-url', async (event, file: ChatImageFile) => {
    authorize(event);
    const { target, mimeType } = resolveMedia(file);
    const info = await fs.lstat(target);
    if (!info.isFile()) throw new Error('媒体文件不存在，无法在对话中预览。');
    const url = issueMediaToken(target, mimeType);
    return { url, mimeType, filePath: target };
  });

  ipcMain.handle('chat-image:read', async (event, file: ChatImageFile) => {
    authorize(event);
    const { target, mimeType } = resolve(file);
    const info = await fs.lstat(target);
    if (!info.isFile() || info.size > 50 * 1024 * 1024)
      throw new Error('图片不存在或过大，无法在对话中预览。');
    const handle = await fs.open(target, 'r');
    let bytes: Buffer;
    try {
      const opened = await handle.stat();
      if (opened.dev !== info.dev || opened.ino !== info.ino || resolve(file).target !== target)
        throw new Error('图片来源已变化，请重新选择。');
      bytes = await handle.readFile();
      if (bytes.length > 50 * 1024 * 1024) throw new Error('图片过大，无法在对话中预览。');
    } finally {
      await handle.close();
    }
    return { filePath: target, dataUrl: `data:${mimeType};base64,${bytes.toString('base64')}` };
  });
  ipcMain.handle(
    'chat-image:menu',
    async (event, request: { x: number; y: number; file?: ChatImageFile }) => {
      const window = authorize(event);
      const size = window.getContentBounds();
      const zoom = event.sender.getZoomFactor();
      if (
        !request ||
        !Number.isFinite(request.x) ||
        !Number.isFinite(request.y) ||
        request.x < 0 ||
        request.y < 0 ||
        request.x > size.width / zoom ||
        request.y > size.height / zoom
      )
        throw new Error('图片操作位置无效。');
      let target: string | undefined;
      if (request.file) {
        try {
          target = resolveMedia(request.file).target;
        } catch {
          /* Copy rendered pixels remains available. */
        }
      }
      const chinese = locale().toLowerCase().startsWith('zh');
      const traditional = /^zh[-_](?:tw|hk|hant)/i.test(locale());
      Menu.buildFromTemplate([
        {
          label: chinese ? (traditional ? '複製圖片' : '复制图片') : 'Copy image',
          click: () => {
            // Chromium copies the pixels actually under the pointer. No remote
            // download, arbitrary local path or renderer-supplied file read.
            if (!window.isDestroyed())
              window.webContents.copyImageAt(Math.round(request.x), Math.round(request.y));
          },
        },
        {
          label: chinese ? (traditional ? '在檔案總管中顯示' : '在文件夹中显示') : 'Show in folder',
          enabled: Boolean(target),
          click: () => {
            if (!request.file || !target) return;
            // Revalidate on selection; a replaced symlink or changed ownership
            // cannot turn an already-open menu into another file's authority.
            try {
              shell.showItemInFolder(resolveMedia(request.file).target);
            } catch {
              /* File no longer available. */
            }
          },
        },
      ]).popup({ window });
    }
  );
}
