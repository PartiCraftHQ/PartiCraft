import { expect, it, vi } from 'vitest';
import { FrameReader, frameBytes } from './frameReader';
import type { CadReply, PrecisionCadApi } from '../../geometry/precisionCad';
import type { ParticleFrame } from './simulationClient';

const fields = { solid: 'stress', water: 'velocity', rigid: 'position' };
const reply = (path: string, identity = {}) =>
  ({ ok: true, result: { result_frame: { source_path: path, ...identity } } }) as CadReply;

it('charges backing buffers once, including grid edges and unused tails', () => {
  const storage = new ArrayBuffer(512);
  const frame = {
    points: [],
    cloud: { positions: new Float32Array(storage, 0, 3) },
    computational_domain: { grid: { edges_m: new Float32Array(storage, 12, 6) } },
  } as unknown as ParticleFrame;
  expect(frameBytes(frame)).toBe(4096 + 512);
  expect(frameBytes(frame, 65536)).toBe(65536 + 512);
});

it('promotes a prefetch without a second transfer and never evicts the foreground for it', async () => {
  const request = vi.fn(async (_dir, _session, req) => reply(req.source_path));
  const reader = new FrameReader(
    { request } as unknown as PrecisionCadApi,
    '.',
    's',
    () => ({ points: [] }),
    8192
  );
  await reader.load('first', fields);
  await Promise.all([reader.load('next', fields, true), reader.load('next', fields)]);
  await reader.load('first', fields);
  expect(request).toHaveBeenCalledTimes(2);
  expect(reader.retainedBytes).toBe(8192);
  await reader.load('first', { ...fields, solid: 'strain' });
  expect(request).toHaveBeenCalledTimes(3);
  reader.clear();
  expect(reader.retainedBytes).toBe(0);
});

it('discards 100 stale responses before decoding even after the same path is reopened', async () => {
  const releaseFrames = vi.fn();
  const decode = vi.fn(() => ({ points: [] }));
  const api = { request: async (_dir: string, _session: string, req: { source_path: string }) => reply(req.source_path), releaseFrames } as unknown as PrecisionCadApi;
  const reader = new FrameReader(api, '.', 's', decode);
  const old = Array.from({ length: 100 }, (_, i) => reader.load(String(i), fields));
  reader.clear();
  const last = reader.load('0', fields);
  expect((await Promise.allSettled(old)).every((r) => r.status === 'rejected')).toBe(true);
  await last;
  expect(decode).toHaveBeenCalledOnce();
  expect(releaseFrames).toHaveBeenCalledOnce();
});

it('coalesces 100 seeks behind one transfer, decoding only the final target', async () => {
  let finish!: (result: CadReply) => void;
  const request = vi.fn().mockImplementationOnce(() => new Promise<CadReply>(resolve => { finish = resolve; }))
    .mockResolvedValueOnce(reply('99'));
  const releaseFrames = vi.fn();
  const decode = vi.fn(() => ({ points: [] }));
  const reader = new FrameReader({ request, releaseFrames } as unknown as PrecisionCadApi, '.', 's', decode);
  const results = Promise.allSettled(Array.from({ length: 100 }, (_, i) => reader.load(String(i), fields)));
  expect(request).toHaveBeenCalledOnce();
  finish(reply('0'));
  const settled = await results;
  expect(settled.slice(0, 99).every(r => r.status === 'rejected')).toBe(true);
  expect(settled[99].status).toBe('fulfilled');
  expect(request).toHaveBeenCalledTimes(2);
  expect(request.mock.calls[1][2].source_path).toBe('99');
  expect(decode).toHaveBeenCalledOnce();
  expect(releaseFrames).not.toHaveBeenCalled();
});

it.each([{}, { job_id: 'j' }, { job_id: 'j', manifest_revision: 'old' },
  { job_id: 'other', manifest_revision: 'rev' }])('rejects stale renderer replies %o before decode', async identity => {
  const request = vi.fn().mockResolvedValue(reply('f', identity));
  const decode = vi.fn(() => ({ points: [] }));
  const reader = new FrameReader({ request } as unknown as PrecisionCadApi, '.', 's', decode, 8192, 'j', 'rev');
  await expect(reader.load('f', fields)).rejects.toThrow();
  expect(decode).not.toHaveBeenCalled();
  expect(reader.retainedBytes).toBe(0);
  expect(request).toHaveBeenCalledOnce();
});

