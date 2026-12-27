import { EventEmitter } from 'node:events';
import path from 'node:path';
import { mkdir, mkdtemp, rm, writeFile, realpath, utimes } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { beforeEach, afterEach, expect, it, vi } from 'vitest';
import { registerPrecisionCad, disposeWorkspaceResources } from './precisionCad';
import { hydrateBinaryViews } from '../geometry/frameViews';
import { FramePacket } from './framePacket';
import type { CadReply } from '../geometry/precisionCad';

const mocks = vi.hoisted(() => ({
  handlers: new Map<string, (...args: any[]) => any>(),
  spawn: vi.fn(),
  execFile: vi.fn(),
}));
vi.mock('electron', () => ({
  app: { once: vi.fn() },
  dialog: {},
  ipcMain: {
    handle: mocks.handlers.set.bind(mocks.handlers),
    on: mocks.handlers.set.bind(mocks.handlers),
  },
}));
vi.mock('node:fs', async (importOriginal) => ({
  ...(await importOriginal<typeof import('node:fs')>()),
  existsSync: () => true,
  default: { ...(await importOriginal<typeof import('node:fs')>()), existsSync: () => true },
}));
vi.mock('node:child_process', async (importOriginal) => ({
  ...(await importOriginal<typeof import('node:child_process')>()),
  spawn: mocks.spawn,
  execFile: mocks.execFile,
  default: { spawn: mocks.spawn, execFile: mocks.execFile },
}));
vi.mock('../tianix/bootstrap', () => ({
  pythonPath: 'mock',
  runtimeRoot: '.',
  independentCad: true,
}));
vi.mock('./projects', () => ({
  projectRepository: () => ({ resolve: (p: string) => ({ path: p, sessionId: 's' }) }),
}));
vi.mock('./windows', () => ({ requireRegularRendererWindow: vi.fn() }));

let directory: string;
// UUIDv5(URL, 'unified-v2:job-aa:rev2') from the host, independent of mtime.
const managedDir = 'results/imported-850f15be-08e5-5d79-97e4-bf2023e74e41';
const framePath = managedDir + '/frames/000000.json';
const identity = { job_id: 'job-aa', manifest_revision: 'rev2' };
async function writeIndex(revision: string) {
  await writeFile(path.join(directory, managedDir, 'series.json'), JSON.stringify({
    ...identity, snapshot_index_version: 2, manifest_revision: revision, frames: [{ path: framePath }],
  }));
}
function child() {
  return Object.assign(new EventEmitter(), {
    stdout: Object.assign(new EventEmitter(), { destroy: vi.fn() }),
    stderr: Object.assign(new EventEmitter(), {
      setEncoding: vi.fn().mockReturnThis(),
      destroy: vi.fn(),
    }),
    exitCode: null,
    signalCode: null,
    kill: vi.fn(),
    stdin: Object.assign(new EventEmitter(), { write: vi.fn(), end: vi.fn(), destroy: vi.fn() }),
  });
}
const request = (viewer = 'v', sender = Object.assign(new EventEmitter(), { id: 1 })) =>
  mocks.handlers.get('precision-cad:request')!({ sender }, directory, 's', {
    action: 'get_result_frame',
    source_path: framePath,
    viewer,
    job_id: 'job-aa',
    manifest_revision: 'rev2',
    max_packet_bytes: 4096,
    phase_fields: { solid: 's32', rigid: 's1', water: 's0' },
  }) as Promise<CadReply>;
const cancelled = { ok: false, error: { code: 'viewer_cancelled' } };
const release = (id: number, viewer = 'v') =>
  mocks.handlers.get('precision-cad:release')!({ sender: { id } }, viewer);

beforeEach(async () => {
  directory = await realpath(await mkdtemp(path.join(tmpdir(), 'frame-index-')));
  await mkdir(path.dirname(path.join(directory, framePath)), { recursive: true });
  await writeFile(path.join(directory, framePath), JSON.stringify({ ...identity, snapshot_index_version: 2 }));
  await writeIndex('rev2');
  vi.clearAllMocks();
  mocks.execFile.mockReset();
  mocks.spawn.mockImplementation(child);
  registerPrecisionCad();
});
afterEach(async () => {
  disposeWorkspaceResources(directory);
  await rm(directory, { recursive: true, force: true });
  vi.useRealTimers();
  for (const [, args] of mocks.execFile.mock.calls) {
    expect(args).toContain('-c');
    expect(args.join(' ')).not.toContain('get_result_frame');
  }
});

