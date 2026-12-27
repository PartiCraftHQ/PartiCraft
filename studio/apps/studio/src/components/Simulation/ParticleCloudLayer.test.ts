import { expect, it } from 'vitest';
import { ParticleCloudLayer } from './ParticleCloudLayer';
import { buildStratifiedPointIndex, DEFAULT_MAX_STRATIFIED_INDEX_COUNT } from './interactiveLod';

it('reuses one bounded interactive EBO across growth, shrink, empty and full-detail draws', () => {
  const positions = new Float32Array(180_200 * 3);
  const ids = new Uint32Array(180_200);
  const cloud = (n: number) => ({
    positions: positions.subarray(0, n * 3), ids: ids.subarray(0, n),
    count: n, totalCount: n, bounds: [[0, 0, 0], [1, 1, 1]], fields: {}, ranges: {},
  });
  const layer = new ParticleCloudLayer(cloud(179_800), 0.02);
  layer.setInteractiveDetail(4_000);
  const index = layer.mesh.geometry.getIndex()!;
  const buffer = index.array;
  expect(buffer.byteLength).toBe(DEFAULT_MAX_STRATIFIED_INDEX_COUNT * 4);
  for (const n of [180_200, 179_800, 180_200, 6_123, 0, 35_100]) {
    expect(layer.updateCloud(cloud(n))).toBe(true);
    const geometry = layer.mesh.geometry;
    expect(geometry.drawRange.count).toBe(Math.min(n, 4_000));
    if (!n) continue;
    expect(geometry.getIndex()).toBe(index);
    expect(index.array).toBe(buffer);
    const reference = buildStratifiedPointIndex(n);
    expect(index.count).toBe(reference.length);
    expect(index.updateRanges).toEqual([{ start: 0, count: reference.length }]);
    expect(Buffer.from(buffer.buffer, 0, reference.byteLength).equals(Buffer.from(reference.buffer))).toBe(true);
  }
  layer.setInteractiveDetail(null);
  expect(layer.mesh.geometry.getIndex()).toBeNull();
  expect(layer.mesh.geometry.drawRange.count).toBe(35_100);
  const geometry = layer.mesh.geometry;
  let attached = false;
  geometry.addEventListener('dispose', () => { attached = geometry.index === index; });
  geometry.dispose();
  expect(attached).toBe(true);
});
