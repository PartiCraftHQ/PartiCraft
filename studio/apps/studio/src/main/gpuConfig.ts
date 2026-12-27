import fsSync from 'node:fs';
import path from 'node:path';
import { app, BrowserWindow } from 'electron';
import type {
  GpuAdapterInfo,
  GpuRenderPreferences,
  GpuRenderState,
  GraphicsBackend,
  ViewSettingsPatch,
} from '../compute/types';
import {
  isValidGraphicsBackend,
  isValidRenderQualityPreset,
  normalizeGpuRenderPreferences,
  type Settings,
} from '../utils/settings';
import { getSettings, updateSettings } from './settings';

let activeStartupBackend: GraphicsBackend = 'auto';
let activeStartupPreferHighPerformanceGpu = true;
let startupCrashSteppedDown = false;
let watchdogInstalled = false;

interface GpuBootState {
  backend: GraphicsBackend;
  consecutiveCrashes: number;
  lastCrashReason?: string;
  lastCrashAt?: number;
}

const GPU_CRASH_STEPDOWN_THRESHOLD = 2;

function getGpuBootStatePath(): string {
  return path.join(app.getPath('userData'), 'gpu-boot-state.json');
}

function readGpuBootState(statePath = getGpuBootStatePath()): GpuBootState | null {
  try {
    if (!fsSync.existsSync(statePath)) return null;
    const parsed = JSON.parse(fsSync.readFileSync(statePath, 'utf8')) as Partial<GpuBootState>;
    if (!parsed || typeof parsed !== 'object') return null;
    return {
      backend: isValidGraphicsBackend(parsed.backend) ? parsed.backend : 'auto',
      consecutiveCrashes:
        typeof parsed.consecutiveCrashes === 'number' && parsed.consecutiveCrashes > 0
          ? Math.floor(parsed.consecutiveCrashes)
          : 0,
      lastCrashReason:
        typeof parsed.lastCrashReason === 'string' ? parsed.lastCrashReason : undefined,
      lastCrashAt: typeof parsed.lastCrashAt === 'number' ? parsed.lastCrashAt : undefined,
    };
  } catch {
    return null;
  }
}

function writeGpuBootState(state: GpuBootState, statePath = getGpuBootStatePath()): void {
  try {
    fsSync.mkdirSync(path.dirname(statePath), { recursive: true });
    fsSync.writeFileSync(statePath, JSON.stringify(state, null, 2), 'utf8');
  } catch {
    // Non-fatal: startup continues even if boot state cannot be persisted
  }
}

export function stepDownGraphicsBackend(backend: GraphicsBackend): GraphicsBackend {
  switch (backend) {
    case 'vulkan':
    case 'gl':
      return 'd3d11';
    case 'd3d11':
    case 'auto':
      return 'swiftshader';
    case 'swiftshader':
    default:
      return 'swiftshader';
  }
}

export function resolveSafeStartupBackend(
  configured: GraphicsBackend,
  bootState: GpuBootState | null
): { backend: GraphicsBackend; steppedDown: boolean } {
  if (
    bootState &&
    bootState.backend === configured &&
    bootState.consecutiveCrashes >= GPU_CRASH_STEPDOWN_THRESHOLD &&
    configured !== 'swiftshader'
  ) {
    return {
      backend: stepDownGraphicsBackend(configured),
      steppedDown: true,
    };
  }
  return { backend: configured, steppedDown: false };
}

export function recordGpuProcessCrash(reason: string, statePath = getGpuBootStatePath()): void {
  const prev = readGpuBootState(statePath);
  const consecutiveCrashes =
    prev && prev.backend === activeStartupBackend ? prev.consecutiveCrashes + 1 : 1;
  writeGpuBootState(
    {
      backend: activeStartupBackend,
      consecutiveCrashes,
      lastCrashReason: reason,
      lastCrashAt: Date.now(),
    },
    statePath
  );
}

