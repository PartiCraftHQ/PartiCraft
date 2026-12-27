import type { CadOctreeGridResult, FrameFields } from '../../geometry/precisionCad';
import type { ComputationalGrid, ParticleFrame } from './simulationClient';
import type { PointCloud } from './pointCloud';

/** Single-source unified ceiling across frameReader, simulationClient, SimulationWorkspace, and octree grids. */
export const DEFAULT_RESULT_MEMORY_BUDGET_BYTES = 160 * 1024 * 1024;
export const DEFAULT_RESULT_MEMORY_MAX_ENTRIES = 64;

/**
 * Eviction priority tiers (higher value = retained longer, lower value = evicted first):
 *   CURRENT_FRAME (4) > VISIBLE_PHASE (3) > PREFETCH (2) > HISTORY (1) > INACTIVE_CASE (0)
 */
export const RESULT_CACHE_PRIORITY = {
  INACTIVE_CASE: 0,
  HISTORY: 1,
  PREFETCH: 2,
  VISIBLE_PHASE: 3,
  CURRENT_FRAME: 4,
} as const;

export type ResultCachePriority = (typeof RESULT_CACHE_PRIORITY)[keyof typeof RESULT_CACHE_PRIORITY];

export type ResultCacheKind = 'frame' | 'point-cloud' | 'octree';

export interface ResultFrameIdentityInput {
  scope?: string;
  job_id?: string;
  manifest_revision?: string;
  source_path: string;
  phase_fields?: Partial<Record<string, string>> | string;
}

/** Normalize phase_fields into a deterministic signature so equivalent field objects share one cache/flight key. */
export function normalizePhaseFieldsSignature(
  phaseFields?: Partial<Record<string, string>> | string
): string {
  if (!phaseFields) return '';
  if (typeof phaseFields === 'string') return phaseFields;
  const keys = Object.keys(phaseFields).sort();
  if (!keys.length) return '';
  return keys.map((k) => `${k}=${phaseFields[k] ?? ''}`).join('&');
}

/** Shared canonical frame identity key across all result caches and single-flight deduplication. */
export function buildResultFrameKey(identity: ResultFrameIdentityInput): string {
  return JSON.stringify([
    identity.scope ?? '',
    identity.job_id ?? '',
    identity.manifest_revision ?? '',
    identity.source_path,
    normalizePhaseFieldsSignature(identity.phase_fields),
  ]);
}

function collectBufferBytes(
  value: unknown,
  seenBuffers: Set<ArrayBufferLike>,
  seenObjects: Set<object>
): number {
  if (value == null) return 0;
  if (ArrayBuffer.isView(value)) {
    if (!seenBuffers.has(value.buffer)) {
      seenBuffers.add(value.buffer);
      return value.buffer.byteLength;
    }
    return 0;
  }
  if (value instanceof ArrayBuffer) {
    if (!seenBuffers.has(value)) {
      seenBuffers.add(value);
      return value.byteLength;
    }
    return 0;
  }
  if (Array.isArray(value)) {
    return value.length * 8;
  }
  if (typeof value === 'object') {
    if (seenObjects.has(value)) return 0;
    seenObjects.add(value);
    let total = 0;
    for (const v of Object.values(value as Record<string, unknown>)) {
      total += collectBufferBytes(v, seenBuffers, seenObjects);
    }
    return total;
  }
  return 0;
}

/**
 * Measure exact retained TypedArray bytes for a ParticleFrame, deduplicating shared
 * backing ArrayBuffers (e.g. MPB1 multi-phase views) so slices are never double-counted.
 */
