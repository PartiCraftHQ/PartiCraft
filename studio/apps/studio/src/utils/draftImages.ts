export interface DraftImage {
  id: string;
  dataUrl?: string;
  imagePath?: string;
  isLoading?: boolean;
  error?: string;
  persistenceError?: string;
}

/** The compressed bytes already used by the composer become an immutable attachment. */
export async function storeDraftImage(dataUrl: string, name = '粘贴图片'): Promise<string> {
  const match = /^data:(image\/[a-z0-9.+-]+);base64,([\s\S]+)$/i.exec(dataUrl);
  if (!match) throw new Error('图片内容无效，草稿尚未保存。');
  const extensions: Record<string, string> = {
    'image/png': 'png',
    'image/jpeg': 'jpg',
    'image/gif': 'gif',
    'image/webp': 'webp',
    'image/bmp': 'bmp',
    'image/svg+xml': 'svg',
  };
  const extension = extensions[match[1].toLowerCase()];
  if (!extension) throw new Error('不支持保存此图片格式。');
  const binary = atob(match[2]);
  const bytes = Uint8Array.from(binary, (character) => character.charCodeAt(0));
  const base = name.replace(/\.(?:png|jpe?g|gif|webp|bmp|svg)$/i, '');
  const path = await window.electron.storeFileAttachment(`${base}.${extension}`, bytes);
  if (!path?.trim()) throw new Error('图片草稿未保存。');
  return path;
}

/** Metadata only: base64 pixels never enter localStorage. */
export function encodeDraftImages<T extends DraftImage>(items: T[]): unknown {
  return items.map(({ dataUrl: _pixels, ...item }) => item);
}

export function restoreDraftImage<T extends DraftImage>(item: T): T {
  if (item.imagePath) return { ...item, dataUrl: '', isLoading: true, error: undefined };
  return {
    ...item,
    dataUrl: '',
    isLoading: false,
    error: item.error || '图片草稿尚未保存完成，请重新选择或粘贴。',
  };
}
