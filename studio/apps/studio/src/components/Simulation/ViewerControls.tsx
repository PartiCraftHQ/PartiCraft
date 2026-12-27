import { useCallback, useId, useRef, useState } from 'react';
import {
  ArrowLeftRight,
  Blend,
  CircleDot,
  Compass,
  Grid3x3,
  Palette,
  RotateCcw,
  Ruler,
  Scan,
  Scissors,
  SlidersHorizontal,
  SquareDashed,
  View,
} from 'lucide-react';
import { defineMessages, useIntl } from '../../i18n';
import type { SurfaceMode, ViewSettings } from './SimulationScene';
import type { BackgroundStyle, SectionAxis } from './viewSettings';
import { formatScaleNumber } from './viewerColors';
import { RenderingControls } from './RenderingControls';
import { CadPartIcon, ParticleDotsIcon } from '../DeliverableFileIcon';
import { AppSelect } from '../ui/AppSelect';
import { HintTooltip } from '../ui/Tooltip';
import { ViewportCapturePopover } from '../Viewport/ViewportCapturePopover';
import type { ViewportCapturePreferences } from '../../utils/screenshotSettings';

const i18n = defineMessages({
  controls: { id: 'mpm.viewer.controls', defaultMessage: 'View controls' },
  screenshot: { id: 'geometry.result.screenshot', defaultMessage: 'Save image' },
  sectionCamera: { id: 'mpm.viewer.sectionCamera', defaultMessage: 'Camera & view' },
  sectionParticles: { id: 'mpm.viewer.sectionParticles', defaultMessage: 'Particles & shading' },
  sectionModel: { id: 'mpm.viewer.sectionModel', defaultMessage: 'Model & domain' },
  sectionClipHeading: { id: 'mpm.viewer.sectionClipHeading', defaultMessage: 'Section view' },
  sectionClipToggle: { id: 'mpm.viewer.sectionClipToggle', defaultMessage: 'Enable section' },
  sectionClipAxis: { id: 'mpm.viewer.sectionClipAxis', defaultMessage: 'Section plane axis' },
  sectionClipFlip: { id: 'mpm.viewer.sectionClipFlip', defaultMessage: 'Flip side' },
  sectionClipPosition: { id: 'mpm.viewer.sectionClipPosition', defaultMessage: 'Plane position' },
  sectionBackground: { id: 'mpm.viewer.sectionBackground', defaultMessage: 'Background style' },
  reset: { id: 'mpm.viewer.resetView', defaultMessage: 'Restore initial view' },
  axisViews: { id: 'mpm.viewer.axisViews', defaultMessage: 'Axis-aligned views' },
  axisView: { id: 'mpm.viewer.axisView', defaultMessage: '{axis} view' },
  perspective: { id: 'mpm.viewer.perspective', defaultMessage: 'Perspective' },
  dimensions: { id: 'mpm.viewer.dimensions', defaultMessage: 'Dimension rulers' },
  domain: { id: 'mpm.viewer.domain', defaultMessage: 'Computational domain' },
  computationalGrid: {
    id: 'mpm.viewer.computationalGrid',
    defaultMessage: 'Computational grid',
  },
  octreeGrid: {
    id: 'mpm.viewer.octreeGrid',
    defaultMessage: 'Octree grid',
  },
  rectilinearGrid: {
    id: 'mpm.viewer.rectilinearGrid',
    defaultMessage: 'Rectilinear grid',
  },
  background: { id: 'mpm.viewer.background', defaultMessage: 'Background color' },
  customBackground: {
    id: 'mpm.viewer.customBackground',
    defaultMessage: 'Custom background color',
  },
  bgSolid: { id: 'mpm.viewer.bgSolid', defaultMessage: 'Solid' },
  bgGradient: { id: 'mpm.viewer.bgGradient', defaultMessage: 'Gradient' },
  bgStudio: { id: 'mpm.viewer.bgStudio', defaultMessage: 'Studio' },
  bgGrid: { id: 'mpm.viewer.bgGrid', defaultMessage: 'Grid' },
  followTheme: { id: 'mpm.viewer.followTheme', defaultMessage: 'Follow theme' },
  white: { id: 'mpm.viewer.backgroundWhite', defaultMessage: 'White background' },
  gray: { id: 'mpm.viewer.backgroundGray', defaultMessage: 'Gray background' },
  slate: { id: 'mpm.viewer.backgroundSlate', defaultMessage: 'Slate dark background' },
  dark: { id: 'mpm.viewer.backgroundDark', defaultMessage: 'Dark background' },
  particles: { id: 'mpm.viewer.particles', defaultMessage: 'Show particles' },
  wireframe: { id: 'mpm.viewer.wireframe', defaultMessage: 'Wireframe' },
  translucent: { id: 'mpm.viewer.transparent', defaultMessage: 'Translucent' },
  solid: { id: 'mpm.viewer.solidMode', defaultMessage: 'Solid' },
  displayMode: { id: 'mpm.viewer.displayMode', defaultMessage: 'Surface display' },
  selectionMode: { id: 'mpm.viewer.selectionMode', defaultMessage: 'Surface picking' },
  surface: { id: 'mpm.viewer.connectedSurface', defaultMessage: 'Connected surface' },
  triangle: { id: 'mpm.viewer.triangle', defaultMessage: 'Single face' },
});

