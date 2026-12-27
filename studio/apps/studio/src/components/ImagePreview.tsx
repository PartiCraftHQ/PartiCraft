import { useContext, useEffect, useState, type MouseEvent } from 'react';
import { ImageOff, LoaderCircle, Maximize2 } from 'lucide-react';
import { defineMessages, useIntl } from '../i18n';
import {
  ProjectFileSessionContext,
  ProjectFileSessionVisibleContext,
} from '../projects/ProjectFileContext';
import { projectFilePath } from '../projects/projectFileLinks';
import { acpGetSessionListItem } from '../acp/sessions';
import type { ChatImageFile } from '../chatImages';
import { Dialog, DialogContent, DialogTitle } from './ui/dialog';
import { cn } from '../utils';
import { useImageLightbox } from './ImageLightboxContext';
import { Z_INDEX } from './Layout/constants';

const i18n = defineMessages({
  unableToLoad: { id: 'imagePreview.unableToLoad', defaultMessage: 'Unable to load image' },
  altText: { id: 'imagePreview.altText', defaultMessage: 'PartiCraft image' },
  clickToExpand: { id: 'imagePreview.clickToExpand', defaultMessage: 'View full-size image' },
  loading: { id: 'imagePreview.loading', defaultMessage: 'Loading image…' },
  actionFailed: {
    id: 'imagePreview.actionFailed',
    defaultMessage: 'The image action could not be completed.',
  },
});

interface ImagePreviewProps {
  src: string;
  alt?: string;
  sourcePath?: string;
  sessionId?: string | null;
  variant?: 'attachment' | 'deliverable' | 'thumbnail' | 'lightbox';
  onExpand?: () => void;
}

