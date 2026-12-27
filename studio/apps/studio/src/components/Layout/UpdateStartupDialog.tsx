import { ArrowUpRight, Check, ChevronDown, ChevronUp } from 'lucide-react';
import {
  type ComponentRef,
  memo,
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
} from 'react';
import { defineMessages, useIntl } from '../../i18n';
import { cn } from '../../utils';
import { type AppRelease, type ReleaseNoteItem, groupReleaseNotes } from '../../utils/appUpdates';
import { normalizeAppVersion } from '../../utils/appVersion';
import { Button } from '../ui/button';
import { Dialog, DialogContent, DialogTitle } from '../ui/dialog';
import { Z_INDEX } from './constants';

const messages = defineMessages({
  uiUpdate: { id: 'appUpdate.uiUpdate', defaultMessage: 'Interface update' },
  solverUpdate: {
    id: 'appUpdate.solverUpdate',
    defaultMessage: 'Solver update',
  },
  combinedUpdate: { id: 'appUpdate.combinedUpdate', defaultMessage: 'Interface and solver update' },
  close: { id: 'dialog.close', defaultMessage: 'Close' },
  download: { id: 'appUpdate.download', defaultMessage: 'Download update' },
  restart: { id: 'appUpdate.restart', defaultMessage: 'Restart to update' },
  installer: { id: 'appUpdate.installer', defaultMessage: 'Open installer' },
  missingManifest: {
    id: 'appUpdate.missingManifest',
    defaultMessage: 'Signed update manifest missing',
  },
  invalid: { id: 'appUpdate.invalid', defaultMessage: 'Verification failed' },
  failed: { id: 'appUpdate.failed', defaultMessage: 'Update failed' },
  busy: {
    id: 'appUpdate.busy',
    defaultMessage: 'Calculation in progress. Restart when it finishes.',
  },
  retry: { id: 'appUpdate.retry', defaultMessage: 'Retry' },
  linkFailed: { id: 'appUpdate.linkFailed', defaultMessage: 'Could not open link' },
  title: { id: 'appUpdate.title', defaultMessage: 'PartiCraft {version} is ready' },
  highlights: { id: 'appUpdate.highlights', defaultMessage: 'Highlights' },
  fixes: { id: 'appUpdate.fixes', defaultMessage: 'Bug fixes' },
  expandFixes: {
    id: 'appUpdate.expandFixes',
    defaultMessage: '{count, plural, one {Show # more bug fix} other {Show # more bug fixes}}',
  },
  collapseFixes: { id: 'appUpdate.collapseFixes', defaultMessage: 'Collapse bug fixes' },
  expandFeatures: {
    id: 'appUpdate.expandFeatures',
    defaultMessage: '{count, plural, one {Show # more feature} other {Show # more features}}',
  },
  collapseFeatures: { id: 'appUpdate.collapseFeatures', defaultMessage: 'Collapse features' },
  releaseNotes: { id: 'appUpdate.releaseNotes', defaultMessage: 'Release notes' },
  later: { id: 'appUpdate.later', defaultMessage: 'Later' },
  verifyOnGitHub: { id: 'appUpdate.verifyOnGitHub', defaultMessage: 'Verify on GitHub' },
  updateNow: { id: 'appUpdate.updateNow', defaultMessage: 'Update now' },
});

// Renderer lifetime only. A route remount must not re-prompt for the same release.
const shownVersions = new Set<string>();
let startedAt = Date.now();

export function resetStartupUpdatesForTests() {
  shownVersions.clear();
  startedAt = Date.now();
}

interface DialogProps {
  release: AppRelease;
  sidebarWidth?: number;
  onClose: () => void;
}

