// Preserve indexed access for legacy statistics and rigid previews without
// allocating a nested mesh. The viewport reads the packed buffers directly.
export function indexed<T>(length: number, read: (i: number) => T): T[] {
  const index = (key: PropertyKey) =>
    typeof key === 'string' &&
    Number.isInteger(+key) &&
    +key >= 0 &&
    +key < length &&
    String(+key) === key;
  return new Proxy(new Array<T>(length), {
    get(a, k, r) {
      if (k === Symbol.iterator)
        return function* () {
          for (let i = 0; i < length; i++) yield read(i);
        };
      return index(k) ? read(Number(k)) : Reflect.get(a, k, r);
    },
    has: (a, k) => index(k) || Reflect.has(a, k),
  });
}

export function unpackMesh(metadata: unknown, buffer: ArrayBuffer) {
  const views = metadata as Record<string, unknown>;
  let offset = 0;
  function take(name: string, width: number) {
    const d = views[name] as { byte_offset: number; count: number };
    if (!d || d.byte_offset !== offset || !Number.isSafeInteger(d.count) || d.count < 0)
      throw new Error('Invalid CAD descriptor');
    offset += d.count * width;
    if (offset > buffer.byteLength) throw new Error('Truncated CAD buffer');
    return [buffer, d.byte_offset, d.count] as const;
  }
  const xyz = new Float64Array(...take('vertices_f64', 8));
  const indices = new Uint32Array(...take('triangles_u32', 4));
  if (
    xyz.length % 3 ||
    indices.length % 3 ||
    indices.some((i) => i >= xyz.length / 3) ||
    !xyz.every(Number.isFinite)
  )
    throw new Error('Invalid CAD mesh');
  function ids(kind: string) {
    const table = views[kind + '_id_table'];
    const keys = new Uint32Array(...take('triangle_' + kind + '_indices_u32', 4));
    if (
      !Array.isArray(table) ||
      !table.every((v) => typeof v === 'string' && v) ||
      keys.length !== indices.length / 3 ||
      keys.some((i) => i >= table.length)
    )
      throw new Error('Invalid CAD mapping');
    return {
      keys,
      table: table as string[],
      ids: indexed<string>(keys.length, (i) => table[keys[i]]),
    };
  }
  const rows = (a: Float64Array | Uint32Array) =>
    indexed(a.length / 3, (i) => [a[i * 3], a[i * 3 + 1], a[i * 3 + 2]]);
  const faces = ids('face');
  const instances = 'instance_id_table' in views ? ids('instance') : undefined;
  const mesh = {
    faces,
    instances,
    xyz,
    indices,
    vertices: rows(xyz),
    triangles: rows(indices),
    face_ids: faces.ids,
    instance_ids: instances?.ids,
  };
  if (offset !== buffer.byteLength) throw new Error('Unexpected CAD bytes');
  return mesh;
}