export default function ImagePreview({
  src,
  alt,
  sourcePath,
  sessionId: selectedSession,
  variant = 'attachment',
  onExpand,
}: ImagePreviewProps) {
  const intl = useIntl();
  const boundSession = useContext(ProjectFileSessionContext);
  const visibleSession = useContext(ProjectFileSessionVisibleContext);
  const sessionId = selectedSession ?? boundSession;
  const [expandedKey, setExpandedKey] = useState<string | null>(null);
  const [error, setError] = useState(false);
  const [actionError, setActionError] = useState(false);
  const local = projectFilePath(src);
  const filePath = projectFilePath(sourcePath ?? '') ?? local;
  const mediaHint = sourcePath || filePath || src;
  const isVideo = /\.(mp4|webm|mov|m4v|ogv|ogg)(?:$|[?#])/i.test(mediaHint);
  const isGif = /\.gif(?:$|[?#])/i.test(mediaHint);
  const key = `${sessionId ?? ''}\n${src}\n${sourcePath ?? ''}`;
  const shouldLoadOriginal = Boolean(
    filePath &&
      (local || isVideo || isGif || variant === 'lightbox' || variant === 'deliverable' || expandedKey === key)
  );
  const lightbox = useImageLightbox(
    variant === 'lightbox' || onExpand || isVideo ? null : [{ key, src, alt, sourcePath, sessionId }]
  );
  useEffect(() => {
    setExpandedKey(null);
  }, [key, visibleSession]);
  const [loaded, setLoaded] = useState<{
    key: string;
    dataUrl?: string;
    file?: ChatImageFile;
    usedFallback?: boolean;
  } | null>(null);
  useEffect(() => {
    let current = true;
    setError(false);
    setActionError(false);
    if (!filePath) return;
    if (!sessionId) {
      if (local) setError(true);
      return;
    }
    void (async () => {
      try {
        const session = await acpGetSessionListItem(sessionId);
        const file = { directory: session.workingDir, sessionId, filePath };
        if (shouldLoadOriginal) {
          if (isVideo) {
            if (window.electron?.chatImages?.mediaUrl) {
              try {
                const streamed = await window.electron.chatImages.mediaUrl(file);
                if (streamed?.url) {
                  if (current) setLoaded({ key, dataUrl: streamed.url, file });
                  return;
                }
              } catch {
                // fall through to error
              }
            }
            if (current) setError(true);
            return;
          }
          // Prefer chatImages.read (base64 data URL) for images so custom protocol/path quirks never break <img>.
          if (window.electron?.chatImages?.read) {
            try {
              const result = await window.electron.chatImages.read(file);
              if (result?.dataUrl) {
                if (current) setLoaded({ key, dataUrl: result.dataUrl, file });
                return;
              }
            } catch {
              // Fall back to mediaUrl (e.g. for very large images > 50 MB)
            }
          }
          if (window.electron?.chatImages?.mediaUrl) {
            try {
              const streamed = await window.electron.chatImages.mediaUrl(file);
              if (streamed?.url) {
                if (current) setLoaded({ key, dataUrl: streamed.url, file });
                return;
              }
            } catch {
              // fall through
            }
          }
          if (current && local) setError(true);
          else if (current) setLoaded({ key, file });
        } else {
          if (current) setLoaded({ key, file });
        }
      } catch {
        if (current && local) setError(true);
      }
    })();
    return () => {
      current = false;
    };
  }, [key, sessionId, filePath, local, shouldLoadOriginal, isVideo, isGif]);
  const current = loaded?.key === key ? loaded : null;
  const displayedSrc = local ? current?.dataUrl : (current?.dataUrl ?? src);
  const handleImageError = () => {
    if (
      current?.file &&
      !current.usedFallback &&
      current.dataUrl?.startsWith('particraft-media://') &&
      window.electron?.chatImages?.read
    ) {
      const targetKey = key;
      const targetFile = current.file;
      void window.electron.chatImages
        .read(targetFile)
        .then((res) => {
          if (res?.dataUrl) {
            setLoaded({ key: targetKey, dataUrl: res.dataUrl, file: targetFile, usedFallback: true });
          } else if (!local && src) {
            setLoaded({ key: targetKey, dataUrl: undefined, file: targetFile, usedFallback: true });
          } else {
            setError(true);
          }
        })
        .catch(() => {
          if (!local && src) {
            setLoaded({ key: targetKey, dataUrl: undefined, file: targetFile, usedFallback: true });
          } else {
            setError(true);
          }
        });
      return;
    }
    if (!local && src && current?.dataUrl && current.dataUrl !== src && !current.usedFallback) {
      setLoaded({ key, dataUrl: undefined, file: current.file, usedFallback: true });
      return;
    }
    setError(true);
  };
  const description = alt || intl.formatMessage(i18n.altText);
  const showMenu = (event: MouseEvent) => {
    event.preventDefault();
    event.stopPropagation();
    if (!window.electron?.chatImages) return;
    void window.electron.chatImages
      .menu({
        x: event.clientX,
        y: event.clientY,
        ...(current?.file ? { file: current.file } : {}),
      })
      .catch(() => setActionError(true));
  };
  const thumbnail = variant === 'thumbnail';
  const loadingBox = thumbnail
    ? 'flex h-36 w-full flex-col items-center justify-center gap-1.5 rounded-lg border border-border-primary bg-background-secondary/60 px-3 text-center text-xs text-text-secondary animate-pulse'
    : 'my-2 inline-flex items-center gap-2 rounded-lg border border-border-primary bg-background-secondary/50 px-3 py-2 text-center text-xs text-text-secondary';
  const errorBox = thumbnail
    ? 'flex h-36 w-full flex-col items-center justify-center gap-1.5 rounded-lg border border-border-danger/40 bg-background-danger/[0.05] px-3 text-center text-xs text-text-danger'
    : variant === 'lightbox'
      ? 'my-2 inline-flex min-w-[220px] items-center justify-center gap-2 rounded-lg border border-border-danger/40 bg-background-danger/[0.05] px-5 py-3 pr-10 text-center text-xs text-text-danger'
      : 'my-2 inline-flex items-center gap-2 rounded-lg border border-border-danger/40 bg-background-danger/[0.05] px-3 py-2 text-center text-xs text-text-danger';
  if (error)
    return (
      <span ref={lightbox.anchor} role="status" className={errorBox}>
        <ImageOff className="h-4 w-4 shrink-0 opacity-80" aria-hidden="true" />
        <span>{intl.formatMessage(i18n.unableToLoad)}</span>
      </span>
    );
  if (!displayedSrc)
    return (
      <span ref={lightbox.anchor} role="status" className={loadingBox}>
        <LoaderCircle className="h-4 w-4 shrink-0 animate-spin text-accent" aria-hidden="true" />
        <span>{intl.formatMessage(i18n.loading)}</span>
      </span>
    );
  if (isVideo) {
    return (
      <video
        src={displayedSrc}
        controls
        playsInline
        preload="metadata"
        aria-label={description}
        onError={() => setError(true)}
        onContextMenu={showMenu}
        className={
          variant === 'lightbox'
            ? 'mx-auto block max-h-[86vh] max-w-[92vw] rounded-lg bg-black object-contain'
            : thumbnail
              ? 'block h-36 w-full rounded-lg border border-border-primary bg-black object-contain'
              : 'my-3 mx-auto block max-h-[520px] max-w-full rounded-lg border border-border-primary bg-black object-contain'
        }
      />
    );
  }
  if (variant === 'lightbox')
    return (
      <img
        src={displayedSrc}
        alt={description}
        data-fullres-loaded={current?.dataUrl ? 'true' : 'false'}
        onError={handleImageError}
        onContextMenu={showMenu}
        className="mx-auto block max-h-[86vh] max-w-[92vw] object-contain"
      />
    );
  return (
    <span
      className={cn(
        'image-preview not-prose flex w-full min-w-0 flex-col items-center justify-center',
        !thumbnail && 'my-3'
      )}
      data-image-presentation={variant}
      data-image-source={sourcePath ?? local ?? ''}
      ref={lightbox.anchor}
    >
      <button
        type="button"
        onClick={() =>
          onExpand ? onExpand() : lightbox.open ? lightbox.open(0) : setExpandedKey(key)
        }
        className={
          thumbnail
            ? 'group relative block w-full cursor-zoom-in overflow-hidden rounded-lg focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-border-primary'
            : variant === 'deliverable'
              ? 'group relative block w-1/2 max-w-[720px] cursor-zoom-in overflow-hidden rounded-lg focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-border-primary'
              : 'group relative block max-w-40 cursor-zoom-in overflow-hidden rounded-lg'
        }
        aria-label={intl.formatMessage(i18n.clickToExpand)}
      >
        <img
          src={displayedSrc}
          alt={description}
          onError={handleImageError}
          onContextMenu={showMenu}
          className={
            thumbnail
              ? 'block h-36 w-full rounded-lg border border-border-primary bg-background-secondary/35 object-contain transition-transform duration-200 group-hover:scale-[1.015]'
              : variant === 'deliverable'
                ? 'mx-auto block max-h-[520px] max-w-full rounded-lg border border-border-primary bg-background-secondary/25 object-contain transition-transform duration-200 group-hover:scale-[1.01]'
                : 'mx-auto max-h-40 max-w-40 rounded-lg object-contain'
          }
        />
        {(thumbnail || variant === 'deliverable') && (
          <span
            aria-hidden="true"
            className="pointer-events-none absolute top-2 right-2 flex h-6 w-6 items-center justify-center rounded-md border border-border-primary/80 bg-surface-raised/85 text-text-secondary opacity-0 shadow-sm backdrop-blur-sm transition-opacity duration-150 group-hover:opacity-100"
          >
            <Maximize2 className="h-3 w-3" />
          </span>
        )}
      </button>
      {actionError && (
        <span role="status" className="mt-1 text-xs text-text-secondary">
          {intl.formatMessage(i18n.actionFailed)}
        </span>
      )}
      <Dialog
        open={visibleSession && expandedKey === key}
        onOpenChange={(open) => setExpandedKey(open ? key : null)}
      >
        <DialogContent
          className="w-fit max-w-[96vw] p-3 sm:max-w-[96vw]"
          overlayProps={{ style: { zIndex: Z_INDEX.OVERLAY } }}
          style={{ zIndex: Z_INDEX.OVERLAY + 1 }}
          aria-describedby={undefined}
        >
          <DialogTitle className="sr-only">{description}</DialogTitle>
          <img
            src={displayedSrc}
            alt={description}
            onContextMenu={showMenu}
            className="mx-auto block max-h-[88vh] max-w-[90vw] object-contain"
          />
        </DialogContent>
      </Dialog>
    </span>
  );
}
