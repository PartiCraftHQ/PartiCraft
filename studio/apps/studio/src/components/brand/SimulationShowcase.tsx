import { useEffect, useRef, useState, type ComponentRef } from 'react';
import { ArrowUpRight } from 'lucide-react';
import { defineMessages, useIntl } from '../../i18n';
import { HintTooltip } from '../ui/Tooltip';
import { useTheme } from '../../contexts/ThemeContext';
import type { ShowcaseCaseId } from './showcaseCases';
import shearlightPoster from '../../assets/showcase/shear-light-approved.webp';
import sheardarkPoster from '../../assets/showcase/shear-dark-approved.webp';
import wakelightPoster from '../../assets/showcase/wake-light-approved.webp';
import wakedarkPoster from '../../assets/showcase/wake-dark-approved.webp';

const approvedVideos = import.meta.glob<string>('../../assets/showcase/*-approved.webm', {
  eager: true,
  import: 'default',
});

export type ShowcaseVideoAssetName =
  | 'shear-light-approved.webm'
  | 'shear-dark-approved.webm'
  | 'wake-light-approved.webm'
  | 'wake-dark-approved.webm';

export type ShowcaseVideoMap = Partial<Record<ShowcaseVideoAssetName, string>>;

function resolveApprovedVideo(
  fileName: ShowcaseVideoAssetName,
  overrides?: ShowcaseVideoMap
): string | undefined {
  if (overrides !== undefined) {
    return overrides[fileName];
  }
  return (
    approvedVideos[`../../assets/showcase/${fileName}`] ??
    Object.entries(approvedVideos).find(([key]) => key.endsWith(`/${fileName}`))?.[1]
  );
}

const messages = defineMessages({
  shear: { id: 'hub.showcase.shear', defaultMessage: 'Kelvin–Helmholtz instability' },
  shearInfo: {
    id: 'hub.showcase.shearInfo',
    defaultMessage: 'Vorticity · A shear layer rolls into vortices.',
  },
  wake: { id: 'hub.showcase.wake', defaultMessage: 'Flow past a cylinder' },
  wakeInfo: {
    id: 'hub.showcase.wakeVorticity',
    defaultMessage: 'Vorticity · Alternating vortices shed behind the cylinder.',
  },
  tryInPartiCraft: {
    id: 'hub.showcase.tryInPartiCraft',
    defaultMessage: 'Try in PartiCraft',
  },
});
const clips: ReadonlyArray<{
  id: ShowcaseCaseId;
  title: (typeof messages)['shear'] | (typeof messages)['wake'];
  info: (typeof messages)['shearInfo'] | (typeof messages)['wakeInfo'];
  media: {
    light: [ShowcaseVideoAssetName, string];
    dark: [ShowcaseVideoAssetName, string];
  };
}> = [
  {
    id: 'shear',
    title: messages.shear,
    info: messages.shearInfo,
    media: {
      light: ['shear-light-approved.webm', shearlightPoster],
      dark: ['shear-dark-approved.webm', sheardarkPoster],
    },
  },
  {
    id: 'wake',
    title: messages.wake,
    info: messages.wakeInfo,
    media: {
      light: ['wake-light-approved.webm', wakelightPoster],
      dark: ['wake-dark-approved.webm', wakedarkPoster],
    },
  },
];

