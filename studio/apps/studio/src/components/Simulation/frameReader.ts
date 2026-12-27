import { assertFrameMatches, hydrateBinaryViews, validFrameIdentity } from '../../geometry/frameViews';
import type { CadResultFrame, FrameFields, PrecisionCadApi } from '../../geometry/precisionCad';
import type { ParticleFrame } from './simulationClient';
import {
  RESULT_CACHE_PRIORITY,
  ResultMemoryBudget,
  buildResultFrameKey,
  measureParticleFrameBytes,
  sharedResultMemoryBudget,
} from './resultMemoryBudget';
import { scheduleFrameFieldValidityPrecompute } from './particleMaskWorker';

const MAX_ENTRIES = 32;
const MPB1_HEADER_BYTES = 12;
class PrefetchLimit extends Error {}

export function frameBytes(frame: ParticleFrame, metaBytes = 0) {
  return measureParticleFrameBytes(frame, metaBytes);
}

// One viewer per session, job and manifest generation. The main process
// can overlap two bounded reads. A promoted foreground packet stays charged
// while two speculative descriptors advance through the same byte window.
export class FrameReader<T extends ParticleFrame> {
  private readonly viewer = crypto.randomUUID();
  private readonly memoryBudget: ResultMemoryBudget;
  private readonly budget: number;
  private readonly cache = new Map<string, { path: string; frame: T; bytes: number; estimate: number }>();
  private readonly declined = new Set<string>();
  private readonly pending = new Map<string, {
    prefetch: boolean;
    promise: Promise<T>;
    reserved: number;
    stale: boolean;
    controller: AbortController;
  }>();
  private queued?: { start: () => void; reject: (error: Error) => void };
  private generation = 0;
  private previous = '';
  private current = '';
  private bytes = 0;
  private maskAbortController = new AbortController();

  constructor(
    private readonly api: PrecisionCadApi,
    private readonly directory: string,
    private readonly session: string,
    private readonly decode: (frame: CadResultFrame) => T,
    budget?: number,
    private readonly jobId?: string,
    private readonly revision?: string,
    sharedBudget?: ResultMemoryBudget
  ) {
    if (sharedBudget) {
      this.memoryBudget = sharedBudget;
      this.budget = budget !== undefined ? Math.min(budget, sharedBudget.maxBytes) : sharedBudget.maxBytes;
    } else if (budget === undefined) {
      this.memoryBudget = sharedResultMemoryBudget;
      this.budget = sharedResultMemoryBudget.maxBytes;
    } else {
      this.memoryBudget = new ResultMemoryBudget(budget, MAX_ENTRIES);
      this.budget = budget;
    }
  }

  get retainedBytes() {
    return this.bytes;
  }

  get scopeId() {
    return this.viewer;
  }

  private dropQueued() {
    this.queued?.reject(new Error('结果帧请求已过期。'));
    this.queued = undefined;
  }

  private resetMaskAbort() {
    this.maskAbortController.abort();
    this.maskAbortController = new AbortController();
  }

  cancel() {
    this.generation++;
    this.dropQueued();
    for (const task of this.pending.values()) {
      task.stale = true;
      task.controller.abort();
    }
    this.pending.clear();
    this.declined.clear();
    this.resetMaskAbort();
    this.memoryBudget.cancelScope(this.viewer);
    this.api.releaseFrames?.(this.viewer);
  }

  clear() {
    this.cancel();
    this.previous = '';
    this.current = '';
    this.cache.clear();
    this.bytes = 0;
    this.memoryBudget.clearScope(this.viewer, false);
  }

  async verify(path: string) {
    if (!this.api.verifyFrame || this.jobId === undefined) return;
    const valid = await this.api.verifyFrame(this.directory, this.session, {
      source_path: path, job_id: this.jobId, manifest_revision: this.revision,
    });
    if (!valid) throw new Error('结果帧作业、版本或路径不匹配。');
  }

  private protectedKeys(protectCurrent: boolean, neighbor?: string): Set<string> {
    const keys = new Set<string>();
    if (neighbor) keys.add(neighbor);
    if (protectCurrent) {
      if (this.current) keys.add(this.current);
      if (this.previous && this.pending.has(this.current)) keys.add(this.previous);
    }
    return keys;
  }