const oldDir = 'results/imported-11111111-1111-1111-1111-111111111111';
const receipt = { ...identity, series_dir: managedDir, materialized: true };
const readSeries = (revision?: unknown, job: unknown = 'job-aa') =>
  mocks.handlers.get('precision-cad:read-results')!(
    { sender: Object.assign(new EventEmitter(), { id: 1 }) }, directory, 's', job, 'v', revision
  );

async function writeSeries(folder = managedDir, version: number | null = 2, times = [0, 1, 2]) {
  const dir = path.join(directory, folder);
  await mkdir(path.join(dir, 'frames'), { recursive: true });
  const source = path.join(directory, 'd6ed6d2ffd6dd4bb');
  await mkdir(source, { recursive: true });
  const frames = times.map((time, step) => ({
    path: folder + '/frames/00000' + step + '.json', name: 'Step ' + step, step, time,
  }));
  const binding = { ...identity, snapshot_index_version: version ?? undefined };
  for (const { path: rel, step, time } of frames) {
    await writeFile(path.join(directory, rel), JSON.stringify({
      ...binding, step, time, snapshot_stamps: {}, phases: { water: 'snapshot.npz' },
      schema: 'particraft.unified-dual-phase-frame/1',
    }));
  }
  const payload = {
    ...identity, kind: 'unified-dual-phase', frames, selected_frame_path: frames[2].path,
    materialization: 'on_demand', ready_frame_count: 2, manifest_complete: false,
  };
  const file = path.join(dir, 'series.json');
  await writeFile(file, JSON.stringify({ ...payload, ...binding, source_run_dir: source, frame_count: frames.length }));
  if (folder === oldDir) await utimes(file, new Date(), new Date(Date.now() + 60000));
  return payload;
}

it.each([null, 1, 2, 3])('ignores a newer duplicate directory (version %s) for a pinned selection', async version => {
  const expected = await writeSeries();
  await writeSeries(oldDir, version);
  expect(await readSeries('rev2')).toEqual(expected);
  expect(mocks.execFile).not.toHaveBeenCalled();
});

it.each([['job-aa', 'rev1'], ['job-bb', 'rev2']])(
  'does not substitute a valid cached selection for unavailable %s / %s', async (job, revision) => {
    await writeSeries();
    mocks.execFile.mockImplementationOnce((_, _args, _options, done) => done(new Error('unavailable'), ''));
    expect(await readSeries(revision, job)).toBeNull();
    expect(mocks.execFile.mock.calls[0][1].slice(-2)).toEqual([job, revision]);
  }
);

it.each([null, 1, 3])('also rejects version %s inside the canonical directory', async version => {
  await writeSeries(managedDir, version);
  mocks.execFile.mockImplementationOnce((_, _args, _options, done) => done(null, JSON.stringify(receipt)));
  expect(await readSeries('rev2')).toBeNull();
  expect(mocks.execFile).toHaveBeenCalledOnce();
});

it.each(['legacy', 'reversed', 'foreign frame', 'broken index'])('rebuilds %s at the pinned revision', async mode => {
  if (mode === 'legacy') await writeSeries(oldDir, null, [0, 2, 1]);
  else {
    const series = await writeSeries(managedDir, 2, mode === 'reversed' ? [0, 2, 1] : undefined);
    if (mode === 'foreign frame') await writeFile(path.join(directory, series.frames[1].path), '{}');
    if (mode === 'broken index') await writeFile(path.join(directory, managedDir, 'series.json'), '{');
  }
  mocks.execFile.mockImplementationOnce(async (_, _args, _options, done) => {
    await writeSeries();
    done(null, JSON.stringify(receipt));
  });
  const result = await readSeries('rev2');
  expect(mocks.execFile).toHaveBeenCalledOnce();
  const args = mocks.execFile.mock.calls[0][1];
  expect(args.slice(-3)).toEqual([directory, 'job-aa', 'rev2']);
  expect(args.join(' ')).toContain('target_manifest_revision');
  expect(result.frames.map((f: { time: number }) => f.time)).toEqual([0, 1, 2]);
});

it.each([{ job_id: 'job-bb' }, { manifest_revision: 'new' }, { manifest_revision: undefined },
  { series_dir: oldDir }, { materialized: undefined }])('rejects mismatched rebuild receipt %j', async changes => {
  await writeSeries(oldDir, null);
  mocks.execFile.mockImplementationOnce(async (_, _args, _options, done) => {
    await writeSeries();
    done(null, JSON.stringify({ ...receipt, ...changes }));
  });
  expect(await readSeries('rev2')).toBeNull();
  expect(mocks.execFile).toHaveBeenCalledOnce();
});