/** Approved native particle renders, with no runtime RGB or alpha rewriting. */
export function SimulationShowcase({
  onTryCase,
  disabled = false,
  videoSources,
}: {
  onTryCase?: (caseId: ShowcaseCaseId) => void;
  disabled?: boolean;
  videoSources?: ShowcaseVideoMap;
}) {
  const intl = useIntl();
  const { resolvedTheme, resolvedThemeId } = useTheme();
  const themeVariant: 'light' | 'dark' = resolvedThemeId
    ? resolvedThemeId === 'dark' || resolvedThemeId === 'slate'
      ? 'dark'
      : 'light'
    : (resolvedTheme ?? 'light');
  const region = useRef<HTMLElement>(null);
  const video = useRef<ComponentRef<'video'>>(null);
  const switchTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const [playing, setPlaying] = useState(false);
  const [index, setIndex] = useState(0);
  const [switching, setSwitching] = useState(false);
  const [ready, setReady] = useState(false);
  const [failed, setFailed] = useState(false);
  const clip = clips[index];
  const [videoFile, poster] = clip.media[themeVariant];
  const source = resolveApprovedVideo(videoFile, videoSources);
  useEffect(() => {
    const media = window.matchMedia('(prefers-reduced-motion: reduce)');
    let visible = true;
    const sync = () => setPlaying(visible && !document.hidden && !media.matches);
    const observer = new window.IntersectionObserver(([entry]) => {
      visible = entry.isIntersecting;
      sync();
    });
    if (region.current) observer.observe(region.current);
    media.addEventListener('change', sync);
    document.addEventListener('visibilitychange', sync);
    sync();
    return () => {
      observer.disconnect();
      media.removeEventListener('change', sync);
      document.removeEventListener('visibilitychange', sync);
    };
  }, []);
  useEffect(() => () => clearTimeout(switchTimer.current), []);
  useEffect(() => {
    setReady(false);
    setFailed(false);
  }, [source]);
  useEffect(() => {
    let current = true;
    if (source && playing && ready)
      void video.current?.play().catch((error: unknown) => {
        if (current && !(error instanceof DOMException && error.name === 'AbortError'))
          setFailed(true);
      });
    else video.current?.pause();
    return () => {
      current = false;
    };
  }, [playing, ready, source]);
  const choose = (value: number) => {
    if (value === index && !switching) return;
    clearTimeout(switchTimer.current);
    if (!playing) {
      setIndex(value);
      setSwitching(false);
      return;
    }
    setSwitching(true);
    switchTimer.current = setTimeout(() => {
      setIndex(value);
      setSwitching(false);
    }, 180);
  };
  return (
    <figure
      className="pc-home-kelvin"
      ref={region}
      tabIndex={0}
      aria-label={intl.formatMessage(clip.title)}
      data-case={index}
      data-theme={themeVariant}
    >
      <div className={`pc-home-kelvin-media${switching ? ' is-switching' : ''}`}>
        {source && playing && !failed ? (
          <video
            key={source}
            ref={video}
            src={source}
            muted
            playsInline
            preload="auto"
            style={{ opacity: ready ? 1 : 0 }}
            aria-label={intl.formatMessage(clip.title)}
            onLoadedData={() => setReady(true)}
            onError={() => setFailed(true)}
            onEnded={() => {
              if (!switching) setIndex((value) => (value + 1) % clips.length);
            }}
          />
        ) : (
          <img src={poster} alt={intl.formatMessage(clip.title)} draggable={false} />
        )}
      </div>
      {onTryCase && (
        <button
          type="button"
          data-testid="showcase-try-button"
          className="pc-showcase-try"
          disabled={disabled}
          onClick={() => onTryCase(clip.id)}
        >
          <span>{intl.formatMessage(messages.tryInPartiCraft)}</span>
          <ArrowUpRight size={12} strokeWidth={2} aria-hidden="true" />
        </button>
      )}
      <figcaption>
        <strong>{intl.formatMessage(clip.title)}</strong>
        <div className="pc-showcase-description">
          <span>{intl.formatMessage(clip.info)}</span>
          <div className="pc-showcase-dots">
            {clips.map((item, i) => (
              <HintTooltip key={item.title.id} content={intl.formatMessage(item.title)} side="top">
                <button
                  type="button"
                  aria-label={intl.formatMessage(item.title)}
                  aria-pressed={i === index}
                  onClick={() => choose(i)}
                >
                  <span aria-hidden="true" />
                </button>
              </HintTooltip>
            ))}
          </div>
        </div>
      </figcaption>
    </figure>
  );
}
