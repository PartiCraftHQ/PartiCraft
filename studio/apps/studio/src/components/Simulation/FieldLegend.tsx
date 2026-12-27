import { ResultFieldSelect } from './ResultFieldSelect';
import { useEffect, useRef, useState, type PointerEventHandler } from 'react';
import { Eye, EyeOff, RotateCcw, X } from 'lucide-react';
import { AppSelect } from '../ui/AppSelect';
import { HintTooltip } from '../ui/Tooltip';
import { defineMessages, useIntl } from '../../i18n';
import type { ParticleFrame } from './simulationClient';
import {
  ALL_PALETTES,
  PALETTES,
  PRIMARY_PALETTES,
  fieldRange,
  formatScaleNumber,
  getPalette,
  paletteGradientCss,
  type PaletteId,
} from './viewerColors';
import { viewportStyle } from './viewportTheme';

export type LegendLayout = 'horiz-stack' | 'vert-dual' | 'horiz-row';
export type SolidSubTarget = 'deformable' | 'rigid';

export interface PhaseScaleConfig {
  id?: string;
  phase: 'solid' | 'water';
  sourcePhase?: 'solid' | 'rigid' | 'water';
  subLabel?: string;
  hideWhenUniform?: boolean;
  visible: boolean;
  field: string;
  label: string;
  unit?: string;
  palette: PaletteId;
  uniformColor: boolean;
  customRange: [number, number] | null;
  opacity?: number;
}

export interface MixedSolidPopoverControls {
  activeTarget: SolidSubTarget;
  onSelectTarget: (target: SolidSubTarget) => void;
  deformableVisible: boolean;
  rigidVisible: boolean;
  onToggleVisibility: (target: SolidSubTarget) => void;
  fieldGroups: Array<{
    id: string;
    label: string;
    primaryKey: string;
    components: Array<{ key: string; label: string }>;
  }>;
  activeGroupId: string;
  activeFieldKey: string;
  uniformColor: boolean;
  onFieldChange: (groupIdOrUniform: string) => void;
  onComponentChange: (fieldKey: string) => void;
}

const i18n = defineMessages({
  legend: { id: 'mpm.viewer.legend', defaultMessage: 'Field color scale' },
  unavailable: { id: 'mpm.viewer.fieldUnavailable', defaultMessage: 'No field data available' },
  velocity: { id: 'mpm.viewer.velocity_magnitude', defaultMessage: 'Velocity' },
  displacement: { id: 'mpm.viewer.displacement_magnitude', defaultMessage: 'Displacement' },
  dragToMove: { id: 'mpm.viewer.dragLegend', defaultMessage: 'Drag to move color bar' },
  solidPhase: { id: 'mpm.viewer.phaseSolid', defaultMessage: 'Solid' },
  waterPhase: { id: 'mpm.viewer.phaseWater', defaultMessage: 'Fluid' },
  solidDeformable: { id: 'mpm.viewer.solidDeformable', defaultMessage: 'Deformable' },
  solidRigid: { id: 'mpm.viewer.solidRigid', defaultMessage: 'Rigid' },
  toggleDeformableVisibility: {
    id: 'mpm.viewer.toggleDeformableVisibility',
    defaultMessage: 'Toggle deformable solid visibility',
  },
  toggleRigidVisibility: {
    id: 'mpm.viewer.toggleRigidVisibility',
    defaultMessage: 'Toggle rigid body visibility',
  },
  subLayerField: { id: 'mpm.viewer.subLayerField', defaultMessage: 'Color by' },
  uniformLabel: { id: 'mpm.viewer.uniformColorShort', defaultMessage: 'Uniform' },
  uniformColor: { id: 'precisionCad.resultVtuUniform', defaultMessage: 'Uniform color' },
  scaleSettings: { id: 'mpm.viewer.scaleSettings', defaultMessage: 'Scale settings' },
  paletteScheme: { id: 'mpm.viewer.paletteScheme', defaultMessage: 'Palette' },
  morePalettes: { id: 'mpm.viewer.morePalettes', defaultMessage: 'More' },
  lessPalettes: { id: 'mpm.viewer.lessPalettes', defaultMessage: 'Less' },
  scaleRange: { id: 'mpm.viewer.scaleRange', defaultMessage: 'Range' },
  rangeAuto: { id: 'mpm.viewer.rangeAuto', defaultMessage: 'Auto' },
  phaseTranslucent: { id: 'mpm.viewer.phaseTranslucent', defaultMessage: 'Translucent' },
  phaseOpacity: { id: 'mpm.viewer.phaseOpacity', defaultMessage: 'Opacity' },
  legendLayout: { id: 'mpm.viewer.legendLayout', defaultMessage: 'Legend layout' },
  layoutStack: { id: 'mpm.viewer.layoutStack', defaultMessage: 'Stack' },
  layoutVertical: { id: 'mpm.viewer.layoutVertical', defaultMessage: 'Vertical' },
  layoutRow: { id: 'mpm.viewer.layoutRow', defaultMessage: 'Row' },
  close: { id: 'mpm.viewer.closePopover', defaultMessage: 'Close' },
  resetScale: { id: 'mpm.viewer.resetScale', defaultMessage: 'Reset defaults' },
  clickToCustomize: {
    id: 'mpm.viewer.clickScaleToCustomize',
    defaultMessage: 'Click scale to adjust palette and range',
  },
});

