import { BufferAttribute, BufferGeometry, LineBasicMaterial, LineSegments, Sphere, Vector2 } from 'three';

const fullCoverageDiameterPx = 320;
const nearOpacity = 0.88;

// WebGL often clamps native lines to one pixel. Scale their coverage instead.
// Each draw needs its own material so consecutive rigids upload distinct opacity uniforms.
export function createCadEdgeMaterial() {
  const material = new LineBasicMaterial({ color: 0x000000, transparent: true, opacity: nearOpacity });
  const sphere = new Sphere();
  const size = new Vector2();
  material.onBeforeRender = (renderer, _scene, camera, geometry, object) => {
    // Frustum culling caches this sphere, including after asynchronous edge replacement.
    if (!geometry.boundingSphere) geometry.computeBoundingSphere();
    sphere.copy(geometry.boundingSphere!).applyMatrix4(object.modelViewMatrix);
    const projection = camera.projectionMatrix.elements;
    const w = projection[11] * sphere.center.z + projection[15];
    // Logical pixels keep coverage stable across DPR changes and capture supersampling.
    const diameter = w > 0
      ? (sphere.radius * projection[5] * renderer.getSize(size).y) / w
      : fullCoverageDiameterPx;
    material.opacity = nearOpacity * Math.min(1, diameter / fullCoverageDiameterPx);
  };
  return material;
}

type Job = { source: BufferGeometry; target: LineSegments; key?: string };

// One queue per viewport. Only the primary mesh uses visibility keys, scoped to replace().
export class CadEdges {
  private jobs = new Map<LineSegments, Job>();
  private cache = new Map<string, Float32Array>();
  private worker?: Worker;
  private frame?: number;
  private enabled = false;

  constructor(private invalidate: () => void) {}

  add(source: BufferGeometry, target: LineSegments, key?: string) {
    this.remove(target);
    target.geometry.dispose();
    target.geometry = new BufferGeometry();
    target.visible = this.enabled;
    const cached = key === undefined ? undefined : this.cache.get(key);
    if (cached) {
      target.geometry.setAttribute('position', new BufferAttribute(cached, 3));
      return;
    }
    this.jobs.set(target, { source, target, key });
    this.schedule();
  }

  remove(target: LineSegments) {
    if (this.jobs.keys().next().value === target) this.stop();
    this.jobs.delete(target);
    this.schedule();
  }

  show(enabled: boolean) {
    this.enabled = enabled;
    if (!enabled) this.stop();
    else this.schedule();
  }

  clear() {
    this.stop();
    this.jobs.clear();
    this.cache.clear();
  }

  private stop() {
    if (this.frame !== undefined) cancelAnimationFrame(this.frame);
    this.frame = undefined;
    this.worker?.terminate();
    this.worker = undefined;
  }

  private schedule() {
    if (!this.enabled || this.worker || this.frame !== undefined || !this.jobs.size) return;
    this.frame = requestAnimationFrame(() => {
      this.frame = undefined;
      const job = this.jobs.values().next().value;
      if (job) this.start(job);
    });
  }

  private start({ source, target, key }: Job) {
    const fail = (error: unknown) => {
      console.warn('CAD feature edges unavailable', error);
      this.remove(target);
    };
    try {
      const worker = new Worker(new URL('./cadEdges.worker.ts', import.meta.url), { type: 'module' });
      this.worker = worker;
      worker.onerror = worker.onmessageerror = (error: Event) => {
        if (this.worker === worker) fail(error);
      };
      worker.onmessage = ({ data }: MessageEvent<Float32Array>) => {
        if (this.worker !== worker) return;
        // Empty placeholders may already have a cached empty bounding sphere.
        target.geometry.boundingSphere = null;
        target.geometry.setAttribute('position', new BufferAttribute(data, 3));
        if (key !== undefined && data.byteLength <= 16 * 1024 * 1024) {
          if (this.cache.size >= 3) this.cache.delete(this.cache.keys().next().value!);
          this.cache.set(key, data);
        }
        this.remove(target);
        this.invalidate();
      };
      // Structured clone once. The renderer still owns both live picking buffers.
      worker.postMessage({ positions: source.getAttribute('position').array, indices: source.index!.array });
    } catch (error) {
      fail(error);
    }
  }
}