it('refreshes unpinned results and never falls back to a stale index on host failure', async () => {
  await writeSeries(oldDir, null);
  mocks.execFile.mockImplementationOnce((_, _args, _options, done) => done(new Error('offline'), ''));
  expect(await readSeries()).toBeNull();
  const current = await writeSeries();
  mocks.execFile.mockImplementationOnce((_, _args, _options, done) => done(null, JSON.stringify(receipt)));
  expect(await readSeries()).toEqual(current);
  expect(mocks.execFile).toHaveBeenCalledTimes(2);
});

it('repairs a corrupt descriptor even when the host accepts the index header', async () => {
  const current = await writeSeries();
  await writeFile(path.join(directory, current.frames[1].path), '{');
  mocks.execFile.mockImplementationOnce((_, _args, _options, done) =>
    done(null, JSON.stringify({ ...receipt, materialized: false })));
  mocks.execFile.mockImplementationOnce(async (_, _args, _options, done) => {
    await writeSeries();
    done(null, JSON.stringify(receipt));
  });
  expect(await readSeries('rev2')).toEqual(current);
  const args = mocks.execFile.mock.calls[1][1];
  expect(args.slice(-3)).toEqual([directory, 'job-aa', 'rev2']);
  expect(args.join(' ')).toContain('client.results(job, revision=revision)');
});

it.each([[null, 'rev2'], ['job-aa', ''], ['job-aa', null], [' ', undefined], [5, undefined]])(
  'never broadens a malformed selection %j / %j', async (job, revision) => {
    await writeSeries();
    expect(await readSeries(revision, job)).toBeNull();
    expect(mocks.execFile).not.toHaveBeenCalled();
  }
);

it('rejects malformed refresh receipts but retains a valid cache offline', async () => {
  const expected = await writeSeries();
  mocks.execFile.mockImplementationOnce((_, _args, _options, done) => done(null, '{'));
  expect(await readSeries()).toBeNull();
  mocks.execFile.mockImplementationOnce((_, _args, _options, done) => done(new Error('offline'), ''));
  expect(await readSeries()).toEqual(expected);
});

it('does not accept an older completion after the same viewer starts a new read', async () => {
  const first = readSeries('rev2');
  await vi.waitFor(() => expect(mocks.execFile).toHaveBeenCalledOnce());
  const [, , options, done] = mocks.execFile.mock.calls[0];
  const expected = await writeSeries();
  expect(await readSeries('rev2')).toEqual(expected);
  expect(options.signal.aborted).toBe(true);
  done(null, JSON.stringify(receipt));
  await expect(first).resolves.toBeNull();
});

it.each(['vtu', 'unified-dual-phase'])('restores standalone %s without a host or snapshot version', async kind => {
  const file = kind === 'vtu' ? '000000.vtu' : 'frames/000000.json';
  const series = { kind, frames: [{ name: 'local', path: oldDir + '/' + file }] };
  await mkdir(path.join(directory, oldDir, 'frames'), { recursive: true });
  await writeFile(path.join(directory, oldDir, file), '{}');
  await writeFile(path.join(directory, oldDir, 'series.json'), JSON.stringify(series));
  expect(await readSeries(undefined, null)).toEqual(series);
  expect(mocks.execFile).not.toHaveBeenCalled();
});

function packet(overrides: Record<string, unknown> = {}) {
  const meta = Buffer.from(
    JSON.stringify({
      ok: true,
      result: {
        result_frame: {
          source_path: framePath,
          job_id: 'job-aa',
          manifest_revision: 'rev2',
          ...overrides,
          phases: {
            solid: {
              fields: Array.from({ length: 33 }, (_, i) => ({ key: 's' + i })),
              binary_views: { positions: [0, 3], particle_ids: [12, 1], scalars: { s32: [16, 1] } },
            },
          },
          computational_domain: { grid: { edges_binary_view: [20, 6] } },
        },
      },
    })
  );
  const buf = Buffer.alloc(12 + meta.length + 44);
  buf.write('MPB1');
  buf.writeUInt32LE(meta.length, 4);
  buf.writeUInt32LE(44, 8);
  meta.copy(buf, 12);
  buf.writeUInt32LE(4000000000, 12 + meta.length + 12);
  buf.writeFloatLE(-3.5, 12 + meta.length + 16);
  buf.writeFloatLE(1.25, 12 + meta.length + 20);
  return buf;
}

it.each([
  { job_id: 'wrong' }, { manifest_revision: 'old' }, { source_path: 'other' },
  { job_id: undefined }, { job_id: undefined, manifest_revision: undefined },
])('rejects a cached packet with mismatched identity %o without fetch or fallback', async bad => {
  const response = request();
  const proc = mocks.spawn.mock.results[0].value;
  proc.stdout.emit('data', packet(bad));
  await expect(response).rejects.toThrow();
  expect(mocks.execFile).not.toHaveBeenCalled();
  expect(proc.stdin.write).toHaveBeenCalledOnce();
});

