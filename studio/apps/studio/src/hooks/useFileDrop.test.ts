import { act, renderHook } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import {
  MAX_DROPPED_FILE_SIZE_BYTES,
  MAX_DROPPED_IMAGES,
  useFileDrop,
} from './useFileDrop';
import { getAttachmentPath } from '../utils/fileAttachment';

vi.mock('../utils/fileAttachment', () => ({
  getAttachmentPath: vi.fn(async (file: File) => `/workspace/${file.name}`),
}));

vi.mock('../utils/draftImages', () => ({
  encodeDraftImages: (items: unknown) => items,
  storeDraftImage: vi.fn(async (_dataUrl: string, name: string) => `/drafts/${name}`),
}));

vi.mock('../utils/conversionUtils', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../utils/conversionUtils')>()),
  compressImageDataUrl: vi.fn(async (raw: string) => raw),
}));

function makeFile(name: string, type: string, sizeBytes: number): File {
  const file = new File(['x'], name, { type });
  Object.defineProperty(file, 'size', { value: sizeBytes });
  return file;
}

describe('useFileDrop size and image count guards', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('intercepts files exceeding 50 MB upfront before invoking FileReader or getAttachmentPath', async () => {
    const { result } = renderHook(() => useFileDrop());
    const oversizeCad = makeFile(
      'huge_assembly.step',
      'application/step',
      MAX_DROPPED_FILE_SIZE_BYTES + 1024
    );

    await act(async () => {
      await result.current.handleDrop({
        preventDefault: vi.fn(),
        dataTransfer: { files: [oversizeCad] },
      } as unknown as React.DragEvent<HTMLDivElement>);
    });

    expect(getAttachmentPath).not.toHaveBeenCalled();
    expect(result.current.droppedFiles).toHaveLength(1);
    expect(result.current.droppedFiles[0].isLoading).toBe(false);
    expect(result.current.droppedFiles[0].error).toContain('50 MB');
  });

  it('enforces the 10-image limit matching paste while still accepting non-image files in the same drop', async () => {
    const { result } = renderHook(() =>
      useFileDrop(undefined, 'local-files', null, { existingImageCount: 9 })
    );
    const img1 = makeFile('wireframe-1.png', 'image/png', 1024);
    const img2 = makeFile('wireframe-2.png', 'image/png', 1024);
    const cadFile = makeFile('plate.step', 'application/step', 2048);

    await act(async () => {
      await result.current.handleDrop({
        preventDefault: vi.fn(),
        dataTransfer: { files: [img1, img2, cadFile] },
      } as unknown as React.DragEvent<HTMLDivElement>);
    });

    expect(getAttachmentPath).toHaveBeenCalledTimes(1);
    const imageItems = result.current.droppedFiles.filter((f) => f.isImage);
    const docItems = result.current.droppedFiles.filter((f) => !f.isImage);
    expect(imageItems).toHaveLength(1);
    expect(imageItems[0].error).toContain(String(MAX_DROPPED_IMAGES));
    expect(docItems).toHaveLength(1);
    expect(docItems[0].path).toBe('/workspace/plate.step');
    expect(docItems[0].error).toBeUndefined();
  });
});