export function measureParticleFrameBytes(frame: ParticleFrame, metaBytes = 0): number {
  const seenBuffers = new Set<ArrayBufferLike>();
  let bytes =
    Math.max(4096, metaBytes) +
    (frame.points?.length ?? 0) * (64 + 8 * Object.keys(frame.cloud?.fields ?? {}).length);

  const add = (value: unknown) => {
    if (ArrayBuffer.isView(value)) {
      if (!seenBuffers.has(value.buffer)) {
        seenBuffers.add(value.buffer);
        bytes += value.buffer.byteLength;
      }
    } else if (Array.isArray(value)) {
      bytes += 8 * value.length;
    }
  };

  for (const cloud of [frame.cloud, ...Object.values(frame.phases ?? {}).map((p) => p?.cloud)]) {
    if (!cloud) continue;
    add(cloud.positions);
    add(cloud.ids);
    add(cloud.triangles);
    for (const field of Object.values(cloud.fields ?? {})) add(field);
    if (cloud.fieldValidity) {
      for (const validity of Object.values(cloud.fieldValidity)) {
        if (!validity) continue;
        add(validity.sanitized);
        add(validity.present);
      }
    }
  }
  add(frame.computational_domain?.grid?.edges_m);
  add(frame.computational_domain?.grid?.leaf_boxes_m);
  return bytes;
}

/** Measure exact retained TypedArray bytes for a standalone PointCloud (deduplicating backing buffers). */
export function measurePointCloudBytes(cloud: PointCloud, metaBytes = 0): number {
  const seenBuffers = new Set<ArrayBufferLike>();
  const seenObjects = new Set<object>();
  let bytes = Math.max(0, metaBytes);
  const add = (value: unknown) => {
    bytes += collectBufferBytes(value, seenBuffers, seenObjects);
  };
  add(cloud.positions);
  add(cloud.ids);
  add(cloud.triangles);
  for (const field of Object.values(cloud.fields ?? {})) add(field);
  if (cloud.fieldValidity) {
    for (const validity of Object.values(cloud.fieldValidity)) {
      if (!validity) continue;
      add(validity.sanitized);
      add(validity.present);
    }
  }
  add(cloud.computationalDomain?.grid?.edges_m);
  add(cloud.computationalDomain?.grid?.leaf_boxes_m);
  return bytes;
}

/** Measure exact retained TypedArray bytes for an octree/domain grid payload (`leaf_boxes_m`, `edges_m`, `axes_m`). */
export function measureOctreeGridBytes(
  grid: ComputationalGrid | CadOctreeGridResult | null | undefined
): number {
  if (!grid) return 0;
  const seenBuffers = new Set<ArrayBufferLike>();
  const seenObjects = new Set<object>();
  let bytes = 0;
  bytes += collectBufferBytes(grid.leaf_boxes_m, seenBuffers, seenObjects);
  if ('edges_m' in grid) {
    bytes += collectBufferBytes(grid.edges_m, seenBuffers, seenObjects);
  }
  if (grid.axes_m) {
    bytes +=
      ((grid.axes_m.x?.length ?? 0) +
        (grid.axes_m.y?.length ?? 0) +
        (grid.axes_m.z?.length ?? 0)) *
      8;
  }
  return bytes;
}

function extractBackingBuffers(
  value: unknown,
  seenBuffers = new Set<ArrayBufferLike>(),
  seenObjects = new Set<object>()
): Set<ArrayBufferLike> {
  if (value == null || typeof value !== 'object') return seenBuffers;
  if (ArrayBuffer.isView(value)) {
    seenBuffers.add(value.buffer);
    return seenBuffers;
  }
  if (
    value instanceof ArrayBuffer ||
    (typeof SharedArrayBuffer !== 'undefined' && value instanceof SharedArrayBuffer)
  ) {
    seenBuffers.add(value);
    return seenBuffers;
  }
  if (seenObjects.has(value)) return seenBuffers;
  seenObjects.add(value);
  if (Array.isArray(value)) {
    for (let i = 0; i < value.length; i++) {
      const item = value[i];
      if (item !== null && typeof item === 'object') {
        extractBackingBuffers(item, seenBuffers, seenObjects);
      }
    }
    return seenBuffers;
  }
  for (const [k, v] of Object.entries(value as Record<string, unknown>)) {
    if (v === null || typeof v !== 'object') continue;
    if (k === 'points' && Array.isArray(v) && v.length > 0 && !ArrayBuffer.isView(v[0])) {
      continue;
    }
    extractBackingBuffers(v, seenBuffers, seenObjects);
  }
  return seenBuffers;
}