it.each([{ job_id: 'job-aa' }, { manifest_revision: 'rev2' },
  { job_id: '', manifest_revision: 'rev2' }, { job_id: null, manifest_revision: null }])(
  'rejects malformed request identity %o before spawning a worker', bad => {
    const sender = Object.assign(new EventEmitter(), { id: 1 });
    expect(() => mocks.handlers.get('precision-cad:request')!({ sender }, directory, 's',
      { action: 'get_result_frame', source_path: framePath, ...bad })).toThrow();
    expect(mocks.spawn).not.toHaveBeenCalled();
  }
);

it('rejects an old successful packet when the index changes in transit', async () => {
  const response = request();
  const proc = mocks.spawn.mock.results[0].value;
  const bytes = packet();
  proc.stdout.emit('data', bytes.subarray(0, -1));
  await writeIndex('rev3');
  proc.stdout.emit('data', bytes.subarray(-1));
  expect(await response).toMatchObject({ ok: false, error: { code: 'frame_identity_mismatch' } });
  expect(mocks.execFile).not.toHaveBeenCalled();
});

it('streams a split header and projected packet, sharing particle fields while detaching grid edges', async () => {
  const response = request();
  const proc = mocks.spawn.mock.results[0].value;
  expect(JSON.parse(proc.stdin.write.mock.calls[0][0])).toMatchObject({
    binary: true,
    job_id: 'job-aa',
    manifest_revision: 'rev2',
    phase_fields: { solid: 's32' },
    rigid_only_field: 's32',
    max_packet_bytes: 4096,
  });
  expect(mocks.spawn.mock.calls[0][2].env.OPENBLAS_NUM_THREADS).toBe('1');
  const bytes = packet();
  for (let i = 0; i < bytes.length; i += 5) proc.stdout.emit('data', bytes.subarray(i, i + 5));
  const wire = Object.freeze(structuredClone(await response));
  const reply = hydrateBinaryViews(wire);
  if (!reply.ok || !('result_frame' in reply.result)) throw Error('no frame');
  const frame = reply.result.result_frame;
  const solid = frame.phases!.solid!;
  expect(solid.fields).toHaveLength(33);
  expect(solid.particle_ids[0]).toBe(4000000000);
  expect(solid.scalars.s32[0]).toBe(-3.5);
  const grid = frame.computational_domain!.grid as { edges_m: Float32Array };
  const particles = (solid.positions as Float32Array).buffer;
  expect((solid.scalars.s32 as Float32Array).buffer).toBe(particles);
  expect((solid.particle_ids as Uint32Array).buffer).toBe(particles);
  expect(grid.edges_m.buffer).not.toBe(particles);
  expect(grid.edges_m[0]).toBe(1.25);
  expect(() => new FramePacket(bytes.length - 1).push(bytes.subarray(0, 12))).toThrow();
});

it.each(['oversize', 'magic', 'truncated', 'timeout', 'crash'])(
  'rejects %s without spawning a JSON reader',
  async (kind) => {
    vi.useFakeTimers();
    const sender = Object.assign(new EventEmitter(), { id: 1 });
    const result = request('v', sender);
    const proc = mocks.spawn.mock.results[0].value;
    const bytes = packet();
    if (kind === 'oversize') bytes.writeUInt32LE(315945664, 8);
    if (kind === 'magic') bytes[0] = 0;
    proc.stdout.emit('data', bytes.subarray(0, 12));
    if (kind === 'truncated') proc.emit('exit', 1);
    if (kind === 'timeout') vi.advanceTimersByTime(30001);
    if (kind === 'crash') sender.emit('render-process-gone');
    await expect(result).rejects.toThrow();
    expect(proc.kill).toHaveBeenCalledOnce();
    expect(mocks.spawn).toHaveBeenCalledOnce();
    expect(mocks.execFile).not.toHaveBeenCalled();
  }
);

it('drops queued work and ignores late data from a disposed reader and other senders', async () => {
  const first = request();
  const queued = request('stale');
  const current = request('next');
  const old = mocks.spawn.mock.results[0].value;
  release(1, 'stale');
  release(2);
  expect(old.kill).not.toHaveBeenCalled();
  release(1);
  await Promise.all([expect(first).resolves.toMatchObject(cancelled), expect(queued).resolves.toMatchObject(cancelled)]);
  old.emit('exit', 0);
  old.stdout.emit('data', packet());
  expect(mocks.spawn).toHaveBeenCalledTimes(2);
  mocks.spawn.mock.results[1].value.stdout.emit('data', packet());
  expect((await current).ok).toBe(true);
});