  private trim(needed: number, protectCurrent: boolean, neighbor?: string) {
    const protectedSet = this.protectedKeys(protectCurrent, neighbor);
    const callerPriority = protectCurrent
      ? RESULT_CACHE_PRIORITY.PREFETCH
      : RESULT_CACHE_PRIORITY.CURRENT_FRAME;
    // Evict through the unified memory budget (lowest priority first: inactive cases -> history -> prefetch),
    // never allowing speculative prefetch trims to evict higher-priority VISIBLE_PHASE / CURRENT_FRAME entries.
    this.memoryBudget.evictFor(needed, {
      protectedKeys: protectedSet,
      maxPriorityToEvict: callerPriority,
      callerPriority,
      targetScope: this.viewer,
      scopeCapBytes: this.budget,
    });
    for (const [key, entry] of this.cache) {
      if (this.bytes + needed <= this.budget && this.cache.size < MAX_ENTRIES) break;
      if (protectedSet.has(key)) continue;
      const entryPrio = this.memoryBudget.getPriority(key);
      if (entryPrio !== undefined && entryPrio > callerPriority) continue;
      this.cache.delete(key);
      this.bytes = Math.max(0, this.bytes - entry.bytes);
      this.memoryBudget.delete(key);
    }
  }

  private insertCacheEntry(
    key: string,
    entry: { path: string; frame: T; bytes: number; estimate: number },
    isCurrent: boolean
  ): boolean {
    const priority = isCurrent
      ? RESULT_CACHE_PRIORITY.CURRENT_FRAME
      : RESULT_CACHE_PRIORITY.PREFETCH;
    const protectedSet = this.protectedKeys(!isCurrent);
    if (isCurrent) {
      this.memoryBudget.setActiveScope(this.viewer);
      this.memoryBudget.demoteScope(this.viewer, RESULT_CACHE_PRIORITY.HISTORY, key);
    }
    const admitted = this.memoryBudget.put(key, entry.frame, {
      scope: this.viewer,
      kind: 'frame',
      bytes: entry.bytes,
      priority,
      protectedKeys: protectedSet,
      onEvict: () => {
        if (this.cache.get(key) === entry) {
          this.cache.delete(key);
          this.bytes = Math.max(0, this.bytes - entry.bytes);
        }
      },
    });
    if (!admitted) return false;
    const prev = this.cache.get(key);
    if (prev) {
      this.bytes = Math.max(0, this.bytes - prev.bytes);
    }
    this.cache.set(key, entry);
    this.bytes += entry.bytes;
    return true;
  }

  private identity() {
    return this.jobId === undefined && this.revision === undefined
      ? {} : { job_id: this.jobId, manifest_revision: this.revision };
  }

  private keyOf(path: string, fields: FrameFields | undefined) {
    return buildResultFrameKey({
      scope: this.viewer,
      job_id: this.jobId,
      manifest_revision: this.revision,
      source_path: path,
      phase_fields: fields,
    });
  }

  private windowAnchor() {
    const cached = this.cache.get(this.current);
    if (cached) return cached;
    const previous = this.cache.get(this.previous);
    if (this.pending.get(this.current)?.prefetch && previous && previous.estimate * 4 <= this.budget)
      return previous;
    return undefined;
  }

  prefetch(path: string, fields: FrameFields | undefined, following?: string) {
    // An already queued or cached neighbor needs no additional work. Every
    // foreground cache hit still performs the authoritative index check.
    const key = this.keyOf(path, fields);
    const current = this.windowAnchor();
    if (this.declined.has(key)) return;
    const pair = following && current && current.estimate * 3 <= this.budget;
    const cached = this.cache.get(key);
    if (cached) {
      this.cache.delete(key);
      this.cache.set(key, cached);
      this.memoryBudget.setPriority(key, RESULT_CACHE_PRIORITY.PREFETCH);
    } else if (!this.pending.has(key)) {
      void this.load(path, fields, true, !!pair).catch(() => undefined);
    }
    if (!pair || !following) return;
    const followingKey = this.keyOf(following, fields);
    if (this.cache.has(followingKey) || this.pending.has(followingKey)) return;
    // For an already cached neighbor reserve only one more packet. Protect
    // both the foreground and that neighbor when topology sizes vary.
    if (cached && cached.bytes + current.bytes + current.estimate > this.budget) return;
    void this.load(following, fields, true, !cached, cached ? key : undefined).catch(() => undefined);
  }

