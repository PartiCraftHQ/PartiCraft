import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import * as THREE from 'three';
import {
  DEFAULT_RESULT_MEMORY_BUDGET_BYTES,
  RESULT_CACHE_PRIORITY,
  ResultMemoryBudget,
  buildResultFrameKey,
  measureOctreeGridBytes,
  measureParticleFrameBytes,
  measurePointCloudBytes,
  sharedResultMemoryBudget,
} from './resultMemoryBudget';
import { FrameReader } from './frameReader';
import { clearPointCloudCache, simulationRequest, type ParticleFrame } from './simulationClient';
import { IndependentResultPreview, buildPhaseFieldsRequest } from './IndependentResultPreview';
import { SimulationWorkspace } from './SimulationWorkspace';
import {
  ParticleCloudLayer,
  estimateParticleRadius,
  isVariableParticleBufferReuseEnabled,
} from './ParticleCloudLayer';
import { computeFieldValidity } from './particleMask';
import type { PointCloud } from './pointCloud';
import type { CadDisplay, CadReply, CadRequest, PrecisionCadApi } from '../../geometry/precisionCad';
import { CadDocumentStore } from '../Geometry/cadDocumentStore';
import { buildComputeRouteWithParams, isAllowedComputeResultRoute } from '../../compute/types';

vi.mock('../../i18n', () => ({
  defineMessages: (messages: unknown) => messages,
  useIntl: () => ({
    locale: 'zh-CN',
    formatMessage: (
      { defaultMessage }: { defaultMessage: string },
      values?: Record<string, unknown>
    ) => defaultMessage.replace(/\{(\w+)\}/g, (_m, k: string) => String(values?.[k] ?? '')),
    formatNumber: (value: number, opts?: Intl.NumberFormatOptions) =>
      new Intl.NumberFormat('en-US', opts).format(value),
  }),
}));

vi.mock('../../toasts', () => ({ toastError: vi.fn() }));
vi.mock('../../acp/sessions', () => ({
  acpGetSessionListItem: async (sessionId: string) => ({ workingDir: `/project/${sessionId}` }),
}));
vi.mock('../../projects/ProjectContext', () => ({
  useProject: () => ({ selectProject: vi.fn() }),
}));
vi.mock('../../workflow/useWorkflow', () => ({
  useWorkflow: () => ({ state: null }),
}));
vi.mock('../Layout/NavigationContext', () => ({
  useNavigationContext: () => ({ isNavExpanded: true, setIsNavExpanded: vi.fn() }),
}));
vi.mock('./SimulationScene', () => ({
  SimulationScene: class {
    selectionMode = 'surface';
    supportsWater = false;
    setPhaseOptions = vi.fn();
    update = vi.fn();
    updateComputationalGrid = vi.fn();
    getSectionBounds = vi.fn(() => null);
    setHighlightedFaces = vi.fn();
    setOrientationBottomOffset = vi.fn();
    setDisplaySettings = vi.fn();
    cameraState = vi.fn(() => null);
    restoreCamera = vi.fn();
    fitFrameIfOffscreen = vi.fn();
    resetView = vi.fn();
    setAxisView = vi.fn();
    focusSelection = vi.fn();
    clearSelection = vi.fn();
    dispose = vi.fn();
  },
}));

function makeCloud(
  count: number,
  options?: {
    xOffset?: number;
    span?: number;
    pressureFn?: (i: number) => number;
    velocityFn?: (i: number) => number;
  }
): PointCloud {
  const xOffset = options?.xOffset ?? 0;
  const span = options?.span ?? 1;
  const positions = new Float32Array(count * 3);
  const ids = new Uint32Array(count);
  const pressure = new Float32Array(count);
  const velocity = new Float32Array(count);
  let minX = Infinity,
    minY = Infinity,
    minZ = Infinity;
  let maxX = -Infinity,
    maxY = -Infinity,
    maxZ = -Infinity;
  for (let i = 0; i < count; i++) {
    const x = xOffset + (i / Math.max(1, count - 1)) * span;
    const y = (i % 5) * 0.1;
    const z = Math.floor(i / 5) * 0.05;
    positions[i * 3] = x;
    positions[i * 3 + 1] = y;
    positions[i * 3 + 2] = z;
    ids[i] = i + 1;
    pressure[i] = options?.pressureFn ? options.pressureFn(i) : i * 10;
    velocity[i] = options?.velocityFn ? options.velocityFn(i) : i * 0.5;
    if (x < minX) minX = x;
    if (y < minY) minY = y;
    if (z < minZ) minZ = z;
    if (x > maxX) maxX = x;
    if (y > maxY) maxY = y;
    if (z > maxZ) maxZ = z;
  }
  return {
    positions,
    ids,
    fields: { pressure, velocity_magnitude: velocity },
    ranges: {
      pressure: [0, Math.max(1, (count - 1) * 10)],
      velocity_magnitude: [0, Math.max(1, (count - 1) * 0.5)],
    },
    bounds:
      count > 0
        ? [
            [minX, minY, minZ],
            [maxX, maxY, maxZ],
          ]
        : [
            [0, 0, 0],
            [0, 0, 0],
          ],
    count,
    totalCount: count,
  };
}

function makeMpm1Buffer(cloud: PointCloud): ArrayBuffer {
  const fields = Object.keys(cloud.fields);
  const headerObj = {
    version: 1,
    count: cloud.count,
    total_points: cloud.count,
    fields,
    bounding_box: cloud.bounds,
    field_ranges: cloud.ranges,
    frame_index: 0,
  };
  let headerStr = JSON.stringify(headerObj);
  while (headerStr.length % 4 !== 0) headerStr += ' ';
  const headerBytes = new TextEncoder().encode(headerStr);
  const totalBytes = 8 + headerBytes.byteLength + cloud.count * (16 + 4 * fields.length);
  const buf = new ArrayBuffer(totalBytes);
  const dv = new DataView(buf);
  dv.setUint32(0, 0x314d504d, true);
  dv.setUint32(4, headerBytes.byteLength, true);
  new Uint8Array(buf, 8, headerBytes.byteLength).set(headerBytes);
  let off = 8 + headerBytes.byteLength;
  new Float32Array(buf, off, cloud.count * 3).set(cloud.positions);
  off += cloud.count * 12;
  new Uint32Array(buf, off, cloud.count).set(cloud.ids);
  off += cloud.count * 4;
  for (const key of fields) {
    new Float32Array(buf, off, cloud.count).set(cloud.fields[key]);
    off += cloud.count * 4;
  }
  return buf;
}