it('rechecks the live index after IPC and on cache hits before returning anything', async () => {
  const identity = { job_id: 'job', manifest_revision: 'rev' };
  const request = vi.fn().mockResolvedValue(reply('f', identity));
  const verifyFrame = vi.fn().mockResolvedValueOnce(false).mockResolvedValueOnce(true)
    .mockResolvedValueOnce(false);
  const decode = vi.fn(() => ({ points: [] }));
  const reader = new FrameReader({ request, verifyFrame } as unknown as PrecisionCadApi,
    '.', 's', decode, 8192, 'job', 'rev');
  await expect(reader.load('f', fields)).rejects.toThrow();
  expect(decode).not.toHaveBeenCalled();
  expect(reader.retainedBytes).toBe(0);
  await reader.load('f', fields);
  expect(reader.retainedBytes).toBe(4096);
  await expect(reader.load('f', fields)).rejects.toThrow();
  expect(reader.retainedBytes).toBe(0);
  expect(request).toHaveBeenCalledTimes(2);
});

it('discards a packet if the view closes during the final index check', async () => {
  let finish!: (valid: boolean) => void;
  const verifyFrame = vi.fn(() => new Promise<boolean>(resolve => { finish = resolve; }));
  const request = vi.fn().mockResolvedValue(reply('f', { job_id: 'job', manifest_revision: 'rev' }));
  const decode = vi.fn(() => ({ points: [] }));
  const reader = new FrameReader({ request, verifyFrame } as unknown as PrecisionCadApi,
    '.', 's', decode, 8192, 'job', 'rev');
  const inFlight = reader.load('f', fields);
  await Promise.resolve();
  reader.clear();
  finish(true);
  await expect(inFlight).rejects.toThrow();
  expect(decode).not.toHaveBeenCalled();
  expect(reader.retainedBytes).toBe(0);
});

it('allows a single uncached oversized frame and suppresses speculative reads', async () => {
  const request = vi.fn(async (_dir, _session, req) => reply(req.source_path));
  const reader = new FrameReader(
    { request } as unknown as PrecisionCadApi,
    '.',
    's',
    () => ({ points: [] }),
    4095
  );
  await reader.load('first', fields);
  await expect(reader.load('next', fields, true)).rejects.toThrow();
  expect(reader.retainedBytes).toBe(0);
  expect(request).toHaveBeenCalledOnce();
});

it('retries a promoted prefetch only for an explicit smaller-budget refusal', async () => {
  const request = vi
    .fn()
    .mockResolvedValueOnce(reply('a', { job_id: 'job-aa', manifest_revision: 'rev2' }))
    .mockResolvedValueOnce({
      ok: false,
      error: { code: 'result_too_large', message: 'budget' },
    })
    .mockResolvedValueOnce(reply('b', { job_id: 'job-aa', manifest_revision: 'rev2' }));
  const reader = new FrameReader(
    { request } as unknown as PrecisionCadApi,
    '.',
    's',
    () => ({ points: [] }),
    8192,
    'job-aa',
    'rev2'
  );
  await reader.load('a', fields);
  const speculative = reader.load('b', fields, true);
  const foreground = reader.load('b', fields);
  await expect(speculative).rejects.toThrow('budget');
  await foreground;
  expect(request.mock.calls[1][2]).toMatchObject({ max_packet_bytes: 4096, prefetch: true });
  expect(request.mock.calls[2][2]).toMatchObject({
    prefetch: false,
    job_id: 'job-aa',
    manifest_revision: 'rev2',
    source_path: 'b',
  });
});

it('overlaps two bounded playback packets, promotes in order and prunes on a seek', async () => {
  const prunePrefetch = vi.fn();
  const waiters = new Map<string, () => void>();
  const request = vi.fn((_dir, _session, req) => new Promise<CadReply>(resolve => {
    waiters.set(req.source_path, () => resolve(reply(req.source_path)));
  }));
  const decode = vi.fn(() => ({ points: [] }));
  const reader = new FrameReader({ request, prunePrefetch } as unknown as PrecisionCadApi,
    '.', 's', decode, 3 * 4096);
  const first = reader.load('0', fields);
  waiters.get('0')!();
  await first;
  const a = reader.load('1', fields, true, true);
  const b = reader.load('2', fields, true, true);
  const both = Promise.allSettled([a, b]);
  expect(request.mock.calls.slice(1).map(call => call[2].max_packet_bytes)).toEqual([4096, 4096]);
  await expect(reader.load('3', fields, true, true)).rejects.toThrow();
  const promoted = reader.load('1', fields);
  waiters.get('1')!();
  await promoted;
  waiters.get('2')!();
  await both;
  expect(request).toHaveBeenCalledTimes(3);
  expect(reader.retainedBytes).toBe(3 * 4096);
  await reader.load('2', fields);
  const stale = Promise.allSettled(['3', '4'].map(path => reader.load(path, fields, true, true)));
  const seek = reader.load('99', fields);
  expect(prunePrefetch).toHaveBeenCalledOnce();
  waiters.get('3')!();
  waiters.get('4')!();
  expect((await stale).every(r => r.status === 'rejected')).toBe(true);
  expect(decode).toHaveBeenCalledTimes(3);
  waiters.get('99')!();
  await seek;
  expect(decode).toHaveBeenCalledTimes(4);
  reader.clear();
  expect(reader.retainedBytes).toBe(0);
});