it.each(['success', 'wrong revision', 'index only', 'cancel', 'wrong packet'])(
  'fetches only an explicit miss, %s',
  async (mode) => {
    const result = request();
    const proc = mocks.spawn.mock.results[0].value;
    const meta = Buffer.from(
      JSON.stringify({ ok: false, error: { code: 'frame_not_materialized', message: 'missing' } })
    );
    const header = Buffer.alloc(12);
    header.write('MPB1');
    header.writeUInt32LE(meta.length, 4);
    proc.stdout.emit('data', Buffer.concat([header, meta]));
    await vi.waitFor(() => expect(mocks.spawn).toHaveBeenCalledTimes(2));
    const [, args, options] = mocks.spawn.mock.calls[1];
    expect(options.env.OPENBLAS_NUM_THREADS).toBe('1');
    const fetcher = mocks.spawn.mock.results[1].value;
    expect(args.slice(-3)).toEqual([directory, 'job-aa', 'rev2']);
    expect(JSON.parse(fetcher.stdin.write.mock.calls[0][0])).toBe(framePath);
    if (mode === 'cancel') {
      release(1);
      expect(fetcher.kill).toHaveBeenCalledOnce();
    }
    fetcher.stdout.emit(
      'data',
      JSON.stringify({
        job_id: 'job-aa',
        frame_path: framePath,
        materialized: mode !== 'index only',
        manifest_revision: mode === 'wrong revision' ? 'rev3' : 'rev2',
      }) + '\n'
    );
    if (mode === 'success' || mode === 'wrong packet') {
      await vi.waitFor(() => expect(proc.stdin.write).toHaveBeenCalledTimes(2));
      expect(JSON.parse(proc.stdin.write.mock.calls[1][0])).toMatchObject({
        job_id: 'job-aa', manifest_revision: 'rev2', source_path: framePath,
      });
      proc.stdout.emit('data', packet(mode === 'wrong packet' ? { job_id: 'other' } : {}));
      if (mode === 'wrong packet') await expect(result).rejects.toThrow();
      else expect((await result).ok).toBe(true);
      expect(mocks.execFile).not.toHaveBeenCalled();
    } else {
      if (mode === 'cancel') await expect(result).resolves.toMatchObject(cancelled);
      else await expect(result).rejects.toThrow();
      expect(proc.stdin.write).toHaveBeenCalledOnce();
    }
  }
);

it.each(['release', 'idle'])('reuses imports only for adjacent explicit misses and handles %s', async mode => {
  if (mode === 'idle') vi.useFakeTimers();
  const meta = Buffer.from(JSON.stringify({ ok: false, error: { code: 'frame_not_materialized' } }));
  const header = Buffer.alloc(12);
  header.write('MPB1');
  header.writeUInt32LE(meta.length, 4);
  for (let i = 0; i < 2; i++) {
    const result = request();
    const cad = mocks.spawn.mock.results[0].value;
    cad.stdout.emit('data', Buffer.concat([header, meta]));
    await vi.waitFor(() => expect(mocks.spawn.mock.results[1]?.value.stdin.write).toHaveBeenCalledTimes(i + 1));
    const helper = mocks.spawn.mock.results[1].value;
    helper.stdout.emit('data', Buffer.from(JSON.stringify({ ...identity, materialized: true, frame_path: framePath })));
    helper.stdout.emit('data', Buffer.from('\n'));
    await vi.waitFor(() => expect(cad.stdin.write).toHaveBeenCalledTimes(2 * i + 2));
    cad.stdout.emit('data', packet());
    expect((await result).ok).toBe(true);
  }
  expect(mocks.spawn).toHaveBeenCalledTimes(2);
  if (mode === 'idle') {
    const fetcher = mocks.spawn.mock.results[1].value;
    vi.advanceTimersByTime(1500);
    expect(fetcher.stdin.end).toHaveBeenCalledOnce();
    expect(fetcher.kill).not.toHaveBeenCalled();
    vi.advanceTimersByTime(500);
    expect(fetcher.kill).toHaveBeenCalledOnce();
  } else {
    release(1);
    for (const { value } of mocks.spawn.mock.results) expect(value.kill).toHaveBeenCalledOnce();
  }
});

