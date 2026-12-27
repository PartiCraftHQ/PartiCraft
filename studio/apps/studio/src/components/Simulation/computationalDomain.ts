import type { ComputationalDomain, SimulationGeometry } from './simulationClient';

const metresPerUnit: Record<string, number> = { m: 1, cm: 0.01, mm: 0.001 };

/** Domain and imported geometry may use different units; never mix their coordinates. */
export function domainBounds(domain?: ComputationalDomain, units?: string): number[][] | undefined {
  if (!domain || domain.solver !== 'mpm') return undefined;
  const bounds = domain.bounding_box;
  if (
    bounds?.length !== 2 ||
    bounds.some((row) => row.length !== 3 || row.some((v) => !Number.isFinite(v))) ||
    bounds[0].some((min, axis) => min >= bounds[1][axis])
  )
    return undefined;
  const target = units ?? domain.units;
  const scale = domain.units === target ? 1 : metresPerUnit[domain.units] / metresPerUnit[target];
  // An imported geometry with unspecified physical units cannot be aligned to an
  // input in metres until its units are explicitly known.
  if (!Number.isFinite(scale) || scale <= 0) return undefined;
  return bounds.map((row) => row.map((value) => value * scale));
}

export function domainGridScale(domain?: ComputationalDomain, units?: string): number | undefined {
  if (!domain || domain.solver !== 'mpm' || !domain.grid) return undefined;
  const target = units ?? domain.units;
  const scale = domain.units === target ? 1 : metresPerUnit[domain.units] / metresPerUnit[target];
  if (!Number.isFinite(scale) || scale <= 0) return undefined;
  return scale;
}

/** Multiplier converting metre-based geometry (e.g. boundary_ports) into scene display units. */
export function domainMetersScale(
  domain?: ComputationalDomain,
  units?: string
): number | undefined {
  if (!domain || domain.solver !== 'mpm') return undefined;
  const target = units ?? domain.units;
  const targetMetres = metresPerUnit[target];
  if (!Number.isFinite(targetMetres) || targetMetres <= 0) return undefined;
  return 1 / targetMetres;
}

export function hasDomainGrid(domain?: ComputationalDomain, units?: string): boolean {
  const scale = domainGridScale(domain, units);
  if (scale === undefined || !domain?.grid) return false;
  const g = domain.grid;
  if (g.leaf_boxes_m && g.leaf_boxes_m.length >= 6) return true;
  if (g.kind === 'octree' && g.edges_m && g.edges_m.length >= 6) return true;
  if (
    g.axes_m &&
    g.axes_m.x?.length >= 2 &&
    g.axes_m.y?.length >= 2 &&
    g.axes_m.z?.length >= 2
  ) {
    return true;
  }
  if ((g.leaf_count ?? g.cell_count ?? 0) > 0) return true;
  return false;
}

export function modelBounds(geometry?: SimulationGeometry, cloudBounds?: number[][]): number[][] {
  const boxes = [geometry?.bounding_box, cloudBounds].filter(
    (box): box is number[][] =>
      !!box &&
      box.length === 2 &&
      box.every((row) => row.length === 3 && row.every(Number.isFinite))
  );
  if (!boxes.length)
    return [
      [0, 0, 0],
      [1, 1, 1],
    ];
  return [
    [0, 1, 2].map((axis) => Math.min(...boxes.map((box) => box[0][axis]))),
    [0, 1, 2].map((axis) => Math.max(...boxes.map((box) => box[1][axis]))),
  ];
}
