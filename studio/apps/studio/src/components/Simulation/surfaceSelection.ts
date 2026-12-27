import { Vector3 } from 'three';

/** A patch must remain close to the clicked normal, avoiding transitive growth across a mountain. */
export function connectedSurface(
  vertices: number[][],
  faces: number[][],
  seed: number,
  maxAngle = 12
): number[] {
  if (!faces[seed]) return [];
  const normal = (face: number[]) => {
    const a = new Vector3(...vertices[face[0]]);
    const b = new Vector3(...vertices[face[1]]).sub(a);
    const c = new Vector3(...vertices[face[2]]).sub(a);
    return b.cross(c).normalize();
  };
  const anchor = normal(faces[seed]);
  const threshold = Math.cos((maxAngle * Math.PI) / 180);
  const edges = new Map<string, number[]>();
  faces.forEach((face, index) =>
    face.forEach((a, i) => {
      const b = face[(i + 1) % face.length];
      const key = a < b ? `${a}:${b}` : `${b}:${a}`;
      const entry = edges.get(key) ?? [];
      entry.push(index);
      edges.set(key, entry);
    })
  );
  const seen = new Set<number>([seed]);
  const pending = [seed];
  for (let cursor = 0; cursor < pending.length; cursor++) {
    const face = faces[pending[cursor]];
    face.forEach((a, i) => {
      const b = face[(i + 1) % face.length];
      const entry = edges.get(a < b ? `${a}:${b}` : `${b}:${a}`) ?? [];
      if (entry.length !== 2) return;
      for (const next of entry)
        if (!seen.has(next) && anchor.dot(normal(faces[next])) >= threshold) {
          seen.add(next);
          pending.push(next);
        }
    });
  }
  return pending;
}
