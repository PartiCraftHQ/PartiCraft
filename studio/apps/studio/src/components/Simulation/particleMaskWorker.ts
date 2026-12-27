import { computeFieldValidity, type PointCloudFieldValidity } from './particleMask';
import type { PointCloud } from './pointCloud';
import type { ParticleFrame } from './simulationClient';
import { sharedResultMemoryBudget } from './resultMemoryBudget';

const WORKER_MIN_PARTICLE_COUNT = 4096;

interface MaskWorkerResponse {
  id: number;
  mask: 'empty' | 'full' | 'mixed';
  finiteCount: number;
  range?: [number, number];
  sanitized?: ArrayBuffer;
  present?: ArrayBuffer;
}

const WORKER_SOURCE = `
self.onmessage = function(ev) {
  const { id, buffer, activeCount } = ev.data;
  const values = new Float32Array(buffer);
  const count = Math.max(0, Math.min(activeCount, values.length));
  if (count === 0) {
    self.postMessage({ id, mask: 'empty', finiteCount: 0 });
    return;
  }
  let firstNonFinite = -1;
  let min = Infinity;
  let max = -Infinity;
  for (let i = 0; i < count; i++) {
    const v = values[i];
    if (Number.isFinite(v)) {
      if (v < min) min = v;
      if (v > max) max = v;
    } else {
      firstNonFinite = i;
      break;
    }
  }
  if (firstNonFinite === -1) {
    self.postMessage({ id, mask: 'full', finiteCount: count, range: [min, max] });
    return;
  }
  const sanitized = new Float32Array(count);
  const present = new Uint8Array(count);
  let finiteCount = firstNonFinite;
  for (let i = 0; i < firstNonFinite; i++) {
    sanitized[i] = values[i];
    present[i] = 1;
  }
  for (let i = firstNonFinite + 1; i < count; i++) {
    const v = values[i];
    if (Number.isFinite(v)) {
      sanitized[i] = v;
      present[i] = 1;
      finiteCount += 1;
      if (v < min) min = v;
      if (v > max) max = v;
    }
  }
  if (finiteCount === 0) {
    self.postMessage({ id, mask: 'empty', finiteCount: 0 });
    return;
  }
  self.postMessage(
    {
      id,
      mask: 'mixed',
      finiteCount,
      range: [min, max],
      sanitized: sanitized.buffer,
      present: present.buffer,
    },
    [sanitized.buffer, present.buffer]
  );
};
`;

class ParticleMaskWorkerRunner {
  private worker: Worker | null = null;
  private workerUrl: string | null = null;
  private workerFailed = false;
  private nextId = 1;
  private readonly pending = new Map<
    number,
    { resolve: (value: PointCloudFieldValidity) => void; reject: (reason?: unknown) => void }
  >();

  private ensureWorker(): Worker | null {
    if (this.workerFailed) return null;
    if (this.worker) return this.worker;
    if (typeof Worker === 'undefined' || typeof Blob === 'undefined' || typeof URL === 'undefined' || typeof URL.createObjectURL !== 'function') {
      this.workerFailed = true;
      return null;
    }
    try {
      const blob = new Blob([WORKER_SOURCE], { type: 'application/javascript' });
      const url = URL.createObjectURL(blob);
      const worker = new Worker(url);
      worker.onmessage = (event: MessageEvent<MaskWorkerResponse>) => {
        const data = event.data;
        const job = this.pending.get(data.id);
        if (!job) return;
        this.pending.delete(data.id);
        const validity: PointCloudFieldValidity = {
          mask: data.mask,
          finiteCount: data.finiteCount,
          range: data.range,
          ...(data.sanitized ? { sanitized: new Float32Array(data.sanitized) } : {}),
          ...(data.present ? { present: new Uint8Array(data.present) } : {}),
        };
        job.resolve(validity);
      };
      worker.onerror = () => {
        this.dispose(new Error('粒子掩码工作线程不可用。'));
        this.workerFailed = true;
      };
      this.workerUrl = url;
      this.worker = worker;
      return worker;
    } catch {
      this.workerFailed = true;
      return null;
    }
  }