export function UpdateStartupDialog({
  release,
  requested = false,
  onClose,
  sidebarWidth,
}: Omit<DialogProps, 'onClose'> & { requested?: boolean; onClose?: () => void }) {
  const [visibleVersion, setVisibleVersion] = useState<string>();
  const version = normalizeAppVersion(release.version);
  useEffect(() => {
    if (shownVersions.has(version)) return;
    shownVersions.add(version);
    if (!requested && shownVersions.size === 1 && Date.now() - startedAt < 30_000) {
      setVisibleVersion(version);
    }
  }, [requested, version]);

  if (!requested && visibleVersion !== version) return null;
  return (
    <UpdateDialog
      key={version}
      release={release}
      sidebarWidth={sidebarWidth}
      onClose={() => {
        setVisibleVersion(undefined);
        onClose?.();
      }}
    />
  );
}

function NoteText({ item }: { item: ReleaseNoteItem }) {
  return (
    <span className="min-w-0 [overflow-wrap:anywhere]">
      {item.lead && <strong className="font-semibold text-text-primary">{item.lead}</strong>}
      {item.lead && item.detail && ' '}
      {item.detail}
    </span>
  );
}

// Scrolling only changes the progress indicator. Keep the release rows out of that render path.
const NoteList = memo(function NoteList({ items }: { items: ReleaseNoteItem[] }) {
  return (
    <ol>
      {items.map((item, index) => (
        <li key={index} className="flex items-start gap-2.5 py-[5px] leading-5">
          <span
            aria-hidden="true"
            className="min-w-[2ch] shrink-0 font-mono text-[11px] text-text-tertiary tabular-nums"
          >
            {String(index + 1).padStart(2, '0')}
          </span>
          <NoteText item={item} />
        </li>
      ))}
    </ol>
  );
});

function readingProgress(list: HTMLElement) {
  const { scrollTop, clientHeight, scrollHeight } = list;
  if (scrollHeight - clientHeight - scrollTop < 1) return 100;
  return ((Math.max(0, scrollTop) + clientHeight) / scrollHeight) * 100;
}

const FEATURE_PREVIEW = 4;
const PATCH_PREVIEW = 3;