describe('HUB-087 J3-UI-1: ResultMemoryBudget unified cache, deduplication, priority eviction & abort', () => {
  afterEach(() => {
    sharedResultMemoryBudget.clearAll();
    clearPointCloudCache();
    vi.unstubAllGlobals();
  });

  it('deduplicates shared ArrayBuffer backing stores and accounts for octree leaf_boxes_m', () => {
    const sharedBuf = new ArrayBuffer(4096);
    const leafBuf = new Float32Array(60); // 10 octree leaves = 240 B
    const frame = {
      points: [],
      phases: {
        water: {
          phase: 'water',
          label: 'Water',
          totalCount: 10,
          fields: [],
          ranges: {},
          cloud: {
            positions: new Float32Array(sharedBuf, 0, 30),
            ids: new Uint32Array(sharedBuf, 120, 10),
            fields: { pressure: new Float32Array(sharedBuf, 160, 10) },
            ranges: {},
            bounds: [[0, 0, 0], [1, 1, 1]],
            count: 10,
            totalCount: 10,
          },
        },
        solid: {
          phase: 'solid',
          label: 'Solid',
          totalCount: 10,
          fields: [],
          ranges: {},
          cloud: {
            positions: new Float32Array(sharedBuf, 200, 30),
            ids: new Uint32Array(sharedBuf, 320, 10),
            fields: { stress_von_mises: new Float32Array(sharedBuf, 360, 10) },
            ranges: {},
            bounds: [[0, 0, 0], [1, 1, 1]],
            count: 10,
            totalCount: 10,
          },
        },
      },
      computational_domain: {
        solver: 'mpm',
        source: 'input',
        units: 'm',
        bounding_box: [[0, 0, 0], [1, 1, 1]],
        fixed_planes: [],
        outlet_planes: [],
        grid: { kind: 'octree', leaf_boxes_m: leafBuf },
      },
    } as unknown as ParticleFrame;

    // 4096 min meta + 4096 single backing ArrayBuffer (not 6x) + 240 leaf_boxes_m
    expect(measureParticleFrameBytes(frame)).toBe(4096 + 4096 + 240);
    expect(measureOctreeGridBytes({ kind: 'octree', leaf_boxes_m: leafBuf })).toBe(240);

    const cloud = {
      positions: new Float32Array(sharedBuf, 0, 30),
      ids: new Uint32Array(sharedBuf, 120, 10),
      fields: { pressure: new Float32Array(sharedBuf, 160, 10) },
      ranges: {},
      bounds: [[0, 0, 0], [1, 1, 1]],
      count: 10,
      totalCount: 10,
    } as PointCloud;
    expect(measurePointCloudBytes(cloud)).toBe(4096);
  });

  it('evicts strictly by priority (INACTIVE_CASE -> HISTORY -> PREFETCH -> VISIBLE_PHASE -> CURRENT_FRAME)', () => {
    const budget = new ResultMemoryBudget(1000, 16);
    const evicted: string[] = [];

    budget.put('inactive-case', { id: 0 }, {
      scope: 'old-case',
      kind: 'frame',
      bytes: 250,
      priority: RESULT_CACHE_PRIORITY.INACTIVE_CASE,
      onEvict: () => evicted.push('inactive-case'),
    });
    budget.put('history-frame', { id: 1 }, {
      scope: 'active-case',
      kind: 'frame',
      bytes: 250,
      priority: RESULT_CACHE_PRIORITY.HISTORY,
      onEvict: () => evicted.push('history-frame'),
    });
    budget.put('prefetch-frame', { id: 2 }, {
      scope: 'active-case',
      kind: 'frame',
      bytes: 250,
      priority: RESULT_CACHE_PRIORITY.PREFETCH,
      onEvict: () => evicted.push('prefetch-frame'),
    });
    budget.put('current-frame', { id: 3 }, {
      scope: 'active-case',
      kind: 'frame',
      bytes: 250,
      priority: RESULT_CACHE_PRIORITY.CURRENT_FRAME,
      onEvict: () => evicted.push('current-frame'),
    });

    expect(budget.totalBytes).toBe(1000);

    // Admitting an octree buffer of 500 bytes must evict INACTIVE_CASE then HISTORY, keeping PREFETCH and CURRENT_FRAME.
    budget.put('active-octree', { id: 4 }, {
      scope: 'active-case',
      kind: 'octree',
      bytes: 500,
      priority: RESULT_CACHE_PRIORITY.VISIBLE_PHASE,
    });
    expect(evicted).toEqual(['inactive-case', 'history-frame']);
    expect(budget.has('current-frame')).toBe(true);
    expect(budget.has('prefetch-frame')).toBe(true);
    expect(budget.has('active-octree')).toBe(true);
    expect(budget.totalBytes).toBe(1000);

    // Another 250-byte visible phase entry evicts PREFETCH while keeping CURRENT_FRAME.
    budget.put('visible-cloud', { id: 5 }, {
      scope: 'active-case',
      kind: 'point-cloud',
      bytes: 250,
      priority: RESULT_CACHE_PRIORITY.VISIBLE_PHASE,
    });
    expect(evicted).toEqual(['inactive-case', 'history-frame', 'prefetch-frame']);
    expect(budget.has('current-frame')).toBe(true);
    expect(budget.totalBytes).toBe(1000);
  });

  it('deduplicates single-flight requests and cancels prefetch/in-flight work via AbortSignal', async () => {
    const budget = new ResultMemoryBudget(1024 * 1024);
    const key = buildResultFrameKey({
      job_id: 'job-1',
      manifest_revision: 'rev-1',
      source_path: 'frames/0001.json',
      phase_fields: { water: 'pressure', solid: 'displacement_magnitude' },
    });
    const keyReordered = buildResultFrameKey({
      job_id: 'job-1',
      manifest_revision: 'rev-1',
      source_path: 'frames/0001.json',
      phase_fields: { solid: 'displacement_magnitude', water: 'pressure' },
    });
    expect(key).toBe(keyReordered);

    let resolveFetch!: (val: string) => void;
    let receivedSignal!: AbortSignal;
    const fetcher = vi.fn((signal: AbortSignal) => {
      receivedSignal = signal;
      return new Promise<string>((resolve, reject) => {
        resolveFetch = resolve;
        signal.addEventListener('abort', () => reject(new Error('aborted')));
      });
    });

    const p1 = budget.runSingleFlight(key, { scope: 's1', priority: RESULT_CACHE_PRIORITY.CURRENT_FRAME }, fetcher);
    const p2 = budget.runSingleFlight(key, { scope: 's1', priority: RESULT_CACHE_PRIORITY.CURRENT_FRAME }, fetcher);
    expect(fetcher).toHaveBeenCalledTimes(1);
    resolveFetch('ok-frame');
    expect(await Promise.all([p1, p2])).toEqual(['ok-frame', 'ok-frame']);

    // Prefetch cancellation via cancelPrefetch aborts underlying signal immediately
    let prefetchSignal!: AbortSignal;
    const prefetchPromise = budget.runSingleFlight(
      'prefetch-key',
      { scope: 's1', priority: RESULT_CACHE_PRIORITY.PREFETCH },
      (sig) => {
        prefetchSignal = sig;
        return new Promise((_res, rej) => sig.addEventListener('abort', () => rej(new Error('aborted'))));
      }
    );
    expect(budget.cancelPrefetch('s1')).toBe(1);
    expect(prefetchSignal.aborted).toBe(true);
    await expect(prefetchPromise).rejects.toThrow('aborted');

    // External AbortSignal cancellation aborts underlying flight when sole caller cancels
    const ext = new AbortController();
    let extFlightSignal!: AbortSignal;
    const extPromise = budget.runSingleFlight(
      'ext-key',
      { scope: 's1', priority: RESULT_CACHE_PRIORITY.CURRENT_FRAME, externalSignal: ext.signal },
      (sig) => {
        extFlightSignal = sig;
        return new Promise((_res, rej) => sig.addEventListener('abort', () => rej(new Error('aborted'))));
      }
    );
    ext.abort();
    expect(extFlightSignal.aborted).toBe(true);
    await expect(extPromise).rejects.toThrow();
    expect(receivedSignal.aborted).toBe(false);
  });

  it('bounds memory flat with zero monotonic growth across 20 consecutive step/field/case switches', async () => {
    const cap = 64 * 1024; // 64 KiB unified cap
    const budget = new ResultMemoryBudget(cap, 32);
    const historyBytes: number[] = [];

    for (let i = 0; i < 20; i++) {
      const caseIdx = Math.floor(i / 7);
      const scope = `case-${caseIdx}`;
      if (i > 0 && caseIdx !== Math.floor((i - 1) / 7)) {
        budget.setActiveScope(scope);
      }
      const key = buildResultFrameKey({
        scope,
        job_id: `job-${caseIdx}`,
        source_path: `step-${i}.json`,
        phase_fields: { water: i % 2 === 0 ? 'pressure' : 'velocity_magnitude' },
      });
      budget.demoteScope(scope, RESULT_CACHE_PRIORITY.HISTORY, key);
      budget.put(key, { step: i }, {
        scope,
        kind: 'frame',
        bytes: 16 * 1024,
        priority: RESULT_CACHE_PRIORITY.CURRENT_FRAME,
      });
      // Add octree grid on every even step
      budget.put(`octree:${scope}:${i}`, { leafCount: 100 }, {
        scope,
        kind: 'octree',
        bytes: 8 * 1024,
        priority: RESULT_CACHE_PRIORITY.VISIBLE_PHASE,
      });
      historyBytes.push(budget.totalBytes);
      expect(budget.totalBytes).toBeLessThanOrEqual(cap);
    }

    // Memory plateaus cleanly within cap and drops to 0 on clearAll
    expect(Math.max(...historyBytes)).toBeLessThanOrEqual(cap);
    budget.clearAll();
    expect(budget.totalBytes).toBe(0);
  });
});

