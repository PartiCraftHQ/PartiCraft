import { useCallback, useRef, useEffect } from 'react';
import { getLocale } from '../i18n';
import { compressImageDataUrl, errorMessage } from '../utils/conversionUtils';
import { getAttachmentPath } from '../utils/fileAttachment';
import type { ChatDraftScope } from '../utils/chatDraftStorage';
import { encodeDraftImages, storeDraftImage } from '../utils/draftImages';
import { decodeDraftFiles, mergePendingDraftItems } from '../utils/draftFiles';
import { useChatDraftState } from './useChatDraftState';
import { useDraftImagePreviews } from './useDraftImagePreviews';

export const MAX_DROPPED_IMAGES = 10;
export const MAX_DROPPED_FILE_SIZE_BYTES = 50 * 1024 * 1024;

export interface DroppedFile {
  id: string;
  path: string;
  name: string;
  type: string;
  isImage: boolean;
  dataUrl?: string;
  imagePath?: string;
  isLoading?: boolean;
  error?: string;
  persistenceError?: string;
}

export interface UseFileDropOptions {
  existingImageCount?: number;
  maxImages?: number;
  maxFileSizeBytes?: number;
}

export const useFileDrop = (
  scope?: ChatDraftScope,
  lane = 'local-files',
  pendingIdentity: string | null = scope?.sessionId ?? null,
  options?: UseFileDropOptions
) => {
  const [droppedFiles, setDroppedFiles, draftError] = useChatDraftState<DroppedFile[]>(
    scope,
    lane,
    [],
    decodeDraftFiles,
    encodeDraftImages,
    { identity: pendingIdentity, merge: mergePendingDraftItems }
  );
  useDraftImagePreviews(droppedFiles, setDroppedFiles);
  const droppedFilesRef = useRef(droppedFiles);
  droppedFilesRef.current = droppedFiles;
  const activeReadersRef = useRef(new Set<FileReader>());
  useEffect(
    () => () => {
      for (const reader of activeReadersRef.current) reader.abort();
      activeReadersRef.current.clear();
    },
    []
  );

  const maxImages = options?.maxImages ?? MAX_DROPPED_IMAGES;
  const maxFileSizeBytes = options?.maxFileSizeBytes ?? MAX_DROPPED_FILE_SIZE_BYTES;
  const existingImageCount = options?.existingImageCount ?? 0;

  const handleDrop = useCallback(
    async (event: React.DragEvent<HTMLDivElement>) => {
      event.preventDefault();
      const files = Array.from(event.dataTransfer.files);
      if (files.length === 0) return;

      const isZh = getLocale().locale.toLowerCase().startsWith('zh');
      const currentValidImages =
        existingImageCount +
        droppedFilesRef.current.filter((item) => item.isImage && !item.error).length;
      const incomingImageCount = files.filter((file) => file.type.startsWith('image/')).length;
      const rejectAllIncomingImages =
        incomingImageCount > 0 && currentValidImages + incomingImageCount > maxImages;

      if (rejectAllIncomingImages) {
        const limitId = `dropped-${window.crypto.randomUUID()}`;
        const limitMsg = isZh
          ? `无法添加 ${incomingImageCount} 张图片：单条消息最多允许 ${maxImages} 张图片（当前已有 ${currentValidImages} 张）。`
          : `Cannot add ${incomingImageCount} image(s). Maximum ${maxImages} images per message allowed. Currently have ${currentValidImages}.`;
        setDroppedFiles((previous) => [
          ...previous,
          {
            id: limitId,
            path: '',
            name: files.find((file) => file.type.startsWith('image/'))?.name ?? 'images',
            type: 'image/*',
            isImage: true,
            isLoading: false,
            error: limitMsg,
          },
        ]);
      }

      for (const file of files) {
        const isImage = file.type.startsWith('image/');
        if (isImage && rejectAllIncomingImages) {
          continue;
        }
        const id = `dropped-${window.crypto.randomUUID()}`;
        if (typeof file.size === 'number' && file.size > maxFileSizeBytes) {
          const sizeMsg = isZh
            ? `文件“${file.name}”超过 50 MB 上限。`
            : `File "${file.name}" exceeds the 50 MB limit.`;
          setDroppedFiles((previous) => [
            ...previous,
            {
              id,
              path: '',
              name: file.name,
              type: file.type,
              isImage,
              isLoading: false,
              error: sizeMsg,
            },
          ]);
          continue;
        }
        setDroppedFiles((previous) => [
          ...previous,
          {
            id,
            path: '',
            name: file.name,
            type: file.type,
            isImage,
            isLoading: true,
          },
        ]);
        try {
          if (!isImage) {
            const path = await getAttachmentPath(file);
            if (!path?.trim()) throw new Error('附件未保存。');
            setDroppedFiles((previous) =>
              previous.map((item) =>
                item.id === id ? { ...item, path, isLoading: false, error: undefined } : item
              )
            );
            continue;
          }
          const raw = await new Promise<string>((resolve, reject) => {
            const reader = new FileReader();
            activeReadersRef.current.add(reader);
            const finish = () => activeReadersRef.current.delete(reader);
            reader.onload = () => {
              finish();
              if (typeof reader.result === 'string' && reader.result) resolve(reader.result);
              else reject(new Error('图片内容为空。'));
            };
            reader.onerror = () => {
              finish();
              reject(reader.error ?? new Error('图片读取失败。'));
            };
            reader.onabort = () => {
              finish();
              reject(new Error('图片读取被中断，请重新选择。'));
            };
            reader.readAsDataURL(file);
          });
          const dataUrl = await compressImageDataUrl(raw);
          setDroppedFiles((previous) =>
            previous.map((item) => (item.id === id ? { ...item, dataUrl } : item))
          );
          try {
            const imagePath = await storeDraftImage(dataUrl, file.name);
            setDroppedFiles((previous) =>
              previous.map((item) =>
                item.id === id
                  ? {
                      ...item,
                      path: imagePath,
                      imagePath,
                      dataUrl,
                      isLoading: false,
                      error: undefined,
                      persistenceError: undefined,
                    }
                  : item
              )
            );
          } catch (cause) {
            setDroppedFiles((previous) =>
              previous.map((item) =>
                item.id === id
                  ? {
                      ...item,
                      dataUrl,
                      isLoading: false,
                      persistenceError: `图片草稿未能保存：${String(cause)}`,
                    }
                  : item
              )
            );
          }
        } catch (cause) {
          setDroppedFiles((previous) =>
            previous.map((item) =>
              item.id === id
                ? { ...item, isLoading: false, error: errorMessage(cause, '附件读取失败。') }
                : item
            )
          );
        }
      }
    },
    [existingImageCount, maxFileSizeBytes, maxImages, setDroppedFiles]
  );

  const handleDragOver = useCallback(
    (event: React.DragEvent<HTMLDivElement>) => event.preventDefault(),
    []
  );
  return { droppedFiles, setDroppedFiles, handleDrop, handleDragOver, draftError };
};