  compute(
    values: Float32Array,
    activeCount: number,
    signal?: AbortSignal
  ): Promise<PointCloudFieldValidity> {
    if (signal?.aborted) {
      return Promise.reject(new DOMException('Aborted', 'AbortError'));
    }
    const worker = activeCount >= WORKER_MIN_PARTICLE_COUNT ? this.ensureWorker() : null;
    if (!worker) {
      return Promise.resolve(computeFieldValidity(values, activeCount));
    }
    const id = this.nextId++;
    // Copy the active slice so we never detach or mutate the frame cache's shared MPB1 ArrayBuffer.
    const copy = values.slice(0, activeCount);
    return new Promise<PointCloudFieldValidity>((resolve, reject) => {
      const onAbort = () => {
        this.pending.delete(id);
        reject(new DOMException('Aborted', 'AbortError'));
      };
      signal?.addEventListener('abort', onAbort, { once: true });
      this.pending.set(id, {
        resolve: (result) => {
          signal?.removeEventListener('abort', onAbort);
          resolve(result);
        },
        reject: (err) => {
          signal?.removeEventListener('abort', onAbort);
          reject(err);
        },
      });
      worker.postMessage({ id, buffer: copy.buffer, activeCount }, [copy.buffer]);
    });
  }

  dispose(reason?: unknown): void {
    if (this.worker) {
      this.worker.terminate();
      this.worker = null;
    }
    if (this.workerUrl && typeof URL !== 'undefined' && typeof URL.revokeObjectURL === 'function') {
      URL.revokeObjectURL(this.workerUrl);
      this.workerUrl = null;
    }
    for (const job of this.pending.values()) {
      job.reject(reason ?? new DOMException('Aborted', 'AbortError'));
    }
    this.pending.clear();
  }
}

const sharedMaskWorker = new ParticleMaskWorkerRunner();

/**
 * Asynchronously precompute finite-value masks for all scalar columns in a PointCloud
 * on the background Worker (falling back synchronously for small clouds or non-Worker environments).
 */
export async function precomputePointCloudFieldValidity(
  cloud: PointCloud | undefined,
  signal?: AbortSignal
): Promise<void> {
  if (!cloud || cloud.count <= 0) return;
  const keys = Object.keys(cloud.fields ?? {});
  if (!keys.length) return;
  if (!cloud.fieldValidity) {
    cloud.fieldValidity = Object.create(null) as Record<string, PointCloudFieldValidity>;
  }
  const masks = cloud.fieldValidity;
  const count = cloud.count;
  for (const key of keys) {
    if (signal?.aborted) return;
    const values = cloud.fields[key];
    if (!values || values.length < count) continue;
    const previous = masks[key];
    if (previous && (!previous.source || previous.source === values)) continue;
    let validity: PointCloudFieldValidity;
    try {
      validity = await sharedMaskWorker.compute(values, count, signal);
    } catch {
      // Aborted or worker unavailable; ParticleCloudLayer computes lazily on demand.
      return;
    }
    if (signal?.aborted || cloud.count !== count || cloud.fieldValidity !== masks) return;
    // A foreground setField or a second reader may have won the race.
    if (cloud.fields[key] !== values || masks[key] !== previous) continue;
    validity.source = values;
    masks[key] = validity;
    if (validity.mask === 'mixed' || previous?.mask === 'mixed') {
      sharedResultMemoryBudget.refreshFieldValidity(masks);
    }
  }
}

/** Precompute finite-value masks across all clouds/phases of a decoded ParticleFrame. */
export function scheduleFrameFieldValidityPrecompute(
  frame: ParticleFrame,
  signal?: AbortSignal
): Promise<void> {
  const clouds = new Set<PointCloud>();
  if (frame.cloud && frame.cloud.count > 0) clouds.add(frame.cloud);
  if (frame.phases) {
    for (const phase of Object.values(frame.phases)) {
      if (phase?.cloud && phase.cloud.count > 0 && !phase.cloud.triangles?.length) {
        clouds.add(phase.cloud);
      }
    }
  }
  return Promise.all(Array.from(clouds, (c) => precomputePointCloudFieldValidity(c, signal))).then(() => undefined);
}

export function disposeParticleMaskWorker(): void {
  sharedMaskWorker.dispose();
}