export function markGpuBootHealthy(statePath = getGpuBootStatePath()): void {
  const prev = readGpuBootState(statePath);
  if (prev && prev.consecutiveCrashes > 0) {
    writeGpuBootState(
      {
        backend: activeStartupBackend,
        consecutiveCrashes: 0,
      },
      statePath
    );
  }
}

export function installGpuCrashWatchdog(targetApp: Pick<typeof app, 'on'> = app): void {
  if (watchdogInstalled) return;
  watchdogInstalled = true;
  targetApp.on('child-process-gone', (_event, details) => {
    if (details.type === 'GPU' && details.reason !== 'clean-exit') {
      console.warn(`[GPUWatchdog] GPU process gone: ${details.reason}`);
      recordGpuProcessCrash(details.reason);
    }
  });
  const healthyTimer = setTimeout(() => {
    markGpuBootHealthy();
  }, 90_000);
  healthyTimer.unref?.();
}

const VENDOR_NAMES: Record<number, string> = {
  0x10de: 'NVIDIA',
  0x1002: 'AMD',
  0x1022: 'AMD',
  0x8086: 'Intel',
  0x1414: 'Microsoft',
  0x106b: 'Apple',
  0x1af4: 'VirtIO',
  0x15ad: 'VMware',
};

const SOFTWARE_DEVICE_RE =
  /swiftshader|microsoft basic render|llvmpipe|softpipe|software|warp/i;

export function vendorNameFromId(vendorId: number | string | undefined): string {
  if (typeof vendorId === 'number' && Number.isFinite(vendorId)) {
    return VENDOR_NAMES[vendorId] ?? `0x${vendorId.toString(16).toUpperCase()}`;
  }
  if (typeof vendorId === 'string' && vendorId.trim()) {
    const cleaned = vendorId.trim();
    const numeric = cleaned.startsWith('0x')
      ? Number.parseInt(cleaned.slice(2), 16)
      : Number.parseInt(cleaned, 16);
    if (Number.isFinite(numeric) && VENDOR_NAMES[numeric]) {
      return VENDOR_NAMES[numeric];
    }
    return cleaned.toUpperCase();
  }
  return 'Unknown';
}

export function applyStartupGpuSwitches(
  settings: Partial<Pick<Settings, 'graphicsBackend' | 'preferHighPerformanceGpu'>> = getSettings(),
  targetApp: Pick<typeof app, 'commandLine' | 'disableHardwareAcceleration'> = app,
  options: { bootState?: GpuBootState | null; env?: NodeJS.ProcessEnv } = {}
): GraphicsBackend {
  const normalized = normalizeGpuRenderPreferences(settings);
  const bootState = options.bootState !== undefined ? options.bootState : readGpuBootState();
  const { backend, steppedDown } = resolveSafeStartupBackend(
    normalized.graphicsBackend,
    bootState
  );
  activeStartupBackend = backend;
  activeStartupPreferHighPerformanceGpu = normalized.preferHighPerformanceGpu;
  startupCrashSteppedDown = steppedDown;

  if (steppedDown) {
    console.warn(
      `[GPUWatchdog] Repeated GPU crashes detected on backend "${normalized.graphicsBackend}", stepping down to "${backend}"`
    );
  }

  const env = options.env ?? process.env;
  const isRdpSession = (env.SESSIONNAME ?? '').toUpperCase().startsWith('RDP-');

  switch (backend) {
    case 'd3d11':
      targetApp.commandLine.appendSwitch('use-gl', 'angle');
      targetApp.commandLine.appendSwitch('use-angle', 'd3d11');
      if (!steppedDown) {
        targetApp.commandLine.appendSwitch('ignore-gpu-blocklist');
      }
      break;
    case 'vulkan':
      targetApp.commandLine.appendSwitch('use-gl', 'angle');
      targetApp.commandLine.appendSwitch('use-angle', 'vulkan');
      if (!steppedDown) {
        targetApp.commandLine.appendSwitch('ignore-gpu-blocklist');
      }
      break;
    case 'gl':
      targetApp.commandLine.appendSwitch('use-gl', 'angle');
      targetApp.commandLine.appendSwitch('use-angle', 'gl');
      if (!steppedDown) {
        targetApp.commandLine.appendSwitch('ignore-gpu-blocklist');
      }
      break;
    case 'swiftshader':
      targetApp.disableHardwareAcceleration();
      targetApp.commandLine.appendSwitch('use-gl', 'angle');
      targetApp.commandLine.appendSwitch('use-angle', 'swiftshader');
      targetApp.commandLine.appendSwitch('enable-unsafe-swiftshader');
      break;
    case 'auto':
    default:
      if (isRdpSession) {
        targetApp.commandLine.appendSwitch('enable-unsafe-swiftshader');
      }
      break;
  }

  if (backend !== 'swiftshader') {
    targetApp.commandLine.appendSwitch(
      normalized.preferHighPerformanceGpu ? 'force_high_performance_gpu' : 'force_low_power_gpu'
    );
  }

  return backend;
}