it('advances a bounded window without reloading a cached neighbor and rejects both replies after close', async () => {
  const verifyFrame = vi.fn(async () => true);
  const identity = { job_id: 'job', manifest_revision: 'A' };
  const request = vi.fn(async (_dir, _session, req) => reply(req.source_path, identity));
  const decode = vi.fn(() => ({ points: [] }));
  const api = { verifyFrame, request } as unknown as PrecisionCadApi;
  const reader = new FrameReader(api, '.', 's', decode, 3 * 4096, 'job', 'A');
  await reader.load('0', fields);
  reader.prefetch('1', fields, '2');
  await reader.load('1', fields);
  reader.prefetch('2', fields, '3');
  await reader.load('2', fields);
  await reader.load('3', fields);
  expect(request.mock.calls.map(call => call[2].source_path)).toEqual(['0', '1', '2', '3']);
  expect(reader.retainedBytes).toBe(3 * 4096);
  reader.prefetch('4', fields, '5');
  expect(request).toHaveBeenCalledTimes(6);
  reader.clear();
  await Promise.resolve();
  expect(decode).toHaveBeenCalledTimes(4);
  expect(reader.retainedBytes).toBe(0);
});

it('charges a promoted in-flight packet while preparing the next two within the same byte cap', async () => {
  const waiters = new Map<string, () => void>();
  const request = vi.fn((_dir, _session, req) => new Promise<CadReply>(resolve => {
    waiters.set(req.source_path, () => resolve(reply(req.source_path)));
  }));
  const reader = new FrameReader({ request } as unknown as PrecisionCadApi, '.', 's',
    () => ({ points: [] }), 4 * 4096);
  const first = reader.load('0', fields);
  waiters.get('0')!();
  await first;
  reader.prefetch('1', fields, '2');
  const next = reader.load('1', fields);
  reader.prefetch('2', fields, '3');
  expect(request.mock.calls.map(c => c[2].source_path)).toEqual(['0', '1', '2', '3']);
  const reservations = request.mock.calls.slice(1).reduce((sum, c) => sum + c[2].max_packet_bytes, 0);
  expect(reader.retainedBytes + reservations).toBe(4 * 4096);
  await expect(reader.load('4', fields, true, true)).rejects.toThrow();
  for (const id of ['3', '2', '1']) waiters.get(id)!();
  await next;
  expect(reader.retainedBytes).toBe(4 * 4096);
});

it.each([0, 4096, 131072])('keeps a cached neighbor and admits variable MPB1 lengths (+%i)', async growth => {
  // Out-of-order completion from a real two-reader trace. Sizes exclude the wire header.
  const retained = [28517234, 28517224, 28517222, 28517228, 28517223 + growth, 28517235, 28517230];
  const cap = 128 * 1024 * 1024;
  const pending = new Map<number, { finish: () => void; reserved: number }>();
  const request = vi.fn((_d, _s, req) => new Promise<CadReply>(resolve => {
    const index = Number(req.source_path) - 20;
    const reserved = req.max_packet_bytes ?? 0;
    pending.set(index, { reserved, finish: () => {
      if (reserved && retained[index] + 12 > reserved) {
        resolve({ ok: false, error: { code: 'result_too_large', message: 'budget' } });
        return;
      }
      const binary = new ArrayBuffer(28506944);
      resolve({ ...reply(req.source_path, { phases: { water: { binary_views: {
        positions: [0, 3], particle_ids: [12, 1], scalars: {},
      } } } }), binary, binaryMetadataBytes: retained[index] - binary.byteLength } as CadReply);
    } });
  }));
  const reader = new FrameReader({ request } as unknown as PrecisionCadApi, '.', 's', frame =>
    ({ points: [], cloud: { positions: frame.phases!.water!.positions } }) as unknown as ParticleFrame, cap);
  async function finish(n: number) {
    expect(pending.size).toBeLessThanOrEqual(3);
    const sum = [...pending.values()].reduce((total, entry) => total + entry.reserved, reader.retainedBytes);
    expect(sum).toBeLessThanOrEqual(cap);
    const task = pending.get(n - 20)!;
    pending.delete(n - 20);
    task.finish();
    await new Promise(resolve => setTimeout(resolve, 0));
  }
  for (const n of [20, 21]) {
    const loaded = reader.load(String(n), undefined);
    await finish(n);
    await loaded;
  }
  reader.prefetch('22', undefined);
  await finish(22);
  reader.prefetch('22', undefined, '23');
  const a = reader.load('22', undefined);
  reader.prefetch('23', undefined, '24');
  await a;
  expect(pending.get(4)!.reserved).toBeGreaterThanOrEqual(retained[4] + 12);
  await finish(24);
  const b = reader.load('23', undefined);
  reader.prefetch('24', undefined, '25');
  await finish(23);
  await b;
  const c = reader.load('24', undefined);
  reader.prefetch('25', undefined, '26');
  await c;
  expect([...pending.keys()]).toEqual([5, 6]);
  await finish(25);
  await finish(26);
  expect(request.mock.calls.map(call => call[2].source_path)).toEqual(retained.map((_, i) => String(i + 20)));
  reader.clear();
  expect(reader.retainedBytes).toBe(0);
});

