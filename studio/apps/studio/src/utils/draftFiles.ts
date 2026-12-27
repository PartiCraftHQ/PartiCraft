import type { DroppedFile } from '../hooks/useFileDrop';

export function mergePendingDraftItems<T extends { id: string }>(pending: T[], saved: T[]): T[] {
  const items = new Map(saved.map((item) => [item.id, item]));
  for (const item of pending) items.set(item.id, item);
  return [...items.values()];
}
import { restoreDraftImage } from './draftImages';

export function decodeDraftFiles(value: unknown): DroppedFile[] {
  if (!Array.isArray(value)) return [];
  return value
    .filter(
      (item): item is DroppedFile =>
        item &&
        typeof item.id === 'string' &&
        typeof item.name === 'string' &&
        typeof item.path === 'string' &&
        typeof item.isImage === 'boolean'
    )
    .map((item) =>
      item.isImage
        ? restoreDraftImage(item)
        : {
            ...item,
            isLoading: false,
            error: item.error || (!item.path ? '附件草稿尚未保存完成，请重新选择。' : undefined),
          }
    );
}
