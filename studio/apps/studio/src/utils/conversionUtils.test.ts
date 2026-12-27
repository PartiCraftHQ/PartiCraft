import { afterEach, describe, expect, it, vi } from 'vitest';
import { compressImageDataUrl, errorMessage } from './conversionUtils';

describe('errorMessage', () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it('prefers ACP JSON-RPC error data over generic messages', () => {
    expect(
      errorMessage({
        error: {
          message: 'Invalid params',
          data: 'MLX backend error: failed to load model',
        },
      })
    ).toBe('MLX backend error: failed to load model');
  });

  it('prefers ACP JSON-RPC error data from Error instances', () => {
    const error = Object.assign(new Error('Invalid params'), {
      error: {
        message: 'Invalid params',
        data: 'MLX backend error: failed to load model',
      },
    });

    expect(errorMessage(error)).toBe('MLX backend error: failed to load model');
  });

  it.each([[4096, 1], [1, 4096]])('keeps both axes positive for a %i by %i image and rejects empty output', async (width, height) => {
    vi.stubGlobal('Image', class {
      width = width;
      height = height;
      onload?: () => void;
      set src(_value: string) { queueMicrotask(() => this.onload?.()); }
    });
    const drawImage = vi.fn();
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue({
      drawImage, fillRect: vi.fn(),
    } as unknown as CanvasRenderingContext2D);
    vi.spyOn(HTMLCanvasElement.prototype, 'toDataURL').mockReturnValueOnce('data:image/jpeg;base64,QQ==')
      .mockReturnValueOnce('data:,');
    await expect(compressImageDataUrl('source')).resolves.toContain('QQ==');
    expect(drawImage).toHaveBeenCalledWith(expect.anything(), 0, 0, width === 1 ? 1 : 1024, height === 1 ? 1 : 1024);
    await expect(compressImageDataUrl('source')).rejects.toThrow('图片内容为空');
  });

  it('fills a pure white #ffffff canvas backdrop before drawing transparent PNGs to JPEG', async () => {
    const ops: string[] = [];
    const fakeCtx = {
      fillStyle: '#000000',
      fillRect(x: number, y: number, w: number, h: number) {
        ops.push(`fillRect:${this.fillStyle}:${x},${y},${w},${h}`);
      },
      drawImage(_img: unknown, x: number, y: number, w: number, h: number) {
        ops.push(`drawImage:${x},${y},${w},${h}`);
      },
    };
    const origCreateElement = document.createElement.bind(document);
    vi.spyOn(document, 'createElement').mockImplementation(((tagName: string) => {
      if (tagName === 'canvas') {
        return {
          width: 0,
          height: 0,
          getContext: () => fakeCtx,
          toDataURL: (mime: string) => `data:${mime};base64,WHITE_BG_OK`,
        } as unknown as HTMLCanvasElement;
      }
      return origCreateElement(tagName);
    }) as typeof document.createElement);

    vi.stubGlobal(
      'Image',
      class {
        width = 800;
        height = 400;
        onload: (() => void) | null = null;
        onerror: (() => void) | null = null;
        set src(_value: string) {
          queueMicrotask(() => this.onload?.());
        }
      }
    );

    const out = await compressImageDataUrl('data:image/png;base64,TRANSPARENT_WIREFRAME');
    expect(out).toBe('data:image/jpeg;base64,WHITE_BG_OK');
    expect(ops).toEqual(['fillRect:#ffffff:0,0,800,400', 'drawImage:0,0,800,400']);
  });
});