export function PhaseGlyph({
  phase,
  hex,
}: {
  phase: 'solid' | 'water';
  hex?: string;
}) {
  if (phase === 'water') {
    return (
      <span
        aria-hidden="true"
        className="inline-block h-[6.5px] w-[6.5px] shrink-0 rotate-45 border border-black/30 dark:border-white/40"
        style={{ backgroundColor: hex ?? '#0891b2' }}
      />
    );
  }
  return (
    <span
      aria-hidden="true"
      className="inline-block h-[7px] w-[7px] shrink-0 border border-black/30 dark:border-white/40"
      style={{ backgroundColor: hex ?? '#d97706' }}
    />
  );
}

function resolveFieldRange(
  frame: ParticleFrame | null,
  field: string,
  sourcePhase?: 'solid' | 'rigid' | 'water',
  customRange?: [number, number] | null
): [number, number] | null {
  if (customRange) return customRange;
  if (!frame) return null;
  if (sourcePhase && frame.phases?.[sourcePhase]) {
    const p = frame.phases[sourcePhase]!;
    return p.ranges?.[field] ?? p.cloud?.ranges?.[field] ?? null;
  }
  return frame.ranges?.[field] ?? frame.cloud?.ranges[field] ?? fieldRange(frame.points, field);
}

export function FieldLegend({
  frame,
  field,
  label,
  unit,
  onPointerDown,
  background,
  phase,
  sourcePhase,
  subLabel,
  palette,
  customRange,
  uniformColor = false,
  orientation = 'horizontal',
  onClick,
}: {
  frame: ParticleFrame | null;
  field: string;
  label: string;
  unit?: string;
  onPointerDown?: PointerEventHandler<HTMLDivElement>;
  background?: string;
  phase?: 'solid' | 'water';
  sourcePhase?: 'solid' | 'rigid' | 'water';
  subLabel?: string;
  palette?: PaletteId | string;
  customRange?: [number, number] | null;
  uniformColor?: boolean;
  orientation?: 'horizontal' | 'vertical';
  onClick?: () => void;
}) {
  const intl = useIntl();
  if (!frame) return null;
  const effectiveSourcePhase = sourcePhase ?? phase;
  const activePaletteId: PaletteId | string =
    palette ??
    (effectiveSourcePhase === 'rigid'
      ? 'cividis'
      : phase === 'solid'
        ? 'rainbow'
        : phase === 'water'
          ? 'cool_warm'
          : 'cool_warm');
  const paletteObj = getPalette(activePaletteId);
  const range = resolveFieldRange(frame, field, effectiveSourcePhase, customRange);
  const basePhasePrefix =
    effectiveSourcePhase === 'rigid' && !subLabel
      ? intl.formatMessage(i18n.solidRigid)
      : phase
        ? intl.formatMessage(phase === 'solid' ? i18n.solidPhase : i18n.waterPhase)
        : null;
  const phasePrefix = basePhasePrefix
    ? subLabel
      ? `${basePhasePrefix} (${subLabel})`
      : basePhasePrefix
    : null;
  const baseTitle = (() => {
    const vector = /^(velocity|displacement)_(magnitude|x|y|z)$/.exec(field);
    if (!vector) return label;
    const prefix = intl.formatMessage(
      vector[1] === 'displacement' ? i18n.displacement : i18n.velocity
    );
    return vector[2] === 'magnitude' ? prefix : `${vector[2].toLowerCase()}${prefix}`;
  })();
  const displayTitle = phasePrefix
    ? `${phasePrefix} · ${uniformColor ? intl.formatMessage(i18n.uniformLabel) : baseTitle}`
    : baseTitle;

  const haloStyle = {
    ...(background ? viewportStyle(background) : {}),
    textShadow: 'var(--viewport-halo, none)',
  };

  const interactiveClass = onClick
    ? 'cursor-pointer rounded-md px-1.5 py-0.5 -mx-1.5 -my-0.5 transition-colors hover:bg-[var(--viewport-soft)]'
    : '';

  if (uniformColor) {
    return (
      <HintTooltip content={onClick ? intl.formatMessage(i18n.clickToCustomize) : undefined} side="top">
        <div
          data-scale-trigger={onClick ? 'true' : undefined}
          className={`viewport-text pointer-events-auto inline-flex min-w-0 select-none items-center gap-1.5 py-0.5 text-xs font-semibold tracking-tight ${interactiveClass}`}
          style={haloStyle}
          role="figure"
          aria-label={intl.formatMessage(i18n.legend)}
          onPointerDown={onPointerDown}
          onClick={onClick}
        >
          {phase && <PhaseGlyph phase={phase} hex={paletteObj.uniformHex} />}
          <span>{displayTitle}</span>
        </div>
      </HintTooltip>
    );
  }

  const ticks = (() => {
    if (!range) return [];
    const span = range[1] - range[0];
    const absSpan = Math.abs(span);
    if (absSpan === 0) return [formatScaleNumber(range[0], Math.abs(range[0]) || 1)];
    return [0, 0.25, 0.5, 0.75, 1].map((f) => formatScaleNumber(range[0] + span * f, absSpan));
  })();

  const barBackground =
    !range || range[0] === range[1]
      ? paletteObj.stops[2]
      : paletteGradientCss(activePaletteId, orientation === 'vertical' ? 'top' : 'right');

  if (orientation === 'vertical') {
    const verticalTicks = [...ticks].reverse();
    return (
      <HintTooltip content={onClick ? intl.formatMessage(i18n.clickToCustomize) : undefined} side="left">
        <div
          data-scale-trigger={onClick ? 'true' : undefined}
          className={`viewport-text pointer-events-auto flex min-w-0 select-none flex-col items-start gap-1.5 ${interactiveClass}`}
          style={haloStyle}
          role="figure"
          aria-label={intl.formatMessage(i18n.legend)}
          onPointerDown={onPointerDown}
          onClick={onClick}
        >
          <div className="flex flex-col gap-0.5">
            <div className="flex items-center gap-1.5 text-xs font-semibold tracking-tight">
              {phase && <PhaseGlyph phase={phase} hex={paletteObj.uniformHex} />}
              <span className="whitespace-nowrap">{displayTitle}</span>
            </div>
            {unit && (
              <span className="simulation-numeric text-xs opacity-75">[{unit}]</span>
            )}
          </div>
          <span className="sr-only">
            {label}
            {unit ? ` (${unit})` : ''}
          </span>
          {range ? (
            <div className="flex h-[156px] flex-row items-stretch">
              <div
                className="h-[156px] w-[7px] shrink-0 rounded-none"
                style={{
                  background: barBackground,
                  boxShadow: 'inset 0 0 0 1px var(--viewport-bar-stroke, rgba(15,23,42,0.3))',
                }}
              />
              <div className="relative h-[156px] w-[5px] shrink-0" aria-hidden="true">
                <span className="bg-current absolute left-0 top-0 h-px w-[4.5px] opacity-65" />
                {range[0] !== range[1] && (
                  <>
                    <span
                      className="absolute left-0 top-[25%] h-px w-[2.5px] opacity-35"
                      style={{ backgroundColor: 'currentColor' }}
                    />
                    <span className="bg-current absolute left-0 top-1/2 h-px w-[4.5px] opacity-65" />
                    <span
                      className="absolute left-0 top-[75%] h-px w-[2.5px] opacity-35"
                      style={{ backgroundColor: 'currentColor' }}
                    />
                  </>
                )}
                <span className="bg-current absolute bottom-0 left-0 h-px w-[4.5px] opacity-65" />
              </div>
              <div className="simulation-numeric flex h-[156px] flex-col justify-between pl-1 text-xs leading-[1.2] tabular-nums">
                {verticalTicks.map((tick, idx) => (
                  <span key={idx} className="whitespace-nowrap">
                    {tick}
                  </span>
                ))}
              </div>
            </div>
          ) : (
            <div className="text-xs opacity-75">{intl.formatMessage(i18n.unavailable)}</div>
          )}
        </div>
      </HintTooltip>
    );
  }

  const horizontalHint = onClick
    ? intl.formatMessage(i18n.clickToCustomize)
    : onPointerDown
      ? intl.formatMessage(i18n.dragToMove)
      : undefined;

  return (
    <HintTooltip content={horizontalHint} side="top">
      <div
        data-scale-trigger={onClick ? 'true' : undefined}
        className={`viewport-text pointer-events-auto min-w-0 select-none ${interactiveClass}`}
        style={haloStyle}
        role="figure"
        aria-label={intl.formatMessage(i18n.legend)}
        onPointerDown={onPointerDown}
        onClick={onClick}
      >
      <div
        className={`mb-1 flex h-[17px] items-baseline justify-between gap-2 text-xs font-semibold tracking-tight ${onPointerDown ? 'cursor-move' : ''}`}
      >
        <span className="inline-flex min-w-0 items-center gap-1.5 truncate">
          {phase && <PhaseGlyph phase={phase} hex={paletteObj.uniformHex} />}
          <span className="truncate">{displayTitle}</span>
        </span>
        {unit && (
          <span className="simulation-numeric shrink-0 text-xs font-medium opacity-75">
            {unit}
          </span>
        )}
      </div>
      <span className="sr-only">
        {label}
        {unit ? ` (${unit})` : ''}
      </span>
      {range ? (
        <>
          <div
            className="h-[6px] w-full rounded-none"
            style={{
              background: barBackground,
              boxShadow: 'inset 0 0 0 1px var(--viewport-bar-stroke, rgba(15,23,42,0.3))',
            }}
          />
          <div className="pointer-events-none relative h-[5px] w-full" aria-hidden="true">
            <span className="bg-current absolute left-0 top-0 h-[4.5px] w-px opacity-65" />
            {range[0] !== range[1] && (
              <>
                <span
                  className="absolute left-1/4 top-0 h-[2.5px] w-px opacity-35"
                  style={{ backgroundColor: 'currentColor' }}
                />
                <span className="bg-current absolute left-1/2 top-0 h-[4.5px] w-px opacity-65" />
                <span
                  className="absolute left-3/4 top-0 h-[2.5px] w-px opacity-35"
                  style={{ backgroundColor: 'currentColor' }}
                />
              </>
            )}
            <span className="bg-current absolute right-0 top-0 h-[4.5px] w-px opacity-65" />
          </div>
          <div className="simulation-numeric relative mt-0.5 h-[14px] text-xs leading-[1.2] tabular-nums">
            <span className="absolute left-0 top-0 whitespace-nowrap">{ticks[0]}</span>
            {range[0] !== range[1] && (
              <>
                <span className="absolute left-1/2 top-0 -translate-x-1/2 whitespace-nowrap">
                  {ticks[2]}
                </span>
                <span className="absolute right-0 top-0 whitespace-nowrap">{ticks[4]}</span>
              </>
            )}
          </div>
        </>
      ) : (
        <div className="text-center text-xs opacity-75">{intl.formatMessage(i18n.unavailable)}</div>
      )}
      </div>
    </HintTooltip>
  );
}

