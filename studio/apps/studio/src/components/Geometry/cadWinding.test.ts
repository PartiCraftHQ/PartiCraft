import { expect, it } from 'vitest';
import { orientClosedInstances } from './cadWinding';

const inward = [0, 1, 2, 0, 3, 1, 0, 2, 3, 3, 2, 1];
const points = [[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1]];

it.each([
  inward.slice(3),
  [...inward, 0, 1, 2],
  [...inward.slice(0, 9), 3, 1, 2],
  [...inward, ...inward.map((i) => i + 4)],
  [...inward].reverse(),
])('leaves ambiguous, open, multi-shell and outward meshes unchanged (%#)', (...raw) => {
  const vertices = [...points, ...points.map((v) => v.map((c) => c + 2))];
  const indices = new Uint32Array(raw);
  orientClosedInstances({
    vertices, triangles: [], face_ids: [], instance_ids: Array(raw.length / 3).fill('solid'),
  }, new Float32Array(vertices.flat()), indices);
  expect(Array.from(indices)).toEqual(raw);
});

it('recognizes duplicated seam vertices in a packed assembly', () => {
  const xyz = new Float64Array(inward.flatMap((i) => points[i]));
  const indices = Uint32Array.from(inward, (_, i) => i);
  orientClosedInstances({
    vertices: [], triangles: [], face_ids: [], xyz,
    instances: { keys: new Uint32Array(4), table: ['solid'] },
  }, new Float32Array(xyz), indices);
  expect(Array.from(indices)).toEqual([0, 2, 1, 3, 5, 4, 6, 8, 7, 9, 11, 10]);
});