  async load(
    path: string,
    fields: FrameFields | undefined,
    prefetch = false,
    pipeline = false,
    neighbor?: string,
    externalSignal?: AbortSignal
  ): Promise<T> {
    if (externalSignal?.aborted) throw new Error('结果帧请求已过期。');
    const identity = this.identity();
    if (!validFrameIdentity(identity)) throw new Error('结果帧身份不完整。');
    const key = this.keyOf(path, fields);
    if (!prefetch) {
      this.memoryBudget.setActiveScope(this.viewer);
      const retry = this.declined.delete(key);
      if ((retry || this.current !== key) && !this.pending.has(key) && !this.cache.has(key)) {
        // Keep the active worker warm. Discard unstarted speculative work
        // immediately, even while another renderer reply is in transit.
        if (this.pending.size > 1 || (retry && this.pending.size)) this.api.prunePrefetch?.(this.viewer);
        for (const task of this.pending.values()) {
          task.stale = true;
          task.controller.abort();
        }
      }
      if (this.current !== key) {
        if (this.current) {
          this.memoryBudget.setPriority(this.current, RESULT_CACHE_PRIORITY.HISTORY);
        }
        this.previous = this.current;
      }
      this.current = key;
      this.dropQueued();
    }
    // Reuse a cached frame for the same source path whenever every selected
    // field is already resident (including geometry-only `'position'` requests
    // and rigid-only solid slots).
    if (fields && !this.cache.has(key)) {
      for (const [oldKey, entry] of this.cache) {
        const phases = entry.frame.phases;
        if (entry.path !== path || !phases) continue;
        if (
          Object.values(phases).every((phase) => {
            if (!phase) return true;
            const slot = phase.phase === 'rigid' && !phases.solid ? 'solid' : phase.phase;
            const requested = fields[slot];
            if (requested === 'position') return true;
            return phase.fields.some(({ key }) => key === requested) &&
              phase.cloud.fields[requested]?.length === phase.cloud.count;
          })
        ) {
          this.cache.delete(oldKey);
          this.bytes = Math.max(0, this.bytes - entry.bytes);
          this.memoryBudget.delete(oldKey);
          this.insertCacheEntry(key, entry, !prefetch);
          break;
        }
      }
    }
    const hit = this.cache.get(key);
    if (hit) {
      const generation = this.generation;
      if (this.api.verifyFrame && this.jobId) {
        try {
          await this.verify(path);
        } catch (error) {
          if (this.cache.get(key) === hit) {
            this.cache.delete(key);
            this.bytes = Math.max(0, this.bytes - hit.bytes);
            this.memoryBudget.delete(key);
          }
          throw error;
        }
      }
      if (
        externalSignal?.aborted ||
        generation !== this.generation ||
        this.cache.get(key) !== hit ||
        (!prefetch && key !== this.current)
      ) {
        throw new Error('结果帧请求已过期。');
      }
      this.cache.delete(key);
      this.cache.set(key, hit);
      if (!prefetch) {
        this.memoryBudget.demoteScope(this.viewer, RESULT_CACHE_PRIORITY.HISTORY, key);
        this.memoryBudget.setPriority(key, RESULT_CACHE_PRIORITY.CURRENT_FRAME);
      } else {
        this.memoryBudget.setPriority(key, RESULT_CACHE_PRIORITY.PREFETCH);
      }
      return hit.frame;
    }
    const pending = this.pending.get(key);
    if (pending && !pending.stale) {
      try {
        return await pending.promise;
      } catch (error) {
        // Topology may grow between frames. A promoted speculative request
        // may retry only a declared budget miss with the foreground allowance.
        if (!prefetch && pending.prefetch && this.current === key && error instanceof PrefetchLimit &&
            this.declined.has(key))
          return this.load(path, fields, false, false, undefined, externalSignal);
        throw error;
      }
    }
    // One replaceable seek behind the bounded window. A seek must never tear
    // down a warm worker. Explicit close/cancel still aborts immediately.
    if (!prefetch && this.pending.size) {
      return new Promise<T>((resolve, reject) => {
        const onAbort = () => {
          if (this.queued?.reject === reject) {
            this.queued = undefined;
          }
          reject(new Error('结果帧请求已过期。'));
        };
        externalSignal?.addEventListener('abort', onAbort, { once: true });
        this.queued = {
          start: () => {
            externalSignal?.removeEventListener('abort', onAbort);
            resolve(this.load(path, fields, false, false, undefined, externalSignal));
          },
          reject: (err) => {
            externalSignal?.removeEventListener('abort', onAbort);
            reject(err);
          },
        };
      });
    }
    const current = this.windowAnchor();
    let limit: number | undefined;
    if (prefetch) {
      const promoted = this.pending.has(this.current);
      const slots = pipeline && current && current.estimate * 3 <= this.budget ? 2 + Number(promoted) : 1;
      if (!current || this.pending.size >= slots || current.bytes + current.estimate > this.budget ||
          this.queued || pending || this.declined.has(key)) throw new Error('预取预算不足。');
      let reserved = 0;
      for (const task of this.pending.values()) {
        if (!task.prefetch || task.stale) throw new Error('预取已过期。');
        reserved += task.reserved;
      }
      const count = slots - this.pending.size;
      // Budget the whole wire packet, with room for varying metadata and
      // payloads. A cached neighbor still occupies a slot in the window.
      const width = current.estimate * 4 <= this.budget ? 4 : current.estimate * 3 <= this.budget ? 3 : 2;
      const share = Math.floor(this.budget / width);
      this.trim(reserved + share * count, true, neighbor);
      limit = Math.floor((this.budget - this.bytes - reserved) / count);
      if ((pipeline || neighbor) && width === 4) limit = Math.min(limit, share);
      if (limit < current.estimate) throw new Error('预取预算不足。');
    } else if (current) this.trim(current.bytes, false);

    const controller = new AbortController();
    const onExternalAbort = () => {
      const task = this.pending.get(key);
      if (task && task.controller === controller) {
        task.stale = true;
      }
      controller.abort();
    };
    externalSignal?.addEventListener('abort', onExternalAbort, { once: true });

    const obsolete = () => {
      const task = this.pending.get(key);
      return (
        controller.signal.aborted ||
        task?.promise !== promise ||
        task.stale ||
        (key !== this.current && (!prefetch || !!this.queued))
      );
    };
    const promise = this.api
      .request(this.directory, this.session, {
        action: 'get_result_frame',
        source_path: path,
        viewer: this.viewer,
        ...identity,
        phase_fields: fields,
        include_grid: false,
        prefetch,
        max_packet_bytes: limit,
      })
      .then(async (reply) => {
        if (obsolete()) {
          throw new Error('结果帧请求已过期。');
        }
        if (!reply.ok) {
          if (prefetch && reply.error.code === 'result_too_large')
            throw new PrefetchLimit(reply.error.message);
          throw new Error(reply.error.message);
        }
        if (!('result_frame' in reply.result)) throw new Error('Expected a result frame.');
        assertFrameMatches({ ...identity, source_path: path }, reply.result.result_frame);
        if (this.api.verifyFrame && this.jobId) {
          await this.verify(path);
          if (obsolete()) {
            throw new Error('结果帧请求已过期。');
          }
        }
        const hydrated = hydrateBinaryViews(reply);
        if (!hydrated.ok || !('result_frame' in hydrated.result))
          throw new Error('Expected a result frame.');
        const frame = this.decode(hydrated.result.result_frame);
        const bytes = frameBytes(frame, reply.binaryMetadataBytes);
        if (limit !== undefined && bytes > limit) throw new PrefetchLimit('预取预算不足。');
        if (bytes <= this.budget) {
          this.trim(bytes, key !== this.current);
          if (this.bytes + bytes <= this.budget) {
            const wire = reply.binary
              ? MPB1_HEADER_BYTES + (reply.binaryMetadataBytes ?? 0) + reply.binary.byteLength
              : 0;
            this.insertCacheEntry(
              key,
              { path, frame, bytes, estimate: Math.max(bytes, wire) },
              key === this.current
            );
          }
        }
        // Precompute finite-value masks off the main thread for future setField calls.
        void scheduleFrameFieldValidityPrecompute(frame, this.maskAbortController.signal);
        return frame;
      })
      .catch((error) => {
        // Don't keep probing the same refused packet on successive draws.
        // Promotion prunes speculative work, but waits for its reservations
        // to settle before requesting the larger foreground allowance.
        if (error instanceof PrefetchLimit && !obsolete()) {
          if (this.declined.size >= MAX_ENTRIES) this.declined.clear();
          this.declined.add(key);
        }
        throw error;
      })
      .finally(() => {
        externalSignal?.removeEventListener('abort', onExternalAbort);
        if (this.pending.get(key)?.promise !== promise) return;
        this.pending.delete(key);
        if (this.pending.size) return;
        const next = this.queued;
        this.queued = undefined;
        next?.start();
      });
    this.pending.set(key, { prefetch, promise, reserved: limit ?? 0, stale: false, controller });
    return promise;
  }
}
