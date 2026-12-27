import type { PrecisionCadMesh } from './PrecisionCadViewport';

// CAD face seams duplicate vertices. Weld only exact source coordinates for the
// topology check, without changing the vertex buffer or its shading boundaries.
function singleClosedShell(mesh: PrecisionCadMesh, indices: Uint32Array, offsets: number[]) {
  const vertices = new Map<string, number>();
  const vertex = (i: number) => {
    const xyz = mesh.xyz;
    const key = xyz
      ? [xyz[3 * i], xyz[3 * i + 1], xyz[3 * i + 2]].join(',')
      : mesh.vertices[i].join(',');
    let id = vertices.get(key);
    if (id === undefined) {
      id = vertices.size;
      vertices.set(key, id);
    }
    return id;
  };

  // Each directed edge must have exactly one opposite. Join adjacent faces
  // so nested voids and disconnected solids cannot be flipped as a group.
  const parent = Int32Array.from(offsets, (_, i) => i);
  const root = (i: number) => {
    while (parent[i] !== i) {
      parent[i] = parent[parent[i]];
      i = parent[i];
    }
    return i;
  };
  const edges = new Map<string, number>();
  let components = offsets.length;
  let pairs = 0;
  for (let i = 0; i < offsets.length; i++) {
    const offset = offsets[i];
    const ids = [vertex(indices[offset]), vertex(indices[offset + 1]), vertex(indices[offset + 2])];
    for (let j = 0; j < 3; j++) {
      const a = ids[j];
      const b = ids[(j + 1) % 3];
      const key = a + ':' + b;
      if (a === b || edges.has(key)) return false;
      edges.set(key, i);
      const other = edges.get(b + ':' + a);
      if (other === undefined) continue;
      pairs++;
      const left = root(i);
      const right = root(other);
      if (left !== right) {
        parent[left] = right;
        components--;
      }
    }
  }
  return components === 1 && pairs * 2 === edges.size;
}

// Only modify the renderer's private copy. Triangle numbers are used by picking,
// clipping and the model tree and must stay identical to the published mesh.
export function orientClosedInstances(mesh: PrecisionCadMesh, p: Float32Array, indices: Uint32Array) {
  if (!mesh.instances && !mesh.instance_ids) return;
  const groups = new Map<string, number[]>();
  for (let i = 0; i < indices.length; i += 3) {
    const id = mesh.instances
      ? mesh.instances.table[mesh.instances.keys[i / 3]]
      : mesh.instance_ids?.[i / 3];
    if (!id) continue;
    const group = groups.get(id);
    if (group) group.push(i);
    else groups.set(id, [i]);
  }
  for (const offsets of groups.values()) {
    // Translate to a local vertex before accumulating signed tetrahedral volume.
    const o = indices[offsets[0]] * 3;
    let volume = 0;
    let magnitude = 0;
    for (const i of offsets) {
      const a = indices[i] * 3;
      const b = indices[i + 1] * 3;
      const c = indices[i + 2] * 3;
      const bx = p[b] - p[o], by = p[b + 1] - p[o + 1], bz = p[b + 2] - p[o + 2];
      const cx = p[c] - p[o], cy = p[c + 1] - p[o + 1], cz = p[c + 2] - p[o + 2];
      const term = (p[a] - p[o]) * (by * cz - bz * cy)
        + (p[a + 1] - p[o + 1]) * (bz * cx - bx * cz)
        + (p[a + 2] - p[o + 2]) * (bx * cy - by * cx);
      volume += term;
      magnitude += Math.abs(term);
    }
    if (!(volume < -Number.EPSILON * offsets.length * magnitude)) continue;
    if (!singleClosedShell(mesh, indices, offsets)) continue;
    for (const i of offsets) {
      const second = indices[i + 1];
      indices[i + 1] = indices[i + 2];
      indices[i + 2] = second;
    }
  }
}
