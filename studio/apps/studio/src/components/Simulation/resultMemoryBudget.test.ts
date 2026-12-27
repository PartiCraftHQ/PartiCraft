import { afterEach, expect, it, vi } from 'vitest';
import { ParticleCloudLayer } from './ParticleCloudLayer';
import { precomputePointCloudFieldValidity, scheduleFrameFieldValidityPrecompute } from './particleMaskWorker';
import type { PointCloud } from './pointCloud';
import {
  measurePointCloudBytes,
  RESULT_CACHE_PRIORITY as priority,
  sharedResultMemoryBudget as budget,
} from './resultMemoryBudget';
import type { ParticleFrame } from './simulationClient';

function cloud(): PointCloud {
  const buffer = new ArrayBuffer(32 * 4);
  return {
    positions: new Float32Array(buffer, 0, 12), ids: new Uint32Array(buffer, 48, 4),
    count: 4, totalCount: 4, ranges: {}, bounds: [[0, 0, 0], [1, 1, 1]],
    fields: {
      mixed: new Float32Array([2, NaN, 0, Infinity]),
      mixed2: new Float32Array([-1, 3, NaN, -Infinity]),
      full: new Float32Array([0, 1, 2, 3]),
      empty: new Float32Array(4).fill(NaN),
    },
  };
}

afterEach(() => budget.clearAll());

it('charges each mixed mask immediately across frame and cloud aliases without duplicating buffers', async () => {
  const value = cloud();
  const bytes = measurePointCloudBytes(value);
  const frame = { points: [], phases: { solid: { cloud: value } } } as unknown as ParticleFrame;
  budget.put('cloud', value, { kind: 'point-cloud', bytes, priority: priority.PREFETCH, scope: 'client' });
  budget.put('frame', frame, { kind: 'frame', bytes: bytes + 128, priority: priority.CURRENT_FRAME, scope: 'view' });
  const job = scheduleFrameFieldValidityPrecompute(frame);
  await Promise.resolve();
  expect(budget.totalBytes).toBe(bytes + 128 + 4 * 5);
  await job;
  expect(budget.totalBytes).toBe(bytes + 128 + 4 * 5 * 2);
  expect(budget.scopeBytes('client')).toBe(bytes + 40);
  expect(budget.scopeBytes('view')).toBe(bytes + 128 + 40);
  expect(value.fieldValidity!.full.mask).toBe('full');
  expect(value.fieldValidity!.empty.mask).toBe('empty');
  expect(value.fields.mixed[1]).toBeNaN();
  expect(value.fields.mixed[3]).toBe(Infinity);
  expect(Array.from(value.fieldValidity!.mixed.present!)).toEqual([1, 0, 1, 0]);
  budget.delete('cloud');
  expect(budget.totalBytes).toBe(bytes + 168);
  budget.delete('frame');
  expect(budget.totalBytes).toBe(0);
});

it.each([true, false])('evicts the lower priority entry on mask growth (current=%s)', async (current) => {
  const value = cloud();
  const bytes = measurePointCloudBytes(value);
  const onEvict = vi.fn();
  budget.put('other', {}, {
    kind: 'frame', bytes: budget.maxBytes - bytes, scope: 'other',
    priority: current ? priority.HISTORY : priority.CURRENT_FRAME,
  });
  budget.put('cloud', value, {
    kind: 'point-cloud', scope: 'client', bytes, onEvict,
    priority: current ? priority.CURRENT_FRAME : priority.PREFETCH,
  });
  await precomputePointCloudFieldValidity(value);
  expect(budget.has('other')).toBe(!current);
  expect(budget.has('cloud')).toBe(current);
  expect(onEvict).toHaveBeenCalledTimes(current ? 0 : 1);
  expect(budget.totalBytes).toBe(current ? bytes + 40 : budget.maxBytes - bytes);
});

it('ignores aborted, replaced and late results and charges a synchronous foreground mask only once', async () => {
  const value = cloud();
  const bytes = measurePointCloudBytes(value);
  const options = { kind: 'point-cloud', scope: 'client', bytes, priority: priority.VISIBLE_PHASE } as const;
  budget.put('cloud', value, options);
  const controller = new AbortController();
  const cancelled = precomputePointCloudFieldValidity(value, controller.signal);
  controller.abort();
  await cancelled;
  expect(value.fieldValidity?.mixed).toBeUndefined();
  const job = precomputePointCloudFieldValidity(value);
  const layer = new ParticleCloudLayer(value, 0.02);
  layer.setField('mixed', null);
  const mask = value.fieldValidity!.mixed;
  expect(budget.totalBytes).toBe(bytes + 20);
  await job;
  expect(value.fieldValidity!.mixed).toBe(mask);
  expect(budget.totalBytes).toBe(bytes + 40);
  layer.mesh.geometry.dispose();
  const materials = layer.mesh.material;
  for (const material of Array.isArray(materials) ? materials : [materials]) material.dispose();
  const late = cloud();
  budget.put('cloud', late, options);
  const pending = precomputePointCloudFieldValidity(late);
  late.fields.mixed = new Float32Array(4);
  budget.clearAll();
  const replacement = cloud();
  budget.put('cloud', replacement, options);
  await pending;
  expect(late.fieldValidity!.mixed).toBeUndefined();
  expect(budget.get('cloud')).toBe(replacement);
  expect(budget.totalBytes).toBe(bytes);
});
