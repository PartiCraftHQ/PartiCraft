import { isDefaultField } from '../../geometry/nativeFields';
import type { LegendLayout } from './FieldLegend';
import {
  createDefaultExportOptions,
  type VideoExportFps,
  type VideoExportOptions,
  type VideoExportQuality,
  type VideoExportSequenceMode,
} from './ResultPlayback';
import type { PhaseName } from './SimulationScene';
import { ALL_PALETTES, type PaletteId } from './viewerColors';

export type PhaseControlState = {
  visible: boolean;
  fieldKey: string;
  palette: PaletteId;
  customRange: [number, number] | null;
  uniformColor: boolean;
  opacity: number;
};

export type PersistedPostProcessState = {
  version: 1;
  nativeRevision?: number;
  phaseControls: Record<PhaseName, PhaseControlState>;
  rigidControl: PhaseControlState;
  legendLayout: LegendLayout;
  requestedField: string | null;
  index: number;
  exportOptions: VideoExportOptions;
};

export type ResultSeriesIdentity = {
  kind?: string;
  title?: string;
  frames: ReadonlyArray<{ path: string; name?: string }>;
};

export const INITIAL_PHASE_CONTROLS: Record<PhaseName, PhaseControlState> = {
  solid: {
    visible: true,
    fieldKey: 'displacement_magnitude',
    palette: 'rainbow',
    customRange: null,
    uniformColor: false,
    opacity: 1.0,
  },
  water: {
    visible: true,
    fieldKey: 'velocity_magnitude',
    palette: 'cool_warm',
    customRange: null,
    uniformColor: false,
    opacity: 1.0,
  },
};

export const INITIAL_RIGID_CONTROL: PhaseControlState = {
  visible: true,
  fieldKey: '',
  palette: 'cividis',
  customRange: null,
  uniformColor: true,
  opacity: 1.0,
};

export function createDefaultPhaseControls(): Record<PhaseName, PhaseControlState> {
  return {
    solid: { ...INITIAL_PHASE_CONTROLS.solid },
    water: { ...INITIAL_PHASE_CONTROLS.water },
  };
}

export function createDefaultRigidControl(): PhaseControlState {
  return { ...INITIAL_RIGID_CONTROL };
}

const VALID_LAYOUTS = new Set<LegendLayout>(['horiz-stack', 'vert-dual', 'horiz-row']);
const VALID_PALETTES = new Set<string>(ALL_PALETTES);
const VALID_QUALITIES = new Set<VideoExportQuality>(['standard', 'high', 'ultra']);
const VALID_SEQUENCE_MODES = new Set<VideoExportSequenceMode>(['once', 'pingpong', 'reverse']);
const VALID_FPS = new Set<VideoExportFps>(['auto', 24, 30, 60]);

function fnv1a32(input: string, seed: number): string {
  let hash = seed >>> 0;
  for (let i = 0; i < input.length; i += 1) {
    hash ^= input.charCodeAt(i);
    hash = Math.imul(hash, 0x01000193) >>> 0;
  }
  return hash.toString(16).padStart(8, '0');
}

function normalizePathPart(raw: string | undefined): string {
  return (raw ?? '').trim().replace(/\\/g, '/').toLowerCase();
}

/**
 * Compute a deterministic, stable storage key for a specific post-processing model/result series
 * within its conversation workspace directory. Identical series objects re-fetched after switching
 * conversations or reloading produce the exact same key; different conversations or different
 * result datasets get isolated keys so their settings never overwrite one another.
 */
export function buildResultModelKey(
  directory: string,
  series: ResultSeriesIdentity | null
): string | null {
  if (!series || series.frames.length === 0) return null;
  const firstPath = normalizePathPart(series.frames[0]?.path);
  const lastPath = normalizePathPart(series.frames[series.frames.length - 1]?.path);
  const canonical = [
    normalizePathPart(directory),
    (series.kind ?? 'vtu').toLowerCase(),
    (series.title ?? '').trim(),
    String(series.frames.length),
    firstPath,
    lastPath,
  ].join('|');
  const h1 = fnv1a32(canonical, 0x811c9dc5);
  const h2 = fnv1a32(`pc2:${canonical}`, 0x9e3779b9);
  return `${h1}${h2}`;
}

export function postStateStorageKey(modelKey: string): string {
  return `mpm-studio.post.v1.${modelKey}`;
}

export function postViewStorageKey(modelKey: string): string {
  return `mpm-studio.post-view.v1.${modelKey}`;
}

function sanitizePhaseControl(
  raw: unknown,
  fallback: PhaseControlState
): PhaseControlState {
  if (!raw || typeof raw !== 'object') return { ...fallback };
  const record = raw as Record<string, unknown>;
  const visible = typeof record.visible === 'boolean' ? record.visible : fallback.visible;
  const fieldKey =
    typeof record.fieldKey === 'string' && record.fieldKey.trim().length > 0
      ? record.fieldKey
      : fallback.fieldKey;
  const palette =
    typeof record.palette === 'string' && VALID_PALETTES.has(record.palette)
      ? (record.palette as PaletteId)
      : fallback.palette;
  let customRange: [number, number] | null = fallback.customRange;
  if (record.customRange === null) {
    customRange = null;
  } else if (
    Array.isArray(record.customRange) &&
    record.customRange.length === 2 &&
    Number.isFinite(record.customRange[0]) &&
    Number.isFinite(record.customRange[1]) &&
    Number(record.customRange[0]) <= Number(record.customRange[1])
  ) {
    customRange = [Number(record.customRange[0]), Number(record.customRange[1])];
  }
  const uniformColor =
    typeof record.uniformColor === 'boolean' ? record.uniformColor : fallback.uniformColor;
  const opacity =
    typeof record.opacity === 'number' && Number.isFinite(record.opacity)
      ? Math.max(0.05, Math.min(1, record.opacity))
      : fallback.opacity;
  return {
    visible,
    fieldKey,
    palette,
    customRange,
    uniformColor,
    opacity,
  };
}