it.each(['cut', 'prune', 'close'])('overlaps bounded prefetch only after the first bytes and handles %s', async mode => {
  const sender = Object.assign(new EventEmitter(), { id: 1 });
  const prefetch = () => mocks.handlers.get('precision-cad:request')!({ sender }, directory, 's', {
    action: 'get_result_frame', source_path: framePath, viewer: 'v', ...identity,
    prefetch: true, max_packet_bytes: 4096,
  });
  const first = prefetch();
  const second = prefetch();
  const results = Promise.allSettled([first, second]);
  const packetBytes = packet();
  const cad = mocks.spawn.mock.results[0].value;
  expect(mocks.spawn).toHaveBeenCalledOnce();
  cad.stdout.emit('data', packetBytes.subarray(0, 12));
  expect(mocks.spawn).toHaveBeenCalledTimes(2);
  const helper = mocks.spawn.mock.results[1].value;
  expect(mocks.spawn.mock.calls[1][2].env).not.toHaveProperty('SOLVER_API_KEY');
  expect(mocks.spawn.mock.calls[1][2].env.OPENBLAS_NUM_THREADS).toBe('1');
  if (mode === 'cut') await writeIndex('changed');
  if (mode === 'prune') mocks.handlers.get('precision-cad:prune-prefetch')!({ sender }, 'v');
  if (mode === 'close') release(1);
  helper.stdout.emit('data', packetBytes);
  cad.stdout.emit('data', packetBytes.subarray(12));
  const [a, b] = await results;
  if (mode === 'cut') {
    for (const item of [a, b]) expect(item).toMatchObject({ status: 'fulfilled', value: { ok: false } });
  } else {
    expect(b).toMatchObject({ status: 'fulfilled', value: cancelled });
    expect(a).toMatchObject({ status: 'fulfilled', value: mode === 'close' ? cancelled : { ok: true } });
    expect(helper.kill).toHaveBeenCalledOnce();
  }
});

it.each(['ready', 'cut', 'prune', 'close', 'seek', 'corrupt', 'distant'])(
  'overlaps only a confirmed adjacent miss with a bounded retry (%s)', async mode => {
    const next = framePath.replace('0.json', '1.json');
    await writeFile(path.join(directory, next), JSON.stringify({ ...identity, snapshot_index_version: 2 }));
    const frames = [{ path: framePath }, ...(mode === 'distant' ? [{ path: 'gap' }] : []), { path: next }];
    await writeFile(path.join(directory, managedDir, 'series.json'), JSON.stringify({ ...identity, snapshot_index_version: 2, frames }));
    const sender = Object.assign(new EventEmitter(), { id: 1 });
    const prefetch = (source_path: string) => mocks.handlers.get('precision-cad:request')!({ sender }, directory, 's', {
      action: 'get_result_frame', source_path, viewer: 'v', ...identity, prefetch: true, max_packet_bytes: 4096,
    });
    const error = (code: string) => {
      const meta = Buffer.from(JSON.stringify({ ok: false, error: { code } }));
      const header = Buffer.alloc(12);
      header.write('MPB1');
      header.writeUInt32LE(meta.length, 4);
      return Buffer.concat([header, meta]);
    };
    const miss = error('frame_not_materialized');
    const [a, b] = [prefetch(framePath), prefetch(next)];
    const results = Promise.allSettled([a, b]);
    const cad = mocks.spawn.mock.results[0].value;
    cad.stdout.emit('data', miss);
    await vi.waitFor(() => expect(mocks.spawn).toHaveBeenCalledTimes(2));
    const fetcher = mocks.spawn.mock.results[1].value;
    const confirm = (frame_path: string) => fetcher.stdout.emit('data',
      JSON.stringify({ ...identity, materialized: true, frame_path }) + '\n');
    confirm(framePath);
    await vi.waitFor(() => expect(cad.stdin.write).toHaveBeenCalledTimes(2));
    if (mode === 'distant') {
      expect(mocks.spawn).toHaveBeenCalledTimes(2);
      release(1);
      await results;
      return;
    }
    await vi.waitFor(() => expect(mocks.spawn).toHaveBeenCalledTimes(3));
    expect(fetcher.stdin.write).toHaveBeenCalledOnce();
    const helper = mocks.spawn.mock.results[2].value;
    helper.stdout.emit('data', mode === 'corrupt' ? error('invalid_result') : miss);
    if (mode === 'corrupt') {
      cad.stdout.emit('data', packet());
      expect((await results)[1]).toMatchObject({ status: 'fulfilled', value: { ok: false } });
      expect(fetcher.stdin.write).toHaveBeenCalledOnce();
      return;
    }
    // First reread has not completed yet. No second downloader was started.
    await vi.waitFor(() => expect(fetcher.stdin.write).toHaveBeenCalledTimes(2));
    expect(JSON.parse(fetcher.stdin.write.mock.calls[1][0])).toBe(next);
    if (mode === 'cut') await writeIndex('changed');
    if (mode === 'prune') mocks.handlers.get('precision-cad:prune-prefetch')!({ sender }, 'v');
    if (mode === 'close') release(1);
    const interactive = mode === 'seek' ? request('v', sender) : undefined;
    confirm(next);
    cad.stdout.emit('data', packet());
    if (mode === 'ready' || interactive) {
      await vi.waitFor(() => expect(cad.stdin.write).toHaveBeenCalledTimes(3));
      const source_path = interactive ? framePath : next;
      expect(JSON.parse(cad.stdin.write.mock.calls[2][0]).source_path).toBe(source_path);
      cad.stdout.emit('data', packet({ source_path }));
      if (interactive) expect((await interactive).ok).toBe(true);
    }
    const [, second] = await results;
    if (mode === 'ready' || mode === 'cut')
      expect(second).toMatchObject({ status: 'fulfilled', value: { ok: mode === 'ready' } });
    else {
      expect(second).toMatchObject({ status: 'fulfilled', value: cancelled });
      expect(fetcher.kill).toHaveBeenCalledOnce();
    }
    expect(mocks.spawn).toHaveBeenCalledTimes(3);
  }
);