export function DualPhaseLegendGroup({
  frame,
  phases,
  layout,
  background,
  onOpenPopover,
}: {
  frame: ParticleFrame | null;
  phases: PhaseScaleConfig[];
  layout: LegendLayout;
  background?: string;
  onOpenPopover: (phase: 'solid' | 'water', subTarget?: SolidSubTarget) => void;
}) {
  if (!frame) return null;
  const visiblePhases = phases.filter((p) => p.visible && !(p.hideWhenUniform && p.uniformColor));
  if (visiblePhases.length === 0) return null;

  const containerClass =
    layout === 'vert-dual'
      ? 'pointer-events-none absolute right-4 top-14 z-[4] flex flex-row gap-4'
      : layout === 'horiz-row'
        ? 'pointer-events-none absolute right-4 bottom-[92px] z-[4] flex flex-row items-end gap-5'
        : 'pointer-events-none absolute right-4 bottom-[92px] z-[4] flex w-[224px] flex-col gap-3';

  return (
    <div className={containerClass} data-testid="dual-phase-legends" data-layout={layout}>
      {visiblePhases.map((cfg) => (
        <div key={cfg.id ?? cfg.phase} className={layout === 'horiz-row' ? 'w-[196px]' : undefined}>
          <FieldLegend
            frame={frame}
            phase={cfg.phase}
            sourcePhase={cfg.sourcePhase}
            subLabel={cfg.subLabel}
            field={cfg.field}
            label={cfg.label}
            unit={cfg.unit}
            palette={cfg.palette}
            customRange={cfg.customRange}
            uniformColor={cfg.uniformColor}
            background={background}
            orientation={layout === 'vert-dual' ? 'vertical' : 'horizontal'}
            onClick={() => {
              if (cfg.phase === 'solid' && cfg.subLabel) {
                onOpenPopover(cfg.phase, cfg.sourcePhase === 'rigid' ? 'rigid' : 'deformable');
              } else {
                onOpenPopover(cfg.phase);
              }
            }}
          />
        </div>
      ))}
    </div>
  );
}