function sanitizeExportOptions(raw: unknown, frameCount: number): VideoExportOptions {
  const safeCount = Math.max(1, frameCount);
  const defaults = createDefaultExportOptions(safeCount);
  if (!raw || typeof raw !== 'object') return defaults;
  const record = raw as Record<string, unknown>;
  const quality =
    typeof record.quality === 'string' && VALID_QUALITIES.has(record.quality as VideoExportQuality)
      ? (record.quality as VideoExportQuality)
      : defaults.quality;
  const fps = VALID_FPS.has(record.fps as VideoExportFps)
    ? (record.fps as VideoExportFps)
    : defaults.fps;
  const sequenceMode =
    typeof record.sequenceMode === 'string' &&
    VALID_SEQUENCE_MODES.has(record.sequenceMode as VideoExportSequenceMode)
      ? (record.sequenceMode as VideoExportSequenceMode)
      : defaults.sequenceMode;
  const rawStart =
    typeof record.startFrame === 'number' && Number.isFinite(record.startFrame)
      ? Math.max(1, Math.min(safeCount, Math.round(record.startFrame)))
      : defaults.startFrame;
  const rawEnd =
    typeof record.endFrame === 'number' && Number.isFinite(record.endFrame)
      ? Math.max(rawStart, Math.min(safeCount, Math.round(record.endFrame)))
      : defaults.endFrame;
  return {
    quality,
    fps,
    sequenceMode,
    startFrame: rawStart,
    endFrame: rawEnd,
    includeTimeHud:
      typeof record.includeTimeHud === 'boolean' ? record.includeTimeHud : defaults.includeTimeHud,
    includeLegend:
      typeof record.includeLegend === 'boolean' ? record.includeLegend : defaults.includeLegend,
    watermarkText:
      typeof record.watermarkText === 'string' ? record.watermarkText : defaults.watermarkText,
  };
}

export function createDefaultPostProcessState(frameCount: number): PersistedPostProcessState {
  return {
    version: 1,
    phaseControls: createDefaultPhaseControls(),
    rigidControl: createDefaultRigidControl(),
    legendLayout: 'horiz-stack',
    requestedField: null,
    index: 0,
    exportOptions: createDefaultExportOptions(Math.max(1, frameCount)),
  };
}

export function hasStoredPostProcessState(modelKey: string | null): boolean {
  if (!modelKey) return false;
  try {
    return localStorage.getItem(postStateStorageKey(modelKey)) !== null;
  } catch {
    return false;
  }
}

export function readPostProcessState(
  modelKey: string | null,
  frameCount: number
): PersistedPostProcessState {
  const defaults = createDefaultPostProcessState(frameCount);
  if (!modelKey) return defaults;
  try {
    const raw = localStorage.getItem(postStateStorageKey(modelKey));
    if (!raw) return defaults;
    const parsed = JSON.parse(raw) as Record<string, unknown> | null;
    if (!parsed || typeof parsed !== 'object') return defaults;
    const rawPhases =
      parsed.phaseControls && typeof parsed.phaseControls === 'object'
        ? (parsed.phaseControls as Record<string, unknown>)
        : {};
    const legendLayout =
      typeof parsed.legendLayout === 'string' &&
      VALID_LAYOUTS.has(parsed.legendLayout as LegendLayout)
        ? (parsed.legendLayout as LegendLayout)
        : defaults.legendLayout;
    const requestedField =
      typeof parsed.requestedField === 'string' ? parsed.requestedField : null;
    const maxIdx = Math.max(0, frameCount - 1);
    const rigidControl = sanitizePhaseControl(parsed.rigidControl, INITIAL_RIGID_CONTROL);
    if (rigidControl.uniformColor || !isDefaultField('rigid', rigidControl.fieldKey)) {
      if (!rigidControl.uniformColor) rigidControl.palette = INITIAL_RIGID_CONTROL.palette;
      Object.assign(rigidControl, { uniformColor: true, fieldKey: '', customRange: null });
    }
    const index =
      typeof parsed.index === 'number' && Number.isFinite(parsed.index)
        ? Math.max(0, Math.min(maxIdx, Math.round(parsed.index)))
        : 0;
    return {
      version: 1,
      ...(typeof parsed.nativeRevision === 'number' ? { nativeRevision: parsed.nativeRevision } : {}),
      phaseControls: {
        solid: sanitizePhaseControl(rawPhases.solid, INITIAL_PHASE_CONTROLS.solid),
        water: sanitizePhaseControl(rawPhases.water, INITIAL_PHASE_CONTROLS.water),
      },
      rigidControl,
      legendLayout,
      requestedField,
      index,
      exportOptions: sanitizeExportOptions(parsed.exportOptions, frameCount),
    };
  } catch {
    return defaults;
  }
}

export function writePostProcessState(
  modelKey: string,
  state: Omit<PersistedPostProcessState, 'version'>
): void {
  try {
    const payload: PersistedPostProcessState = {
      version: 1,
      ...state,
    };
    localStorage.setItem(postStateStorageKey(modelKey), JSON.stringify(payload));
  } catch {
    // Keep interactive post-processing available when storage is full or restricted.
  }
}