it('cancels active and queued layers without affecting a reopened viewer', async () => {
  const sender = Object.assign(new EventEmitter(), { id: 1 });
  const layer = () => mocks.handlers.get('precision-cad:request')!({ sender }, directory, 's', {
    action: 'get_discretization_layer', viewer: 'v', document_id: 'doc', layer: 'grid',
  });
  const results = Promise.all([layer(), layer()]);
  const old = mocks.spawn.mock.results[0].value;
  release(1);
  const reopened = request();
  old.stdout.emit('data', packet());
  expect(await results).toMatchObject([cancelled, cancelled]);
  expect(old.kill).toHaveBeenCalledOnce();
  mocks.spawn.mock.results[1].value.stdout.emit('data', packet());
  expect((await reopened).ok).toBe(true);
});

it('preserves a pipe failure even when followed immediately by viewer release', async () => {
  const result = request();
  const error = new Error('结果读取器已关闭。');
  mocks.spawn.mock.results[0].value.stdin.emit('error', error);
  release(1);
  await expect(result).rejects.toBe(error);
});

it('cancels during index verification before a miss can start a download', async () => {
  const result = request();
  const meta = Buffer.from(JSON.stringify({ ok: false, error: { code: 'frame_not_materialized' } }));
  const header = Buffer.alloc(12);
  header.write('MPB1');
  header.writeUInt32LE(meta.length, 4);
  mocks.spawn.mock.results[0].value.stdout.emit('data', Buffer.concat([header, meta]));
  await Promise.resolve();
  release(1);
  await expect(result).resolves.toMatchObject(cancelled);
  expect(mocks.spawn).toHaveBeenCalledOnce();
});

it.each(['index', 'materialize', 'pinned'])('returns null for an explicitly released series read during %s', async stage => {
  const sender = Object.assign(new EventEmitter(), { id: 1 });
  const result = mocks.handlers.get('precision-cad:read-results')!(
    { sender }, directory, 's', 'job-aa', 'v', stage === 'pinned' ? 'rev2' : undefined
  );
  if (stage !== 'index') await vi.waitFor(() => expect(mocks.execFile).toHaveBeenCalledOnce());
  release(1);
  if (stage !== 'index') {
    const [, , options, done] = mocks.execFile.mock.calls[0];
    expect(options.signal.aborted).toBe(true);
    done(options.signal.reason, '');
  } else {
    expect(mocks.execFile).not.toHaveBeenCalled();
  }
  await expect(result).resolves.toBeNull();
});