export function ScaleSettingsPopover({
  activePhase,
  phases,
  frame,
  layout,
  mixedSolidControls,
  onSelectPhase,
  onPaletteChange,
  onCustomRangeChange,
  onOpacityChange,
  onLayoutChange,
  onResetDefaults,
  onClose,
}: {
  activePhase: 'solid' | 'water';
  phases: PhaseScaleConfig[];
  frame: ParticleFrame | null;
  layout: LegendLayout;
  mixedSolidControls?: MixedSolidPopoverControls;
  onSelectPhase: (phase: 'solid' | 'water') => void;
  onPaletteChange: (phase: 'solid' | 'water', palette: PaletteId) => void;
  onCustomRangeChange: (phase: 'solid' | 'water', range: [number, number] | null) => void;
  onOpacityChange: (phase: 'solid' | 'water', opacity: number) => void;
  onLayoutChange: (layout: LegendLayout) => void;
  onResetDefaults?: () => void;
  onClose: () => void;
}) {
  const intl = useIntl();
  const popoverRef = useRef<HTMLDivElement>(null);
  const lastTranslucentOpacityRef = useRef<Record<'solid' | 'rigid' | 'water', number>>({
    solid: 0.72,
    rigid: 0.72,
    water: 0.75,
  });
  const topTabs: PhaseScaleConfig[] = [];
  for (const p of phases) {
    if (!topTabs.some((t) => t.phase === p.phase)) {
      topTabs.push(p);
    }
  }
  const desiredSourcePhase: 'solid' | 'rigid' | 'water' =
    activePhase === 'solid' && mixedSolidControls
      ? mixedSolidControls.activeTarget === 'rigid'
        ? 'rigid'
        : 'solid'
      : activePhase;
  const cfg =
    phases.find(
      (p) => p.phase === activePhase && (p.sourcePhase ?? p.phase) === desiredSourcePhase
    ) ??
    phases.find((p) => p.phase === activePhase) ??
    phases[0];
  const opacityKey: 'solid' | 'rigid' | 'water' = cfg?.sourcePhase ?? cfg?.phase ?? 'solid';
  const currentOpacity = cfg?.opacity ?? 1.0;
  const isTranslucent = currentOpacity < 0.999;
  if (cfg && isTranslucent) {
    lastTranslucentOpacityRef.current[opacityKey] = Math.max(0.15, Math.min(0.95, currentOpacity));
  }
  const autoRange = cfg ? resolveFieldRange(frame, cfg.field, cfg.sourcePhase ?? cfg.phase, null) : null;
  const effectiveRange = cfg?.customRange ?? autoRange;
  const [minText, setMinText] = useState(effectiveRange ? String(effectiveRange[0]) : '');
  const [maxText, setMaxText] = useState(effectiveRange ? String(effectiveRange[1]) : '');
  const [rangeInvalid, setRangeInvalid] = useState(false);
  const [expandedPalettes, setExpandedPalettes] = useState(false);

  useEffect(() => {
    const r =
      cfg?.customRange ??
      resolveFieldRange(frame, cfg?.field ?? '', cfg?.sourcePhase ?? cfg?.phase, null);
    const rSpan = r ? Math.abs(r[1] - r[0]) || Math.abs(r[0]) || 1 : 1;
    setMinText(r ? formatScaleNumber(r[0], rSpan) : '');
    setMaxText(r ? formatScaleNumber(r[1], rSpan) : '');
    setRangeInvalid(false);
  }, [activePhase, cfg?.field, cfg?.phase, cfg?.sourcePhase, cfg?.customRange, frame]);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.stopPropagation();
        onClose();
      }
    };
    const onPointerDown = (event: globalThis.PointerEvent) => {
      const target = event.target as HTMLElement | null;
      if (!target) return;
      if (popoverRef.current?.contains(target)) return;
      if (target.closest('[data-scale-trigger]')) return;
      onClose();
    };
    window.addEventListener('keydown', onKeyDown);
    window.addEventListener('pointerdown', onPointerDown);
    return () => {
      window.removeEventListener('keydown', onKeyDown);
      window.removeEventListener('pointerdown', onPointerDown);
    };
  }, [onClose]);

  if (!cfg) return null;
  const paletteChoices: readonly PaletteId[] = expandedPalettes
    ? ALL_PALETTES
    : PRIMARY_PALETTES.includes(cfg.palette)
      ? PRIMARY_PALETTES
      : [cfg.palette, ...PRIMARY_PALETTES.slice(0, 3)];

  const activeSubGroup =
    activePhase === 'solid' && mixedSolidControls
      ? mixedSolidControls.fieldGroups.find((g) => g.id === mixedSolidControls.activeGroupId)
      : undefined;

  const commitRange = (nextMinText: string, nextMaxText: string) => {
    const lo = Number(nextMinText);
    const hi = Number(nextMaxText);
    if (nextMinText.trim() !== '' && nextMaxText.trim() !== '' && Number.isFinite(lo) && Number.isFinite(hi) && lo <= hi) {
      setRangeInvalid(false);
      onCustomRangeChange(activePhase, [lo, hi]);
    } else {
      setRangeInvalid(true);
      const fallback = cfg.customRange ?? autoRange;
      if (fallback) {
        const fbSpan = Math.abs(fallback[1] - fallback[0]) || Math.abs(fallback[0]) || 1;
        setMinText(formatScaleNumber(fallback[0], fbSpan));
        setMaxText(formatScaleNumber(fallback[1], fbSpan));
      }
    }
  };

  const popoverBottomClass =
    layout === 'horiz-stack'
      ? 'bottom-[198px] max-h-[calc(100%-206px)]'
      : layout === 'horiz-row'
        ? 'bottom-[156px] max-h-[calc(100%-164px)]'
        : 'bottom-[92px] max-h-[calc(100%-100px)]';

  return (
    <div
      ref={popoverRef}
      role="dialog"
      aria-label={intl.formatMessage(i18n.scaleSettings)}
      data-testid="scale-settings-popover"
      className={`no-drag viewport-panel viewport-text viewport-border absolute ${popoverBottomClass} right-4 z-[35] flex w-[256px] max-w-[calc(100%-32px)] flex-col gap-2.5 overflow-y-auto rounded-lg border p-2.5 text-xs shadow-xl backdrop-blur-md`}
    >
      <div className="flex items-center justify-between border-b viewport-border pb-1.5">
        <div className="inline-flex gap-1">
          {topTabs.map((p) => (
            <button
              key={p.phase}
              type="button"
              onClick={() => onSelectPhase(p.phase)}
              className={`inline-flex items-center gap-1 rounded-[3px] border px-2 py-0.5 text-xs font-semibold transition-colors ${
                p.phase === activePhase
                  ? 'border-[var(--viewport-accent,#2563eb)] bg-[var(--viewport-hover)]'
                  : 'viewport-border opacity-70 hover:opacity-100'
              }`}
            >
              <PhaseGlyph phase={p.phase} hex={getPalette(p.palette).uniformHex} />
              <span>
                {intl.formatMessage(
                  p.sourcePhase === 'rigid' && !p.subLabel
                    ? i18n.solidRigid
                    : p.phase === 'solid'
                      ? i18n.solidPhase
                      : i18n.waterPhase
                )}
              </span>
            </button>
          ))}
        </div>
        <div className="flex items-center gap-0.5">
          {onResetDefaults && (
            <HintTooltip content={intl.formatMessage(i18n.resetScale)} side="top">
              <button
                type="button"
                onClick={onResetDefaults}
                aria-label={intl.formatMessage(i18n.resetScale)}
                className="rounded p-0.5 opacity-70 transition-opacity hover:opacity-100"
              >
                <RotateCcw className="h-3.5 w-3.5" />
              </button>
            </HintTooltip>
          )}
          <button
            type="button"
            onClick={onClose}
            aria-label={intl.formatMessage(i18n.close)}
            className="rounded p-0.5 opacity-70 transition-opacity hover:opacity-100"
          >
            <X className="h-3.5 w-3.5" />
          </button>
        </div>
      </div>

      {activePhase === 'solid' && mixedSolidControls && (
        <div className="space-y-1.5 border-b viewport-border pb-2" data-testid="solid-subtarget-section">
          <div className="grid grid-cols-2 gap-1" data-testid="solid-subtarget-switcher">
            {(
              [
                {
                  key: 'deformable' as const,
                  label: intl.formatMessage(i18n.solidDeformable),
                  visible: mixedSolidControls.deformableVisible,
                  toggleLabel: intl.formatMessage(i18n.toggleDeformableVisibility),
                },
                {
                  key: 'rigid' as const,
                  label: intl.formatMessage(i18n.solidRigid),
                  visible: mixedSolidControls.rigidVisible,
                  toggleLabel: intl.formatMessage(i18n.toggleRigidVisibility),
                },
              ] as const
            ).map((item) => {
              const selected = mixedSolidControls.activeTarget === item.key;
              return (
                <div
                  key={item.key}
                  className={`flex items-center justify-between rounded-[3px] border transition-colors ${
                    selected
                      ? 'border-[var(--viewport-accent,#2563eb)] bg-[var(--viewport-hover)]'
                      : 'viewport-border opacity-80 hover:opacity-100'
                  }`}
                >
                  <button
                    type="button"
                    data-testid={`solid-subtarget-${item.key}`}
                    aria-pressed={selected}
                    onClick={() => mixedSolidControls.onSelectTarget(item.key)}
                    className={`min-w-0 flex-1 truncate px-1.5 py-0.5 text-left text-xs font-medium ${
                      item.visible ? '' : 'line-through opacity-55'
                    }`}
                  >
                    {item.label}
                  </button>
                  <HintTooltip content={item.toggleLabel} side="top">
                    <button
                      type="button"
                      data-testid={`solid-subtarget-${item.key}-eye`}
                      aria-pressed={item.visible}
                      aria-label={item.toggleLabel}
                      onClick={() => mixedSolidControls.onToggleVisibility(item.key)}
                      className="inline-flex h-5 w-5 shrink-0 items-center justify-center rounded-r-[2px] opacity-75 transition-opacity hover:opacity-100"
                    >
                      {item.visible ? (
                        <Eye className="h-3 w-3" />
                      ) : (
                        <EyeOff className="h-3 w-3 opacity-60" />
                      )}
                    </button>
                  </HintTooltip>
                </div>
              );
            })}
          </div>

          <div className="flex items-center gap-1.5">
            <span className="viewport-muted shrink-0 text-xs font-medium">
              {intl.formatMessage(i18n.subLayerField)}
            </span>
            <div className="min-w-0 flex-1">
              <ResultFieldSelect
                key={mixedSolidControls.activeTarget} phase={mixedSolidControls.activeTarget === 'rigid' ? 'rigid' : 'solid'}
                size="xs"
                tone="viewport"
                aria-label={intl.formatMessage(i18n.subLayerField)}
                data-testid="solid-subtarget-field"
                className="h-[22px] rounded-[3px] pl-1.5 pr-1.5 text-xs"
                value={
                  mixedSolidControls.uniformColor
                    ? '__uniform__'
                    : mixedSolidControls.activeGroupId
                }
                onValueChange={(value) => mixedSolidControls.onFieldChange(value)}
                options={[
                  ...mixedSolidControls.fieldGroups.map((g) => ({ value: g.id, label: g.label, fieldKey: g.primaryKey })),
                  { value: '__uniform__', label: intl.formatMessage(i18n.uniformColor) },
                ]}
              />
            </div>
            {activeSubGroup &&
              !mixedSolidControls.uniformColor &&
              activeSubGroup.components.length > 1 && (
                <div className="w-[72px] min-w-0 shrink-0">
                  <AppSelect
                    size="xs"
                    tone="viewport"
                    aria-label={`${intl.formatMessage(i18n.subLayerField)} component`}
                    data-testid="solid-subtarget-component"
                    className="h-[22px] rounded-[3px] pl-1.5 pr-1.5 text-xs"
                    value={mixedSolidControls.activeFieldKey}
                    onValueChange={(value) => mixedSolidControls.onComponentChange(value)}
                    options={activeSubGroup.components.map((comp) => ({
                      value: comp.key,
                      label: comp.label,
                    }))}
                  />
                </div>
              )}
          </div>
        </div>
      )}

      <div className="space-y-1">
        <div className="viewport-muted text-xs font-medium">
          {intl.formatMessage(i18n.paletteScheme)}
        </div>
        <div className="grid grid-cols-2 gap-1">
          {paletteChoices.map((id) => {
            const pal = PALETTES[id];
            const selected = cfg.palette === id;
            return (
              <button
                key={id}
                type="button"
                onClick={() => onPaletteChange(activePhase, id)}
                className={`flex flex-col gap-1 rounded-[3px] border px-1.5 py-1 text-left text-xs transition-colors ${
                  selected
                    ? 'border-[var(--viewport-accent,#2563eb)] bg-[var(--viewport-hover)]'
                    : 'viewport-border hover:bg-[var(--viewport-hover)]'
                }`}
              >
                <span className="truncate font-medium">{pal.defaultLabel}</span>
                <span
                  className="h-[5px] w-full rounded-none"
                  style={{
                    background: paletteGradientCss(id, 'right'),
                    boxShadow: 'inset 0 0 0 1px var(--viewport-bar-stroke, rgba(15,23,42,0.3))',
                  }}
                />
              </button>
            );
          })}
        </div>
        <div className="flex justify-end pt-0.5">
          <button
            type="button"
            onClick={() => setExpandedPalettes((prev) => !prev)}
            aria-expanded={expandedPalettes}
            className="text-xs font-medium text-[var(--viewport-accent,#2563eb)] hover:underline"
          >
            {intl.formatMessage(expandedPalettes ? i18n.lessPalettes : i18n.morePalettes)}
          </button>
        </div>
      </div>

      {!cfg.uniformColor && (
        <div className="space-y-1">
          <div className="flex items-center justify-between">
            <span className="viewport-muted text-xs font-medium">
              {intl.formatMessage(i18n.scaleRange)}
            </span>
            <button
              type="button"
              onClick={() => onCustomRangeChange(activePhase, null)}
              className="text-xs font-medium text-[var(--viewport-accent,#2563eb)] hover:underline"
            >
              {intl.formatMessage(i18n.rangeAuto)}
            </button>
          </div>
          <div className="grid grid-cols-2 gap-1.5">
            <input
              type="text"
              inputMode="decimal"
              aria-label="Min"
              value={minText}
              onChange={(e) => {
                setRangeInvalid(false);
                setMinText(e.target.value);
              }}
              onBlur={() => commitRange(minText, maxText)}
              onKeyDown={(e) => {
                if (e.key === 'Enter') commitRange(minText, maxText);
              }}
              className={`simulation-numeric viewport-field h-6 w-full rounded-[3px] border px-1.5 text-xs tabular-nums outline-none focus:border-[var(--viewport-accent,#2563eb)] ${
                rangeInvalid ? 'border-red-500' : ''
              }`}
            />
            <input
              type="text"
              inputMode="decimal"
              aria-label="Max"
              value={maxText}
              onChange={(e) => {
                setRangeInvalid(false);
                setMaxText(e.target.value);
              }}
              onBlur={() => commitRange(minText, maxText)}
              onKeyDown={(e) => {
                if (e.key === 'Enter') commitRange(minText, maxText);
              }}
              className={`simulation-numeric viewport-field h-6 w-full rounded-[3px] border px-1.5 text-xs tabular-nums outline-none focus:border-[var(--viewport-accent,#2563eb)] ${
                rangeInvalid ? 'border-red-500' : ''
              }`}
            />
          </div>
        </div>
      )}

      <div className="space-y-1.5 border-t viewport-border pt-1.5">
        <div className="flex items-center justify-between gap-2">
          <span className="viewport-muted shrink-0 text-xs font-medium">
            {intl.formatMessage(i18n.phaseTranslucent)}
          </span>
          <button
            type="button"
            role="switch"
            aria-checked={isTranslucent}
            aria-label={intl.formatMessage(i18n.phaseTranslucent)}
            data-testid="phase-translucent-toggle"
            onClick={() => {
              if (isTranslucent) {
                onOpacityChange(cfg.phase, 1.0);
              } else {
                onOpacityChange(cfg.phase, lastTranslucentOpacityRef.current[opacityKey] ?? 0.75);
              }
            }}
            className={`relative inline-flex h-[16px] w-[28px] shrink-0 cursor-pointer items-center rounded-full border transition-colors ${
              isTranslucent
                ? 'border-transparent bg-[var(--viewport-accent,#2563eb)]'
                : 'viewport-border bg-[var(--viewport-hover)]'
            }`}
          >
            <span
              aria-hidden="true"
              className={`pointer-events-none inline-block h-[12px] w-[12px] rounded-full bg-white shadow-sm transition-transform ${
                isTranslucent ? 'translate-x-[13px]' : 'translate-x-[1px]'
              }`}
            />
          </button>
        </div>
        {isTranslucent && (
          <label className="flex items-center justify-between gap-2">
            <span className="viewport-muted shrink-0 text-xs font-medium">
              {intl.formatMessage(i18n.phaseOpacity)}
            </span>
            <div className="flex items-center gap-1.5">
              <input
                type="range"
                min={15}
                max={95}
                aria-label={intl.formatMessage(i18n.phaseOpacity)}
                data-testid="phase-opacity-slider"
                value={Math.round(Math.max(0.15, Math.min(0.95, currentOpacity)) * 100)}
                onChange={(e) => {
                  const next = Number(e.target.value) / 100;
                  lastTranslucentOpacityRef.current[opacityKey] = next;
                  onOpacityChange(cfg.phase, next);
                }}
                className="h-1.5 w-24 cursor-pointer accent-[var(--viewport-accent,#2563eb)]"
              />
              <span className="simulation-numeric w-7 text-right text-xs tabular-nums">
                {Math.round(currentOpacity * 100)}%
              </span>
            </div>
          </label>
        )}
      </div>

      <div className="flex items-center justify-between gap-2 border-t viewport-border pt-1.5">
        <span className="viewport-muted text-xs font-medium">
          {intl.formatMessage(i18n.legendLayout)}
        </span>
        <div className="inline-flex rounded-[3px] border viewport-border p-0.5">
          {(
            [
              ['horiz-stack', i18n.layoutStack],
              ['vert-dual', i18n.layoutVertical],
              ['horiz-row', i18n.layoutRow],
            ] as const
          ).map(([value, msg]) => (
            <button
              key={value}
              type="button"
              onClick={() => onLayoutChange(value)}
              className={`rounded-[2px] border px-1.5 py-0.5 text-xs transition-colors ${
                layout === value
                  ? 'border-[var(--viewport-accent,#2563eb)] bg-[var(--viewport-hover)] font-semibold'
                  : 'border-transparent opacity-70 hover:opacity-100'
              }`}
            >
              {intl.formatMessage(msg)}
            </button>
          ))}
        </div>
      </div>
    </div>
  );
}