describe('HUB-087 J3-UI-2: Full-path phase_fields (VTU + dual-phase + hidden + uniformColor) & zero AI calls', () => {
  afterEach(() => {
    sharedResultMemoryBudget.clearAll();
    clearPointCloudCache();
    vi.unstubAllGlobals();
  });

  it('builds on-demand phase_fields for dual-phase, standalone VTU, hidden phases, and uniformColor position fast path', () => {
    const baseControls = {
      solid: { visible: true, fieldKey: 'stress_von_mises', uniformColor: false },
      water: { visible: true, fieldKey: 'pressure', uniformColor: false },
    };
    const baseRigid = { visible: true, fieldKey: 'contact_normal_traction', uniformColor: true };

    // Dual-phase: uniform rigid -> 'position', visible solid/water -> active fields
    expect(
      buildPhaseFieldsRequest({
        seriesKind: 'unified-dual-phase',
        phaseControls: baseControls,
        rigidControl: baseRigid,
      })
    ).toEqual({
      solid: 'stress_von_mises',
      water: 'pressure',
      rigid: 'position',
    });

    // Hidden water & uniform solid -> both request pure-geometry 'position' fast path
    expect(
      buildPhaseFieldsRequest({
        seriesKind: 'unified-dual-phase',
        phaseControls: {
          solid: { visible: true, fieldKey: 'stress_von_mises', uniformColor: true },
          water: { visible: false, fieldKey: 'pressure', uniformColor: false },
        },
        rigidControl: { visible: true, fieldKey: 'contact_normal_traction', uniformColor: false },
      })
    ).toEqual({
      solid: 'position',
      water: 'position',
      rigid: 'position',
    });

    // Standalone VTU: forwards active single field instead of undefined
    expect(
      buildPhaseFieldsRequest({
        seriesKind: 'vtu',
        phaseControls: {
          solid: { visible: true, fieldKey: 'vtu.abc123', uniformColor: false },
          water: { visible: true, fieldKey: 'velocity_magnitude', uniformColor: false },
        },
        rigidControl: baseRigid,
        requestedField: 'vtu.def456',
        appearance: 'field',
      })
    ).toEqual({
      solid: 'vtu.def456',
      water: 'position',
      rigid: 'position',
    });

    // Standalone VTU with uniform appearance ('water') or hidden solid -> 'position'
    expect(
      buildPhaseFieldsRequest({
        seriesKind: 'vtu',
        phaseControls: baseControls,
        rigidControl: baseRigid,
        requestedField: 'vtu.def456',
        appearance: 'water',
      })
    ).toEqual({
      solid: 'position',
      water: 'position',
      rigid: 'position',
    });
  });

  it('FrameReader satisfies position requests from cached frames (0 extra IPC) and refetches scalar on unhide', async () => {
    const cloud = makeCloud(10);
    const makeReply = (path: string, withScalar: boolean): CadReply =>
      ({
        ok: true,
        result: {
          result_frame: {
            source_path: path,
            points: [],
            total_points: 10,
            ranges: {},
            fields: [],
            phases: {
              water: {
                phase: 'water',
                label: 'Water',
                total_points: 10,
                bounding_box: cloud.bounds,
                positions: cloud.positions,
                particle_ids: cloud.ids,
                scalars: withScalar ? { pressure: cloud.fields.pressure } : {},
                ranges: { pressure: [0, 90] },
                fields: [{ key: 'pressure', label: 'Pressure' }],
              },
            },
          },
        },
      }) as unknown as CadReply;

    const request = vi
      .fn()
      .mockResolvedValueOnce(makeReply('f0', false)) // loaded as 'position' (geometry-only)
      .mockResolvedValueOnce(makeReply('f0', true)); // reloaded when pressure requested

    const reader = new FrameReader(
      { request } as unknown as PrecisionCadApi,
      '.',
      'sess',
      (raw) =>
        ({
          points: [],
          phases: raw.phases
            ? {
                water: {
                  phase: 'water',
                  label: 'Water',
                  totalCount: 10,
                  fields: raw.phases.water!.fields,
                  ranges: raw.phases.water!.ranges,
                  cloud: {
                    positions: raw.phases.water!.positions as Float32Array,
                    ids: raw.phases.water!.particle_ids as Uint32Array,
                    fields: raw.phases.water!.scalars as Record<string, Float32Array>,
                    ranges: raw.phases.water!.ranges,
                    bounds: cloud.bounds,
                    count: 10,
                    totalCount: 10,
                  },
                },
              }
            : undefined,
        }) as unknown as ParticleFrame,
      undefined,
      undefined,
      undefined,
      new ResultMemoryBudget(16 * 1024 * 1024)
    );

    // 1. Load geometry-only ('position') -> 1 IPC call
    await reader.load('f0', { solid: 'position', water: 'position', rigid: 'position' });
    expect(request).toHaveBeenCalledTimes(1);

    // 2. Unhide & request 'pressure' -> cache miss because pressure scalar wasn't fetched -> 2nd IPC call
    await reader.load('f0', { solid: 'position', water: 'pressure', rigid: 'position' });
    expect(request).toHaveBeenCalledTimes(2);

    // 3. Switch back to 'position' (uniformColor or hide) -> instant cache hit -> still 2 IPC calls (0 extra!)
    await reader.load('f0', { solid: 'position', water: 'position', rigid: 'position' });
    expect(request).toHaveBeenCalledTimes(2);
    reader.clear();
  });

  it('forwards phase_fields & AbortSignal in simulationClient and triggers 0 AI model requests', async () => {
    const cloud = makeCloud(8);
    const buf = makeMpm1Buffer(cloud);
    const fetchedUrls: string[] = [];
    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      fetchedUrls.push(String(url));
      if (init?.signal?.aborted) {
        throw new DOMException('Aborted', 'AbortError');
      }
      return {
        ok: true,
        status: 200,
        arrayBuffer: async () => buf.slice(0),
      };
    });
    vi.stubGlobal('fetch', fetchMock);

    const frame = await simulationRequest<ParticleFrame>('/tools/get_particle_frame', {
      job_id: 'job-99',
      frame_index: 0,
      phase: 'water',
      phase_fields: { water: 'pressure', solid: 'position', rigid: 'position' },
    });
    expect(frame.cloud?.count).toBe(8);
    expect(fetchedUrls).toHaveLength(1);
    expect(fetchedUrls[0]).toContain('/v1/jobs/job-99/frames/0');
    expect(fetchedUrls[0]).toContain('phase_fields=');
    // Strict zero-AI discipline: no chat/completions/responses/acp endpoints called
    expect(
      fetchedUrls.some((u) => /chat\/completions|\/responses|\/messages|acp/i.test(u))
    ).toBe(false);

    // Aborted signal cancels immediately without issuing network fetch
    const aborted = new AbortController();
    aborted.abort();
    await expect(
      simulationRequest(
        '/tools/get_particle_frame',
        { job_id: 'job-99', frame_index: 1, phase: 'water', phase_fields: { water: 'position' } },
        aborted.signal
      )
    ).rejects.toThrow();
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
});

