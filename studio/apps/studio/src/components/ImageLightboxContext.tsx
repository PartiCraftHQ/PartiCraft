import { createContext, useContext, useEffect, useId, useRef } from 'react';
import type { GalleryImage } from './imagePresentation';

export type LightboxImage = GalleryImage & { sessionId: string | null };
export interface LightboxGroup {
  anchor: HTMLElement;
  images: readonly LightboxImage[];
}
export const ImageLightboxContext = createContext<{
  register: (id: string, group: LightboxGroup) => () => void;
  open: (id: string, index: number) => void;
} | null>(null);

/** Register source identities, not decoded pixels; unseen pages load on demand. */
export function useImageLightbox(images: readonly LightboxImage[] | null) {
  const lightbox = useContext(ImageLightboxContext);
  const id = useId();
  const anchor = useRef<HTMLDivElement>(null);
  const sources = useRef<readonly LightboxImage[] | null>(null);
  const sequence = useRef(0);
  const sameSource = (a: LightboxImage | undefined, b: LightboxImage) =>
    !!a && a.src === b.src && a.sourcePath === b.sourcePath && a.sessionId === b.sessionId;
  if (images === null) sources.current = null;
  else if (
    !sources.current ||
    sources.current.length !== images.length ||
    images.some(
      (image, index) =>
        !sameSource(sources.current?.[index], image) || sources.current?.[index].alt !== image.alt
    )
  ) {
    const previous = sources.current;
    sources.current = images.map((image, index) => ({
      ...image,
      key: sameSource(previous?.[index], image)
        ? previous![index].key
        : `${id}:${++sequence.current}`,
    }));
  }
  const descriptors = sources.current;
  const register = lightbox?.register;
  useEffect(() => {
    if (!register || !anchor.current || !descriptors) return;
    return register(id, { anchor: anchor.current, images: descriptors });
  }, [register, id, descriptors]);
  return { anchor, open: lightbox ? (index: number) => lightbox.open(id, index) : null };
}
