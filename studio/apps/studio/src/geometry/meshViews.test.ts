import { it, expect } from 'vitest';
import { unpackMesh } from './meshViews';
it('keeps double precision and maps faces and instances by triangle', () => {
  const buffer = new ArrayBuffer(92);
  new Float64Array(buffer, 0, 9)[0] = 1.000000000001;
  new Uint32Array(buffer, 72).set([0, 1, 2, 1, 0]);
  const meta = {
    vertices_f64: { byte_offset: 0, count: 9 },
    triangles_u32: { byte_offset: 72, count: 3 },
    triangle_face_indices_u32: { byte_offset: 84, count: 1 },
    face_id_table: ['other', 'face'],
    triangle_instance_indices_u32: { byte_offset: 88, count: 1 },
    instance_id_table: ['part'],
  };
  const mesh = unpackMesh(meta, buffer);
  expect(mesh.vertices[0][0]).toBe(1.000000000001);
  expect(mesh.face_ids[0]).toBe('face');
  expect(mesh.instance_ids?.every((id) => id === 'part')).toBe(true);
  expect(() => unpackMesh(meta, buffer.slice(0, 91))).toThrow();
  new Uint32Array(buffer, 84)[0] = 2;
  expect(() => unpackMesh(meta, buffer)).toThrow();
});