describe('HUB-087 J3-UI-3: CadDocumentStore decouples heavy mesh TypedArrays from React state', () => {
  it('emits lightweight CadDocumentMeta without mesh arrays, enforces (docId, rev, gen), and releases on clear/switch', () => {
    const store = new CadDocumentStore();
    const xyz1 = new Float64Array([0, 0, 0, 10, 0, 0, 0, 10, 0]);
    const idx1 = new Uint32Array([0, 1, 2]);
    const display1 = {
      document: {
        id: 'doc-a',
        revision: 1,
        unit: 'mm',
        model_type: 'feature_model',
        parameters: { features: [] },
      },
      measurements: { volume_mm3: 1234.5 },
      movable_face_ids: ['f1'],
      mesh: {
        xyz: xyz1,
        indices: idx1,
        faces: { keys: new Uint32Array([0]), table: ['f1'] },
        instances: { keys: new Uint32Array([0]), table: ['body1'] },
        vertices: [[0, 0, 0], [10, 0, 0], [0, 10, 0]],
        triangles: [[0, 1, 2]],
        face_ids: ['f1'],
        instance_ids: ['body1'],
      },
    } as unknown as CadDisplay;

    const meta1 = store.publish(display1)!;
    // Lightweight metadata holds NO heavy mesh buffers
    expect('mesh' in (meta1 as unknown as Record<string, unknown>)).toBe(false);
    expect(meta1.document.id).toBe('doc-a');
    expect(meta1.document.revision).toBe(1);
    expect(meta1.uniqueFaceIds).toEqual(['f1']);
    expect(meta1.uniqueBodyKeys).toEqual(['instance:body1']);
    expect(meta1.vertexCount).toBe(3);
    expect(meta1.triangleCount).toBe(1);

    // Exact (docId, rev, gen) match retrieves binary mesh; stale identity returns null
    expect(store.getMesh('doc-a', 1, meta1.generation)?.xyz).toBe(xyz1);
    expect(store.getMesh('doc-a', 2, meta1.generation)).toBeNull();
    expect(store.getMesh('doc-b', 1, meta1.generation)).toBeNull();
    expect(store.getMesh('doc-a', 1, meta1.generation + 1)).toBeNull();

    // Discretization layer buffers live outside React state and release cleanly
    const leaves = new Float32Array(24);
    store.setGridLeafBoxes('layer-k1', leaves);
    expect(store.getLayerBuffers('layer-k1')?.gridLeafBoxesM).toBe(leaves);
    expect(store.getLayerBuffers('layer-other')).toBeNull();

    // Switching document drops previous revision's mesh & layer buffers
    const meta2 = store.publish({
      ...display1,
      document: { ...display1.document, revision: 2 },
    })!;
    expect(meta2.generation).toBeGreaterThan(meta1.generation);
    expect(store.getMesh('doc-a', 1, meta1.generation)).toBeNull();
    expect(store.getMesh('doc-a', 2, meta2.generation)).not.toBeNull();
    expect(store.getLayerBuffers('layer-k1')).toBeNull();

    // Clear releases everything on unmount
    store.clear();
    expect(store.getMeta()).toBeNull();
    expect(store.getCurrentDisplay()).toBeNull();
    expect(store.getMesh('doc-a', 2, meta2.generation)).toBeNull();
  });
});