interface BufferRefRecord {
  readonly byteLength: number;
  refCount: number;
  readonly scopeRefs: Map<string, number>;
}

export interface ResultBudgetEntry<T = unknown> {
  key: string;
  scope: string;
  kind: ResultCacheKind;
  value: T;
  bytes: number;
  overheadBytes: number;
  buffers: ReadonlySet<ArrayBufferLike>;
  priority: ResultCachePriority;
  lastAccess: number;
  onEvict?: () => void;
}

interface InFlightTask<T = unknown> {
  key: string;
  scope: string;
  priority: ResultCachePriority;
  controller: AbortController;
  promise: Promise<T>;
  subscribers: number;
}

function createAbortError(message = '结果帧请求已取消。'): Error {
  const err = new Error(message);
  err.name = 'AbortError';
  return err;
}

export interface ResultBudgetPutOptions {
  scope: string;
  kind: ResultCacheKind;
  bytes: number;
  priority: ResultCachePriority;
  maxPriorityToEvict?: ResultCachePriority;
  protectedKeys?: ReadonlySet<string>;
  onEvict?: () => void;
}

/**
 * Unified memory budget & single-flight scheduler shared by:
 *   - FrameReader (IndependentResultPreview dual-phase & VTU frames)
 *   - simulationClient.loadPointCloud (binary point clouds)
 *   - SimulationWorkspace frame cache (legacy result playback)
 *   - Octree grid `leaf_boxes_m` buffers
 */
export class ResultMemoryBudget {
  private readonly entries = new Map<string, ResultBudgetEntry>();
  private readonly bufferRefs = new Map<ArrayBufferLike, BufferRefRecord>();
  private readonly inFlight = new Map<string, InFlightTask>();
  private accessCounter = 0;
  private _totalBytes = 0;
  private readonly scopeBytesMap = new Map<string, number>();

  constructor(
    readonly maxBytes = DEFAULT_RESULT_MEMORY_BUDGET_BYTES,
    readonly maxEntries = DEFAULT_RESULT_MEMORY_MAX_ENTRIES
  ) {}

  get totalBytes(): number {
    return this._totalBytes;
  }

  get size(): number {
    return this.entries.size;
  }

  get inFlightCount(): number {
    return this.inFlight.size;
  }

  scopeBytes(scope: string): number {
    return this.scopeBytesMap.get(scope) ?? 0;
  }

  has(key: string): boolean {
    return this.entries.has(key);
  }

  get<T>(key: string, promotePriority?: ResultCachePriority): T | undefined {
    const entry = this.entries.get(key);
    if (!entry) return undefined;
    entry.lastAccess = ++this.accessCounter;
    if (promotePriority !== undefined && promotePriority > entry.priority) {
      entry.priority = promotePriority;
    }
    return entry.value as T;
  }

  getPriority(key: string): ResultCachePriority | undefined {
    return this.entries.get(key)?.priority;
  }

  setPriority(key: string, priority: ResultCachePriority): void {
    const entry = this.entries.get(key);
    if (!entry) return;
    entry.priority = priority;
    entry.lastAccess = ++this.accessCounter;
  }

  /** Demote all entries belonging to scopes other than `activeScope` so inactive cases evict first. */
  setActiveScope(activeScope: string): void {
    for (const entry of this.entries.values()) {
      if (entry.scope !== activeScope && entry.priority > RESULT_CACHE_PRIORITY.INACTIVE_CASE) {
        entry.priority = RESULT_CACHE_PRIORITY.INACTIVE_CASE;
      }
    }
  }

  /** Demote all entries of a given scope to a target priority (e.g., CURRENT -> HISTORY on frame change). */
  demoteScope(scope: string, maxPriority: ResultCachePriority, keepKey?: string): void {
    for (const entry of this.entries.values()) {
      if (entry.scope !== scope || entry.key === keepKey) continue;
      if (entry.priority > maxPriority) {
        entry.priority = maxPriority;
      }
    }
  }