it('coalesces a revision, resolves viewer_cancelled on switch and falls back once to runCad on worker crash', async () => {
  const sender = Object.assign(new EventEmitter(), { id: 90 });
  const read = (revision: number) => mocks.handlers.get('precision-cad:request')!(
    { sender }, directory, 's', { action: 'get_document', document_id: 'd', revision }
  );
  const old = Promise.all([read(1), read(1)]);
  expect(mocks.spawn).toHaveBeenCalledTimes(1);
  const first = mocks.spawn.mock.results[0].value;
  expect(first.stdin.write).toHaveBeenCalledTimes(1);

  const switched = read(2);
  expect(await old).toMatchObject([
    { ...cancelled, cancelled: true },
    { ...cancelled, cancelled: true },
  ]);
  expect(first.kill).toHaveBeenCalled();

  // Simulate unexpected read-worker exit -> single automatic fallback to runCad succeeds.
  mocks.spawn.mock.results[1].value.emit('exit', 1);
  await vi.waitFor(() => expect(mocks.spawn).toHaveBeenCalledTimes(3));
  const fallbackProc = mocks.spawn.mock.results[2].value;
  expect(mocks.spawn.mock.calls[2][1]).not.toContain('--read-worker');
  fallbackProc.stdout.emit(
    'data',
    Buffer.from(JSON.stringify({ ok: true, result: { document: { id: 'd', revision: 2 } } }))
  );
  fallbackProc.emit('close', 0, null);
  await expect(switched).resolves.toMatchObject({ ok: true });

  // Next read respawns read-worker cleanly.
  const recovered = read(2);
  const meta = Buffer.from(JSON.stringify({ ok: true, result: { document: { id: 'd', revision: 2 } } }));
  const header = Buffer.alloc(12);
  header.write('MPB1');
  header.writeUInt32LE(meta.length, 4);
  const last = mocks.spawn.mock.results[3].value;
  last.stdout.emit('data', Buffer.concat([header, meta]));
  await expect(recovered).resolves.toMatchObject({ ok: true });
  sender.emit('did-start-loading');
  expect(last.kill).toHaveBeenCalled();
});

it('supports PARTICRAFT_CAD_READ_WORKER=0, PARTICRAFT_CAD_BINARY_DOC=0, and routes get_selection to readCad', async () => {
  const sender = Object.assign(new EventEmitter(), { id: 91 });
  try {
    // get_selection uses read-worker with StatePacket JSON reply.
    const selPromise = mocks.handlers.get('precision-cad:request')!(
      { sender }, directory, 's', { action: 'get_selection' }
    );
    expect(mocks.spawn.mock.calls[0][1]).toContain('--read-worker');
    const selProc = mocks.spawn.mock.results[0].value;
    selProc.stdout.emit('data', Buffer.from(JSON.stringify({ ok: true, result: { selection: null } }) + '\n'));
    await expect(selPromise).resolves.toEqual({ ok: true, result: { selection: null } });

    // PARTICRAFT_CAD_BINARY_DOC=0 omits binary_mesh and forwards env flag.
    vi.stubEnv('PARTICRAFT_CAD_BINARY_DOC', '0');
    const docPromise = mocks.handlers.get('precision-cad:request')!(
      { sender }, directory, 's', { action: 'get_document', document_id: 'd', revision: 1 }
    );
    const docProc = mocks.spawn.mock.results[1].value;
    expect(mocks.spawn.mock.calls[1][2].env.PARTICRAFT_CAD_BINARY_DOC).toBe('0');
    expect(JSON.parse(docProc.stdin.write.mock.calls[0][0])).not.toHaveProperty('binary_mesh');
    docProc.stdout.emit(
      'data',
      Buffer.from(JSON.stringify({ ok: true, result: { document: { id: 'd', revision: 1 } } }) + '\n')
    );
    await expect(docPromise).resolves.toMatchObject({ ok: true });

    // PARTICRAFT_CAD_READ_WORKER=0 bypasses --read-worker and routes directly to runCad.
    vi.stubEnv('PARTICRAFT_CAD_READ_WORKER', '0');
    const statePromise = mocks.handlers.get('precision-cad:request')!(
      { sender }, directory, 's', { action: 'workspace_state' }
    );
    const runProc = mocks.spawn.mock.results[2].value;
    expect(mocks.spawn.mock.calls[2][1]).not.toContain('--read-worker');
    runProc.stdout.emit(
      'data',
      Buffer.from(JSON.stringify({ ok: true, result: { documents: [], selection: null } }))
    );
    runProc.emit('close', 0, null);
    await expect(statePromise).resolves.toMatchObject({ ok: true });
  } finally {
    vi.unstubAllEnvs();
  }
});

it('bounds the read-worker JSON path without retrying the same oversized document', async () => {
  vi.stubEnv('PARTICRAFT_CAD_BINARY_DOC', '0');
  const sender = Object.assign(new EventEmitter(), { id: 92 });
  try {
    const result = mocks.handlers.get('precision-cad:request')!(
      { sender }, directory, 's', { action: 'get_document', document_id: 'd', revision: 3 }
    );
    const proc = mocks.spawn.mock.results[0].value;
    const block = Buffer.alloc(1024 * 1024, 32);
    for (let i = 0; i < 17; i++) proc.stdout.emit('data', block);
    await expect(result).rejects.toThrow('文档过大');
    expect(mocks.spawn).toHaveBeenCalledOnce();
    expect(proc.kill).toHaveBeenCalled();
  } finally {
    vi.unstubAllEnvs();
  }
});