describe('HUB-087 J3-UI-4: Worker/cached finite mask & ParticleCloudLayer variable buffer reuse (5 guardrails + =0 fallback)', () => {
  const prevEnv = process.env.PARTICRAFT_REUSE_VAR_PARTICLE_BUFFER;

  beforeEach(() => {
    delete process.env.PARTICRAFT_REUSE_VAR_PARTICLE_BUFFER;
  });

  afterEach(() => {
    if (prevEnv === undefined) {
      delete process.env.PARTICRAFT_REUSE_VAR_PARTICLE_BUFFER;
    } else {
      process.env.PARTICRAFT_REUSE_VAR_PARTICLE_BUFFER = prevEnv;
    }
  });

  it('respects PARTICRAFT_REUSE_VAR_PARTICLE_BUFFER=0 fallback and =1 reuse switch', () => {
    process.env.PARTICRAFT_REUSE_VAR_PARTICLE_BUFFER = '0';
    expect(isVariableParticleBufferReuseEnabled()).toBe(false);
    const layerOff = new ParticleCloudLayer(makeCloud(100), 0.01);
    expect(layerOff.updateCloud(makeCloud(120))).toBe(false);
    expect(layerOff.updateCloud(makeCloud(100))).toBe(true);
    layerOff.mesh.geometry.dispose();
    (layerOff.mesh.material as THREE.Material).dispose();

    process.env.PARTICRAFT_REUSE_VAR_PARTICLE_BUFFER = '1';
    expect(isVariableParticleBufferReuseEnabled()).toBe(true);
    const layerOn = new ParticleCloudLayer(makeCloud(100), 0.01);
    expect(layerOn.updateCloud(makeCloud(120))).toBe(true);
    expect(layerOn.count).toBe(120);
    expect(layerOn.allocatedCapacity).toBe(Math.ceil(120 * 1.25)); // 150 (1.25x growth)
    // Next frame within capacity reuses exact same geometry without reallocating
    const geoBefore = layerOn.mesh.geometry;
    expect(layerOn.updateCloud(makeCloud(140))).toBe(true);
    expect(layerOn.mesh.geometry).toBe(geoBefore);
    expect(layerOn.count).toBe(140);
    expect(layerOn.allocatedCapacity).toBe(150);
    layerOn.mesh.geometry.dispose();
    (layerOn.mesh.material as THREE.Material).dispose();
  });

  it('computes finite-value masks without mutating source Float32Array and caches on PointCloud', () => {
    const raw = new Float32Array([1.5, Number.NaN, 3.5, Number.POSITIVE_INFINITY, -2.0]);
    const copy = raw.slice();
    const validity = computeFieldValidity(raw, 5);
    expect(validity.mask).toBe('mixed');
    expect(validity.finiteCount).toBe(3);
    expect(validity.range).toEqual([-2.0, 3.5]);
    expect(Array.from(validity.present!)).toEqual([1, 0, 1, 0, 1]);
    expect(Array.from(validity.sanitized!)).toEqual([1.5, 0, 3.5, 0, -2.0]);
    // Source Float32Array strictly unmutated
    expect(Number.isNaN(raw[1])).toBe(true);
    expect(raw[3]).toBe(Number.POSITIVE_INFINITY);
    expect(raw[0]).toBe(copy[0]);
  });

  it('enforces all 5 guardrails across variable growth, shrink, LOD, bounds, and raycasting', () => {
    process.env.PARTICRAFT_REUSE_VAR_PARTICLE_BUFFER = '1';

    const cloudA = makeCloud(100, { xOffset: 0, span: 1 });
    const cloudB = makeCloud(200, {
      xOffset: 0,
      span: 5,
      pressureFn: (i) => (i % 10 === 0 ? Number.NaN : i * 2),
    });
    const cloudBPosSnapshot = cloudB.positions.slice();
    const cloudBPressureSnapshot = cloudB.fields.pressure.slice();

    const layer = new ParticleCloudLayer(cloudA, 0.05);
    layer.setField('pressure', cloudA.ranges.pressure);

    // Enable interactive LOD before count change
    layer.setInteractiveDetail(40, false);
    expect(layer.mesh.geometry.getIndex()?.count).toBe(100);
    expect(layer.mesh.geometry.drawRange.count).toBe(40);

    // Grow from 100 -> 200 (capacity becomes 250)
    expect(layer.updateCloud(cloudB)).toBe(true);
    layer.setField('pressure', cloudB.ranges.pressure);

    // Guardrail 1: Cached Float32Arrays in cloudB were NEVER mutated
    expect(layer.count).toBe(200);
    expect(layer.allocatedCapacity).toBe(250);
    for (let i = 0; i < cloudBPosSnapshot.length; i++) {
      expect(cloudB.positions[i]).toBe(cloudBPosSnapshot[i]);
    }
    for (let i = 0; i < cloudBPressureSnapshot.length; i++) {
      if (Number.isNaN(cloudBPressureSnapshot[i])) {
        expect(Number.isNaN(cloudB.fields.pressure[i])).toBe(true);
      } else {
        expect(cloudB.fields.pressure[i]).toBe(cloudBPressureSnapshot[i]);
      }
    }

    // Guardrail 2: stratifiedIndex was invalidated & rebuilt for activeCount=200 (no out-of-bounds indices)
    const lodIndex = layer.mesh.geometry.getIndex();
    expect(lodIndex?.count).toBe(200);
    for (let i = 0; i < lodIndex!.count; i++) {
      expect(lodIndex!.array[i]).toBeLessThan(200);
    }

    // Restore full fidelity
    layer.setInteractiveDetail(null, false);
    expect(layer.mesh.geometry.getIndex()).toBeNull();
    expect(layer.mesh.geometry.drawRange.count).toBe(200);

    // Guardrail 4: BoundingBox / BoundingSphere expanded to match cloudB (span 0..5)
    expect(layer.mesh.geometry.boundingBox?.max.x).toBeCloseTo(5, 4);
    expect(layer.mesh.geometry.boundingSphere?.radius).toBeGreaterThan(2.0);

    // Shrink from 200 -> 80 (still within capacity 250; dead slots 80..199 had data!)
    const cloudC = makeCloud(80, { xOffset: 0, span: 1 });
    // Place a known particle in cloudB's slot 150 at (100, 0, 0) to verify dead tail can NEVER be raycasted
    const posAttr = layer.mesh.geometry.getAttribute('position') as THREE.BufferAttribute;
    (posAttr.array as Float32Array)[150 * 3] = 100;
    (posAttr.array as Float32Array)[150 * 3 + 1] = 0;
    (posAttr.array as Float32Array)[150 * 3 + 2] = 0;

    expect(layer.updateCloud(cloudC)).toBe(true);
    layer.setField('pressure', cloudC.ranges.pressure);

    // Guardrail 3: drawRange strictly truncated to 80 AND tail fieldPresent[80..250) strictly 0 (zero ghosts!)
    expect(layer.count).toBe(80);
    expect(layer.mesh.geometry.drawRange.count).toBe(80);
    const presentArr = layer.mesh.geometry.getAttribute('fieldPresent').array as Uint8Array;
    const valueArr = layer.mesh.geometry.getAttribute('value').array as Float32Array;
    for (let i = 0; i < 80; i++) {
      expect(presentArr[i]).toBe(1);
    }
    for (let i = 80; i < layer.allocatedCapacity; i++) {
      expect(presentArr[i]).toBe(0);
      expect(valueArr[i]).toBe(0);
    }

    // Guardrail 5: Raycaster aimed directly at dead tail slot 150 (100, 0, 0) returns 0 hits!
    const raycaster = new THREE.Raycaster(
      new THREE.Vector3(100, 0, 5),
      new THREE.Vector3(0, 0, -1)
    );
    raycaster.params.Points.threshold = 1.0;
    const deadHits = raycaster.intersectObject(layer.mesh, false);
    expect(deadHits.every((h) => (h.index ?? Infinity) < 80)).toBe(true);
    expect(deadHits).toHaveLength(0);

    // Raycaster aimed at active particle 0 (0, 0, 0) DOES hit index < 80
    const activeRay = new THREE.Raycaster(
      new THREE.Vector3(0, 0, 5),
      new THREE.Vector3(0, 0, -1)
    );
    activeRay.params.Points.threshold = 0.2;
    const activeHits = activeRay.intersectObject(layer.mesh, false);
    expect(activeHits.length).toBeGreaterThan(0);
    expect(activeHits.every((h) => (h.index ?? Infinity) < 80)).toBe(true);

    // Guardrail 5b: estimateParticleRadius strictly ignores tail beyond cloud.count
    const oversizedCloud = makeCloud(50, { xOffset: 0, span: 1 });
    const paddedPos = new Float32Array(200 * 3);
    paddedPos.set(oversizedCloud.positions);
    // Put identical overlapping garbage at tail indices 50..199
    paddedPos.fill(9999, 50 * 3);
    const radiusClean = estimateParticleRadius(oversizedCloud);
    const radiusPadded = estimateParticleRadius({ ...oversizedCloud, positions: paddedPos });
    expect(radiusPadded).toBeCloseTo(radiusClean, 6);

    // Delayed shrink triggers after 8 consecutive frames below 40% watermark (80 / 250 = 32% < 40%)
    for (let step = 0; step < 7; step++) {
      layer.updateCloud(makeCloud(80, { xOffset: 0, span: 1 }));
    }
    expect(layer.allocatedCapacity).toBe(100); // shrunk cleanly to ceil(80 * 1.25) = 100

    layer.mesh.geometry.dispose();
    (layer.mesh.material as THREE.Material).dispose();
  });
});