  private prospectiveNewGlobalBytes(
    incomingBuffers: ReadonlySet<ArrayBufferLike>,
    incomingOverhead: number
  ): number {
    let added = incomingOverhead;
    for (const buf of incomingBuffers) {
      if (!this.bufferRefs.has(buf)) {
        added += buf.byteLength;
      }
    }
    return added;
  }

  private prospectiveNewScopeBytes(
    scope: string,
    incomingBuffers: ReadonlySet<ArrayBufferLike>,
    incomingOverhead: number
  ): number {
    let added = incomingOverhead;
    for (const buf of incomingBuffers) {
      const rec = this.bufferRefs.get(buf);
      if (!rec || (rec.scopeRefs.get(scope) ?? 0) === 0) {
        added += buf.byteLength;
      }
    }
    return added;
  }

  private removeEntry(entry: ResultBudgetEntry, invokeCallback: boolean): void {
    if (!this.entries.delete(entry.key)) return;
    let scopeDecrement = entry.overheadBytes;
    this._totalBytes = Math.max(0, this._totalBytes - entry.overheadBytes);
    for (const buf of entry.buffers) {
      const rec = this.bufferRefs.get(buf);
      if (!rec) continue;
      const prevScopeRefs = rec.scopeRefs.get(entry.scope) ?? 0;
      if (prevScopeRefs <= 1) {
        rec.scopeRefs.delete(entry.scope);
        scopeDecrement += rec.byteLength;
      } else {
        rec.scopeRefs.set(entry.scope, prevScopeRefs - 1);
      }
      rec.refCount -= 1;
      if (rec.refCount <= 0) {
        this.bufferRefs.delete(buf);
        this._totalBytes = Math.max(0, this._totalBytes - rec.byteLength);
      }
    }
    if (scopeDecrement > 0) {
      const nextScopeBytes = Math.max(
        0,
        (this.scopeBytesMap.get(entry.scope) ?? 0) - scopeDecrement
      );
      if (nextScopeBytes === 0) {
        this.scopeBytesMap.delete(entry.scope);
      } else {
        this.scopeBytesMap.set(entry.scope, nextScopeBytes);
      }
    }
    if (invokeCallback) {
      entry.onEvict?.();
    }
  }

  delete(key: string): boolean {
    const entry = this.entries.get(key);
    if (!entry) return false;
    this.removeEntry(entry, false);
    return true;
  }

