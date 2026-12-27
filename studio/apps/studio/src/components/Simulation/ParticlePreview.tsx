import {
  useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState,
  type ReactNode, type SetStateAction,
} from 'react';
import { defineMessages, useIntl } from '../../i18n';
import {
  SimulationScene,
  type PhaseRenderOptions,
  type RenderPhaseKey,
  type SurfaceMode,
  type ViewSettings,
} from './SimulationScene';
import { ViewerControls } from './ViewerControls';
import type {
  ComputationalDomain,
  ParticleFrame,
  RigidBody,
  SimulationGeometry,
} from './simulationClient';
import { domainBounds, hasDomainGrid } from './computationalDomain';
import {
  BACKGROUND_STYLES,
  isViewportWhiteLocked,
  normalizeViewSettings,
  themeDefaultDisplay,
  type ParticleAppearance,
} from './viewSettings';
import { renderCanvasNow, subscribeViewSettingsUpdate } from './renderCapabilities';
import { viewportStyle } from './viewportTheme';
import {
  exportCanvasToFormatBlob,
  getScreenshotFormatMeta,
  type ViewportCapturePreferences,
} from '../../utils/screenshotSettings';

const i18n = defineMessages({
  preview: { id: 'mpm.viewer.preview', defaultMessage: '3D model preview' },
  interact: {
    id: 'mpm.viewer.interact',
    defaultMessage:
      'Left drag to rotate, right or Shift drag to pan, scroll to zoom, double-click to fit',
  },
  reference: { id: 'mpm.viewer.referenceSurface', defaultMessage: 'Reference in chat' },
  focus: { id: 'mpm.viewer.focusSurface', defaultMessage: 'Focus selected surface' },
  clear: { id: 'mpm.viewer.clearSelection', defaultMessage: 'Clear selection' },
  menu: { id: 'mpm.viewer.surfaceMenu', defaultMessage: 'Surface actions' },
  timeLabel: { id: 'mpm.viewer.timeLabel', defaultMessage: 'Time:' },
  solidCount: { id: 'mpm.viewer.hudSolidCount', defaultMessage: 'Solid' },
  rigidCount: { id: 'mpm.viewer.hudRigidCount', defaultMessage: 'Rigid' },
  waterCount: { id: 'mpm.viewer.hudWaterCount', defaultMessage: 'Fluid' },
});

const SETTINGS_KEY = 'mpm-studio.view-settings.v1';

function readSettingsState(viewKey?: string): {
  settings: ViewSettings;
  explicitBackground: boolean;
  explicitBackgroundStyle: boolean;
  showDomain: boolean;
  showGrid: boolean;
  hasStored: boolean;
} {
  const themeDefaults = themeDefaultDisplay();
  try {
    const raw = viewKey
      ? localStorage.getItem(`${viewKey}.settings`)
      : localStorage.getItem(SETTINGS_KEY);
    if (!raw) {
      return {
        settings: normalizeViewSettings(themeDefaults),
        explicitBackground: false,
        explicitBackgroundStyle: false,
        showDomain: true,
        showGrid: false,
        hasStored: false,
      };
    }
    const parsed = JSON.parse(raw) as
      | (Partial<ViewSettings> & {
          explicitBackground?: boolean;
          explicitBackgroundStyle?: boolean;
          showDomain?: boolean;
          showGrid?: boolean;
        })
      | null;
    const hasBg = Boolean(
      parsed && typeof parsed.background === 'string' && /^#[0-9a-f]{6}$/i.test(parsed.background)
    );
    const hasStyle = Boolean(
      parsed &&
        typeof parsed.backgroundStyle === 'string' &&
        BACKGROUND_STYLES.includes(parsed.backgroundStyle)
    );
    const explicitBackground = Boolean(hasBg && parsed?.explicitBackground === true);
    const explicitBackgroundStyle = Boolean(hasStyle && parsed?.explicitBackgroundStyle === true);
    const showDomain = typeof parsed?.showDomain === 'boolean' ? parsed.showDomain : true;
    const showGrid = typeof parsed?.showGrid === 'boolean' ? parsed.showGrid : false;
    return {
      settings: normalizeViewSettings({
        ...(parsed ?? {}),
        ...(explicitBackground ? {} : { background: themeDefaults.background }),
        ...(explicitBackgroundStyle ? {} : { backgroundStyle: themeDefaults.backgroundStyle }),
      }),
      explicitBackground,
      explicitBackgroundStyle,
      showDomain,
      showGrid,
      hasStored: true,
    };
  } catch {
    return {
      settings: normalizeViewSettings(themeDefaults),
      explicitBackground: false,
      explicitBackgroundStyle: false,
      showDomain: true,
      showGrid: false,
      hasStored: false,
    };
  }
}