export function getActiveStartupBackend(): GraphicsBackend {
  return activeStartupBackend;
}

export function getGpuRenderState(
  settings: Partial<GpuRenderPreferences> = getSettings()
): GpuRenderState {
  const normalized = normalizeGpuRenderPreferences(settings);
  return {
    ...normalized,
    activeGraphicsBackend: activeStartupBackend,
    restartRequired:
      normalized.graphicsBackend !== activeStartupBackend ||
      normalized.preferHighPerformanceGpu !== activeStartupPreferHighPerformanceGpu ||
      startupCrashSteppedDown,
  };
}

export function broadcastGpuRenderSettings(state: GpuRenderState): void {
  for (const win of BrowserWindow.getAllWindows()) {
    if (!win.isDestroyed()) {
      win.webContents.send('gpu-render-settings-changed', state);
    }
  }
}

export function configureGpuRendering(
  patch: Partial<GpuRenderPreferences>,
  options: { broadcast?: boolean } = {}
): GpuRenderState {
  if (patch.graphicsBackend !== undefined && !isValidGraphicsBackend(patch.graphicsBackend)) {
    throw new Error(`Invalid graphicsBackend: ${String(patch.graphicsBackend)}`);
  }
  if (
    patch.renderQualityPreset !== undefined &&
    !isValidRenderQualityPreset(patch.renderQualityPreset)
  ) {
    throw new Error(`Invalid renderQualityPreset: ${String(patch.renderQualityPreset)}`);
  }
  if (
    patch.preferHighPerformanceGpu !== undefined &&
    typeof patch.preferHighPerformanceGpu !== 'boolean'
  ) {
    throw new Error('preferHighPerformanceGpu must be a boolean');
  }

  updateSettings((settings) => {
    if (patch.graphicsBackend !== undefined) {
      settings.graphicsBackend = patch.graphicsBackend;
    }
    if (patch.renderQualityPreset !== undefined) {
      settings.renderQualityPreset = patch.renderQualityPreset;
    }
    if (patch.preferHighPerformanceGpu !== undefined) {
      settings.preferHighPerformanceGpu = patch.preferHighPerformanceGpu;
    }
  });

  const nextState = getGpuRenderState();
  if (options.broadcast !== false) {
    broadcastGpuRenderSettings(nextState);
  }
  return nextState;
}