  /**
   * Evict lowest-priority (then LRU) entries until `totalBytes + neededBytes <= maxBytes`
   * and entry count is below `maxEntries`.
   */
  evictFor(
    neededBytes: number,
    options?: {
      protectedKeys?: ReadonlySet<string>;
      maxPriorityToEvict?: ResultCachePriority;
      callerPriority?: ResultCachePriority;
      targetScope?: string;
      scopeCapBytes?: number;
      incomingBuffers?: ReadonlySet<ArrayBufferLike>;
      incomingOverheadBytes?: number;
      reserveEntry?: boolean;
    }
  ): number {
    const protectedKeys = options?.protectedKeys;
    const rawMaxEvict =
      options?.maxPriorityToEvict ??
      options?.callerPriority ??
      RESULT_CACHE_PRIORITY.VISIBLE_PHASE;
    const maxEvictPrio = (
      options?.callerPriority !== undefined
        ? Math.min(rawMaxEvict, options.callerPriority)
        : rawMaxEvict
    ) as ResultCachePriority;
    const targetScope = options?.targetScope;
    const scopeCapBytes = options?.scopeCapBytes;
    const incomingBuffers = options?.incomingBuffers;
    const incomingOverhead = options?.incomingOverheadBytes ?? neededBytes;
    const beforeTotal = this._totalBytes;
    let evictedLogicalBytes = 0;

    const currentGlobalNeeded = () =>
      incomingBuffers
        ? this.prospectiveNewGlobalBytes(incomingBuffers, incomingOverhead)
        : neededBytes;

    const currentScopeNeeded = (scope: string) =>
      incomingBuffers
        ? this.prospectiveNewScopeBytes(scope, incomingBuffers, incomingOverhead)
        : neededBytes;

    const isGlobalOver = () => this._totalBytes + currentGlobalNeeded() > this.maxBytes;
    const isEntriesOver = () => this.entries.size + (options?.reserveEntry === false ? 0 : 1) > this.maxEntries;
    const isScopeOver = () =>
      targetScope !== undefined &&
      scopeCapBytes !== undefined &&
      this.scopeBytes(targetScope) + currentScopeNeeded(targetScope) > scopeCapBytes;

    while (isGlobalOver() || isEntriesOver() || isScopeOver()) {
      let victim: ResultBudgetEntry | null = null;
      const globalOver = isGlobalOver();
      const entriesOver = isEntriesOver();
      const scopeOver = isScopeOver();

      for (const candidate of this.entries.values()) {
        if (protectedKeys?.has(candidate.key)) continue;
        if (candidate.priority > maxEvictPrio) continue;
        if (scopeOver && !globalOver && !entriesOver && candidate.scope !== targetScope) {
          continue;
        }
        // Never evict a sibling entry whose backing ArrayBuffers are 100% shared with the
        // incoming entry when only byte headroom is needed (would reclaim 0 net physical bytes).
        if (!entriesOver && incomingBuffers && incomingBuffers.size > 0) {
          let hasUnsharedBytes = candidate.overheadBytes > 0;
          if (!hasUnsharedBytes) {
            for (const buf of candidate.buffers) {
              if (!incomingBuffers.has(buf)) {
                hasUnsharedBytes = true;
                break;
              }
            }
          }
          if (!hasUnsharedBytes) continue;
        }
        if (
          !victim ||
          candidate.priority < victim.priority ||
          (candidate.priority === victim.priority && candidate.lastAccess < victim.lastAccess)
        ) {
          victim = candidate;
        }
      }
      if (!victim) break;
      evictedLogicalBytes += victim.bytes;
      this.removeEntry(victim, true);
    }
    return Math.max(evictedLogicalBytes, beforeTotal - this._totalBytes);
  }

  /** Insert or update an entry under the unified byte budget. Returns true if admitted into cache. */
  put<T>(key: string, value: T, options: ResultBudgetPutOptions): boolean {
    const requestedBytes = Math.max(0, Math.floor(options.bytes));
    const buffers = extractBackingBuffers(value);
    let bufferBytes = 0;
    for (const buf of buffers) {
      bufferBytes += buf.byteLength;
    }
    const overheadBytes =
      buffers.size > 0 ? Math.max(0, requestedBytes - bufferBytes) : requestedBytes;
    const logicalBytes = bufferBytes + overheadBytes;

    const existing = this.entries.get(key);
    if (existing) {
      this.removeEntry(existing, false);
    }
    if (logicalBytes > this.maxBytes) {
      return false;
    }
    // Enforce strict priority ceiling: an incoming entry can NEVER evict higher-priority entries.
    const effectiveMaxEvictPriority = (
      options.maxPriorityToEvict !== undefined
        ? Math.min(options.priority, options.maxPriorityToEvict)
        : options.priority
    ) as ResultCachePriority;
    this.evictFor(logicalBytes, {
      protectedKeys: options.protectedKeys,
      maxPriorityToEvict: effectiveMaxEvictPriority,
      callerPriority: options.priority,
      incomingBuffers: buffers,
      incomingOverheadBytes: overheadBytes,
    });
    if (
      this._totalBytes + this.prospectiveNewGlobalBytes(buffers, overheadBytes) > this.maxBytes ||
      this.entries.size >= this.maxEntries
    ) {
      return false;
    }
    const entry: ResultBudgetEntry<T> = {
      key,
      scope: options.scope,
      kind: options.kind,
      value,
      bytes: logicalBytes,
      overheadBytes,
      buffers,
      priority: options.priority,
      lastAccess: ++this.accessCounter,
      onEvict: options.onEvict,
    };
    this.attachEntry(entry);
    return true;
  }