it('reduces the window if a full packet is larger than one quarter of the cap', async () => {
  const request = vi.fn(async (_d, _s, req) =>
    ({ ...reply(req.source_path), binary: new ArrayBuffer(0), binaryMetadataBytes: 4096 }) as CadReply);
  const reader = new FrameReader({ request } as unknown as PrecisionCadApi, '.', 's',
    () => ({ points: [] }), 4 * 4096);
  await reader.load('a', fields);
  reader.prefetch('b', fields, 'c');
  expect(request.mock.calls.slice(1).map(call => call[2].max_packet_bytes)).toEqual([6144, 6144]);
  await reader.load('b', fields);
  await reader.load('c', fields);
  reader.clear();
});

it('suppresses a refused neighbor until foreground promotion, without blocking a fresh session', async () => {
  const request = vi.fn().mockResolvedValueOnce(reply('a'))
    .mockResolvedValueOnce({ ok: false, error: { code: 'result_too_large', message: 'budget' } })
    .mockResolvedValueOnce(reply('b')).mockResolvedValueOnce(reply('a')).mockResolvedValueOnce(reply('b'));
  const reader = new FrameReader({ request } as unknown as PrecisionCadApi, '.', 's', () => ({ points: [] }));
  await reader.load('a', fields);
  await expect(reader.load('b', fields, true)).rejects.toThrow('budget');
  reader.prefetch('b', fields, 'c');
  await reader.load('b', fields);
  expect(request.mock.calls[2][2]).toMatchObject({ source_path: 'b', prefetch: false });
  reader.clear();
  await reader.load('a', fields);
  await reader.load('b', fields, true);
  expect(request).toHaveBeenCalledTimes(5);
  reader.clear();
});

it.each(['retry', 'cancel', 'revision'])('prunes before a larger foreground read and waits for retirement (%s)', async mode => {
  const identity = { job_id: 'job', manifest_revision: 'A' };
  const prunePrefetch = vi.fn();
  const releaseFrames = vi.fn();
  const decode = vi.fn(() => ({ points: [] }));
  const waits = new Map<string, (value: CadReply) => void>();
  const request = vi.fn((_d, _s, req) => new Promise<CadReply>(resolve => waits.set(req.source_path, resolve)));
  const api = { request, prunePrefetch, releaseFrames } as unknown as PrecisionCadApi;
  const reader = new FrameReader(api, '.', 's', decode, 4 * 4096, 'job', 'A');
  const first = reader.load('a', fields);
  waits.get('a')!(reply('a', identity));
  await first;
  reader.prefetch('b', fields, 'c');
  const promoted = reader.load('b', fields);
  void promoted.catch(() => undefined);
  reader.prefetch('c', fields, 'd');
  waits.get('b')!({ ok: false, error: { code: 'result_too_large', message: 'budget' } });
  await new Promise(resolve => setTimeout(resolve, 0));
  expect(prunePrefetch).toHaveBeenCalledOnce();
  expect(request).toHaveBeenCalledTimes(4);
  if (mode !== 'retry') reader.clear();
  waits.get('c')!(reply('c', identity));
  await new Promise(resolve => setTimeout(resolve, 0));
  expect(request).toHaveBeenCalledTimes(4);
  waits.get('d')!(reply('d', identity));
  await new Promise(resolve => setTimeout(resolve, 0));
  if (mode === 'retry') {
    expect(request.mock.calls[4][2]).toMatchObject({ source_path: 'b', prefetch: false });
    waits.get('b')!(reply('b', identity));
    await promoted;
    expect(decode).toHaveBeenCalledTimes(2);
  } else {
    await expect(promoted).rejects.toThrow();
    expect(releaseFrames).toHaveBeenCalledOnce();
    expect(reader.retainedBytes).toBe(0);
    expect(request).toHaveBeenCalledTimes(4);
    if (mode === 'revision') {
      const next = new FrameReader(api, '.', 's', decode, 4 * 4096, 'job', 'B');
      const pending = next.load('b', fields);
      waits.get('b')!(reply('b', identity));
      await expect(pending).rejects.toThrow();
      next.clear();
    }
    expect(decode).toHaveBeenCalledOnce();
  }
});