export function sanitizeViewSettingsPatch(input: unknown): ViewSettingsPatch {
  if (!input || typeof input !== 'object') return {};
  const raw = input as Record<string, unknown>;
  const patch: ViewSettingsPatch = {};

  if (raw.appearance === 'field' || raw.appearance === 'water') {
    patch.appearance = raw.appearance;
  }
  for (const flag of [
    'lighting',
    'shadows',
    'particleOutline',
    'perspective',
    'dimensions',
    'showEdges',
    'followTheme',
  ] as const) {
    if (typeof raw[flag] === 'boolean') {
      patch[flag] = raw[flag];
    }
  }
  if (
    typeof raw.particleShape === 'string' &&
    ['sphere', 'disc', 'cube', 'square', 'diamond', 'ring'].includes(raw.particleShape)
  ) {
    patch.particleShape = raw.particleShape as ViewSettingsPatch['particleShape'];
  }
  if (typeof raw.particleScale === 'number' && Number.isFinite(raw.particleScale)) {
    patch.particleScale = Math.min(4, Math.max(0.25, raw.particleScale));
  }
  if (typeof raw.particleSizeScale === 'number' && Number.isFinite(raw.particleSizeScale)) {
    patch.particleSizeScale = Math.min(3, Math.max(0.4, raw.particleSizeScale));
  }
  if (
    typeof raw.backgroundStyle === 'string' &&
    ['solid', 'gradient', 'studio', 'grid'].includes(raw.backgroundStyle)
  ) {
    patch.backgroundStyle = raw.backgroundStyle as ViewSettingsPatch['backgroundStyle'];
  }
  if (typeof raw.background === 'string' && /^#[0-9a-f]{6}$/i.test(raw.background)) {
    patch.background = raw.background;
  }
  if (
    typeof raw.geometryStyle === 'string' &&
    ['by_material', 'by_geometry', 'by_modeling', 'uniform'].includes(raw.geometryStyle)
  ) {
    patch.geometryStyle = raw.geometryStyle as ViewSettingsPatch['geometryStyle'];
  }
  if (
    typeof raw.cadBackgroundStyle === 'string' &&
    ['solid', 'gradient', 'studio', 'grid'].includes(raw.cadBackgroundStyle)
  ) {
    patch.cadBackgroundStyle = raw.cadBackgroundStyle as ViewSettingsPatch['cadBackgroundStyle'];
  }

  return patch;
}

export function broadcastViewSettingsUpdate(input: unknown): ViewSettingsPatch {
  const patch = sanitizeViewSettingsPatch(input);
  if (Object.keys(patch).length === 0) return patch;
  for (const win of BrowserWindow.getAllWindows()) {
    if (!win.isDestroyed()) {
      win.webContents.send('particraft:view-settings-update', patch);
    }
  }
  return patch;
}

interface ElectronGpuDevice {
  vendorId?: number;
  deviceId?: number;
  deviceString?: string;
  driverVendor?: string;
  driverVersion?: string;
  active?: boolean;
}

interface PythonGpuAdapter {
  name?: string;
  vendorId?: string;
  deviceId?: string;
  vendorName?: string;
  driverVersion?: string;
  isSoftware?: boolean;
  memoryMB?: number;
}

function normalizeHexId(value: number | string | undefined): string | undefined {
  if (typeof value === 'number' && Number.isFinite(value) && value >= 0) {
    return `0x${value.toString(16).toUpperCase().padStart(4, '0')}`;
  }
  if (typeof value === 'string' && value.trim()) {
    const cleaned = value.trim().replace(/^0x/i, '');
    if (/^[0-9a-f]{1,8}$/i.test(cleaned)) {
      return `0x${cleaned.toUpperCase().padStart(4, '0')}`;
    }
  }
  return undefined;
}

function normalizeAdapterName(name: string): string {
  return name
    .replace(/\(r\)|\(tm\)|®|™/gi, '')
    .replace(/\s+/g, ' ')
    .trim()
    .toLowerCase();
}

