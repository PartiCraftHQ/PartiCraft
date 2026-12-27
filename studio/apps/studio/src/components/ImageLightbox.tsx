import { useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from 'react';
import { ChevronLeft, ChevronRight } from 'lucide-react';
import { defineMessages, useIntl } from '../i18n';
import {
  ProjectFileSessionContext,
  ProjectFileSessionVisibleContext,
} from '../projects/ProjectFileContext';
import { Dialog, DialogContent, DialogTitle } from './ui/dialog';
import ImagePreview from './ImagePreview';
import { ImageLightboxContext, type LightboxGroup } from './ImageLightboxContext';
import { Z_INDEX } from './Layout/constants';

const messages = defineMessages({
  previous: { id: 'imagePreview.previous', defaultMessage: 'Previous image' },
  next: { id: 'imagePreview.next', defaultMessage: 'Next image' },
  position: { id: 'imagePreview.position', defaultMessage: '{current} of {total}' },
  title: { id: 'imagePreview.altText', defaultMessage: 'PartiCraft image' },
});

export default function ImageLightbox({ children }: { children: ReactNode }) {
  const sessionId = useContext(ProjectFileSessionContext);
  const visible = useContext(ProjectFileSessionVisibleContext);
  const intl = useIntl();
  const [groups, setGroups] = useState<ReadonlyMap<string, LightboxGroup>>(new Map());
  const [selection, select] = useState<{ id: string; index: number; key: string } | null>(null);
  const register = useCallback((id: string, group: LightboxGroup) => {
    setGroups((value) => new Map(value).set(id, group));
    return () =>
      setGroups((value) => {
        const next = new Map(value);
        next.delete(id);
        return next;
      });
  }, []);
  const entries = [...groups]
    .sort((a, b) => {
      const position = a[1].anchor.compareDocumentPosition(b[1].anchor);
      return position & Node.DOCUMENT_POSITION_FOLLOWING
        ? -1
        : position & Node.DOCUMENT_POSITION_PRECEDING
          ? 1
          : 0;
    })
    .flatMap(([id, group]) =>
      group.anchor.isConnected ? group.images.map((image, index) => ({ id, index, image })) : []
    )
    .filter(({ image }) => image.sessionId === sessionId);
  const activeIndex = selection
    ? entries.findIndex(
        ({ id, index, image }) =>
          id === selection.id && index === selection.index && image.key === selection.key
      )
    : -1;
  const active = entries[activeIndex];
  const open = useCallback(
    (id: string, index: number) => {
      const image = groups.get(id)?.images[index];
      if (visible && image?.sessionId === sessionId) select({ id, index, key: image.key });
    },
    [groups, visible, sessionId]
  );
  const context = useMemo(() => ({ register, open }), [register, open]);
  const activeKey = active?.image.key;
  useEffect(() => {
    if (!visible || !activeKey) select(null);
  }, [visible, sessionId, activeKey]);
  const move = (offset: number) => {
    const next = entries[activeIndex + offset];
    if (next) select({ id: next.id, index: next.index, key: next.image.key });
  };
  return (
    <ImageLightboxContext.Provider value={context}>
      {children}
      <Dialog
        open={visible && !!active}
        onOpenChange={(value) => {
          if (!value) select(null);
        }}
      >
        <DialogContent
          className="w-fit max-w-[96vw] p-3 sm:max-w-[96vw]"
          overlayProps={{ style: { zIndex: Z_INDEX.OVERLAY } }}
          style={{ zIndex: Z_INDEX.OVERLAY + 1 }}
          aria-describedby={undefined}
          onKeyDown={(event) => {
            if (event.altKey || event.ctrlKey || event.metaKey) return;
            if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') {
              event.preventDefault();
              move(event.key === 'ArrowLeft' ? -1 : 1);
            }
          }}
        >
          <DialogTitle className="sr-only">
            {active?.image.alt || intl.formatMessage(messages.title)}
          </DialogTitle>
          {active && (
            <ImagePreview
              key={active.image.key}
              src={active.image.src}
              alt={active.image.alt}
              sourcePath={active.image.sourcePath}
              sessionId={active.image.sessionId}
              variant="lightbox"
            />
          )}
          {entries.length > 1 && (
            <div className="flex items-center justify-between gap-4 pt-2 text-sm text-text-secondary">
              <button
                type="button"
                aria-label={intl.formatMessage(messages.previous)}
                disabled={activeIndex <= 0}
                onClick={() => move(-1)}
                className="rounded-md p-2 hover:bg-background-secondary disabled:opacity-30"
              >
                <ChevronLeft className="h-5 w-5" />
              </button>
              <span aria-live="polite">
                {intl.formatMessage(messages.position, {
                  current: activeIndex + 1,
                  total: entries.length,
                })}
              </span>
              <button
                type="button"
                aria-label={intl.formatMessage(messages.next)}
                disabled={activeIndex >= entries.length - 1}
                onClick={() => move(1)}
                className="rounded-md p-2 hover:bg-background-secondary disabled:opacity-30"
              >
                <ChevronRight className="h-5 w-5" />
              </button>
            </div>
          )}
        </DialogContent>
      </Dialog>
    </ImageLightboxContext.Provider>
  );
}
