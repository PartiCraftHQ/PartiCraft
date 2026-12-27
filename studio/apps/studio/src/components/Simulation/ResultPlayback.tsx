import { useEffect, useMemo, useRef, useState } from 'react';
import {
  ChevronLeft,
  ChevronRight,
  Clapperboard,
  Film,
  PanelTop,
  Pause,
  Play,
  Repeat,
  SlidersHorizontal,
  SkipBack,
  SkipForward,
  X,
} from 'lucide-react';
import { defineMessages, useIntl } from '../../i18n';
import { AppSelect } from '../ui/AppSelect';
import { HintTooltip } from '../ui/Tooltip';
import {
  DEFAULT_FALLBACK_FRAME_INTERVAL_MS,
  previewFrameSchedule,
  type TimedResultFrame,
} from './resultTiming';

const i18n = defineMessages({
  first: { id: 'mpm.viewer.firstFrame', defaultMessage: 'First frame' },
  prev: { id: 'mpm.viewer.prevFrame', defaultMessage: 'Previous frame' },
  next: { id: 'mpm.viewer.nextFrame', defaultMessage: 'Next frame' },
  last: { id: 'mpm.viewer.lastFrame', defaultMessage: 'Last frame' },
  play: { id: 'mpm.viewer.play', defaultMessage: 'Play' },
  pause: { id: 'mpm.viewer.pause', defaultMessage: 'Pause' },
  loop: { id: 'mpm.viewer.loopPlayback', defaultMessage: 'Loop playback' },
  frame: { id: 'mpm.viewer.frame', defaultMessage: '{current}/{total}' },
  timeFrame: { id: 'mpm.viewer.timeFrame', defaultMessage: 'Result time frame' },
  speed: { id: 'mpm.viewer.playbackSpeed', defaultMessage: 'Playback speed' },
  export: { id: 'mpm.viewer.exportVideo', defaultMessage: 'Export video' },
  exporting: { id: 'mpm.viewer.exportingVideo', defaultMessage: 'Exporting…' },
  format: { id: 'mpm.viewer.exportFormat', defaultMessage: 'Video format' },
  resolution: { id: 'mpm.viewer.exportResolution', defaultMessage: 'Output resolution' },
  source: { id: 'mpm.viewer.exportSource', defaultMessage: 'Original' },
  resolution1080: { id: 'mpm.viewer.export1080', defaultMessage: '1080p' },
  resolution720: { id: 'mpm.viewer.export720', defaultMessage: '720p' },
  resolution480: { id: 'mpm.viewer.export480', defaultMessage: '480p' },
  exportTitle: { id: 'mpm.viewer.exportTitle', defaultMessage: 'Export result video' },
  exportStart: { id: 'mpm.viewer.exportStart', defaultMessage: 'Export' },
  exportCancel: { id: 'mpm.viewer.exportCancel', defaultMessage: 'Cancel' },
  exportGif: { id: 'mpm.viewer.exportGif', defaultMessage: 'GIF image' },
  exportMp4: { id: 'mpm.viewer.exportMp4', defaultMessage: 'MP4 video' },
  exportWebm: { id: 'mpm.viewer.exportWebm', defaultMessage: 'WebM video' },
  sectionFormat: { id: 'mpm.viewer.exportSectionFormat', defaultMessage: 'Format & quality' },
  sectionRange: { id: 'mpm.viewer.exportSectionRange', defaultMessage: 'Range & pacing' },
  sectionOverlay: { id: 'mpm.viewer.exportSectionOverlay', defaultMessage: 'Overlays & watermark' },
  fps: { id: 'mpm.viewer.exportFps', defaultMessage: 'Frame rate' },
  fpsAuto: { id: 'mpm.viewer.exportFpsAuto', defaultMessage: 'Auto' },
  quality: { id: 'mpm.viewer.exportQuality', defaultMessage: 'Bitrate quality' },
  qualityStandard: { id: 'mpm.viewer.exportQualityStandard', defaultMessage: 'Standard' },
  qualityHigh: { id: 'mpm.viewer.exportQualityHigh', defaultMessage: 'High' },
  qualityUltra: { id: 'mpm.viewer.exportQualityUltra', defaultMessage: 'Ultra' },
  frameRange: { id: 'mpm.viewer.exportFrameRange', defaultMessage: 'Frame range' },
  allFrames: { id: 'mpm.viewer.exportAllFrames', defaultMessage: 'All' },
  sequenceMode: { id: 'mpm.viewer.exportSequenceMode', defaultMessage: 'Sequence' },
  sequenceOnce: { id: 'mpm.viewer.exportSequenceOnce', defaultMessage: 'Forward' },
  sequencePingpong: { id: 'mpm.viewer.exportSequencePingpong', defaultMessage: 'Ping-pong' },
  sequenceReverse: { id: 'mpm.viewer.exportSequenceReverse', defaultMessage: 'Reverse' },
  includeHud: { id: 'mpm.viewer.exportIncludeHud', defaultMessage: 'Time & step HUD' },
  includeLegend: { id: 'mpm.viewer.exportIncludeLegend', defaultMessage: 'Field colorbar legend' },
  watermark: { id: 'mpm.viewer.exportWatermark', defaultMessage: 'Watermark label' },
  watermarkPlaceholder: {
    id: 'mpm.viewer.exportWatermarkPlaceholder',
    defaultMessage: 'Optional corner caption…',
  },
  progressRendering: {
    id: 'mpm.viewer.exportProgressRendering',
    defaultMessage: 'Rendering frame {current}/{total}',
  },
  progressEncoding: {
    id: 'mpm.viewer.exportProgressEncoding',
    defaultMessage: 'Encoding video file…',
  },
});