export function mergeGpuAdapters(
  electronGpuInfo: unknown,
  pythonAdapters: PythonGpuAdapter[] = []
): GpuAdapterInfo[] {
  const byKey = new Map<string, GpuAdapterInfo>();
  const byPci = new Map<string, string>();
  const genericByVendor = new Map<string, string>();
  const devices =
    electronGpuInfo &&
    typeof electronGpuInfo === 'object' &&
    Array.isArray((electronGpuInfo as { gpuDevice?: unknown[] }).gpuDevice)
      ? ((electronGpuInfo as { gpuDevice: ElectronGpuDevice[] }).gpuDevice ?? [])
      : [];

  for (const dev of devices) {
    const rawName = (dev.deviceString ?? '').trim();
    const vendorName =
      dev.vendorId != null
        ? vendorNameFromId(dev.vendorId)
        : (dev.driverVendor ?? '').trim() || 'Unknown';
    const name = rawName || (dev.driverVendor ? `${dev.driverVendor} GPU` : `${vendorName} GPU`);
    const isSoftware =
      SOFTWARE_DEVICE_RE.test(name) ||
      SOFTWARE_DEVICE_RE.test(dev.driverVendor ?? '') ||
      dev.vendorId === 0x1414 ||
      dev.vendorId === 0xffff;
    const vendorId = normalizeHexId(dev.vendorId);
    const deviceId = normalizeHexId(dev.deviceId);
    const key = `${vendorName.toUpperCase()}::${normalizeAdapterName(name)}`;
    byKey.set(key, {
      name,
      vendorId,
      deviceId,
      vendorName,
      driverVersion: dev.driverVersion || undefined,
      active: Boolean(dev.active),
      isSoftware,
    });
    if (vendorId && deviceId) {
      byPci.set(`${vendorId}::${deviceId}`, key);
    }
    if (!rawName && !isSoftware) {
      genericByVendor.set(vendorName.toUpperCase(), key);
    }
  }

  for (const py of pythonAdapters) {
    const name = (py.name ?? '').trim();
    if (!name) continue;
    const vendorName = py.vendorName || vendorNameFromId(py.vendorId) || 'Unknown';
    const vendorId = normalizeHexId(py.vendorId);
    const deviceId = normalizeHexId(py.deviceId);
    const nameKey = `${vendorName.toUpperCase()}::${normalizeAdapterName(name)}`;
    const pciKey = vendorId && deviceId ? byPci.get(`${vendorId}::${deviceId}`) : undefined;
    const genericKey = !byKey.has(nameKey) && !pciKey ? genericByVendor.get(vendorName.toUpperCase()) : undefined;
    const matchedKey = pciKey ?? (byKey.has(nameKey) ? nameKey : genericKey);
    const existing = matchedKey ? byKey.get(matchedKey) : undefined;
    if (existing) {
      if (genericKey && matchedKey === genericKey) {
        existing.name = name;
        genericByVendor.delete(vendorName.toUpperCase());
      }
      if (!existing.driverVersion && py.driverVersion) existing.driverVersion = py.driverVersion;
      if (existing.memoryMB === undefined && py.memoryMB !== undefined) existing.memoryMB = py.memoryMB;
      if (!existing.vendorId && vendorId) existing.vendorId = vendorId;
      if (!existing.deviceId && deviceId) existing.deviceId = deviceId;
    } else {
      byKey.set(nameKey, {
        name,
        vendorId,
        deviceId,
        vendorName,
        driverVersion: py.driverVersion,
        isSoftware: Boolean(py.isSoftware || SOFTWARE_DEVICE_RE.test(name)),
        memoryMB: py.memoryMB,
      });
      if (vendorId && deviceId) {
        byPci.set(`${vendorId}::${deviceId}`, nameKey);
      }
    }
  }

  return [...byKey.values()].sort((a, b) => Number(Boolean(b.active)) - Number(Boolean(a.active)));
}

export async function collectSystemGpuAdapters(
  pythonAdapters: PythonGpuAdapter[] = []
): Promise<GpuAdapterInfo[]> {
  try {
    const info = await Promise.race([
      app.getGPUInfo('complete'),
      new Promise((resolve) => setTimeout(() => resolve(null), 2500)),
    ]);
    return mergeGpuAdapters(info, pythonAdapters);
  } catch {
    return mergeGpuAdapters(null, pythonAdapters);
  }
}