describe('HUB-087 J3 S4 Part B Regression Suite: [SR-P0-2], [SR-P0-3 UI], [SR-P1-4], [SV-P1-3], [SR-P2-6]', () => {
  const originalElectron = window.electron;
  const prevReuseEnv = process.env.PARTICRAFT_REUSE_VAR_PARTICLE_BUFFER;

  beforeEach(() => {
    localStorage.clear();
    sharedResultMemoryBudget.clearAll();
    clearPointCloudCache();
    delete process.env.PARTICRAFT_REUSE_VAR_PARTICLE_BUFFER;
    vi.stubGlobal(
      'ResizeObserver',
      class {
        observe() {}
        disconnect() {}
      }
    );
  });

  afterEach(() => {
    cleanup();
    window.electron = originalElectron;
    sharedResultMemoryBudget.clearAll();
    clearPointCloudCache();
    if (prevReuseEnv === undefined) {
      delete process.env.PARTICRAFT_REUSE_VAR_PARTICLE_BUFFER;
    } else {
      process.env.PARTICRAFT_REUSE_VAR_PARTICLE_BUFFER = prevReuseEnv;
    }
    vi.unstubAllGlobals();
  });

  it('[SR-P0-2] keeps waiting === false (no stuck loading HUD or aria-busy) when all phases are hidden, and immediately fetches on unhide or frame switch', async () => {
    const step0Path = 'results/all-hidden/frames/step-000000.json';
    const step1Path = 'results/all-hidden/frames/step-000001.json';
    const step2Path = 'results/all-hidden/frames/step-000002.json';
    const step3Path = 'results/all-hidden/frames/step-000003.json';
    const frameCalls: Array<{ source_path: string; phase_fields?: unknown; prefetch?: boolean }> = [];

    const requestMock = vi.fn(async (_dir: string, _sid: string, req: CadRequest): Promise<CadReply> => {
      if (req.action === 'get_result_frame') {
        frameCalls.push({
          source_path: req.source_path,
          phase_fields: req.phase_fields,
          prefetch: req.prefetch,
        });
        const match = /step-00000(\d)/.exec(req.source_path);
        const step = match ? Number(match[1]) : 0;
        const reqFields = (req.phase_fields ?? {}) as Record<string, string>;
        const wantSolidScalar = reqFields.solid && reqFields.solid !== 'position';
        return {
          ok: true,
          result: {
            result_frame: {
              source_path: req.source_path,
              step,
              time: step * 0.1,
              time_unit: 's',
              total_points: 2,
              points: [],
              ranges: { displacement_magnitude: [0, 1] },
              fields: [],
              bounding_box: [
                [0, 0, 0],
                [1, 1, 1],
              ],
              phases: {
                solid: {
                  phase: 'solid',
                  label: '固相',
                  total_points: 2,
                  bounding_box: [
                    [0, 0, 0],
                    [1, 1, 1],
                  ],
                  positions: [0.1, 0.1, 0.1, 0.8, 0.8, 0.8],
                  particle_ids: [0, 1],
                  scalars: wantSolidScalar ? { displacement_magnitude: [0.2, 0.9] } : {},
                  ranges: { displacement_magnitude: [0.2, 0.9] },
                  fields: [{ key: 'displacement_magnitude', label: '位移', unit: 'm' }],
                },
              },
            },
          },
        };
      }
      throw new Error(`Unexpected precisionCad request: ${req.action}`);
    });

    window.electron = {
      ...originalElectron,
      precisionCad: {
        available: async () => true,
        independent: async () => true,
        importResults: async () => null,
        releaseFrames: vi.fn(),
        prunePrefetch: vi.fn(),
        request: requestMock,
      },
    } as unknown as typeof window.electron;

    render(
      <IndependentResultPreview
        directory="/tmp/sr-p0-2"
        sessionId="sess-sr-p0-2"
        series={{
          kind: 'unified-dual-phase',
          title: 'All Hidden Regression',
          frames: [
            { path: step0Path, name: 'step-000000', step: 0, time: 0.0, time_unit: 's' },
            { path: step1Path, name: 'step-000001', step: 1, time: 0.1, time_unit: 's' },
            { path: step2Path, name: 'step-000002', step: 2, time: 0.2, time_unit: 's' },
            { path: step3Path, name: 'step-000003', step: 3, time: 0.3, time_unit: 's' },
          ],
        }}
        onSeries={vi.fn()}
      >
        <div>empty</div>
      </IndependentResultPreview>
    );

    const panel = () => screen.getByTestId('independent-vtu-result');
    await waitFor(() => {
      expect(panel()).toHaveAttribute('data-frame-source', 'step-000000');
      expect(panel()).toHaveAttribute('aria-busy', 'false');
    });

    const foregroundCallsBeforeHide = frameCalls.filter((c) => !c.prefetch).length;

    // Hide the sole active phase (Solid): must NOT trigger a redundant load on the current frame
    // and must keep waiting === false (aria-busy="false", zero stuck HUD past 220ms).
    const solidChannel = screen.getByTestId('phase-channel-solid');
    const toggleBtn = solidChannel.querySelector('button[aria-pressed="true"]') as HTMLButtonElement;
    expect(toggleBtn).not.toBeNull();
    fireEvent.click(toggleBtn);

    expect(panel()).toHaveAttribute('aria-busy', 'false');
    await act(async () => {
      await new Promise((r) => setTimeout(r, 280));
    });
    expect(panel()).toHaveAttribute('aria-busy', 'false');
    expect(screen.queryByTestId('result-frame-status-hud')).toBeNull();
    expect(frameCalls.filter((c) => !c.prefetch).length).toBe(foregroundCallsBeforeHide);

    // Jump to un-prefetched step-000003 (`End`) while all phases are hidden: immediately loads
    // pure-geometry ('position') for step-000003 and settles back to aria-busy="false".
    act(() => {
      fireEvent.keyDown(panel(), { key: 'End' });
    });
    await waitFor(() => {
      expect(
        frameCalls.some(
          (c) =>
            !c.prefetch &&
            c.source_path === step3Path &&
            (c.phase_fields as Record<string, string>)?.solid === 'position'
        )
      ).toBe(true);
      expect(panel()).toHaveAttribute('data-frame-source', 'step-000003');
      expect(panel()).toHaveAttribute('aria-busy', 'false');
    });

    // Re-enabling the phase on step-000003 immediately pulls scalar 'displacement_magnitude' and renders!
    const hiddenToggleBtn = screen
      .getByTestId('phase-channel-solid')
      .querySelector('button[aria-pressed="false"]') as HTMLButtonElement;
    expect(hiddenToggleBtn).not.toBeNull();
    fireEvent.click(hiddenToggleBtn);

    await waitFor(() => {
      expect(
        frameCalls.some(
          (c) =>
            !c.prefetch &&
            c.source_path === step3Path &&
            (c.phase_fields as Record<string, string>)?.solid === 'displacement_magnitude'
        )
      ).toBe(true);
      expect(panel()).toHaveAttribute('data-frame-source', 'step-000003');
      expect(panel()).toHaveAttribute('aria-busy', 'false');
    });
    expect(screen.queryByTestId('result-frame-status-hud')).toBeNull();
  });

  it('[SR-P0-3 UI] forwards field/phase_fields + AbortSignal in SimulationWorkspace compute branch & simulationClient, and deduplicates 90 MiB shared ArrayBuffer at 1x without self-eviction', async () => {
    // 1. Cross-entry 90 MiB shared ArrayBuffer reference-counted deduplication in 160 MiB budget
    const NINETY_MIB = 90 * 1024 * 1024;
    const budget = new ResultMemoryBudget(DEFAULT_RESULT_MEMORY_BUDGET_BYTES, 64);
    const sharedBuf = new ArrayBuffer(NINETY_MIB);
    const sharedCloud: PointCloud = {
      positions: new Float32Array(sharedBuf, 0, 30),
      ids: new Uint32Array(sharedBuf, 120, 10),
      fields: { pressure: new Float32Array(sharedBuf, 160, 10) },
      ranges: { pressure: [0, 100] },
      bounds: [
        [0, 0, 0],
        [1, 1, 1],
      ],
      count: 10,
      totalCount: 10,
    };
    const sharedFrame: ParticleFrame = {
      frame_index: 0,
      points: [],
      cloud: sharedCloud,
      bounding_box: sharedCloud.bounds,
    };

    const cloudAdmitted = budget.put('simulation-client:cloud-0', sharedCloud, {
      scope: 'simulation-client:point-cloud',
      kind: 'point-cloud',
      bytes: measurePointCloudBytes(sharedCloud),
      priority: RESULT_CACHE_PRIORITY.CURRENT_FRAME,
    });
    const frameAdmitted = budget.put('workspace:frame-0', sharedFrame, {
      scope: 'workspace:session-1',
      kind: 'frame',
      bytes: NINETY_MIB,
      priority: RESULT_CACHE_PRIORITY.CURRENT_FRAME,
    });

    expect(cloudAdmitted).toBe(true);
    expect(frameAdmitted).toBe(true);
    expect(budget.has('simulation-client:cloud-0')).toBe(true);
    expect(budget.has('workspace:frame-0')).toBe(true);
    // Global budget counts the physical 90 MiB ArrayBuffer strictly 1x (90 MiB, NOT 180 MiB!)
    expect(budget.totalBytes).toBe(NINETY_MIB);

    // Reference-counted release: dropping PointCloud keeps 90 MiB charged until ParticleFrame also releases
    expect(budget.delete('simulation-client:cloud-0')).toBe(true);
    expect(budget.totalBytes).toBe(NINETY_MIB);
    expect(budget.delete('workspace:frame-0')).toBe(true);
    expect(budget.totalBytes).toBe(0);

    // 2. simulationClient forwards BOTH `field` and `phase_fields` + AbortSignal simultaneously
    const miniCloud = makeCloud(4);
    const mpm1Buf = makeMpm1Buffer(miniCloud);
    const seenFetchUrls: string[] = [];
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string, init?: RequestInit) => {
        seenFetchUrls.push(String(url));
        init?.signal?.throwIfAborted();
        return {
          ok: true,
          status: 200,
          arrayBuffer: async () => mpm1Buf,
        };
      })
    );
    await simulationRequest<ParticleFrame>('/tools/get_particle_frame', {
      job_id: 'job-dual-param',
      frame_index: 0,
      phase: 'water',
      field: 'pressure',
      phase_fields: { water: 'pressure', solid: 'position', rigid: 'position' },
    });
    expect(seenFetchUrls).toHaveLength(1);
    const parsedClientUrl = new URL(seenFetchUrls[0]);
    expect(parsedClientUrl.searchParams.get('field')).toBe('pressure');
    expect(JSON.parse(parsedClientUrl.searchParams.get('phase_fields')!)).toEqual({
      water: 'pressure',
      solid: 'position',
      rigid: 'position',
    });

    // 3. SimulationWorkspace `backend === 'compute'` branch forwards `field`, `phase_fields`, and `AbortSignal`
    localStorage.setItem(
      'mpm-studio.workspace.v2.compute-sess',
      JSON.stringify({
        jobId: 'run-abcdef01',
        tab: 'result',
        open: true,
        selectedFrame: 2,
      })
    );
    let capturedFrameRoute = '';
    let capturedFrameOpts:
      | {
          phase?: string;
          field?: string;
          phase_fields?: Record<string, string>;
          prefetch?: boolean;
          signal?: AbortSignal;
        }
      | undefined;
    let resolvePendingFrame!: (frame: ParticleFrame) => void;

    const computeRequestMock = vi.fn(
      (_dir: string, route: string, opts?: typeof capturedFrameOpts) => {
        if (route === '/jobs/run-abcdef01') {
          return Promise.resolve({ job_id: 'run-abcdef01', status: 'completed', progress: 1 });
        }
        if (route === '/jobs/run-abcdef01/results') {
          return Promise.resolve({
            fields: [{ key: 'stress_von_mises', unit: 'Pa' }],
            frames: [
              { frame_id: '0', time: 0 },
              { frame_id: '1', time: 0.1 },
              { frame_id: '2', time: 0.2 },
            ],
          });
        }
        if (route.startsWith('/jobs/run-abcdef01/frames/2')) {
          capturedFrameRoute = route;
          capturedFrameOpts = opts;
          return new Promise<ParticleFrame>((resolve) => {
            resolvePendingFrame = resolve;
          });
        }
        return Promise.resolve({ frame_index: 0, points: [] });
      }
    );

    window.electron = {
      ...originalElectron,
      projects: {
        resolve: vi.fn().mockResolvedValue({
          sessionId: 'compute-sess',
          path: '/project/compute-sess',
          project: { name: 'Compute Project' },
        }),
        readState: vi.fn().mockResolvedValue({}),
      },
      workflow: {
        read: vi.fn().mockResolvedValue({ solver: { id: 'external', adapter: 'abaqus' } }),
      },
      geometry: {
        state: vi.fn().mockResolvedValue(null),
      },
      compute: {
        state: vi.fn().mockResolvedValue({ revision: 'rev-1', job_id: 'run-abcdef01' }),
        request: computeRequestMock,
      },
    } as unknown as typeof window.electron;

    const view = render(
      <MemoryRouter initialEntries={['/pair?resumeSessionId=compute-sess']}>
        <SimulationWorkspace />
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(capturedFrameRoute).toBe('/jobs/run-abcdef01/frames/2');
      expect(capturedFrameOpts).toBeDefined();
    });

    const forwardedHttpRoute = buildComputeRouteWithParams(capturedFrameRoute, capturedFrameOpts);
    expect(isAllowedComputeResultRoute(forwardedHttpRoute)).toBe(true);
    const queryIdx = forwardedHttpRoute.indexOf('?');
    const computeSearch = new URLSearchParams(forwardedHttpRoute.slice(queryIdx + 1));
    expect(computeSearch.get('field')).toBe('stress_von_mises');
    expect(JSON.parse(computeSearch.get('phase_fields')!)).toEqual({
      solid: 'stress_von_mises',
      water: 'stress_von_mises',
      rigid: 'position',
    });
    expect(capturedFrameOpts?.field).toBe('stress_von_mises');
    expect(capturedFrameOpts?.phase_fields).toEqual({
      solid: 'stress_von_mises',
      water: 'stress_von_mises',
      rigid: 'position',
    });
    expect(capturedFrameOpts?.signal).toBeInstanceOf(AbortSignal);
    expect(capturedFrameOpts?.signal?.aborted).toBe(false);

    // Unmounting workspace aborts the in-flight compute frame AbortSignal immediately
    view.unmount();
    expect(capturedFrameOpts?.signal?.aborted).toBe(true);
    resolvePendingFrame?.({ frame_index: 2, points: [] });
  });

  it('[SR-P1-4] prevents PREFETCH(2) from evicting higher-priority VISIBLE_PHASE(3) octree grids in ResultMemoryBudget and FrameReader', async () => {
    const budget = new ResultMemoryBudget(1000, 16);
    let octreeEvicted = false;
    let currentEvicted = false;

    expect(
      budget.put('current-frame', { step: 0 }, {
        scope: 'viewer-1',
        kind: 'frame',
        bytes: 500,
        priority: RESULT_CACHE_PRIORITY.CURRENT_FRAME,
        onEvict: () => {
          currentEvicted = true;
        },
      })
    ).toBe(true);

    expect(
      budget.put('visible-octree', { leafCount: 64 }, {
        scope: 'viewer-1',
        kind: 'octree',
        bytes: 400,
        priority: RESULT_CACHE_PRIORITY.VISIBLE_PHASE,
        onEvict: () => {
          octreeEvicted = true;
        },
      })
    ).toBe(true);

    // Only 100 B left; a 300 B PREFETCH(2) entry must NOT evict VISIBLE_PHASE(3) octree or CURRENT_FRAME(4)!
    const prefetchAdmitted = budget.put('neighbor-prefetch', { step: 1 }, {
      scope: 'viewer-1',
      kind: 'frame',
      bytes: 300,
      priority: RESULT_CACHE_PRIORITY.PREFETCH,
    });
    expect(prefetchAdmitted).toBe(false);
    expect(octreeEvicted).toBe(false);
    expect(currentEvicted).toBe(false);
    expect(budget.has('visible-octree')).toBe(true);
    expect(budget.has('current-frame')).toBe(true);
    expect(budget.has('neighbor-prefetch')).toBe(false);

    // Also verify FrameReader prefetch sharing the same ResultMemoryBudget never evicts VISIBLE_PHASE octree!
    const shared = new ResultMemoryBudget(32 * 1024, 16);
    const makeBigReply = (path: string): CadReply => {
      const cloud = makeCloud(300); // ~300 * 24 = 7.2 KiB + 4 KiB meta = ~11.3 KiB per frame
      return {
        ok: true,
        result: {
          result_frame: {
            source_path: path,
            points: [],
            total_points: 300,
            ranges: {},
            fields: [],
            phases: {
              water: {
                phase: 'water',
                label: 'Water',
                total_points: 300,
                bounding_box: cloud.bounds,
                positions: cloud.positions,
                particle_ids: cloud.ids,
                scalars: { pressure: cloud.fields.pressure },
                ranges: { pressure: [0, 1] },
                fields: [{ key: 'pressure', label: 'Pressure' }],
              },
            },
          },
        },
      } as unknown as CadReply;
    };
    const cadReq = vi.fn(async (_d: string, _s: string, req: CadRequest) => {
      if (req.action !== 'get_result_frame') {
        throw new Error(`Unexpected action: ${req.action}`);
      }
      return makeBigReply(req.source_path);
    });
    const reader = new FrameReader(
      { request: cadReq } as unknown as PrecisionCadApi,
      '.',
      'sess',
      (raw) =>
        ({
          points: [],
          phases: {
            water: {
              phase: 'water',
              label: 'Water',
              totalCount: 300,
              fields: raw.phases!.water!.fields,
              ranges: raw.phases!.water!.ranges,
              cloud: {
                positions: raw.phases!.water!.positions as Float32Array,
                ids: raw.phases!.water!.particle_ids as Uint32Array,
                fields: raw.phases!.water!.scalars as Record<string, Float32Array>,
                ranges: raw.phases!.water!.ranges,
                bounds: [
                  [0, 0, 0],
                  [1, 1, 1],
                ],
                count: 300,
                totalCount: 300,
              },
            },
          },
        }) as unknown as ParticleFrame,
      32 * 1024,
      undefined,
      undefined,
      shared
    );

    const fields = { solid: 'position', water: 'pressure', rigid: 'position' };
    await reader.load('frame-0', fields);
    // Insert active VISIBLE_PHASE octree grid occupying 16 KiB so frame-0 (~11.3 KiB) + octree (16 KiB) = ~27.3 KiB / 32 KiB
    let sharedOctreeEvicted = false;
    expect(
      shared.put('octree:frame-0', { leaf_boxes_m: new Float32Array(4096) }, {
        scope: reader.scopeId,
        kind: 'octree',
        bytes: 16 * 1024,
        priority: RESULT_CACHE_PRIORITY.VISIBLE_PHASE,
        onEvict: () => {
          sharedOctreeEvicted = true;
        },
      })
    ).toBe(true);

    // Speculative prefetch of frame-1 (~11.3 KiB) exceeds remaining ~4.7 KiB: MUST NOT evict octree:frame-0!
    await reader.load('frame-1', fields, true).catch(() => undefined);
    expect(sharedOctreeEvicted).toBe(false);
    expect(shared.has('octree:frame-0')).toBe(true);
    reader.clear();
  });

  it('[SV-P1-3] preserves [0, 200) tail-clear GPU updateRanges on both fieldPresent and value when shrinking updateCloud(200) -> updateCloud(80) -> setField() in the same frame', () => {
    process.env.PARTICRAFT_REUSE_VAR_PARTICLE_BUFFER = '1';

    // Case A: Pooled capacity 250, shrink 200 (mixed) -> 80 (full) with simulated WebGL render commit between frames
    const cloud100 = makeCloud(100);
    const cloud200Mixed = makeCloud(200, {
      pressureFn: (i) => (i % 7 === 0 ? Number.NaN : i * 5 + 1),
    });
    const cloud80Full = makeCloud(80, {
      pressureFn: (i) => i * 3 + 2,
    });

    const layer = new ParticleCloudLayer(cloud100, 0.02);
    layer.setField('pressure', cloud100.ranges.pressure);

    // Frame 1: grow to 200 (capacity 250) + setField + simulate WebGL render commit (clearUpdateRanges)
    expect(layer.updateCloud(cloud200Mixed)).toBe(true);
    layer.setField('pressure', cloud200Mixed.ranges.pressure);
    expect(layer.allocatedCapacity).toBe(250);

    const posAttr1 = layer.mesh.geometry.getAttribute('position') as THREE.BufferAttribute;
    const valAttr1 = layer.mesh.geometry.getAttribute('value') as THREE.BufferAttribute;
    const presAttr1 = layer.mesh.geometry.getAttribute('fieldPresent') as THREE.BufferAttribute;
    posAttr1.clearUpdateRanges();
    valAttr1.clearUpdateRanges();
    presAttr1.clearUpdateRanges();
    const valVersion1 = valAttr1.version;
    const presVersion1 = presAttr1.version;

    // Frame 2: shrink 200 -> 80, calling updateCloud(80) then setField() in the exact SimulationScene order
    expect(layer.updateCloud(cloud80Full)).toBe(true);
    layer.setField('pressure', cloud80Full.ranges.pressure);

    const valAttr2 = layer.mesh.geometry.getAttribute('value') as THREE.BufferAttribute;
    const presAttr2 = layer.mesh.geometry.getAttribute('fieldPresent') as THREE.BufferAttribute;

    expect(valAttr2.version).toBeGreaterThan(valVersion1);
    expect(presAttr2.version).toBeGreaterThan(presVersion1);
    expect(presAttr2.updateRanges).toEqual([{ start: 0, count: 200 }]);
    expect(valAttr2.updateRanges).toEqual([{ start: 0, count: 200 }]);

    for (let i = 0; i < 80; i++) {
      expect((presAttr2.array as Uint8Array)[i]).toBe(1);
    }
    for (let i = 80; i < 200; i++) {
      expect((presAttr2.array as Uint8Array)[i]).toBe(0);
      expect((valAttr2.array as Float32Array)[i]).toBe(0);
    }

    layer.mesh.geometry.dispose();
    (layer.mesh.material as THREE.Material).dispose();

    // Case B: exactUnpooled initial 100 (full) -> shrink 80 (mixed) within capacity 100
    const cloud80Mixed = makeCloud(80, {
      pressureFn: (i) => (i === 3 ? Number.NaN : i + 1),
    });
    const layerUnpooled = new ParticleCloudLayer(cloud100, 0.02);
    layerUnpooled.setField('pressure', cloud100.ranges.pressure);
    (layerUnpooled.mesh.geometry.getAttribute('position') as THREE.BufferAttribute).clearUpdateRanges();
    (layerUnpooled.mesh.geometry.getAttribute('value') as THREE.BufferAttribute).clearUpdateRanges();
    (layerUnpooled.mesh.geometry.getAttribute('fieldPresent') as THREE.BufferAttribute).clearUpdateRanges();

    expect(layerUnpooled.updateCloud(cloud80Mixed)).toBe(true);
    layerUnpooled.setField('pressure', cloud80Mixed.ranges.pressure);

    const valUnpooled = layerUnpooled.mesh.geometry.getAttribute('value') as THREE.BufferAttribute;
    const presUnpooled = layerUnpooled.mesh.geometry.getAttribute('fieldPresent') as THREE.BufferAttribute;
    expect(presUnpooled.updateRanges).toEqual([{ start: 0, count: 100 }]);
    expect(valUnpooled.updateRanges).toEqual([{ start: 0, count: 100 }]);

    layerUnpooled.mesh.geometry.dispose();
    (layerUnpooled.mesh.material as THREE.Material).dispose();
  });

  it('[SR-P2-6] includes both named instance:* and uninstanced component:* keys in CadDocumentStore when instances.table mixes named instances with ""', () => {
    const store = new CadDocumentStore();
    // 3 disconnected triangles: tri 0 belongs to named instance 'hull', tri 1 and tri 2 have '' (uninstanced free bodies)
    const xyz = new Float64Array([
      0, 0, 0, 10, 0, 0, 0, 10, 0, // tri 0 ('hull')
      100, 0, 0, 110, 0, 0, 100, 10, 0, // tri 1 (free component:1)
      200, 0, 0, 210, 0, 0, 200, 10, 0, // tri 2 (free component:2)
    ]);
    const indices = new Uint32Array([0, 1, 2, 3, 4, 5, 6, 7, 8]);
    const mixedDisplay = {
      document: {
        id: 'doc-mixed',
        revision: 1,
        unit: 'mm',
        model_type: 'feature_model',
        parameters: { features: [] },
      },
      measurements: { volume_mm3: 500 },
      mesh: {
        xyz,
        indices,
        faces: { keys: new Uint32Array([0, 1, 2]), table: ['f1', 'f2', 'f3'] },
        instances: {
          keys: new Uint32Array([0, 1, 1]),
          table: ['hull', ''],
        },
        vertices: [
          [0, 0, 0], [10, 0, 0], [0, 10, 0],
          [100, 0, 0], [110, 0, 0], [100, 10, 0],
          [200, 0, 0], [210, 0, 0], [200, 10, 0],
        ],
        triangles: [
          [0, 1, 2],
          [3, 4, 5],
          [6, 7, 8],
        ],
        face_ids: ['f1', 'f2', 'f3'],
        instance_ids: ['hull', '', ''],
      },
    } as unknown as CadDisplay;

    const meta = store.publish(mixedDisplay)!;
    expect(meta.uniqueBodyKeys).toEqual(['instance:hull', 'component:1', 'component:2']);
    store.clear();
  });
});
