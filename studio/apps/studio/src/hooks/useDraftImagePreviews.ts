import { useEffect, useRef, type SetStateAction } from 'react';
import type { DraftImage } from '../utils/draftImages';

/** Read only images created by the paired application attachment store. */
export function useDraftImagePreviews<T extends DraftImage>(
  items: T[],
  setItems: (action: SetStateAction<T[]>) => void
) {
  const loading = useRef(new Set<string>());
  useEffect(() => {
    for (const item of items) {
      if (!item.imagePath || item.dataUrl || item.error || loading.current.has(item.id)) continue;
      loading.current.add(item.id);
      void window.electron
        .readStoredAttachmentImage(item.imagePath)
        .then(
          ({ dataUrl }) =>
            setItems((previous) =>
              previous.map((current) =>
                current.id === item.id
                  ? {
                      ...current,
                      dataUrl,
                      isLoading: false,
                      error: undefined,
                      persistenceError: undefined,
                    }
                  : current
              )
            ),
          (cause: unknown) =>
            setItems((previous) =>
              previous.map((current) =>
                current.id === item.id
                  ? { ...current, isLoading: false, error: `图片草稿无法恢复：${String(cause)}` }
                  : current
              )
            )
        )
        .finally(() => loading.current.delete(item.id));
    }
  }, [items, setItems]);
}
