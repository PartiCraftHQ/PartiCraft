import type { PointCloud } from './pointCloud';
import type { ParticleFrame } from './simulationClient';
import { estimateParticleRadius } from './ParticleCloudLayer';

const initialRadii = new Map<string, number>();
/** Store only one scalar per immutable job/material, never retain a full initial frame. */
export async function stableParticleFrame(
  key: string,
  index: number,
  load: (index: number) => Promise<PointCloud>
): Promise<ParticleFrame> {
  let radius = initialRadii.get(key);
  let cloud: PointCloud | undefined;
  if (radius === undefined) {
    const initial = await load(0);
    if (initial.count) radius = estimateParticleRadius(initial);
    if (index === 0) cloud = initial;
  }
  cloud ??= await load(index);
  radius ??= estimateParticleRadius(cloud);
  if (cloud.count) {
    initialRadii.set(key, radius);
    if (initialRadii.size > 100) initialRadii.delete(initialRadii.keys().next().value!);
  }
  return {
    origin_offset_m: cloud.originOffsetM ?? cloud.computationalDomain?.grid?.origin_offset_m,
    rigid_poses: cloud.rigidPoses,
    rigid_diagnostic: cloud.rigidDiagnostic,
    computational_domain: cloud.computationalDomain,
    points: [],
    cloud,
    bounding_box: cloud.bounds,
    total_points: cloud.totalCount ?? undefined,
    frame_index: index,
    time: cloud.time,
    time_unit: 's',
    particle_radius: radius,
  };
}
