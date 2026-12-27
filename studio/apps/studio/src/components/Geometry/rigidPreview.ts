import type {
  CadDisplay,
  CadDiscretizationPreview,
  CadPreviewRigidMesh,
  CadRigidSource,
} from '../../geometry/precisionCad';
import { computeBodyKeys } from './cadEntityStats';

// The precision CAD scene and its floating origin are in millimetres. Vertices
// already include the frozen pose, including rotation about the solver pivot.
export function rigidPositionsMm(mesh: CadPreviewRigidMesh, origin: readonly number[]) {
  const vertices = mesh.vertices_m ?? mesh.vertices_mm;
  if (!vertices || vertices.length < 9 || vertices.length % 3) return null;
  const scale = mesh.vertices_m ? 1000 : 1;
  const positions = new Float32Array(vertices.length);
  for (let i = 0; i < vertices.length; i++) positions[i] = vertices[i] * scale - origin[i % 3];
  return positions;
}

function validMesh({ vertices_m, vertices_mm, triangles }: CadPreviewRigidMesh) {
  const v = vertices_m ?? vertices_mm;
  if (
    !v ||
    v.length < 9 ||
    v.length % 3 ||
    !triangles ||
    triangles.length < 3 ||
    triangles.length % 3
  )
    return false;
  for (const x of v) if (!Number.isFinite(Math.fround(vertices_m ? x * 1000 : x))) return false;
  for (const i of triangles)
    if (!Number.isSafeInteger(i) || i < 0 || i >= v.length / 3) return false;
  for (let t = 0; t < triangles.length; t += 3) {
    const a = 3 * triangles[t],
      b = 3 * triangles[t + 1],
      c = 3 * triangles[t + 2];
    const x = v[b] - v[a],
      y = v[b + 1] - v[a + 1],
      z = v[b + 2] - v[a + 2];
    const u = v[c] - v[a],
      w = v[c + 1] - v[a + 1],
      h = v[c + 2] - v[a + 2];
    if (y * h !== z * w || z * u !== x * h || x * w !== y * u) return true;
  }
  return false;
}

// The CAD compiler emits feature ids for independent leaves, but assembly instance
// names are a separate namespace. Never use the tree's selection fallback here.
function bodyMap({ document, mesh }: CadDisplay) {
  const map = new Map<string, string[]>();
  if (
    (document.model_type !== 'feature_model' && document.model_type !== 'surface_mesh') ||
    !mesh.triangles.length
  )
    return map;
  const features = Array.isArray(document.parameters.features) ? document.parameters.features : [];
  if (
    features.some((f) => f.kind === 'assembly') ||
    new Set(features.map((f) => f.id)).size !== features.length
  )
    return map;
  const ids = mesh.instance_ids;
  if (ids?.length === mesh.triangles.length && ids.every((id) => typeof id === 'string' && id)) {
    const present = new Set(ids);
    for (const f of features) if (present.has(f.id)) map.set(f.id, ['instance:' + f.id]);
  } else if (
    !ids &&
    features.length === 1 &&
    mesh.face_ids.length === mesh.triangles.length &&
    mesh.face_ids.every((id) => id.startsWith(features[0].id + ':face:'))
  ) {
    map.set(features[0].id, Array.from(new Set(computeBodyKeys(mesh))));
  }
  return map;
}

function sourceIds(source: CadRigidSource | undefined, display: CadDisplay) {
  if (
    !source ||
    !source.document_id ||
    source.document_id !== display.document.id ||
    !Number.isSafeInteger(source.revision) ||
    source.revision < 0 ||
    source.revision !== display.document.revision
  )
    return [];
  const ids = source.feature_ids;
  return Array.isArray(ids) &&
    ids.every((id) => typeof id === 'string' && id.trim()) &&
    new Set(ids).size === ids.length
    ? ids
    : [];
}

export function rigidPreview(
  display: CadDisplay | null,
  preview: CadDiscretizationPreview | undefined,
  binary: CadPreviewRigidMesh[] | null
) {
  const meshes = binary ?? preview?.rigids ?? [];
  const bodies = display && meshes.length ? bodyMap(display) : new Map<string, string[]>();
  const replaced = new Set<string>();
  const features = new Map<string, string[]>();
  const keys = new Map<CadPreviewRigidMesh, string[]>();
  const valid = meshes.filter(validMesh);
  if (display && bodies.size) {
    const claims = meshes.map((m) => sourceIds(m.cad_source, display));
    const shared = new Set<string>();
    const seen = new Set<string>();
    for (const id of claims.flat()) {
      if (seen.has(id)) shared.add(id);
      seen.add(id);
    }
    meshes.forEach((mesh, i) => {
      const ids = claims[i];
      if (
        !ids.length ||
        !valid.includes(mesh) ||
        ids.some((id) => shared.has(id) || !bodies.has(id))
      )
        return;
      if (binary) {
        const meta = preview?.rigids_meta?.filter((m) => m.id === mesh.id);
        if (!mesh.id || meta?.length !== 1 || meshes.filter((m) => m.id === mesh.id).length !== 1)
          return;
        const expected = sourceIds(meta[0].cad_source, display);
        if (
          (meta[0].vertex_count != null &&
            meta[0].vertex_count !== (mesh.vertices_m ?? mesh.vertices_mm)!.length / 3) ||
          expected.length !== ids.length ||
          !expected.every((id) => ids.includes(id)) ||
          (meta[0].triangle_count != null && meta[0].triangle_count !== mesh.triangles.length / 3)
        )
          return;
      }
      const bodyKeys = ids.flatMap((id) => bodies.get(id)!);
      keys.set(mesh, bodyKeys);
      ids.forEach((id) => features.set(id, bodyKeys));
      bodyKeys.forEach((key) => replaced.add(key));
    });
  }
  return {
    replaced,
    features,
    visible: (hidden: ReadonlySet<string>) =>
      hidden.size ? valid.filter((mesh) => !keys.get(mesh)?.some((key) => hidden.has(key))) : valid,
  };
}