export function UpdateDialog({ release, sidebarWidth = 0, onClose }: DialogProps) {
  const intl = useIntl();
  const [expanded, setExpanded] = useState(false);
  const [progress, setProgress] = useState(0);
  const list = useRef<HTMLDivElement>(null);
  const title = useRef<ComponentRef<'h2'>>(null);
  const trigger = useRef<HTMLElement | null>(null);
  const notesId = useId();
  const version = normalizeAppVersion(release.version);
  const transfer = release.transfer;
  const layer = transfer?.layer;
  const solverOnly = layer === 'L2';
  const { features, fixes, solver } = groupReleaseNotes(release.notes, layer);
  const hasSolver = solver.length > 0 || solverOnly || layer === 'L1+L2';
  const showAll = fixes.length <= 2 && features.length + fixes.length <= FEATURE_PREVIEW;
  const previewFixes = features.length ? (showAll ? fixes : []) : fixes.slice(0, PATCH_PREVIEW);
  const hiddenFixes = fixes.length - previewFixes.length;
  const hiddenFeatures = Math.max(0, features.length - FEATURE_PREVIEW);
  const highlights = expanded
    ? features
    : features.slice(0, FEATURE_PREVIEW).concat(hasSolver ? [] : previewFixes);
  const visibleFixes = expanded ? fixes : hasSolver ? previewFixes : [];
  const hasFixes = visibleFixes.length > 0;
  const toggleLabel = hiddenFixes
    ? expanded
      ? messages.collapseFixes
      : messages.expandFixes
    : expanded
      ? messages.collapseFeatures
      : messages.expandFeatures;

  // Opening a release from Settings also counts as seeing it before returning to the workspace.
  useEffect(() => {
    shownVersions.add(version);
  }, [version]);

  useLayoutEffect(() => {
    const viewport = list.current;
    if (!viewport) return;
    const measure = () => setProgress(readingProgress(viewport));
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(viewport);
    observer.observe(viewport.firstElementChild!);
    return () => observer.disconnect();
  }, [hasFixes]);

  const [actionError, setActionError] = useState<'linkFailed' | 'failed'>();
  const phase = transfer?.phase;
  const ready = phase === 'ready' || phase === 'busy';
  const busy = phase === 'downloading' || phase === 'applying';
  const label = !transfer
    ? release.manualOnly
      ? messages.verifyOnGitHub
      : messages.updateNow
    : ready
      ? transfer.layer === 'full'
        ? messages.installer
        : messages.restart
      : phase === 'invalid' || !transfer.layer
        ? messages.retry
        : messages.download;
  const status = actionError
    ? messages[actionError]
    : phase === 'invalid'
      ? transfer?.missingManifest
        ? messages.missingManifest
        : messages.invalid
      : phase === 'failed'
        ? messages.failed
        : phase === 'busy'
          ? messages.busy
          : undefined;

  const openRelease = async (url: string, close = false) => {
    setActionError(undefined);
    const opened = await window.electron.updates.openRelease(url).catch(() => false);
    if (!opened) setActionError('linkFailed');
    else if (close) onClose();
  };
  const update = async () => {
    setActionError(undefined);
    try {
      const api = window.electron.updates;
      if (!transfer) await openRelease(release.downloadUrl || release.url, true);
      else if (phase === 'invalid' || !transfer.layer) {
        if ((await api.check()).manualCheckError) setActionError('failed');
      } else if (ready) await api.apply(release.version);
      else await api.prepare(release.version);
    } catch {
      setActionError('failed');
    }
  };

  // Keep the sidebar visible when the workspace has room for the whole dialog.
  const width = 460;
  const inset = `clamp(0px, 100vw - ${width + 32}px, ${sidebarWidth}px)`;
  return (
    <Dialog open onOpenChange={onClose}>
      <DialogContent
        aria-describedby={undefined}
        onOpenAutoFocus={(event) => {
          event.preventDefault();
          if (document.activeElement instanceof HTMLElement)
            trigger.current = document.activeElement;
          title.current?.focus();
        }}
        onCloseAutoFocus={(event) => {
          event.preventDefault();
          trigger.current?.focus();
        }}
        overlayProps={{
          className: 'bg-background-tertiary/70 backdrop-blur-[3px]',
          style: { left: inset, zIndex: Z_INDEX.OVERLAY },
        }}
        style={{ left: `calc(50% + ${inset} / 2)`, width, zIndex: Z_INDEX.OVERLAY }}
        className="pc-update-dialog top-[clamp(1rem,16vh,9rem)] flex max-h-[calc(100vh-clamp(2rem,18vh,10rem))] translate-y-0 flex-col gap-4 rounded-[14px] border-border-primary p-5 pb-4 text-text-primary shadow-xl"
      >
        <DialogTitle
          ref={title}
          tabIndex={-1}
          className="pr-7 text-[15px] leading-5 font-semibold tabular-nums outline-none [overflow-wrap:anywhere]"
        >
          {intl.formatMessage(messages.title, { version })}
        </DialogTitle>
        {expanded && hasFixes && (
          <div
            role="progressbar"
            aria-label={intl.formatMessage(messages.fixes)}
            aria-valuenow={Math.round(progress)}
            className="h-px shrink-0 bg-border-primary"
          >
            <div
              className="h-full bg-text-primary motion-safe:transition-[width] motion-safe:duration-100"
              style={{ width: `${progress}%` }}
            />
          </div>
        )}
        {(highlights.length > 0 || hasFixes || hasSolver || release.notes.intro) && (
          <div
            id={notesId}
            className={cn(
              'min-h-0 overflow-y-auto text-[13px] leading-5 text-text-secondary',
              !expanded && 'max-h-[min(14rem,36vh)]'
            )}
          >
            {hasSolver && (
              <div className="mb-4 last:mb-0">
                <h3 className="mb-1 font-semibold text-text-primary">
                  {intl.formatMessage(messages.solverUpdate)}
                </h3>
                {solver.length > 0 && <NoteList items={solver} />}
              </div>
            )}
            {highlights.length > 0 && (
              <>
                {(expanded || hasSolver) && (
                  <h3 className="mb-2 font-semibold text-text-primary">
                    {intl.formatMessage(messages.highlights)}
                  </h3>
                )}
                <ul
                  className={cn('space-y-2', expanded && 'max-h-[min(14rem,32vh)] overflow-y-auto')}
                >
                  {highlights.map((item, index) => (
                    <li key={index} className="flex gap-2">
                      <Check
                        className="mt-0.5 size-4 shrink-0 text-text-tertiary"
                        strokeWidth={1.65}
                        aria-hidden="true"
                      />
                      <NoteText item={item} />
                    </li>
                  ))}
                </ul>
              </>
            )}
            {hasFixes && (
              <>
                <h3
                  className={cn(
                    'mb-1 font-semibold text-text-primary',
                    highlights.length && 'mt-4'
                  )}
                >
                  {intl.formatMessage(messages.fixes)}{' '}
                  <span className="font-mono text-[13px] text-text-secondary tabular-nums">
                    ({fixes.length})
                  </span>
                </h3>
                <div
                  ref={list}
                  role="region"
                  aria-label={intl.formatMessage(messages.fixes)}
                  tabIndex={0}
                  className="pc-update-fixes max-h-[min(13.125rem,36vh)] overflow-y-auto overscroll-contain pr-3 focus-visible:outline-1 focus-visible:-outline-offset-1 focus-visible:outline-ring-primary"
                  onScroll={(event) => setProgress(readingProgress(event.currentTarget))}
                >
                  <NoteList items={visibleFixes} />
                </div>
              </>
            )}
            {!highlights.length && !hasFixes && !solver.length && release.notes.intro && (
              <p className="[overflow-wrap:anywhere]">{release.notes.intro}</p>
            )}
          </div>
        )}
        {(hiddenFixes > 0 || hiddenFeatures > 0) && (
          <Button
            type="button"
            variant="secondary"
            aria-controls={notesId}
            aria-expanded={expanded}
            className="w-full text-[13px] tabular-nums shadow-none hover:bg-background-tertiary"
            onClick={() => setExpanded(!expanded)}
          >
            {intl.formatMessage(toggleLabel, { count: hiddenFixes || hiddenFeatures })}
            {expanded ? (
              <ChevronUp strokeWidth={1.65} aria-hidden="true" />
            ) : (
              <ChevronDown strokeWidth={1.65} aria-hidden="true" />
            )}
          </Button>
        )}
        {status && (
          <p role="alert" className="text-xs text-text-secondary">
            {intl.formatMessage(status)}
          </p>
        )}
        {!solverOnly && transfer?.size && (
          <div
            role="status"
            className="flex gap-2 font-mono text-xs text-text-secondary tabular-nums"
          >
            {(layer === 'L1' || layer === 'L1+L2') && (
              <span>
                {intl.formatMessage(layer === 'L1' ? messages.uiUpdate : messages.combinedUpdate)}
              </span>
            )}
            <span>
              {intl.formatNumber(transfer.size / 1_000_000, { maximumFractionDigits: 1 })} MB
            </span>
            {phase === 'downloading' && <span>{transfer.percent}%</span>}
          </div>
        )}
        <div className="flex flex-wrap items-center justify-end gap-2">
          {!solverOnly && (
            <button
              type="button"
              className="mr-auto inline-flex cursor-pointer items-center gap-1 text-xs text-text-secondary hover:text-text-primary"
              onClick={() => openRelease(release.url)}
            >
              {intl.formatMessage(messages.releaseNotes)}
              <ArrowUpRight className="size-3.5" strokeWidth={1.6} aria-hidden="true" />
            </button>
          )}
          <Button type="button" variant="outline" size="sm" className="px-3 text-xs" onClick={onClose}>
            {intl.formatMessage(solverOnly ? messages.close : messages.later)}
          </Button>
          {!solverOnly && (
            <Button
              type="button"
              size="sm"
              className="px-3 text-xs font-medium"
              disabled={busy}
              onClick={update}
            >
              {intl.formatMessage(label)}
            </Button>
          )}
        </div>
      </DialogContent>
    </Dialog>
  );
}