export type VideoExportFormat = 'webm' | 'gif' | 'mp4';
export type VideoExportResolution = 'source' | '1080' | '720' | '480';
export type VideoExportQuality = 'standard' | 'high' | 'ultra';
export type VideoExportSequenceMode = 'once' | 'pingpong' | 'reverse';
export type VideoExportFps = 'auto' | 24 | 30 | 60;

export interface VideoExportOptions {
  quality: VideoExportQuality;
  fps: VideoExportFps;
  sequenceMode: VideoExportSequenceMode;
  startFrame: number;
  endFrame: number;
  includeTimeHud: boolean;
  includeLegend: boolean;
  watermarkText: string;
}

export interface VideoExportProgress {
  current: number;
  total: number;
  stage: 'rendering' | 'encoding';
}

export function createDefaultExportOptions(count: number): VideoExportOptions {
  return {
    quality: 'high',
    fps: 'auto',
    sequenceMode: 'once',
    startFrame: 1,
    endFrame: Math.max(1, count),
    includeTimeHud: true,
    includeLegend: true,
    watermarkText: '',
  };
}

export function ResultPlayback({
  count,
  index,
  ready,
  frames,
  timeUnit,
  onChange,
  onSeek,
  onPreparePlayback,
  onExport,
  onCancelExport,
  exporting = false,
  embedded = false,
  timeText,
  playToggleSignal = 0,
  exportOptions,
  onExportOptionsChange,
  exportProgress = null,
}: {
  count: number;
  index: number;
  ready: boolean;
  frames?: TimedResultFrame[];
  timeUnit?: string;
  onChange: (index: number) => void;
  onSeek?: (index: number) => void;
  onPreparePlayback?: (index: number) => void;
  onExport?: (
    format: VideoExportFormat,
    speed: number,
    resolution: VideoExportResolution
  ) => Promise<unknown>;
  onCancelExport?: () => void;
  exporting?: boolean;
  embedded?: boolean;
  timeText?: string;
  playToggleSignal?: number;
  exportOptions?: VideoExportOptions;
  onExportOptionsChange?: (options: VideoExportOptions) => void;
  exportProgress?: VideoExportProgress | null;
}) {
  const intl = useIntl();
  const [playing, setPlaying] = useState(false);
  const [loop, setLoop] = useState(false);
  const [speedText, setSpeedText] = useState('1');
  const [format, setFormat] = useState<VideoExportFormat>('webm');
  const [resolution, setResolution] = useState<VideoExportResolution>('source');
  const [dialogOpen, setDialogOpen] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [internalExportOptions, setInternalExportOptions] = useState<VideoExportOptions>(() =>
    createDefaultExportOptions(count)
  );
  const activeExportOptions = exportOptions ?? internalExportOptions;
  const updateExportOptions = (patch: Partial<VideoExportOptions>) => {
    const next = { ...activeExportOptions, ...patch };
    if (onExportOptionsChange) onExportOptionsChange(next);
    else setInternalExportOptions(next);
  };

  useEffect(() => {
    const maxCount = Math.max(1, count);
    if (activeExportOptions.endFrame > maxCount || activeExportOptions.startFrame > maxCount) {
      updateExportOptions({
        startFrame: Math.min(activeExportOptions.startFrame, maxCount),
        endFrame: maxCount,
      });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [count]);

  const busy = exporting || submitting;
  const speed = Math.min(10, Math.max(0.1, Number(speedText) || 1));
  const normalizeSpeed = () => setSpeedText(String(speed));

  const canonicalSchedule = useMemo(
    () => (count >= 2 ? previewFrameSchedule(frames, timeUnit, speed, count) : []),
    [frames, timeUnit, speed, count]
  );

  const latestRef = useRef({ playing, count, index, busy, onChange });
  latestRef.current = { playing, count, index, busy, onChange };
  const lastToggleSignalRef = useRef(playToggleSignal);
  const pendingRestartRef = useRef(false);

  useEffect(() => {
    if (playToggleSignal === lastToggleSignalRef.current) return;
    lastToggleSignalRef.current = playToggleSignal;
    const latest = latestRef.current;
    if (latest.count < 2 || latest.busy) return;
    if (latest.playing) {
      pendingRestartRef.current = false;
      setPlaying(false);
      return;
    }
    if (latest.index >= latest.count - 1) {
      pendingRestartRef.current = true;
      latest.onChange(0);
    }
    setPlaying(true);
  }, [playToggleSignal]);

  useEffect(() => {
    const hide = () => {
      if (document.hidden) {
        pendingRestartRef.current = false;
        setPlaying(false);
      }
    };
    document.addEventListener('visibilitychange', hide);
    return () => document.removeEventListener('visibilitychange', hide);
  }, []);
  useEffect(() => {
    if (!dialogOpen || busy) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.stopPropagation();
        setDialogOpen(false);
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [dialogOpen, busy]);
  // Start the interval when a frame is requested. Rendering can consume this
  // time, but never skip a frame or advance before the canvas is ready.
  const clock = useRef<{ index: number; speed: number; start: number } | null>(null);
  useEffect(() => {
    if (index < count - 1) pendingRestartRef.current = false;
    if (!playing || busy) {
      clock.current = null;
      return;
    }
    if (clock.current?.index !== index || clock.current.speed !== speed) {
      const previous = clock.current;
      const now = performance.now();
      const interval = previous && canonicalSchedule[previous.index]?.delayMs;
      const consecutive = previous && interval && previous.speed === speed && index === previous.index + 1;
      // Carry normal timer jitter forward, but restart after a full-frame stall.
      const deadline = consecutive ? previous.start + interval : now;
      clock.current = { index, speed, start: interval && now - deadline < interval ? deadline : now };
    }
    if (!ready) return;
    if (index < count - 1) onPreparePlayback?.(index);
    const elapsed = performance.now() - clock.current.start;
    const fallbackDelay = Math.max(30, DEFAULT_FALLBACK_FRAME_INTERVAL_MS / speed);
    if (index >= count - 1) {
      if (pendingRestartRef.current) return;
      if (loop && count >= 2) {
        const lastDelay = canonicalSchedule[count - 1]?.delayMs ?? fallbackDelay;
        const timer = window.setTimeout(() => onChange(0), Math.max(0, lastDelay - elapsed));
        return () => window.clearTimeout(timer);
      }
      setPlaying(false);
      return;
    }
    const stepDelay = canonicalSchedule[index]?.delayMs ?? fallbackDelay;
    const timer = window.setTimeout(() => onChange(index + 1), Math.max(0, stepDelay - elapsed));
    return () => window.clearTimeout(timer);
  }, [playing, ready, index, count, onChange, speed, busy, loop, canonicalSchedule, onPreparePlayback]);
  const togglePlay = () => {
    if (count < 2 || busy) return;
    if (playing) {
      pendingRestartRef.current = false;
      setPlaying(false);
      return;
    }
    if (index >= count - 1) {
      pendingRestartRef.current = true;
      onChange(0);
    }
    setPlaying(true);
  };
  const seek = (next: number) => {
    pendingRestartRef.current = false;
    setPlaying(false);
    (onSeek ?? onChange)(Math.max(0, Math.min(Math.max(0, count - 1), next)));
  };
  const startExport = async () => {
    if (!onExport || busy || count < 2) return;
    setSubmitting(true);
    try {
      await onExport(format, speed, resolution);
      setDialogOpen(false);
    } finally {
      setSubmitting(false);
    }
  };

  const clampedStart = Math.max(1, Math.min(Math.max(1, count), activeExportOptions.startFrame));
  const clampedEnd = Math.max(clampedStart, Math.min(Math.max(1, count), activeExportOptions.endFrame));
  const progressPct =
    exportProgress && exportProgress.total > 0
      ? Math.min(100, Math.round((exportProgress.current / exportProgress.total) * 100))
      : 0;

  const exportDialog = onExport && dialogOpen && (
    <div
      role="dialog"
      aria-label={intl.formatMessage(i18n.exportTitle)}
      className="absolute bottom-full right-0 z-50 mb-2 max-h-[min(82vh,640px)] w-[376px] max-w-[calc(100vw-28px)] overflow-y-auto rounded-xl border border-border-primary bg-surface-raised p-3 text-xs text-text-primary shadow-xl"
    >
      <div className="mb-2 flex items-center justify-between">
        <strong className="font-medium text-text-primary">{intl.formatMessage(i18n.exportTitle)}</strong>
        <button
          type="button"
          className="rounded-lg p-1 text-text-secondary transition-colors hover:bg-background-secondary hover:text-text-primary"
          aria-label={intl.formatMessage(i18n.exportCancel)}
          onClick={() => (busy ? onCancelExport?.() : setDialogOpen(false))}
          disabled={busy && !onCancelExport}
        >
          <X className="h-4 w-4" />
        </button>
      </div>

      {/* Category 1: Format & Quality */}
      <section className="mb-2 space-y-2 rounded-lg border border-border-primary/80 bg-background-secondary/35 p-2.5">
        <div className="flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wider text-text-secondary">
          <Film className="h-3 w-3 opacity-80" aria-hidden="true" />
          <span>{intl.formatMessage(i18n.sectionFormat)}</span>
        </div>

        <div className="grid grid-cols-[0.9fr_1.35fr] gap-2">
          <div>
            <span className="mb-1 block text-xs font-medium text-text-secondary">
              {intl.formatMessage(i18n.format)}
            </span>
            <div
              className="no-drag grid grid-cols-3 gap-0.5 rounded-lg border border-border-primary bg-background-secondary p-0.5"
              role="radiogroup"
              aria-label={intl.formatMessage(i18n.format)}
            >
              {(
                [
                  ['webm', i18n.exportWebm],
                  ['gif', i18n.exportGif],
                  ['mp4', i18n.exportMp4],
                ] as const
              ).map(([value, label]) => (
                <button
                  key={value}
                  type="button"
                  role="radio"
                  aria-checked={format === value}
                  className={`no-drag whitespace-nowrap rounded-md px-1 py-1 text-xs transition-colors ${format === value ? 'bg-surface-raised font-medium text-text-primary shadow-sm ring-1 ring-border-primary' : 'text-text-secondary hover:text-text-primary'}`}
                  disabled={busy}
                  onClick={() => setFormat(value)}
                >
                  {value.toUpperCase()}
                  <span className="sr-only">{intl.formatMessage(label)}</span>
                </button>
              ))}
            </div>
          </div>

          <div>
            <span className="mb-1 block text-xs font-medium text-text-secondary">
              {intl.formatMessage(i18n.resolution)}
            </span>
            <div
              className="no-drag grid grid-cols-4 gap-0.5 rounded-lg border border-border-primary bg-background-secondary p-0.5"
              role="radiogroup"
              aria-label={intl.formatMessage(i18n.resolution)}
            >
              {(
                [
                  ['source', i18n.source],
                  ['1080', i18n.resolution1080],
                  ['720', i18n.resolution720],
                  ['480', i18n.resolution480],
                ] as const
              ).map(([value, label]) => (
                <button
                  key={value}
                  type="button"
                  role="radio"
                  aria-checked={resolution === value}
                  aria-label={intl.formatMessage(label)}
                  className={`no-drag whitespace-nowrap rounded-md px-1 py-1 text-xs transition-colors ${resolution === value ? 'bg-surface-raised font-medium text-text-primary shadow-sm ring-1 ring-border-primary' : 'text-text-secondary hover:text-text-primary'}`}
                  disabled={busy}
                  onClick={() => setResolution(value)}
                >
                  {value === 'source' ? intl.formatMessage(label) : value}
                  <span className="sr-only">{intl.formatMessage(label)}</span>
                </button>
              ))}
            </div>
          </div>
        </div>

        <div className="grid grid-cols-2 gap-2">
          <div>
            <span className="mb-1 block text-xs font-medium text-text-secondary">
              {intl.formatMessage(i18n.fps)}
            </span>
            <div className="no-drag grid grid-cols-4 gap-0.5 rounded-lg border border-border-primary bg-background-secondary p-0.5">
              {(
                [
                  ['auto', intl.formatMessage(i18n.fpsAuto)],
                  [24, '24'],
                  [30, '30'],
                  [60, '60'],
                ] as const
              ).map(([value, label]) => (
                <button
                  key={String(value)}
                  type="button"
                  aria-pressed={activeExportOptions.fps === value}
                  className={`no-drag whitespace-nowrap rounded-md px-0.5 py-1 text-xs transition-colors ${activeExportOptions.fps === value ? 'bg-surface-raised font-medium text-text-primary shadow-sm ring-1 ring-border-primary' : 'text-text-secondary hover:text-text-primary'}`}
                  disabled={busy}
                  onClick={() => updateExportOptions({ fps: value })}
                >
                  {label}
                </button>
              ))}
            </div>
          </div>

          <div>
            <span className="mb-1 block text-xs font-medium text-text-secondary">
              {intl.formatMessage(i18n.quality)}
            </span>
            <div className="no-drag grid grid-cols-3 gap-0.5 rounded-lg border border-border-primary bg-background-secondary p-0.5">
              {(
                [
                  ['standard', i18n.qualityStandard],
                  ['high', i18n.qualityHigh],
                  ['ultra', i18n.qualityUltra],
                ] as const
              ).map(([value, label]) => (
                <button
                  key={value}
                  type="button"
                  aria-pressed={activeExportOptions.quality === value}
                  className={`no-drag whitespace-nowrap rounded-md px-1 py-1 text-xs transition-colors ${activeExportOptions.quality === value ? 'bg-surface-raised font-medium text-text-primary shadow-sm ring-1 ring-border-primary' : 'text-text-secondary hover:text-text-primary'}`}
                  disabled={busy}
                  onClick={() => updateExportOptions({ quality: value })}
                >
                  {intl.formatMessage(label)}
                </button>
              ))}
            </div>
          </div>
        </div>
      </section>

      {/* Category 2: Range & Pacing */}
      <section className="mb-2 space-y-2 rounded-lg border border-border-primary/80 bg-background-secondary/35 p-2.5">
        <div className="flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wider text-text-secondary">
          <SlidersHorizontal className="h-3 w-3 opacity-80" aria-hidden="true" />
          <span>{intl.formatMessage(i18n.sectionRange)}</span>
        </div>

        <div className="grid grid-cols-[1.55fr_0.95fr] gap-2">
          <div>
            <div className="mb-1 flex items-center justify-between">
              <span className="text-xs font-medium text-text-secondary">
                {intl.formatMessage(i18n.frameRange)}
              </span>
              <button
                type="button"
                disabled={busy}
                onClick={() => updateExportOptions({ startFrame: 1, endFrame: Math.max(1, count) })}
                className="rounded px-1 py-0.5 text-xs text-text-secondary transition-colors hover:bg-background-secondary hover:text-text-primary"
              >
                {intl.formatMessage(i18n.allFrames)} (1–{Math.max(1, count)})
              </button>
            </div>
            <div className="flex items-center gap-1">
              <input
                type="number"
                min={1}
                max={clampedEnd}
                value={clampedStart}
                disabled={busy}
                aria-label="Start frame"
                onChange={(e) => {
                  const v = Math.max(1, Math.min(clampedEnd, Number(e.target.value) || 1));
                  updateExportOptions({ startFrame: v });
                }}
                className="no-drag h-7 min-w-0 flex-1 rounded-md border border-border-primary bg-background-primary px-2 text-xs tabular-nums outline-none"
              />
              <span className="text-text-tertiary">–</span>
              <input
                type="number"
                min={clampedStart}
                max={Math.max(1, count)}
                value={clampedEnd}
                disabled={busy}
                aria-label="End frame"
                onChange={(e) => {
                  const v = Math.max(
                    clampedStart,
                    Math.min(Math.max(1, count), Number(e.target.value) || count)
                  );
                  updateExportOptions({ endFrame: v });
                }}
                className="no-drag h-7 min-w-0 flex-1 rounded-md border border-border-primary bg-background-primary px-2 text-xs tabular-nums outline-none"
              />
            </div>
          </div>

          <label className="block">
            <span className="mb-1 block text-xs font-medium text-text-secondary">
              {intl.formatMessage(i18n.speed)}
            </span>
            <div className="flex items-center gap-1">
              <input
                type="number"
                min={0.1}
                max={10}
                step={0.1}
                inputMode="decimal"
                className="no-drag h-7 min-w-0 flex-1 rounded-md border border-border-primary bg-background-primary px-2 text-xs tabular-nums outline-none transition-colors focus:border-accent"
                aria-label={intl.formatMessage(i18n.speed)}
                value={speedText}
                disabled={busy}
                onChange={(event) => setSpeedText(event.target.value)}
                onBlur={normalizeSpeed}
                onKeyDown={(event) => {
                  if (event.key === 'Enter') normalizeSpeed();
                }}
              />
              <span className="shrink-0 text-text-secondary">×</span>
            </div>
          </label>
        </div>

        <div>
          <span className="mb-1 block text-xs font-medium text-text-secondary">
            {intl.formatMessage(i18n.sequenceMode)}
          </span>
          <div className="no-drag grid grid-cols-3 gap-1 rounded-lg border border-border-primary bg-background-secondary p-0.5">
            {(
              [
                ['once', i18n.sequenceOnce],
                ['pingpong', i18n.sequencePingpong],
                ['reverse', i18n.sequenceReverse],
              ] as const
            ).map(([value, label]) => (
              <button
                key={value}
                type="button"
                aria-pressed={activeExportOptions.sequenceMode === value}
                className={`no-drag whitespace-nowrap rounded-md px-1.5 py-1 text-xs transition-colors ${activeExportOptions.sequenceMode === value ? 'bg-surface-raised font-medium text-text-primary shadow-sm ring-1 ring-border-primary' : 'text-text-secondary hover:text-text-primary'}`}
                disabled={busy}
                onClick={() => updateExportOptions({ sequenceMode: value })}
              >
                {intl.formatMessage(label)}
              </button>
            ))}
          </div>
        </div>
      </section>

      {/* Category 3: Overlays & Watermark */}
      <section className="mb-2.5 space-y-2 rounded-lg border border-border-primary/80 bg-background-secondary/35 p-2.5">
        <div className="flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wider text-text-secondary">
          <PanelTop className="h-3 w-3 opacity-80" aria-hidden="true" />
          <span>{intl.formatMessage(i18n.sectionOverlay)}</span>
        </div>

        <div className="grid grid-cols-2 gap-1.5">
          {(
            [
              ['includeTimeHud', i18n.includeHud],
              ['includeLegend', i18n.includeLegend],
            ] as const
          ).map(([key, label]) => (
            <button
              key={key}
              type="button"
              role="switch"
              aria-checked={activeExportOptions[key]}
              disabled={busy}
              onClick={() => updateExportOptions({ [key]: !activeExportOptions[key] })}
              className="no-drag flex items-center justify-between gap-1 rounded-md border border-border-primary bg-background-primary px-2 py-1 text-xs transition-colors hover:border-border-secondary"
            >
              <span className="truncate">{intl.formatMessage(label)}</span>
              <span
                className={`flex h-3.5 w-6 shrink-0 items-center rounded-full p-0.5 transition-colors ${
                  activeExportOptions[key]
                    ? 'bg-zinc-900 dark:bg-zinc-100'
                    : 'bg-zinc-400/50 dark:bg-zinc-600/70'
                }`}
              >
                <span
                  className={`h-2.5 w-2.5 rounded-full transition-transform ${
                    activeExportOptions[key]
                      ? 'translate-x-2.5 bg-white dark:bg-zinc-950'
                      : 'translate-x-0 bg-white'
                  }`}
                />
              </span>
            </button>
          ))}
        </div>

        <label className="block">
          <span className="mb-1 block text-xs text-text-secondary">
            {intl.formatMessage(i18n.watermark)}
          </span>
          <input
            type="text"
            maxLength={48}
            disabled={busy}
            value={activeExportOptions.watermarkText}
            onChange={(e) => updateExportOptions({ watermarkText: e.target.value })}
            placeholder={intl.formatMessage(i18n.watermarkPlaceholder)}
            className="no-drag h-7 w-full rounded-md border border-border-primary bg-background-primary px-2 text-xs outline-none transition-colors focus:border-accent"
          />
        </label>
      </section>

      {busy && exportProgress && (
        <div className="mb-3 space-y-1 rounded-lg border border-border-primary bg-background-secondary/70 p-2">
          <div className="flex items-center justify-between text-xs">
            <span className="text-text-secondary">
              <span className={exportProgress.stage === 'encoding' ? 'pc-text-shimmer' : undefined}>
                {exportProgress.stage === 'encoding'
                  ? intl.formatMessage(i18n.progressEncoding)
                  : intl.formatMessage(i18n.progressRendering, {
                      current: exportProgress.current,
                      total: exportProgress.total,
                    })}
              </span>
            </span>
            <span className="font-mono font-medium tabular-nums">{progressPct}%</span>
          </div>
          <div className="h-1.5 w-full overflow-hidden rounded-full bg-background-primary">
            <div
              className="h-full rounded-full bg-zinc-900 transition-[width] duration-150 dark:bg-zinc-100"
              style={{ width: `${progressPct}%` }}
            />
          </div>
        </div>
      )}

      <div className="flex justify-end gap-2">
        <button
          type="button"
          className="no-drag rounded-lg border border-border-primary px-3 py-1.5 text-text-secondary transition-colors hover:bg-background-secondary hover:text-text-primary disabled:opacity-50"
          onClick={() => setDialogOpen(false)}
          disabled={busy}
        >
          {intl.formatMessage(i18n.exportCancel)}
        </button>
        <button
          type="button"
          className="no-drag rounded-lg bg-accent px-3 py-1.5 font-medium text-white transition-colors hover:bg-accent-hover dark:bg-zinc-100 dark:text-zinc-950 dark:hover:bg-white disabled:cursor-wait disabled:opacity-50"
          onClick={() => void startExport()}
          disabled={busy || count < 2}
        >
          <span className={busy ? 'pc-text-shimmer pc-text-shimmer-inverse' : undefined}>
            {intl.formatMessage(busy ? i18n.exporting : i18n.exportStart)}
          </span>
        </button>
      </div>
    </div>
  );

  if (embedded) {
    const pct = count > 1 ? (index / (count - 1)) * 100 : 0;
    return (
      <div
        className="relative flex h-[30px] min-w-0 flex-nowrap items-center gap-1.5 px-2"
        data-testid="result-playback"
      >
        {exportDialog}
        <div className="flex items-center gap-0.5">
          {(
            [
              [i18n.first, SkipBack, () => seek(0), false, false],
              [i18n.prev, ChevronLeft, () => seek(index - 1), false, index <= 0],
              [
                playing ? i18n.pause : i18n.play,
                playing ? Pause : Play,
                togglePlay,
                true,
                false,
              ],
              [i18n.next, ChevronRight, () => seek(index + 1), false, index >= count - 1],
              [i18n.last, SkipForward, () => seek(Math.max(0, count - 1)), false, false],
            ] as const
          ).map(([label, Icon, action, primary, edgeDisabled]) => (
            <HintTooltip key={label.id} content={intl.formatMessage(label)} side="top">
              <button
                type="button"
                onClick={action}
                disabled={count < 2 || busy || edgeDisabled}
                aria-label={intl.formatMessage(label)}
                className={`no-drag inline-flex h-[22px] w-6 shrink-0 items-center justify-center rounded-full border transition-colors disabled:opacity-35 ${
                  primary
                    ? 'viewport-border bg-[var(--viewport-hover)] hover:bg-[var(--viewport-hover)]'
                    : 'border-transparent hover:bg-[var(--viewport-hover)]'
                }`}
              >
                <Icon className="pointer-events-none h-3.5 w-3.5" />
              </button>
            </HintTooltip>
          ))}
        </div>

        <div className="relative mx-1 flex h-[22px] min-w-0 flex-1 items-center">
          <div
            className="pointer-events-none absolute inset-x-0 top-1/2 h-[2px] -translate-y-1/2"
            style={{ backgroundColor: 'var(--viewport-border)' }}
            aria-hidden="true"
          >
            <div
              className="h-full"
              style={{
                width: `${pct}%`,
                backgroundColor: 'var(--viewport-accent, #2563eb)',
              }}
            />
            {[0, 25, 50, 75, 100].map((tickPct) => (
              <span
                key={tickPct}
                className="absolute top-[3px] h-1 w-px -translate-x-1/2"
                style={{
                  left: `${tickPct}%`,
                  backgroundColor: 'var(--viewport-tick-minor, rgba(15,23,42,0.28))',
                }}
              />
            ))}
          </div>
          <input
            type="range"
            min={0}
            max={Math.max(0, count - 1)}
            value={index}
            disabled={count < 2 || busy}
            onChange={(event) => seek(Number(event.target.value))}
            className="caliper-range no-drag relative z-[1] block h-full w-full cursor-pointer"
            aria-label={intl.formatMessage(i18n.timeFrame)}
          />
        </div>

        <span
          className={`simulation-numeric shrink-0 whitespace-nowrap px-0.5 text-right text-xs tabular-nums ${
            timeText ? 'min-w-[116px]' : 'min-w-[44px]'
          }`}
        >
          {timeText ? `${timeText} · ` : ''}
          {intl.formatMessage(i18n.frame, { current: index + 1, total: count || 1 })}
        </span>

        <HintTooltip content={intl.formatMessage(i18n.loop)} side="top">
          <button
            type="button"
            onClick={() => setLoop((value) => !value)}
            disabled={count < 2 || busy}
            aria-label={intl.formatMessage(i18n.loop)}
            aria-pressed={loop}
            className={`no-drag inline-flex h-[22px] w-6 shrink-0 items-center justify-center rounded-full border transition-colors disabled:opacity-40 ${
              loop
                ? 'border-[var(--viewport-accent,#2563eb)] bg-[var(--viewport-accent,#2563eb)] text-[var(--viewport-accent-fg,#ffffff)]'
                : 'border-transparent opacity-75 hover:bg-[var(--viewport-hover)] hover:opacity-100'
            }`}
          >
            <Repeat className="h-3 w-3" aria-hidden="true" />
          </button>
        </HintTooltip>

        <AppSelect
          size="xs"
          tone="viewport"
          aria-label={intl.formatMessage(i18n.speed)}
          value={speedText}
          disabled={count < 2 || busy}
          onValueChange={(value) => setSpeedText(value)}
          className="no-drag h-[22px] w-auto min-w-[54px] shrink-0 rounded-full px-2 text-xs"
          options={[
            ...(!['0.25', '0.5', '1', '2', '4'].includes(speedText)
              ? [{ value: speedText, label: `${speedText}×` }]
              : []),
            { value: '0.25', label: '0.25×' },
            { value: '0.5', label: '0.5×' },
            { value: '1', label: '1×' },
            { value: '2', label: '2×' },
            { value: '4', label: '4×' },
          ]}
        />

        {onExport && (
          <HintTooltip content={intl.formatMessage(i18n.export)} side="top">
            <button
              type="button"
              className="no-drag inline-flex h-[22px] w-6 shrink-0 items-center justify-center rounded-[3px] transition-colors hover:bg-[var(--viewport-hover)] disabled:cursor-wait disabled:opacity-40"
              aria-label={intl.formatMessage(i18n.export)}
              disabled={busy || count < 2}
              onClick={() => setDialogOpen((value) => !value)}
            >
              <Clapperboard className="h-3.5 w-3.5" />
            </button>
          </HintTooltip>
        )}
      </div>
    );
  }

  return (
    <div className="relative min-w-0 space-y-2" data-testid="result-playback">
      {exportDialog}
      <div className="flex h-8 min-h-8 flex-nowrap items-center gap-1">
        {(
          [
            [i18n.first, SkipBack, () => seek(0), false],
            [i18n.prev, ChevronLeft, () => seek(index - 1), index <= 0],
            [
              playing ? i18n.pause : i18n.play,
              playing ? Pause : Play,
              togglePlay,
              false,
            ],
            [i18n.next, ChevronRight, () => seek(index + 1), index >= count - 1],
            [i18n.last, SkipForward, () => seek(Math.max(0, count - 1)), false],
          ] as const
        ).map(([label, Icon, action, edgeDisabled]) => (
          <HintTooltip key={label.id} content={intl.formatMessage(label)} side="top">
            <button
              type="button"
              onClick={action}
              disabled={count < 2 || busy || edgeDisabled}
              aria-label={intl.formatMessage(label)}
              className="no-drag flex h-8 w-8 shrink-0 items-center justify-center rounded-lg text-text-primary transition-colors hover:bg-background-tertiary disabled:opacity-40"
            >
              <Icon className="pointer-events-none h-4 w-4" />
            </button>
          </HintTooltip>
        ))}
        <span className="ml-auto shrink-0 whitespace-nowrap text-xs tabular-nums text-text-secondary">
          {intl
            .formatMessage(i18n.frame, { current: index + 1, total: count || 1 })
            .split(/(\d+(?:[.,]\d+)?)/g)
            .map((part, partIndex) =>
              /\d/.test(part) ? (
                <span key={partIndex} className="simulation-numeric font-medium text-text-primary tabular-nums">
                  {part}
                </span>
              ) : (
                <span key={partIndex}>{part}</span>
              )
            )}
        </span>
        {onExport && (
          <HintTooltip content={intl.formatMessage(i18n.export)} side="top">
            <button
              type="button"
              className="no-drag ml-1 inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-lg text-text-secondary transition-colors hover:bg-background-tertiary hover:text-text-primary disabled:cursor-wait disabled:opacity-50"
              aria-label={intl.formatMessage(i18n.export)}
              disabled={busy || count < 2}
              onClick={() => setDialogOpen((value) => !value)}
            >
              <Clapperboard className="h-4 w-4" />
            </button>
          </HintTooltip>
        )}
      </div>
      <input
        type="range"
        min={0}
        max={Math.max(0, count - 1)}
        value={index}
        disabled={count < 2 || busy}
        onChange={(event) => seek(Number(event.target.value))}
        className="square-range no-drag block h-3.5 w-full"
        aria-label={intl.formatMessage(i18n.timeFrame)}
      />
    </div>
  );
}