const BG_STYLES: ReadonlyArray<{
  id: BackgroundStyle;
  label: keyof typeof i18n;
}> = [
  { id: 'solid', label: 'bgSolid' },
  { id: 'gradient', label: 'bgGradient' },
  { id: 'studio', label: 'bgStudio' },
  { id: 'grid', label: 'bgGrid' },
];

export function ViewerControls({
  settings,
  onSettingsChange,
  followingTheme = false,
  onFollowTheme,
  onReset,
  onAxisView,
  mode,
  onModeChange,
  showParticles,
  onParticlesChange,
  showDomain = true,
  onDomainChange,
  showGrid = false,
  onGridChange,
  gridKind,
  selectionMode = 'surface',
  onSelectionModeChange,
  hasParticles = false,
  waterAvailable = false,
  sectionBounds,
  sectionUnit = 'm',
  onScreenshot,
  onCapture,
  captureCanvasSize,
  screenshotDisabled = false,
}: {
  settings: ViewSettings;
  onSettingsChange: (settings: ViewSettings) => void;
  followingTheme?: boolean;
  onFollowTheme?: () => void;
  onReset: () => void;
  onAxisView: (axis: 'x' | 'y' | 'z') => void;
  mode: SurfaceMode;
  onModeChange?: (mode: SurfaceMode) => void;
  showParticles: boolean;
  onParticlesChange?: (visible: boolean) => void;
  showDomain?: boolean;
  onDomainChange?: (visible: boolean) => void;
  showGrid?: boolean;
  onGridChange?: (visible: boolean) => void;
  gridKind?: string;
  selectionMode?: 'surface' | 'triangle';
  onSelectionModeChange?: (mode: 'surface' | 'triangle') => void;
  hasParticles?: boolean;
  waterAvailable?: boolean;
  sectionBounds?: { min: [number, number, number]; max: [number, number, number] } | null;
  sectionUnit?: string;
  onScreenshot?: () => void;
  onCapture?: (prefs: ViewportCapturePreferences) => void | Promise<void>;
  captureCanvasSize?: { width: number; height: number } | null;
  screenshotDisabled?: boolean;
}) {
  const intl = useIntl();
  const panelId = useId();
  const [open, setOpen] = useState(false);
  const childSelectOpenRef = useRef(0);
  const handleChildSelectOpenChange = useCallback((isOpen: boolean) => {
    childSelectOpenRef.current = Math.max(0, childSelectOpenRef.current + (isOpen ? 1 : -1));
    if (isOpen) {
      setOpen(true);
    }
  }, []);
  const container = useRef<HTMLDivElement>(null);
  const row =
    'viewport-text viewport-button no-drag flex min-h-8 w-full items-center gap-2 rounded-lg px-2 text-left text-xs transition-colors focus-visible:outline focus-visible:outline-2 focus-visible:outline-current';
  const showModelSection = Boolean(
    onModeChange || onDomainChange || onGridChange || onSelectionModeChange || onParticlesChange
  );
  const sectionAxisIdx = settings.sectionAxis === 'x' ? 0 : settings.sectionAxis === 'y' ? 1 : 2;
  const sectionCoordLabel = (() => {
    if (!sectionBounds) return `${Math.round(settings.sectionPosition * 100)}%`;
    const minCoord = sectionBounds.min[sectionAxisIdx];
    const span = sectionBounds.max[sectionAxisIdx] - minCoord;
    const coordVal = minCoord + span * settings.sectionPosition;
    const absSpan = Math.abs(span);
    const formatted =
      absSpan > 0 && Math.abs(coordVal) / absSpan > 500
        ? formatScaleNumber(coordVal, absSpan)
        : String(Number(coordVal.toPrecision(3)));
    return `${formatted} ${sectionUnit}`;
  })();

  const effectiveCapture = onCapture ?? (onScreenshot ? () => onScreenshot() : undefined);

  return (
    <div
      data-testid="viewport-topright-actions"
      className="no-drag pointer-events-none absolute right-2.5 top-2.5 z-30 flex items-start gap-1.5"
    >
      {effectiveCapture && (
        <ViewportCapturePopover
          onCapture={effectiveCapture}
          disabled={screenshotDisabled}
          supportsSvg={Boolean(onCapture)}
          canvasSize={captureCanvasSize}
          ariaLabel={intl.formatMessage(i18n.screenshot)}
        />
      )}
      <div
        ref={container}
        className="pointer-events-auto relative"
        onMouseEnter={() => setOpen(true)}
        onMouseLeave={() => {
          if (childSelectOpenRef.current > 0) return;
          const active = document.activeElement as HTMLElement;
          if (container.current?.contains(active) && active.matches(':focus-visible')) return;
          if (container.current?.contains(active)) active.blur();
          setOpen(false);
        }}
        onFocus={() => setOpen(true)}
        onBlur={(event) => {
          if (childSelectOpenRef.current > 0) return;
          if (
            !event.currentTarget.contains(event.relatedTarget) &&
            !event.currentTarget.matches(':hover')
          )
            setOpen(false);
        }}
        onKeyDown={(event) => {
          if (event.key === 'Escape' && childSelectOpenRef.current === 0) {
            (document.activeElement as HTMLElement)?.blur();
            setOpen(false);
          }
        }}
      >
        <HintTooltip content={open ? undefined : intl.formatMessage(i18n.controls)} side="bottom">
          <button
            type="button"
            className="viewport-panel viewport-button viewport-border pointer-events-auto no-drag flex h-8 w-8 items-center justify-center rounded-full border shadow-sm backdrop-blur-md transition-colors"
            aria-label={intl.formatMessage(i18n.controls)}
            aria-expanded={open}
            aria-controls={panelId}
            onClick={() => setOpen((current) => !current)}
          >
            <SlidersHorizontal className="pointer-events-none h-4 w-4" />
          </button>
        </HintTooltip>
        <div
          id={panelId}
          role="group"
          aria-label={intl.formatMessage(i18n.controls)}
          aria-hidden={!open}
          inert={!open}
          className={`pointer-events-auto absolute right-0 top-full z-20 pt-1.5 transition-[opacity,transform] duration-150 ease-out motion-reduce:transition-none ${open ? 'translate-y-0 opacity-100' : 'pointer-events-none -translate-y-1 opacity-0'}`}
        >
          <div className="viewport-panel viewport-border max-h-[calc(100dvh-210px)] w-[252px] space-y-2.5 overflow-auto rounded-2xl border p-2.5 shadow-xl backdrop-blur-xl">
        {/* Category 1: Camera & View */}
        <section className="space-y-1">
          <div className="viewport-muted flex items-center gap-1.5 px-2 text-xs font-semibold uppercase tracking-wider">
            <Compass className="h-3 w-3 opacity-75" aria-hidden="true" />
            <span>{intl.formatMessage(i18n.sectionCamera)}</span>
          </div>
          <button type="button" className={row} onClick={onReset}>
            <RotateCcw className="pointer-events-none h-3.5 w-3.5 opacity-80" />
            <span className="font-medium">{intl.formatMessage(i18n.reset)}</span>
          </button>
          <div
            className="viewport-soft viewport-border grid grid-cols-3 gap-0.5 rounded-lg border p-0.5"
            role="group"
            aria-label={intl.formatMessage(i18n.axisViews)}
          >
            {(['x', 'y', 'z'] as const).map((axis) => (
              <button
                key={axis}
                type="button"
                aria-label={intl.formatMessage(i18n.axisView, { axis: axis.toUpperCase() })}
                className="viewport-button no-drag flex h-7 items-center justify-center rounded-md text-xs font-medium transition-colors"
                onClick={() => onAxisView(axis)}
              >
                {axis.toUpperCase()}
              </button>
            ))}
          </div>
          {(
            [
              ['perspective', i18n.perspective, View],
              ['dimensions', i18n.dimensions, Ruler],
            ] as const
          ).map(([key, label, Icon]) => (
            <button
              key={key}
              type="button"
              className={row}
              role="switch"
              aria-checked={settings[key]}
              onClick={() => onSettingsChange({ ...settings, [key]: !settings[key] })}
            >
              <Icon className="pointer-events-none h-3.5 w-3.5 opacity-80" />
              <span className="flex-1">{intl.formatMessage(label)}</span>
              <span
                className={`flex h-4 w-7 items-center rounded-full p-0.5 transition-colors ${
                  settings[key]
                    ? 'bg-[var(--viewport-accent,#2563eb)]'
                    : 'bg-[var(--viewport-bar-stroke,rgba(128,128,128,0.35))]'
                }`}
              >
                <span
                  className={`h-3 w-3 rounded-full shadow-sm transition-transform ${
                    settings[key]
                      ? 'translate-x-3 bg-[var(--viewport-accent-fg,#ffffff)]'
                      : 'translate-x-0 bg-white'
                  }`}
                />
              </span>
            </button>
          ))}
        </section>

        {/* Category 2: Particles & Shading */}
        <section className="viewport-border space-y-1.5 border-t pt-2">
          <div className="viewport-muted flex items-center gap-1.5 px-2 text-xs font-semibold uppercase tracking-wider">
            <ParticleDotsIcon className="h-3 w-3 opacity-75" aria-hidden="true" />
            <span>{intl.formatMessage(i18n.sectionParticles)}</span>
          </div>
          <RenderingControls
            settings={settings}
            onChange={onSettingsChange}
            hasParticles={hasParticles}
            waterAvailable={waterAvailable}
            onSelectOpenChange={handleChildSelectOpenChange}
          />
        </section>

        {/* Category 3: Model & Domain */}
        {showModelSection && (
          <section className="viewport-border space-y-1.5 border-t pt-2">
            <div className="viewport-muted flex items-center gap-1.5 px-2 text-xs font-semibold uppercase tracking-wider">
              <CadPartIcon className="h-3 w-3 opacity-75" aria-hidden="true" />
              <span>{intl.formatMessage(i18n.sectionModel)}</span>
            </div>
            {onModeChange && (
              <div role="group" aria-label={intl.formatMessage(i18n.displayMode)}>
                <div className="viewport-soft viewport-border grid grid-cols-3 gap-0.5 rounded-lg border p-0.5">
                  {(
                    [
                      ['wireframe', i18n.wireframe, Scan],
                      ['translucent', i18n.translucent, Blend],
                      ['solid', i18n.solid, CadPartIcon],
                    ] as const
                  ).map(([value, label, Icon]) => (
                    <button
                      key={value}
                      type="button"
                      aria-pressed={mode === value}
                      onClick={() => onModeChange(value)}
                      className={`no-drag flex flex-col items-center justify-center gap-0.5 rounded-md px-1 py-1.5 text-xs transition-colors ${
                        mode === value
                          ? 'bg-[var(--viewport-accent,#2563eb)] font-medium text-[var(--viewport-accent-fg,#ffffff)] shadow-sm'
                          : 'viewport-button opacity-80'
                      }`}
                    >
                      <Icon className="pointer-events-none h-3.5 w-3.5" />
                      <span className="truncate">{intl.formatMessage(label)}</span>
                    </button>
                  ))}
                </div>
              </div>
            )}
            {onDomainChange && (
              <button
                type="button"
                className={row}
                role="switch"
                aria-checked={showDomain}
                onClick={() => onDomainChange(!showDomain)}
              >
                <SquareDashed className="pointer-events-none h-3.5 w-3.5 opacity-80" />
                <span className="flex-1">{intl.formatMessage(i18n.domain)}</span>
                <span
                  className={`flex h-4 w-7 items-center rounded-full p-0.5 transition-colors ${
                    showDomain
                      ? 'bg-[var(--viewport-accent,#2563eb)]'
                      : 'bg-[var(--viewport-bar-stroke,rgba(128,128,128,0.35))]'
                  }`}
                >
                  <span
                    className={`h-3 w-3 rounded-full shadow-sm transition-transform ${
                      showDomain
                        ? 'translate-x-3 bg-[var(--viewport-accent-fg,#ffffff)]'
                        : 'translate-x-0 bg-white'
                    }`}
                  />
                </span>
              </button>
            )}
            {onGridChange && (
              <button
                type="button"
                className={row}
                role="switch"
                aria-checked={showGrid}
                onClick={() => onGridChange(!showGrid)}
              >
                <Grid3x3 className="pointer-events-none h-3.5 w-3.5 opacity-80" />
                <span className="flex-1">
                  {intl.formatMessage(
                    gridKind === 'octree'
                      ? i18n.octreeGrid
                      : gridKind === 'orthogonal' || gridKind === 'rectilinear'
                        ? i18n.rectilinearGrid
                        : i18n.computationalGrid
                  )}
                </span>
                <span
                  className={`flex h-4 w-7 items-center rounded-full p-0.5 transition-colors ${
                    showGrid
                      ? 'bg-[var(--viewport-accent,#2563eb)]'
                      : 'bg-[var(--viewport-bar-stroke,rgba(128,128,128,0.35))]'
                  }`}
                >
                  <span
                    className={`h-3 w-3 rounded-full shadow-sm transition-transform ${
                      showGrid
                        ? 'translate-x-3 bg-[var(--viewport-accent-fg,#ffffff)]'
                        : 'translate-x-0 bg-white'
                    }`}
                  />
                </span>
              </button>
            )}
            {onParticlesChange && (
              <button
                type="button"
                className={row}
                aria-pressed={showParticles}
                onClick={() => onParticlesChange(!showParticles)}
              >
                <CircleDot className="pointer-events-none h-3.5 w-3.5 opacity-80" />
                <span className="flex-1">{intl.formatMessage(i18n.particles)}</span>
                <span
                  className={`flex h-4 w-7 items-center rounded-full p-0.5 transition-colors ${
                    showParticles
                      ? 'bg-[var(--viewport-accent,#2563eb)]'
                      : 'bg-[var(--viewport-bar-stroke,rgba(128,128,128,0.35))]'
                  }`}
                >
                  <span
                    className={`h-3 w-3 rounded-full shadow-sm transition-transform ${
                      showParticles
                        ? 'translate-x-3 bg-[var(--viewport-accent-fg,#ffffff)]'
                        : 'translate-x-0 bg-white'
                    }`}
                  />
                </span>
              </button>
            )}
            {onSelectionModeChange && (
              <div className="px-1.5 space-y-1">
                <label
                  className="viewport-muted block text-xs font-medium"
                  htmlFor={`${panelId}-picking`}
                >
                  {intl.formatMessage(i18n.selectionMode)}
                </label>
                <AppSelect
                  id={`${panelId}-picking`}
                  size="sm"
                  tone="viewport"
                  value={selectionMode}
                  onOpenChange={handleChildSelectOpenChange}
                  onValueChange={(value) => onSelectionModeChange(value as 'surface' | 'triangle')}
                  options={[
                    { value: 'surface', label: intl.formatMessage(i18n.surface) },
                    { value: 'triangle', label: intl.formatMessage(i18n.triangle) },
                  ]}
                />
              </div>
            )}
          </section>
        )}

        {/* Category 3b: Section View */}
        <section className="viewport-border space-y-1.5 border-t pt-2">
          <div className="viewport-muted flex items-center gap-1.5 px-2 text-xs font-semibold uppercase tracking-wider">
            <Scissors className="h-3 w-3 opacity-75" aria-hidden="true" />
            <span>{intl.formatMessage(i18n.sectionClipHeading)}</span>
          </div>
          <button
            type="button"
            className={row}
            role="switch"
            aria-checked={settings.sectionEnabled}
            data-testid="post-section-toggle"
            onClick={() =>
              onSettingsChange({
                ...settings,
                sectionEnabled: !settings.sectionEnabled,
              })
            }
          >
            <Scissors className="pointer-events-none h-3.5 w-3.5 opacity-80" />
            <span className="flex-1">{intl.formatMessage(i18n.sectionClipToggle)}</span>
            <span
              className={`flex h-4 w-7 items-center rounded-full p-0.5 transition-colors ${
                settings.sectionEnabled
                  ? 'bg-[var(--viewport-accent,#2563eb)]'
                  : 'bg-[var(--viewport-bar-stroke,rgba(128,128,128,0.35))]'
              }`}
            >
              <span
                className={`h-3 w-3 rounded-full shadow-sm transition-transform ${
                  settings.sectionEnabled
                    ? 'translate-x-3 bg-[var(--viewport-accent-fg,#ffffff)]'
                    : 'translate-x-0 bg-white'
                }`}
              />
            </span>
          </button>
          {settings.sectionEnabled && (
            <div className="space-y-1.5 px-1.5 pt-0.5">
              <div className="flex items-center gap-1">
                <div
                  className="viewport-soft viewport-border grid flex-1 grid-cols-3 gap-0.5 rounded-lg border p-0.5"
                  role="group"
                  aria-label={intl.formatMessage(i18n.sectionClipAxis)}
                >
                  {(['x', 'y', 'z'] as SectionAxis[]).map((axis) => {
                    const active = settings.sectionAxis === axis;
                    return (
                      <button
                        key={axis}
                        type="button"
                        aria-pressed={active}
                        onClick={() => onSettingsChange({ ...settings, sectionAxis: axis })}
                        className={`no-drag flex h-6 items-center justify-center rounded-md text-xs font-medium transition-colors ${
                          active
                            ? 'bg-[var(--viewport-accent,#2563eb)] text-[var(--viewport-accent-fg,#ffffff)] shadow-sm'
                            : 'viewport-button opacity-80'
                        }`}
                      >
                        {axis.toUpperCase()}
                      </button>
                    );
                  })}
                </div>
                <HintTooltip content={intl.formatMessage(i18n.sectionClipFlip)} side="top">
                  <button
                    type="button"
                    aria-pressed={settings.sectionInverted}
                    aria-label={intl.formatMessage(i18n.sectionClipFlip)}
                    onClick={() =>
                      onSettingsChange({
                        ...settings,
                        sectionInverted: !settings.sectionInverted,
                      })
                    }
                    className={`no-drag flex h-7 w-7 shrink-0 items-center justify-center rounded-lg border transition-colors ${
                      settings.sectionInverted
                        ? 'border-[var(--viewport-accent,#2563eb)] bg-[var(--viewport-accent,#2563eb)] text-[var(--viewport-accent-fg,#ffffff)]'
                        : 'viewport-soft viewport-border viewport-button opacity-85'
                    }`}
                  >
                    <ArrowLeftRight className="h-3.5 w-3.5" />
                  </button>
                </HintTooltip>
              </div>
              <label className="block space-y-1">
                <span className="viewport-muted flex items-center justify-between text-xs">
                  <span>{intl.formatMessage(i18n.sectionClipPosition)}</span>
                  <span className="simulation-numeric font-medium tabular-nums">
                    {sectionCoordLabel}
                  </span>
                </span>
                <input
                  type="range"
                  min={0}
                  max={1}
                  step={0.01}
                  value={settings.sectionPosition}
                  aria-label={intl.formatMessage(i18n.sectionClipPosition)}
                  data-testid="post-section-slider"
                  onChange={(event) =>
                    onSettingsChange({
                      ...settings,
                      sectionPosition: Number(event.target.value),
                    })
                  }
                  className="no-drag h-1.5 w-full cursor-pointer accent-[var(--viewport-accent,#2563eb)]"
                />
              </label>
            </div>
          )}
        </section>

        {/* Category 4: Background Style & Palette */}
        <section className="viewport-border space-y-2 border-t px-1.5 pt-2 pb-0.5">
          <div className="flex items-center justify-between gap-1.5 px-0.5">
            <div className="viewport-muted flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wider">
              <Grid3x3 className="h-3 w-3 opacity-75" aria-hidden="true" />
              <span>{intl.formatMessage(i18n.sectionBackground)}</span>
            </div>
            {onFollowTheme && (
              <button
                type="button"
                aria-pressed={followingTheme}
                onClick={onFollowTheme}
                className={`no-drag rounded-full border px-1.5 py-0.5 text-xs font-medium transition-colors ${
                  followingTheme
                    ? 'border-[var(--viewport-accent,#2563eb)] bg-[var(--viewport-accent,#2563eb)] text-[var(--viewport-accent-fg,#ffffff)]'
                    : 'viewport-soft viewport-border viewport-button opacity-85'
                }`}
              >
                {intl.formatMessage(i18n.followTheme)}
              </button>
            )}
          </div>
          <div
            className="grid grid-cols-2 gap-1"
            role="group"
            aria-label={intl.formatMessage(i18n.sectionBackground)}
          >
            {BG_STYLES.map(({ id, label }) => {
              const active = settings.backgroundStyle === id;
              return (
                <button
                  key={id}
                  type="button"
                  aria-pressed={active}
                  onClick={() =>
                    onSettingsChange({
                      ...settings,
                      backgroundStyle: id,
                    })
                  }
                  className={`no-drag rounded-md border px-1.5 py-1 text-xs font-medium transition-colors ${
                    active
                      ? 'border-[var(--viewport-accent,#2563eb)] bg-[var(--viewport-accent,#2563eb)] text-[var(--viewport-accent-fg,#ffffff)] shadow-sm'
                      : 'viewport-soft viewport-border viewport-button opacity-85'
                  }`}
                >
                  {intl.formatMessage(i18n[label])}
                </button>
              );
            })}
          </div>
          <div className="flex items-center gap-1.5 pt-0.5">
            {(
              [
                ['#ffffff', i18n.white],
                ['#e4e4e7', i18n.gray],
                ['#181a20', i18n.slate],
                ['#0d0d0f', i18n.dark],
              ] as const
            ).map(([color, label]) => (
              <button
                key={color}
                type="button"
                aria-label={intl.formatMessage(label)}
                aria-pressed={settings.background === color}
                onClick={() => onSettingsChange({ ...settings, background: color })}
                className={`viewport-border no-drag h-5 w-5 rounded-full border transition-transform hover:scale-105 ${
                  settings.background === color
                    ? 'ring-2 ring-[var(--viewport-accent,#2563eb)] ring-offset-1 ring-offset-[var(--viewport-background,#ffffff)]'
                    : ''
                }`}
                style={{ background: color }}
              />
            ))}
            <HintTooltip content={intl.formatMessage(i18n.customBackground)} side="top">
              <div
                className="no-drag relative ml-auto flex h-5 w-5 items-center justify-center rounded-full p-[1.5px] transition-transform hover:scale-105"
                style={{
                  background:
                    'conic-gradient(from 0deg, #ef4444, #f59e0b, #10b981, #06b6d4, #3b82f6, #ef4444)',
                }}
              >
                <input
                  type="color"
                  value={settings.background}
                  aria-label={intl.formatMessage(i18n.customBackground)}
                  className="no-drag h-full w-full cursor-pointer overflow-hidden rounded-full border-0 bg-transparent p-0 [&::-webkit-color-swatch-wrapper]:p-0 [&::-webkit-color-swatch]:rounded-full [&::-webkit-color-swatch]:border-0"
                  onChange={(event) =>
                    onSettingsChange({ ...settings, background: event.target.value })
                  }
                />
                <Palette
                  className="pointer-events-none absolute h-2.5 w-2.5 text-white drop-shadow-[0_1px_2px_rgba(0,0,0,0.85)]"
                  aria-hidden="true"
                />
              </div>
            </HintTooltip>
          </div>
        </section>

          </div>
        </div>
      </div>
    </div>
  );
}
