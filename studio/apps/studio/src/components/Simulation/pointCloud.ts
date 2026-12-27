import type { ComputationalDomain, RigidPose } from './simulationClient';
import type { PointCloudFieldValidity } from './particleMask';

/** Versioned public display transport. The source particle count is never a draw count. */
export interface PointCloud {
  originOffsetM?: [number, number, number];
  rigidPoses?: RigidPose[];
  rigidDiagnostic?: string;
  computationalDomain?: ComputationalDomain;
  positions: Float32Array;
  ids: Uint32Array;
  triangles?: Uint32Array;
  representation?: 'particles' | 'mesh';
  bodyCount?: number;
  fields: Record<string, Float32Array>;
  /** Optional worker-precomputed finite-value masks & ranges keyed by field name. */
  fieldValidity?: Record<string, PointCloudFieldValidity>;
  ranges: Record<string, [number, number]>;
  bounds: number[][];
  count: number;
  totalCount: number | null;
  sampled?: boolean;
  fieldRangeScope?: 'full' | 'preview';
  frameIndex?: number;
  time?: number;
}

export function decodePointCloud(buffer: ArrayBuffer): PointCloud {
  const data = new DataView(buffer);
  if (buffer.byteLength < 8 || data.getUint32(0, true) !== 0x314d504d)
    throw new Error('粒子预览格式无效');
  const size = data.getUint32(4, true);
  if (size > 65536 || size % 4 || size + 8 > buffer.byteLength) throw new Error('粒子预览头部无效');
  const header = JSON.parse(new TextDecoder().decode(new Uint8Array(buffer, 8, size)));
  const n = header?.count;
  const gridEdgesFloats =
    header?.grid_edges_floats === undefined ? 0 : header.grid_edges_floats;
  if (
    header?.version !== 1 ||
    !Number.isSafeInteger(n) ||
    n < 0 ||
    !Number.isSafeInteger(gridEdgesFloats) ||
    gridEdgesFloats < 0 ||
    (header.total_points !== null &&
      (!Number.isSafeInteger(header.total_points) || header.total_points < n)) ||
    (header.sampled !== undefined && typeof header.sampled !== 'boolean') ||
    (header.sampled === false && header.total_points !== n) ||
    !Array.isArray(header.fields) ||
    header.fields.some((key: unknown) => typeof key !== 'string' || !key.length) ||
    new Set(header.fields).size !== header.fields.length ||
    buffer.byteLength !== 8 + size + n * (16 + 4 * header.fields.length) + gridEdgesFloats * 4
  )
    throw new Error('粒子预览大小或版本无效');
  let offset = 8 + size;
  const positions = new Float32Array(buffer, offset, n * 3);
  offset += n * 12;
  const ids = new Uint32Array(buffer, offset, n);
  offset += n * 4;
  const fields: Record<string, Float32Array> = Object.create(null);
  for (const key of header.fields) {
    fields[key] = new Float32Array(buffer, offset, n);
    offset += n * 4;
  }

  let computationalDomain: ComputationalDomain | undefined = header.computational_domain;
  if (gridEdgesFloats > 0) {
    const edgesM = new Float32Array(buffer, offset, gridEdgesFloats);
    offset += gridEdgesFloats * 4;
    if (computationalDomain?.grid) {
      computationalDomain = {
        ...computationalDomain,
        grid: {
          ...computationalDomain.grid,
          edges_m: edgesM,
        },
      };
    }
  }

  const rawOrigin = header.origin_offset_m;
  const originOffsetM: [number, number, number] | undefined =
    Array.isArray(rawOrigin) &&
    rawOrigin.length >= 3 &&
    Number.isFinite(rawOrigin[0]) &&
    Number.isFinite(rawOrigin[1]) &&
    Number.isFinite(rawOrigin[2])
      ? [Number(rawOrigin[0]), Number(rawOrigin[1]), Number(rawOrigin[2])]
      : undefined;

  return {
    originOffsetM,
    positions,
    ids,
    fields,
    ranges: header.field_ranges,
    bounds: header.bounding_box ?? [
      [0, 0, 0],
      [0, 0, 0],
    ],
    count: n,
    totalCount: header.total_points,
    sampled: header.sampled ?? (header.total_points === null || header.total_points > n),
    fieldRangeScope: header.field_ranges_scope,
    frameIndex: header.frame_index,
    time: header.time,
    rigidPoses: header.rigid_poses,
    rigidDiagnostic: header.rigid_diagnostic,
    computationalDomain,
  };
}