  private attachEntry(entry: ResultBudgetEntry): void {
    const { scope, overheadBytes, buffers } = entry;
    this.entries.set(entry.key, entry);
    if (overheadBytes > 0) {
      this._totalBytes += overheadBytes;
      this.scopeBytesMap.set(scope, this.scopeBytes(scope) + overheadBytes);
    }
    for (const buf of buffers) {
      let rec = this.bufferRefs.get(buf);
      if (!rec) {
        rec = {
          byteLength: buf.byteLength,
          refCount: 0,
          scopeRefs: new Map<string, number>(),
        };
        this.bufferRefs.set(buf, rec);
        this._totalBytes += rec.byteLength;
      }
      rec.refCount += 1;
      const prevScopeRefs = rec.scopeRefs.get(scope) ?? 0;
      if (prevScopeRefs === 0) {
        this.scopeBytesMap.set(scope, this.scopeBytes(scope) + rec.byteLength);
      }
      rec.scopeRefs.set(scope, prevScopeRefs + 1);
    }
  }

  // A cloud can be retained both directly and by several phase/frame entries.
  // Reprice all aliases before invoking any eviction callbacks, preserving LRU,
  // priority and the original packet/metadata overhead. Never reinsert a stale key.
  refreshFieldValidity(validity: NonNullable<PointCloud['fieldValidity']>): void {
    const changed: ResultBudgetEntry[] = [];
    for (const entry of this.entries.values()) {
      if (entry.kind === 'octree') continue;
      const frame = entry.value as ParticleFrame;
      if (entry.kind === 'point-cloud'
        ? (entry.value as PointCloud).fieldValidity === validity
        : frame.cloud?.fieldValidity === validity ||
          Object.values(frame.phases ?? {}).some((phase) => phase?.cloud?.fieldValidity === validity)) {
        changed.push(entry);
      }
    }
    for (const entry of changed) {
      this.removeEntry(entry, false);
      entry.buffers = extractBackingBuffers(entry.value);
      entry.bytes = entry.overheadBytes;
      for (const buffer of entry.buffers) entry.bytes += buffer.byteLength;
      this.attachEntry(entry);
    }
    for (const entry of changed) {
      if (entry.bytes > this.maxBytes && this.entries.get(entry.key) === entry) {
        this.removeEntry(entry, true);
      }
    }
    if (this._totalBytes > this.maxBytes) {
      this.evictFor(0, { reserveEntry: false, maxPriorityToEvict: RESULT_CACHE_PRIORITY.CURRENT_FRAME });
    }
  }

  /** Abort all in-flight prefetch tasks (optionally restricted to one scope). */
  cancelPrefetch(scope?: string): number {
    let cancelled = 0;
    for (const [key, task] of [...this.inFlight.entries()]) {
      if (scope !== undefined && task.scope !== scope) continue;
      if (task.priority <= RESULT_CACHE_PRIORITY.PREFETCH) {
        this.inFlight.delete(key);
        task.controller.abort(createAbortError('预取请求已取消。'));
        cancelled += 1;
      }
    }
    return cancelled;
  }

  /** Abort all in-flight requests for a scope (e.g. case switch, field change, or unmount). */
  cancelScope(scope: string): number {
    let cancelled = 0;
    for (const [key, task] of [...this.inFlight.entries()]) {
      if (task.scope !== scope) continue;
      this.inFlight.delete(key);
      task.controller.abort(createAbortError('结果帧请求已取消。'));
      cancelled += 1;
    }
    return cancelled;
  }

  /** Clear all cached entries and cancel in-flight requests for a scope. */
  clearScope(scope: string, invokeCallbacks = false): void {
    this.cancelScope(scope);
    for (const entry of [...this.entries.values()]) {
      if (entry.scope === scope) {
        this.removeEntry(entry, invokeCallbacks);
      }
    }
  }

  /** Clear all cached entries for a given kind (e.g. 'point-cloud' or 'octree'). */
  clearKind(kind: ResultCacheKind, scope?: string): void {
    for (const entry of [...this.entries.values()]) {
      if (entry.kind === kind && (scope === undefined || entry.scope === scope)) {
        this.removeEntry(entry, false);
      }
    }
  }

