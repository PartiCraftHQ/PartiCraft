import { useContext, useState } from 'react';
import { defineMessages, useIntl } from '../i18n';
import ImagePreview from './ImagePreview';
import type { GalleryImage } from './imagePresentation';
import { ProjectFileSessionContext } from '../projects/ProjectFileContext';
import { useImageLightbox } from './ImageLightboxContext';

const VISIBLE = 3;

const i18n = defineMessages({
  showMore: {
    id: 'imageGallery.showMore',
    defaultMessage: 'Show {count, plural, one {# more image} other {# more images}}',
  },
  showLess: { id: 'imageGallery.showLess', defaultMessage: 'Collapse images' },
});

/** Reply images in one row of three; the rest stay behind an expand control. */
export default function ImageGallery({
  images,
  sessionId,
}: {
  images: readonly GalleryImage[];
  sessionId?: string | null;
}) {
  const intl = useIntl();
  const [expanded, setExpanded] = useState(false);
  const boundSession = useContext(ProjectFileSessionContext);
  const currentSession = sessionId ?? boundSession;
  const lightbox = useImageLightbox(
    images.map((image) => ({ ...image, sessionId: currentSession }))
  );
  if (!images.length) return null;
  const hidden = images.length - VISIBLE;
  const shown = expanded ? images : images.slice(0, VISIBLE);
  return (
    <div
      className="image-gallery not-prose mt-3 w-full min-w-0 first:mt-0"
      data-testid="image-gallery"
      ref={lightbox.anchor}
    >
      <div className="grid grid-cols-3 gap-2.5">
        {shown.map((image, index) => (
          <ImagePreview
            key={image.key}
            src={image.src}
            alt={image.alt}
            sourcePath={image.sourcePath}
            sessionId={sessionId}
            variant="thumbnail"
            onExpand={lightbox.open ? () => lightbox.open!(index) : undefined}
          />
        ))}
      </div>
      {hidden > 0 && (
        <button
          type="button"
          onClick={() => setExpanded((value) => !value)}
          aria-expanded={expanded}
          className="mt-2.5 inline-flex items-center gap-1.5 rounded-full border border-border-primary bg-background-secondary/65 px-3 py-1 text-xs font-medium text-text-secondary transition-colors hover:border-border-secondary hover:bg-background-secondary hover:text-text-primary"
        >
          {expanded
            ? intl.formatMessage(i18n.showLess)
            : intl.formatMessage(i18n.showMore, { count: hidden })}
        </button>
      )}
    </div>
  );
}
