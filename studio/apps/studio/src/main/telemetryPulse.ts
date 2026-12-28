import { app, net } from 'electron';
import { randomUUID } from 'node:crypto';
import { readFile, writeFile } from 'node:fs/promises';
import path from 'node:path';

export const DEFAULT_TELEMETRY_ENDPOINT = 'https://particraft-pulse.particraft-8e51f0.workers.dev/v1/telemetry';
const modes = new Set(['solid_quasistatic', 'solid_dynamic', 'contact', 'coupled', 'fluid', 'udf']);
type State = {
  enabled: boolean | null;
  installCountReported: boolean;
  anonId?: string;
  lastHeartbeatAt?: number;
};

const file = () => path.join(app.getPath('userData'), 'telemetry-pulse.json');
const url = (process.env.PARTICRAFT_TELEMETRY_URL ?? DEFAULT_TELEMETRY_ENDPOINT).trim();
const online = !!url && url !== 'off';
let state: State = { enabled: null, installCountReported: false };
let ready: Promise<void> | undefined;
let writing = Promise.resolve();
const requests = new Set<Electron.ClientRequest>();

function save() {
  const json = JSON.stringify(state);
  return (writing = writing.catch(() => {}).then(() => writeFile(file(), json)));
}

async function gpuModel() {
  type Device = { active?: boolean; deviceString?: string };
  try {
    const { gpuDevice = [] } = await app.getGPUInfo('basic') as { gpuDevice?: Device[] };
    const name = (gpuDevice.find(d => d.active) ?? gpuDevice[0])?.deviceString?.trim() ?? '';
    if (/^(NVIDIA|AMD|Intel|Apple|Qualcomm|GeForce|Radeon|Adreno)\b[ \w().®™+-]*$/i.test(name)
        && !/\b(serial|sn|uuid|driver)|\w{12}|\d{8}/i.test(name)) return name.slice(0, 80);
  } catch { /* GPU discovery is optional. */ }
  return 'unknown';
}

async function send(mode?: string) {
  if (!online) return;
  const { anonId } = state;
  const gpu = anonId ? await gpuModel() : undefined;
  if (state.anonId !== anonId) return;
  const body = anonId ? {
    type: mode ? 'solve_completed' : 'heartbeat',
    anon_id: anonId, version: app.getVersion(), os: process.platform + '-' + process.arch,
    locale: app.getLocale(), gpu, ...(mode ? { solver_mode: mode } : {}),
  } : { type: 'install_only' };
  const req = net.request({ method: 'POST', url, redirect: 'error', credentials: 'omit' });
  requests.add(req);
  const timeout = setTimeout(() => req.abort(), 5000);
  try {
    const ok = await new Promise<boolean>(resolve => {
      req.on('error', () => resolve(false));
      req.once('abort', () => resolve(false));
      req.once('close', () => resolve(false));
      req.once('response', response => {
        response.on('error', () => resolve(false));
        response.on('data', () => {});
        response.once('end', () => resolve(response.statusCode >= 200 && response.statusCode < 300));
      });
      req.setHeader('Content-Type', 'application/json');
      req.end(JSON.stringify(body));
    });
    // The receiver also counts the first successful anonymous event as an installation.
    if (ok && !state.installCountReported) {
      state.installCountReported = true;
      await save();
    }
  } finally {
    clearTimeout(timeout);
    requests.delete(req);
  }
}

async function applyChoice(enabled: boolean) {
  const { installCountReported, anonId, lastHeartbeatAt } = state;
  if (enabled && anonId && lastHeartbeatAt && Date.now() - lastHeartbeatAt < 6 * 3600_000) return;
  const next = enabled
    ? { enabled, installCountReported, anonId: anonId ?? randomUUID(), lastHeartbeatAt: online ? Date.now() : undefined }
    : { enabled, installCountReported };
  state = next;
  for (const req of requests) req.abort();
  try {
    await save();
  } catch (error) {
    if (state === next) state = { enabled: null, installCountReported };
    throw error;
  }
  if (state === next && (enabled || !state.installCountReported)) void send().catch(() => {});
}

function start() {
  return (ready ??= readFile(file(), 'utf8').then(async raw => {
    const data = JSON.parse(raw);
    if (typeof data?.enabled !== 'boolean') return;
    state.installCountReported = data.installCountReported === true;
    if (!data.enabled && state.installCountReported && !data.anonId) {
      state.enabled = false;
      return;
    }
    if (data.enabled && typeof data.anonId === 'string' &&
        /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i.test(data.anonId)) {
      state.enabled = true;
      state.anonId = data.anonId;
      if (Number.isFinite(data.lastHeartbeatAt)) state.lastHeartbeatAt = data.lastHeartbeatAt;
    }
    await applyChoice(data.enabled);
  }).catch(() => {}));
}

export const telemetryPulse = {
  start,
  getEnabled: () => state.enabled,
  canReportSolve: () => online && state.enabled === true,
  async setEnabled(enabled: boolean) {
    if (typeof enabled !== 'boolean') throw new TypeError('Expected a boolean');
    await start();
    if (state.enabled !== enabled) await applyChoice(enabled);
  },
  recordSolveCompleted(mode: unknown) {
    if (state.enabled && typeof mode === 'string' && modes.has(mode)) void send(mode).catch(() => {});
  },
};