  /** Clear the entire budget and abort every in-flight task. */
  clearAll(): void {
    for (const task of this.inFlight.values()) {
      task.controller.abort(createAbortError('结果缓存已清空。'));
    }
    this.inFlight.clear();
    for (const entry of [...this.entries.values()]) {
      this.removeEntry(entry, true);
    }
    this.entries.clear();
    this.bufferRefs.clear();
    this.scopeBytesMap.clear();
    this._totalBytes = 0;
  }

  /**
   * Single-flight request deduplication with AbortController cancellation.
   * Multiple callers requesting the same key share one underlying fetch/IPC call.
   * If a caller's externalSignal aborts, that caller rejects immediately; once no
   * active callers remain (or cancelScope/cancelPrefetch fires), the underlying
   * controller aborts cleanly.
   */
  runSingleFlight<T>(
    key: string,
    options: {
      scope: string;
      priority: ResultCachePriority;
      externalSignal?: AbortSignal;
    },
    fetcher: (signal: AbortSignal) => Promise<T>
  ): Promise<T> {
    if (options.externalSignal?.aborted) {
      return Promise.reject(createAbortError());
    }

    let task = this.inFlight.get(key) as InFlightTask<T> | undefined;
    if (task && !task.controller.signal.aborted) {
      if (options.priority > task.priority) {
        task.priority = options.priority;
      }
      task.subscribers += 1;
    } else {
      const controller = new AbortController();
      let started: Promise<T>;
      try {
        started = Promise.resolve(fetcher(controller.signal));
      } catch (error) {
        started = Promise.reject(error);
      }
      const promise = started.finally(() => {
        if (this.inFlight.get(key)?.controller === controller) {
          this.inFlight.delete(key);
        }
      });
      task = {
        key,
        scope: options.scope,
        priority: options.priority,
        controller,
        promise,
        subscribers: 1,
      };
      this.inFlight.set(key, task);
    }

    const activeTask = task;
    const ext = options.externalSignal;
    if (!ext) {
      return activeTask.promise.finally(() => {
        activeTask.subscribers = Math.max(0, activeTask.subscribers - 1);
      });
    }

    return new Promise<T>((resolve, reject) => {
      let settled = false;
      const cleanup = () => {
        ext.removeEventListener('abort', onAbort);
        activeTask.subscribers = Math.max(0, activeTask.subscribers - 1);
      };
      const onAbort = () => {
        if (settled) return;
        settled = true;
        cleanup();
        if (activeTask.subscribers === 0 && !activeTask.controller.signal.aborted) {
          if (this.inFlight.get(key) === activeTask) {
            this.inFlight.delete(key);
          }
          activeTask.controller.abort(createAbortError());
        }
        reject(createAbortError());
      };
      ext.addEventListener('abort', onAbort, { once: true });
      activeTask.promise.then(
        (value) => {
          if (settled) return;
          settled = true;
          cleanup();
          resolve(value);
        },
        (error) => {
          if (settled) return;
          settled = true;
          cleanup();
          reject(error);
        }
      );
    });
  }

  /** Diagnostic snapshot for testing and telemetry. */
  snapshot() {
    const byKind: Record<ResultCacheKind, number> = {
      frame: 0,
      'point-cloud': 0,
      octree: 0,
    };
    for (const entry of this.entries.values()) {
      byKind[entry.kind] += entry.bytes;
    }
    return {
      totalBytes: this._totalBytes,
      maxBytes: this.maxBytes,
      entryCount: this.entries.size,
      inFlightCount: this.inFlight.size,
      byKind,
    };
  }
}

export const sharedResultMemoryBudget = new ResultMemoryBudget(
  DEFAULT_RESULT_MEMORY_BUDGET_BYTES,
  DEFAULT_RESULT_MEMORY_MAX_ENTRIES
);

export type PhaseFieldsInput = Partial<Record<'solid' | 'water' | 'rigid', string>>;

export function toCompleteFrameFields(fields?: PhaseFieldsInput): FrameFields | undefined {
  if (!fields) return undefined;
  return {
    solid: fields.solid ?? 'position',
    water: fields.water ?? 'position',
    rigid: fields.rigid ?? 'position',
  };
}
