import { expect, it, vi } from 'vitest';
import { stableParticleFrame } from './resultParticles';
import { cloudFromPoints, ParticleCloudLayer } from './ParticleCloudLayer';

function cloud(scale: number, n = 30) {
  return cloudFromPoints(
    Array.from({ length: n }, (_, i) => ({ particle_id: i, position: [i * scale, 0, 0] }))
  );
}
it('loads the initial radius even when opening the last frame and draws all points', async () => {
  const load = vi.fn(async (index: number) => cloud(index ? 20 : 1));
  const last = await stableParticleFrame('test-job:last', 10, load);
  expect(load.mock.calls.map((c) => c[0])).toEqual([0, 10]);
  const first = await stableParticleFrame('test-job:last', 0, load);
  expect(last.particle_radius).toBe(first.particle_radius);
  const layer = new ParticleCloudLayer(last.cloud!, last.particle_radius);
  expect(layer.mesh.geometry.drawRange.count).toBe(30);
  layer.mesh.geometry.dispose();
  for (const material of [layer.mesh.material].flat()) material.dispose();
});
it('accepts sampled initial and later frames with their real draw and source counts', async () => {
  const load = vi.fn(async (i: number) => ({
    ...cloud(i ? 20 : 1),
    totalCount: i ? 200 : 100,
    sampled: true,
  }));
  const first = await stableParticleFrame('test-job:sampled', 0, load);
  const next = await stableParticleFrame('test-job:sampled', 1, load);
  expect(next.cloud?.count).toBe(30);
  expect(next.total_points).toBe(200);
  expect(next.cloud?.sampled).toBe(true);
  expect(next.particle_radius).toBe(first.particle_radius);
  expect(load.mock.calls.map(([i]) => i)).toEqual([0, 1]);
});
it('keeps unknown source counts unknown and opens a populated frame after an empty initial phase', async () => {
  const next = await stableParticleFrame('test-job:empty-initial', 1, async (i) => ({
    ...cloud(1, i ? 20 : 0),
    bounds: [
      [0, 0, 0],
      [1, 1, 1],
    ],
    totalCount: null,
    sampled: true,
  }));
  expect(next.cloud?.count).toBe(20);
  expect(next.total_points).toBeUndefined();
  expect(next.particle_radius).toBeGreaterThan(0);
});
it('never fabricates particles if an outlet really changes the source population', async () => {
  const first = await stableParticleFrame('test-job:outlet', 0, async () => cloud(1));
  const next = await stableParticleFrame('test-job:outlet', 1, async () => cloud(5, 20));
  expect(next.total_points).toBe(20);
  expect(next.particle_radius).toBe(first.particle_radius);
});