// A fresh default array invalidates the overlay effect on every playback
// tick, redrawing millions of unchanged points even for a thumb movement.
const NO_HIGHLIGHTS: number[] = [];

export function ParticlePreview({
  frame,
  field,
  geometry,
  showParticles = true,
  mode = 'solid',
  onModeChange,
  onParticlesChange,
  domain,
  highlightedFaces = NO_HIGHLIGHTS,
  onReference,
  onReady,
  onRenderError,
  onContextRestored,
  fill = false,
  viewKey,
  onAppearanceChange,
  onBackgroundChange,
  onGridVisibleChange,
  time,
  timeUnit = 's',
  step,
  phaseOptions,
  onCanvasReady,
  onSceneReady,
  exporting = false,
  preserveDrawingBuffer = false,
  fitOffscreenFrames = false,
  bottomInset = 8,
  rigidBodies,
  showRigids = true,
  onScreenshot,
  onCapture,
  screenshotDisabled = false,
  children,
}: {
  rigidBodies?: RigidBody[];
  showRigids?: boolean;
  onScreenshot?: () => void;
  onCapture?: (prefs: ViewportCapturePreferences) => void | Promise<void>;
  screenshotDisabled?: boolean;
  frame: ParticleFrame | null;
  field?: string;
  geometry?: SimulationGeometry;
  showParticles?: boolean;
  mode?: SurfaceMode;
  onModeChange?: (mode: SurfaceMode) => void;
  onParticlesChange?: (visible: boolean) => void;
  domain?: ComputationalDomain;
  highlightedFaces?: number[];
  onReference?: (faces: number[]) => Promise<void>;
  onReady?: () => void;
  onRenderError?: (cause: unknown) => void;
  onContextRestored?: () => void;
  fill?: boolean;
  viewKey?: string;
  onAppearanceChange?: (appearance: ParticleAppearance) => void;
  onBackgroundChange?: (background: string) => void;
  onGridVisibleChange?: (visible: boolean) => void;
  time?: number;
  timeUnit?: string;
  step?: number;
  phaseOptions?: Partial<Record<RenderPhaseKey, PhaseRenderOptions>>;
  onCanvasReady?: (canvas: HTMLCanvasElement | null) => void;
  onSceneReady?: (scene: SimulationScene | null) => void;
  exporting?: boolean;
  preserveDrawingBuffer?: boolean;
  fitOffscreenFrames?: boolean;
  bottomInset?: number;
  children?: ReactNode;
}) {
  const intl = useIntl();
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const sceneRef = useRef<SimulationScene | null>(null);
  const initialRef = useRef<ReturnType<typeof readSettingsState> | null>(null);
  if (!initialRef.current) initialRef.current = readSettingsState(viewKey);
  const loadedViewKeyRef = useRef<string | null>(viewKey ?? null);
  const hasCustomizedRef = useRef<boolean>(false);
  const explicitBackgroundRef = useRef(initialRef.current.explicitBackground);
  const explicitBackgroundStyleRef = useRef(initialRef.current.explicitBackgroundStyle);
  const [followingTheme, setFollowingTheme] = useState(
    () => !initialRef.current!.explicitBackground && !initialRef.current!.explicitBackgroundStyle
  );
  const [settings, setSettingsInternal] = useState(() => initialRef.current!.settings);
  const setSettings = useCallback((updater: SetStateAction<ViewSettings>) => {
    hasCustomizedRef.current = true;
    setSettingsInternal(updater);
  }, []);
  const [waterAvailable, setWaterAvailable] = useState(false);
  const restoredCamera = useRef(false);
  const [showDomain, setShowDomainInternal] = useState(() => initialRef.current!.showDomain);
  const setShowDomain = useCallback((updater: SetStateAction<boolean>) => {
    hasCustomizedRef.current = true;
    setShowDomainInternal(updater);
  }, []);
  const [showGrid, setShowGridInternal] = useState(() => initialRef.current!.showGrid);
  const setShowGrid = useCallback((updater: SetStateAction<boolean>) => {
    hasCustomizedRef.current = true;
    setShowGridInternal(updater);
  }, []);
  const prevShowDomainRef = useRef(showDomain);
  const [selectionMode, setSelectionMode] = useState<'surface' | 'triangle'>('surface');
  const [sectionBounds, setSectionBounds] = useState<{
    min: [number, number, number];
    max: [number, number, number];
  } | null>(null);
  const [menu, setMenu] = useState<{ x: number; y: number; faces: number[] } | null>(null);
  const [error, setError] = useState('');
  const effectiveDomain = useMemo<ComputationalDomain | undefined>(() => {
    const frameDomain = frame?.computational_domain;
    if (frameDomain && domain) {
      const mergedOrigin = domain.grid?.origin_offset_m ?? frameDomain.grid?.origin_offset_m;
      const mergedGrid =
        frameDomain.grid && domain.grid?.leaf_boxes_m
          ? {
              ...frameDomain.grid,
              ...domain.grid,
              ...(mergedOrigin ? { origin_offset_m: mergedOrigin } : {}),
            }
          : (frameDomain.grid ?? domain.grid);
      return {
        ...domain,
        ...frameDomain,
        grid: mergedGrid,
        boundary_ports: frameDomain.boundary_ports?.length
          ? frameDomain.boundary_ports
          : domain.boundary_ports,
        outlet_planes: frameDomain.outlet_planes?.length
          ? frameDomain.outlet_planes
          : domain.outlet_planes,
        fixed_planes: frameDomain.fixed_planes?.length
          ? frameDomain.fixed_planes
          : domain.fixed_planes,
      };
    }
    return frameDomain ?? domain;
  }, [domain, frame?.computational_domain]);
  const cloud = frame?.cloud ?? geometry?.particle_cloud;
  const hasPhaseParticles = Boolean(
    frame?.phases?.solid?.cloud.count ||
      frame?.phases?.rigid?.cloud.count ||
      frame?.phases?.water?.cloud.count
  );
  const hasParticles = !!(
    hasPhaseParticles ||
    cloud?.count ||
    frame?.points?.length ||
    geometry?.particle_points?.length
  );
  const domainUnit = frame
    ? 'm'
    : geometry?.units === 'model units'
      ? (effectiveDomain?.display_units ?? geometry.units)
      : geometry?.units;
  const hasDomain = !!domainBounds(effectiveDomain, domainUnit);
  const hasGrid = hasDomainGrid(effectiveDomain, domainUnit);
  const drawFailed = useRef(false);
  const reportFailure = useCallback((cause: unknown) => {
    if (!onRenderError) throw cause;
    drawFailed.current = true;
    onRenderError(cause);
  }, [onRenderError]);
  const onCanvasReadyRef = useRef(onCanvasReady);
  onCanvasReadyRef.current = onCanvasReady;
  const onSceneReadyRef = useRef(onSceneReady);
  onSceneReadyRef.current = onSceneReady;
  const onContextRestoredRef = useRef(onContextRestored);
  onContextRestoredRef.current = onContextRestored;
  const latestRenderStateRef = useRef({
    geometry,
    frame,
    field,
    showParticles,
    mode,
    effectiveDomain,
    showDomain,
    showGrid,
    domainUnit,
    rigidBodies,
    showRigids,
    phaseOptions,
    highlightedFaces,
    onReady,
  });
  latestRenderStateRef.current = {
    geometry,
    frame,
    field,
    showParticles,
    mode,
    effectiveDomain,
    showDomain,
    showGrid,
    domainUnit,
    rigidBodies,
    showRigids,
    phaseOptions,
    highlightedFaces,
    onReady,
  };
  useEffect(() => {
    const nextKey = viewKey ?? null;
    if (loadedViewKeyRef.current === nextKey) return;
    const loaded = readSettingsState(viewKey);
    loadedViewKeyRef.current = nextKey;
    hasCustomizedRef.current = false;
    explicitBackgroundRef.current = loaded.explicitBackground;
    explicitBackgroundStyleRef.current = loaded.explicitBackgroundStyle;
    setFollowingTheme(!loaded.explicitBackground && !loaded.explicitBackgroundStyle);
    setSettingsInternal(loaded.settings);
    setShowDomainInternal(loaded.showDomain);
    setShowGridInternal(loaded.showGrid);
  }, [viewKey]);
  // OrbitControls unregisters keyboard listeners on canvas.getRootNode().
  // Passive cleanup runs after detachment and would leave them on the document.
  useLayoutEffect(() => {
    let scene: SimulationScene;
    try {
      scene = new SimulationScene(canvasRef.current!, { preserveDrawingBuffer });
    } catch (cause) {
      sceneRef.current = null;
      onCanvasReadyRef.current?.(null);
      onSceneReadyRef.current?.(null);
      setWaterAvailable(false);
      setError(
        cause instanceof Error
          ? `3D 图形渲染初始化失败：${cause.message}（可在设置中切换软件渲染 SwiftShader 后重启）`
          : '3D 图形渲染初始化失败（可在设置中切换软件渲染 SwiftShader 后重启）'
      );
      return;
    }
    sceneRef.current = scene;
    if (onRenderError) scene.onRenderError = reportFailure;
    scene.onContextRestored = () => {
      drawFailed.current = false;
      setError('');
      const snap = latestRenderStateRef.current;
      const savedCamera = restoredCamera.current ? scene.cameraState() : null;
      try {
        if (snap.phaseOptions?.solid) scene.setPhaseOptions('solid', snap.phaseOptions.solid);
        if (snap.phaseOptions?.rigid) scene.setPhaseOptions('rigid', snap.phaseOptions.rigid);
        if (snap.phaseOptions?.water) scene.setPhaseOptions('water', snap.phaseOptions.water);
        scene.update(
          snap.geometry,
          snap.frame,
          snap.field,
          snap.showParticles,
          snap.mode,
          snap.showDomain ? snap.effectiveDomain : undefined,
          snap.domainUnit,
          snap.rigidBodies,
          snap.showRigids
        );
        scene.updateComputationalGrid?.(snap.effectiveDomain, snap.domainUnit, snap.showGrid);
        scene.setHighlightedFaces(snap.highlightedFaces);
        if (savedCamera) {
          scene.restoreCamera(savedCamera);
        }
        setSectionBounds(scene.getSectionBounds?.() ?? null);
        onContextRestoredRef.current?.();
        requestAnimationFrame(() => {
          requestAnimationFrame(() => {
            if (sceneRef.current === scene && !drawFailed.current) {
              latestRenderStateRef.current.onReady?.();
            }
          });
        });
      } catch (cause) {
        reportFailure(cause);
      }
    };
    onCanvasReadyRef.current?.(canvasRef.current);
    onSceneReadyRef.current?.(scene);
    setWaterAvailable(scene.supportsWater);
    if (!scene.supportsWater) {
      setSettingsInternal((current) =>
        current.appearance === 'water' ? { ...current, appearance: 'field' } : current
      );
    }
    const saveCamera = () => {
      try {
        if (viewKey && restoredCamera.current) {
          const state = scene.cameraState();
          if (state) localStorage.setItem(`${viewKey}.camera`, JSON.stringify(state));
        }
      } catch {
        /* Always release the renderer even if preferences cannot be saved. */
      }
    };
    scene.onCameraChange = saveCamera;
    window.addEventListener('beforeunload', saveCamera);
    scene.onSelection = () => setMenu(null);
    scene.onContextMenu = (x, y, faces) => {
      const box = canvasRef.current!.getBoundingClientRect();
      setMenu({
        x: Math.max(4, Math.min(x - box.left, box.width - 186)),
        y: Math.max(4, Math.min(y - box.top, box.height - 148)),
        faces,
      });
    };
    return () => {
      saveCamera();
      scene.onCameraChange = undefined;
      window.removeEventListener('beforeunload', saveCamera);
      restoredCamera.current = false;
      scene.dispose();
      sceneRef.current = null;
      onCanvasReadyRef.current?.(null);
      onSceneReadyRef.current?.(null);
    };
  }, [preserveDrawingBuffer, viewKey, reportFailure, onRenderError]);
  useEffect(() => {
    drawFailed.current = false;
    try {
      if (phaseOptions?.solid) sceneRef.current?.setPhaseOptions?.('solid', phaseOptions.solid);
      if (phaseOptions?.rigid) sceneRef.current?.setPhaseOptions?.('rigid', phaseOptions.rigid);
      if (phaseOptions?.water) sceneRef.current?.setPhaseOptions?.('water', phaseOptions.water);
    } catch (cause) {
      reportFailure(cause);
    }
  }, [phaseOptions, frame, reportFailure]);
  useEffect(() => {
    const scene = sceneRef.current;
    const domainToggled = prevShowDomainRef.current !== showDomain;
    prevShowDomainRef.current = showDomain;
    const preservedCamera =
      domainToggled && restoredCamera.current ? scene?.cameraState() : null;
    if (drawFailed.current) return;
    try {
      scene?.update(
        geometry,
        frame,
        field,
        showParticles,
        mode,
        showDomain ? effectiveDomain : undefined,
        domainUnit,
        rigidBodies,
        showRigids
      );
      scene?.updateComputationalGrid?.(effectiveDomain, domainUnit, showGrid);
      setSectionBounds(scene?.getSectionBounds?.() ?? null);
    } catch (cause) {
      reportFailure(cause);
      return;
    }
    if (preservedCamera) {
      scene?.restoreCamera(preservedCamera);
    } else if (viewKey && frame && !restoredCamera.current) {
      restoredCamera.current = true;
      try {
        const camera = JSON.parse(localStorage.getItem(`${viewKey}.camera`) ?? 'null');
        if (camera) scene?.restoreCamera(camera);
      } catch {
        /* stale camera state */
      }
    }
  }, [
    geometry,
    frame,
    field,
    showParticles,
    mode,
    effectiveDomain,
    showDomain,
    showGrid,
    domainUnit,
    viewKey,
    rigidBodies,
    showRigids,
    reportFailure,
  ]);
  const fittedOffscreenRef = useRef(false);
  useEffect(() => {
    fittedOffscreenRef.current = false;
  }, [viewKey]);
  useEffect(() => {
    // When a computational domain anchors the scene, or once an initial frame
    // has already been framed for this series, never hijack the camera mid-playback.
    if (!fitOffscreenFrames || hasDomain || fittedOffscreenRef.current) return;
    const bounds = frame?.bounding_box ?? frame?.cloud?.bounds;
    if (!bounds) return;
    fittedOffscreenRef.current = true;
    sceneRef.current?.fitFrameIfOffscreen(bounds);
  }, [fitOffscreenFrames, hasDomain, frame, viewKey]);
  useEffect(() => {
    sceneRef.current?.setHighlightedFaces(highlightedFaces);
  }, [geometry, frame, highlightedFaces, viewKey, preserveDrawingBuffer]);
  useEffect(() => {
    // SimulationScene schedules its draw on the next animation frame. Wait an
    // additional frame before acknowledging the view so capture cannot race a
    // canvas that still contains the previous frame or appearance.
    let second: number | undefined;
    const first = requestAnimationFrame(() => {
      second = requestAnimationFrame(() => {
        if (sceneRef.current && !drawFailed.current) onReady?.();
      });
    });
    return () => {
      cancelAnimationFrame(first);
      if (second !== undefined) cancelAnimationFrame(second);
    };
  }, [
    geometry,
    frame,
    field,
    highlightedFaces,
    onReady,
    mode,
    showParticles,
    effectiveDomain,
    domainUnit,
    showDomain,
    showGrid,
    settings,
    phaseOptions,
  ]);
  useEffect(() => {
    if (sceneRef.current) sceneRef.current.selectionMode = selectionMode;
  }, [selectionMode]);
  useEffect(() => {
    sceneRef.current?.setOrientationBottomOffset?.(bottomInset);
  }, [bottomInset]);
  const [whiteLocked, setWhiteLocked] = useState(isViewportWhiteLocked);
  useEffect(() => {
    if (typeof document === 'undefined') return;
    const root = document.documentElement;
    const syncThemeDefaults = () => {
      setWhiteLocked(isViewportWhiteLocked());
      if (explicitBackgroundRef.current && explicitBackgroundStyleRef.current) return;
      const defaults = themeDefaultDisplay();
      setSettingsInternal((current) => {
        const nextBg = explicitBackgroundRef.current ? current.background : defaults.background;
        const nextStyle = explicitBackgroundStyleRef.current
          ? current.backgroundStyle
          : defaults.backgroundStyle;
        if (current.background === nextBg && current.backgroundStyle === nextStyle) return current;
        return { ...current, background: nextBg, backgroundStyle: nextStyle };
      });
    };
    syncThemeDefaults();
    if (typeof MutationObserver === 'undefined') return;
    const observer = new MutationObserver(syncThemeDefaults);
    observer.observe(root, {
      attributes: true,
      attributeFilter: ['class', 'data-theme', 'data-viewport-backdrop'],
    });
    return () => observer.disconnect();
  }, []);
  useEffect(() => {
    return subscribeViewSettingsUpdate((patch) => {
      if (patch.followTheme === true) {
        explicitBackgroundRef.current = false;
        explicitBackgroundStyleRef.current = false;
      } else {
        if (typeof patch.background === 'string') {
          explicitBackgroundRef.current = true;
        }
        if (patch.backgroundStyle && BACKGROUND_STYLES.includes(patch.backgroundStyle)) {
          explicitBackgroundStyleRef.current = true;
        }
      }
      setFollowingTheme(!explicitBackgroundRef.current && !explicitBackgroundStyleRef.current);
      setSettings((current) => {
        const nextPatch =
          patch.followTheme === true ? { ...patch, ...themeDefaultDisplay() } : patch;
        const merged = normalizeViewSettings({ ...current, ...nextPatch });
        if (!waterAvailable && merged.appearance === 'water') {
          merged.appearance = 'field';
        }
        return merged;
      });
    });
  }, [setSettings, waterAvailable]);
  const effectiveSettings = useMemo(
    () =>
      whiteLocked
        ? { ...settings, background: '#ffffff', backgroundStyle: 'solid' as const }
        : settings,
    [settings, whiteLocked]
  );
  const lastPerspectiveRef = useRef(settings.perspective);
  useEffect(() => {
    // Appearance is a presentation pass over the same particle positions. Keep
    // the camera snapshot only when switching projection so particle styling
    // updates never trigger redundant camera resets and duplicate renders.
    const scene = sceneRef.current;
    const perspectiveChanged = lastPerspectiveRef.current !== settings.perspective;
    lastPerspectiveRef.current = settings.perspective;
    const camera = perspectiveChanged ? scene?.cameraState() : null;
    scene?.setDisplaySettings(effectiveSettings);
    if (camera) scene?.restoreCamera(camera);
    if (loadedViewKeyRef.current !== (viewKey ?? null) || !hasCustomizedRef.current) {
      return;
    }
    try {
      localStorage.setItem(
        viewKey ? `${viewKey}.settings` : SETTINGS_KEY,
        JSON.stringify({
          ...settings,
          explicitBackground: explicitBackgroundRef.current,
          explicitBackgroundStyle: explicitBackgroundStyleRef.current,
          showDomain,
          showGrid,
        })
      );
    } catch {
      /* Keep interactive rendering available when storage is full. */
    }
  }, [effectiveSettings, settings, showDomain, showGrid, viewKey]);
  const appearance =
    waterAvailable && hasParticles && showParticles && !hasPhaseParticles
      ? settings.appearance
      : 'field';
  useEffect(() => {
    onAppearanceChange?.(appearance);
  }, [appearance, onAppearanceChange]);
  useEffect(() => {
    onBackgroundChange?.(effectiveSettings.background);
  }, [effectiveSettings.background, onBackgroundChange]);
  useEffect(() => {
    onGridVisibleChange?.(showGrid);
  }, [showGrid, onGridVisibleChange]);

  const effectiveStep = step ?? frame?.step;
  const solidVisible = phaseOptions?.solid?.visible ?? Boolean(frame?.phases?.solid);
  const rigidVisible = phaseOptions?.rigid?.visible ?? Boolean(frame?.phases?.rigid);
  const waterVisible = phaseOptions?.water?.visible ?? Boolean(frame?.phases?.water);
  const solidCount = frame?.phases?.solid?.totalCount ?? frame?.phases?.solid?.cloud.count ?? 0;
  const rigidCount = frame?.phases?.rigid?.totalCount ?? frame?.phases?.rigid?.cloud.count ?? 0;
  const waterCount = frame?.phases?.water?.totalCount ?? frame?.phases?.water?.cloud.count ?? 0;
  const subParts: string[] = [];
  if (effectiveStep !== undefined) subParts.push(`STEP ${effectiveStep}`);
  if (hasPhaseParticles) {
    if (solidCount > 0 && solidVisible) {
      subParts.push(
        `${intl.formatMessage(i18n.solidCount)} ${intl.formatNumber(solidCount)}`
      );
    }
    if (rigidCount > 0 && rigidVisible) {
      subParts.push(
        `${intl.formatMessage(i18n.rigidCount)} ${intl.formatNumber(rigidCount)}`
      );
    }
    if (waterCount > 0 && waterVisible) {
      subParts.push(
        `${intl.formatMessage(i18n.waterCount)} ${intl.formatNumber(waterCount)}`
      );
    }
  }

  const handleDefaultCapture = useCallback(
    async (prefs: ViewportCapturePreferences) => {
      if (onCapture) {
        await onCapture(prefs);
        return;
      }
      const canvas = canvasRef.current;
      const scene = sceneRef.current;
      if (!canvas || !scene) return;
      const meta = getScreenshotFormatMeta(prefs.format);
      const stem = Number.isFinite(step) ? `particraft-result-step-${step}` : 'particraft-viewport';
      if (prefs.format === 'svg') {
        const timeHudText = Number.isFinite(time)
          ? `T = ${Number(time).toPrecision(4)} ${timeUnit}${Number.isFinite(step) ? ` · STEP ${step}` : ''}`
          : undefined;
        const svg = scene.exportSvg({ mode: prefs.svgMode, scale: prefs.scale, timeHudText });
        const dialog = await window.electron?.showSaveDialog?.({
          defaultPath: `${stem}.${meta.extension}`,
          filters: [{ name: meta.filterName, extensions: [meta.extension] }],
        });
        if (!dialog || dialog.canceled || !dialog.filePath) return;
        const bytes = new TextEncoder().encode(svg);
        await window.electron?.writeBinaryFile?.(dialog.filePath, bytes);
        return;
      }
      const restore = renderCanvasNow(canvas, prefs.scale);
      try {
        const blob = await exportCanvasToFormatBlob(
          canvas,
          prefs.format,
          effectiveSettings.background
        );
        if (!blob) return;
        const dialog = await window.electron?.showSaveDialog?.({
          defaultPath: `${stem}.${meta.extension}`,
          filters: [{ name: meta.filterName, extensions: [meta.extension] }],
        });
        if (!dialog || dialog.canceled || !dialog.filePath) return;
        const bytes = new Uint8Array(await blob.arrayBuffer());
        await window.electron?.writeBinaryFile?.(dialog.filePath, bytes);
      } finally {
        restore?.();
      }
    },
    [effectiveSettings.background, onCapture, step, time, timeUnit]
  );

  const captureCanvasSize = canvasRef.current
    ? {
        width: canvasRef.current.clientWidth || canvasRef.current.width,
        height: canvasRef.current.clientHeight || canvasRef.current.height,
      }
    : null;

  return (
    <div
      className={`particle-viewport relative ${fill ? 'h-full' : 'aspect-square'} min-w-0 w-full overflow-hidden rounded-xl border border-border-primary`}
      style={{
        ...viewportStyle(effectiveSettings.background),
        maxHeight: fill ? undefined : frame ? 'calc(100dvh - 215px)' : 'calc(100dvh - 180px)',
      }}
    >
      <ViewerControls
        settings={settings}
        followingTheme={followingTheme}
        onFollowTheme={() => {
          explicitBackgroundRef.current = false;
          explicitBackgroundStyleRef.current = false;
          setFollowingTheme(true);
          const defaults = themeDefaultDisplay();
          setSettings((current) => ({ ...current, ...defaults }));
        }}
        onSettingsChange={(next) => {
          if (next.background !== settings.background) explicitBackgroundRef.current = true;
          if (next.backgroundStyle !== settings.backgroundStyle) {
            explicitBackgroundStyleRef.current = true;
          }
          setFollowingTheme(!explicitBackgroundRef.current && !explicitBackgroundStyleRef.current);
          setSettings(next);
          if (next.appearance === 'water' && settings.appearance !== 'water')
            onParticlesChange?.(true);
        }}
        hasParticles={hasParticles}
        waterAvailable={waterAvailable && !hasPhaseParticles}
        onReset={() => sceneRef.current?.resetView()}
        onAxisView={(axis) => sceneRef.current?.setAxisView(axis)}
        mode={mode}
        onModeChange={onModeChange}
        showParticles={showParticles}
        onParticlesChange={onParticlesChange}
        showDomain={showDomain}
        onDomainChange={hasDomain ? setShowDomain : undefined}
        showGrid={showGrid}
        onGridChange={hasGrid ? setShowGrid : undefined}
        gridKind={effectiveDomain?.grid?.kind}
        selectionMode={selectionMode}
        onSelectionModeChange={onReference ? setSelectionMode : undefined}
        sectionBounds={sectionBounds}
        sectionUnit={domainUnit ?? 'm'}
        onScreenshot={onScreenshot}
        onCapture={
          onCapture || onScreenshot || typeof window.electron?.showSaveDialog === 'function'
            ? handleDefaultCapture
            : undefined
        }
        captureCanvasSize={captureCanvasSize}
        screenshotDisabled={screenshotDisabled}
      />
      <canvas
        ref={canvasRef}
        aria-label={intl.formatMessage(i18n.preview)}
        aria-description={intl.formatMessage(i18n.interact)}
        className="absolute inset-0 block h-full w-full cursor-grab active:cursor-grabbing"
        tabIndex={0}
        onPointerDown={() => {
          setMenu(null);
          setError('');
        }}
      />
      {Number.isFinite(time) && (
        <div
          className="pointer-events-none absolute left-3.5 top-3 z-[2] flex max-w-[42%] select-none flex-col items-start gap-0.5"
          style={{ textShadow: 'var(--viewport-halo, none)' }}
        >
          <div className="flex items-center gap-1.5">
            <span
              className="h-[11px] w-[2px] shrink-0"
              style={{ backgroundColor: 'var(--viewport-accent, #2563eb)' }}
              aria-hidden="true"
            />
            <span className="viewport-text simulation-numeric whitespace-nowrap text-xs font-semibold tracking-wide tabular-nums">
              {hasPhaseParticles || effectiveStep !== undefined
                ? `T = ${intl.formatNumber(time as number, { minimumFractionDigits: 3, maximumFractionDigits: 3 })} ${timeUnit}`
                : `${intl.formatMessage(i18n.timeLabel)} ${intl.formatNumber(time as number, { maximumSignificantDigits: 5 })} ${timeUnit}`}
            </span>
          </div>
          {subParts.length > 0 && (
            <div className="viewport-muted simulation-numeric max-w-full truncate pl-2 text-xs tracking-wider tabular-nums">
              {subParts.join(' · ')}
            </div>
          )}
        </div>
      )}
      {menu && onReference && (
        <div
          role="menu"
          aria-label={intl.formatMessage(i18n.menu)}
          style={{ left: menu.x, top: menu.y }}
          className="viewport-panel absolute z-30 w-44 rounded-xl border viewport-border p-1 text-xs shadow-xl backdrop-blur-xl"
        >
          <button
            role="menuitem"
            className="viewport-button w-full rounded-lg px-2.5 py-2 text-left transition-colors"
            onClick={async () => {
              const faces = menu.faces;
              setMenu(null);
              try {
                await onReference(faces);
              } catch (e) {
                setError(e instanceof Error ? e.message : String(e));
              }
            }}
          >
            {intl.formatMessage(i18n.reference)}
          </button>
          <button
            role="menuitem"
            className="viewport-button w-full rounded-lg px-2.5 py-2 text-left transition-colors"
            onClick={() => {
              sceneRef.current?.focusSelection();
              setMenu(null);
            }}
          >
            {intl.formatMessage(i18n.focus)}
          </button>
          <button
            role="menuitem"
            className="viewport-button w-full rounded-lg px-2.5 py-2 text-left transition-colors"
            onClick={() => {
              sceneRef.current?.clearSelection();
              setMenu(null);
            }}
          >
            {intl.formatMessage(i18n.clear)}
          </button>
        </div>
      )}
      {error && (
        <p
          role="alert"
          className="absolute bottom-3 left-3 right-3 rounded-xl border border-border-danger/30 bg-surface-raised/95 px-3 py-2 text-xs text-text-danger shadow-md backdrop-blur-md"
        >
          {error}
        </p>
      )}
      {children}
      {exporting && (
        <div
          className="absolute inset-0 z-[40] cursor-wait bg-transparent"
          aria-label={intl.formatMessage({
            id: 'mpm.viewer.exportingVideo',
            defaultMessage: 'Exporting…',
          })}
        />
      )}
    </div>
  );
}
