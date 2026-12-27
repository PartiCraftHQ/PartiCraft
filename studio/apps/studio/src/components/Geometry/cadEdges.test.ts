import { afterEach, expect, it, vi } from 'vitest';
import { BufferAttribute, BufferGeometry, LineSegments } from 'three';
import * as THREE from 'three';
import { CadEdges, createCadEdgeMaterial } from './cadEdges';

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

it('defers hidden edges, cancels obsolete work and reuses only matching visibility', () => {
  vi.useFakeTimers();
  const workers: FakeWorker[] = [];
  class FakeWorker {
    constructor() { workers.push(this); }
    terminate = vi.fn();
    postMessage = vi.fn();
    onmessage!: (event: { data: Float32Array }) => void;
  }
  vi.stubGlobal('Worker', FakeWorker);
  const queue = new CadEdges(vi.fn());
  const lines = new LineSegments();
  const source = new BufferGeometry();
  source.setAttribute('position', new BufferAttribute(new Float32Array(9), 3));
  source.setIndex([0, 1, 2]);
  queue.add(source, lines, 'all');
  vi.advanceTimersByTime(30);
  expect(workers).toHaveLength(0);
  queue.show(true);
  vi.advanceTimersByTime(30);
  queue.add(source, lines, 'filtered');
  expect(workers[0].terminate).toHaveBeenCalled();
  vi.advanceTimersByTime(30);
  const data = new Float32Array(6);
  workers[0].onmessage({ data });
  expect(lines.geometry.getAttribute('position')).toBeUndefined();
  workers[1].onmessage({ data });
  queue.add(source, lines, 'all');
  queue.add(source, lines, 'filtered');
  vi.advanceTimersByTime(30);
  expect(workers).toHaveLength(2);
  expect(lines.geometry.getAttribute('position').array).toBe(data);
  queue.clear();
  queue.add(source, lines, 'filtered');
  vi.advanceTimersByTime(30);
  expect(workers).toHaveLength(3);
  queue.clear();
  expect(workers[2].terminate).toHaveBeenCalled();
});

it('scales coverage by projected diameter and restores near edges without rebuilding geometry', () => {
  const material = createCadEdgeMaterial();
  const geometry = new BufferGeometry();
  geometry.setAttribute('position', new BufferAttribute(new Float32Array([-1, 0, 0, 1, 0, 0]), 3));
  const lines = new LineSegments(geometry, material);
  const compute = vi.spyOn(geometry, 'computeBoundingSphere');
  const draw = (camera: THREE.Camera, depth: number, height = 640) => {
    lines.modelViewMatrix.makeTranslation(0, 0, -depth);
    const renderer = { getSize: (size: THREE.Vector2) => size.set(height, height) };
    material.onBeforeRender(
      renderer as THREE.WebGLRenderer, new THREE.Scene(), camera, geometry, lines, new THREE.Group()
    );
    return material.opacity;
  };
  const perspective = new THREE.PerspectiveCamera(90, 1);
  expect(draw(perspective, 1)).toBe(0.88);
  expect(draw(perspective, 4)).toBeCloseTo(0.44);
  expect(draw(perspective, 4, 320)).toBeCloseTo(0.22);
  const ortho = new THREE.OrthographicCamera(-4, 4, 4, -4);
  expect(draw(ortho, 100)).toBeCloseTo(0.44);
  ortho.zoom = 4;
  ortho.updateProjectionMatrix();
  expect(draw(ortho, 100)).toBe(0.88);
  expect(compute).toHaveBeenCalledTimes(1);
});
