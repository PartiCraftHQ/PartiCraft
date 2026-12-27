import { unpackMesh } from './meshViews';
import type {
  CadBinaryViewDescriptor,
  CadDiscretizationLayerResult,
  CadOctreeGridResult,
  CadPhaseResult,
  CadPreviewRigidMesh,
  CadReply,
  CadResultFrame,
  FrameRequest,
} from './precisionCad';

type Identity = Pick<FrameRequest, 'job_id' | 'manifest_revision'>;

export function validFrameIdentity(identity: Identity) {
  if (!('job_id' in identity) && !('manifest_revision' in identity)) return true;
  const { job_id: job, manifest_revision: revision } = identity;
  return typeof job === 'string' && !!job.trim() && job.length <= 256 &&
    typeof revision === 'string' && !!revision.trim() && revision.length <= 1024;
}

export function assertFrameMatches(request: Identity & { source_path: string }, frame: CadResultFrame) {
  if (!validFrameIdentity(request) || !validFrameIdentity(frame) ||
      frame.source_path !== request.source_path ||
      (request.job_id !== undefined && (frame.job_id !== request.job_id ||
        frame.manifest_revision !== request.manifest_revision))) {
    throw new Error('结果帧作业、版本或路径不匹配。');
  }
}

type BinaryViewSpan = [number, number];
type RawPhaseWithViews = CadPhaseResult & {
  binary_views?: {
    positions: BinaryViewSpan;
    particle_ids: BinaryViewSpan;
    triangles?: BinaryViewSpan;
    scalars: Record<string, BinaryViewSpan>;
  };
};

function readFloat32View(
  buffer: ArrayBuffer,
  offset: number,
  length: number,
  detach = false
): Float32Array {
  if (!Number.isSafeInteger(offset) || !Number.isSafeInteger(length) || offset < 0 || length < 0) {
    throw new Error('二进制浮点视图索引无效。');
  }
  const byteLength = length * 4;
  if (offset + byteLength > buffer.byteLength) {
    throw new Error('二进制浮点视图越界。');
  }
  if (detach || offset % 4 !== 0) {
    return new Float32Array(buffer.slice(offset, offset + byteLength));
  }
  return new Float32Array(buffer, offset, length);
}

function readUint32View(
  buffer: ArrayBuffer,
  offset: number,
  length: number,
  detach = false
): Uint32Array {
  if (!Number.isSafeInteger(offset) || !Number.isSafeInteger(length) || offset < 0 || length < 0) {
    throw new Error('二进制无符号整型视图索引无效。');
  }
  const byteLength = length * 4;
  if (offset + byteLength > buffer.byteLength) {
    throw new Error('二进制无符号整型视图越界。');
  }
  if (detach || offset % 4 !== 0) {
    return new Uint32Array(buffer.slice(offset, offset + byteLength));
  }
  return new Uint32Array(buffer, offset, length);
}

function readUint8View(
  buffer: ArrayBuffer,
  offset: number,
  length: number,
  detach = false
): Uint8Array {
  if (!Number.isSafeInteger(offset) || !Number.isSafeInteger(length) || offset < 0 || length < 0) {
    throw new Error('二进制字节视图索引无效。');
  }
  if (offset + length > buffer.byteLength) {
    throw new Error('二进制字节视图越界。');
  }
  if (detach) {
    return new Uint8Array(buffer.slice(offset, offset + length));
  }
  return new Uint8Array(buffer, offset, length);
}

function extractDescriptorSpan(
  view: CadBinaryViewDescriptor | BinaryViewSpan | undefined
): [number, number] | null {
  if (!view) return null;
  if (Array.isArray(view) && view.length === 2) {
    return [view[0], view[1]];
  }
  if (typeof view === 'object' && 'offset' in view && 'length' in view) {
    return [view.offset, view.length];
  }
  return null;
}

export function decodeMpb1Packet<TMeta = Record<string, unknown>>(
  packet: ArrayBuffer
): { meta: TMeta; binary: ArrayBuffer; metaBytes: number } {
  if (packet.byteLength < 12) {
    throw new Error('MPB1 数据包不完整。');
  }
  const headerBytes = new Uint8Array(packet, 0, 4);
  if (
    headerBytes[0] !== 0x4d || // M
    headerBytes[1] !== 0x50 || // P
    headerBytes[2] !== 0x42 || // B
    headerBytes[3] !== 0x31 // 1
  ) {
    throw new Error('MPB1 协议头无效。');
  }
  const headerView = new DataView(packet, 0, 12);
  const metaLen = headerView.getUint32(4, true);
  const binLen = headerView.getUint32(8, true);
  if (!metaLen || 12 + metaLen + binLen > packet.byteLength) {
    throw new Error('MPB1 数据包长度越界。');
  }
  const metaText = new TextDecoder('utf-8').decode(new Uint8Array(packet, 12, metaLen));
  const meta = JSON.parse(metaText) as TMeta;
  const payloadStart = 12 + metaLen;
  // Slice into an independent ArrayBuffer so downstream views start at offset 0 (4-byte aligned)
  // and never retain the JSON header bytes.
  const binary = packet.slice(payloadStart, payloadStart + binLen);
  return { meta, binary, metaBytes: metaLen };
}

function hydrateDiscretizationLayer(
  source: CadDiscretizationLayerResult,
  aligned: ArrayBuffer
): CadDiscretizationLayerResult {
  const layer: CadDiscretizationLayerResult = { ...source };
  const leafSpan = extractDescriptorSpan(layer.leaf_boxes_binary_view);
  if (leafSpan) {
    const [off, len] = leafSpan;
    layer.leaf_boxes_m = readFloat32View(aligned, off, len);
    delete layer.leaf_boxes_binary_view;
  }
  const posSpan = extractDescriptorSpan(layer.positions_binary_view);
  if (posSpan) {
    const [off, len] = posSpan;
    layer.positions_m = readFloat32View(aligned, off, len);
    delete layer.positions_binary_view;
  }
  const phaseSpan = extractDescriptorSpan(layer.phase_ids_binary_view);
  if (phaseSpan) {
    const [off, len] = phaseSpan;
    layer.phase_ids = readUint8View(aligned, off, len);
    delete layer.phase_ids_binary_view;
  }
  if (Array.isArray(layer.rigids_binary_views)) {
    const rigids: CadPreviewRigidMesh[] = [];
    for (const item of layer.rigids_binary_views) {
      const vSpan = extractDescriptorSpan(item.vertices_m);
      const tSpan = extractDescriptorSpan(item.triangles);
      if (!vSpan || !tSpan) continue;
      rigids.push({
        id: item.id,
        label: item.label,
        cad_source: item.cad_source,
        vertices_m: readFloat32View(aligned, vSpan[0], vSpan[1]),
        triangles: readUint32View(aligned, tSpan[0], tSpan[1]),
      });
    }
    layer.rigids = rigids;
    delete layer.rigids_binary_views;
  }
  return layer;
}

function hydrateOctreeGrid(
  source: CadOctreeGridResult,
  aligned: ArrayBuffer
): CadOctreeGridResult {
  const grid: CadOctreeGridResult = { ...source };
  const leafSpan = extractDescriptorSpan(grid.leaf_boxes_binary_view);
  if (leafSpan) {
    const [off, len] = leafSpan;
    const detach = off !== 0 || len * 4 !== aligned.byteLength;
    grid.leaf_boxes_m = readFloat32View(aligned, off, len, detach);
    delete grid.leaf_boxes_binary_view;
  }
  return grid;
}

/** JSON represents a non-finite scalar as null. Keep a real zero distinct. */
export function decodeScalarColumn(values: Float32Array | number[]): Float32Array {
  return values instanceof Float32Array
    ? values
    : Float32Array.from(values, (value) => value ?? Number.NaN);
}

// Send a single backing buffer through Electron. Construct views only after crossing
// the context bridge, so even bridges that clone each typed array copy it just once.
export function hydrateBinaryViews(reply: CadReply): CadReply {
  if (!reply.ok) return reply;
  if (!reply.binary) {
    if (!('result_frame' in reply.result) || !reply.result.result_frame.phases) return reply;
    const frame = reply.result.result_frame;
    const phases = { ...frame.phases };
    for (const key of ['solid', 'water', 'rigid'] as const) {
      const phase = phases[key];
      if (!phase?.scalars) continue;
      const scalars: Record<string, Float32Array> = Object.create(null);
      for (const [field, values] of Object.entries(phase.scalars)) {
        scalars[field] = decodeScalarColumn(values);
      }
      phases[key] = { ...phase, scalars };
    }
    return { ...reply, result: { result_frame: { ...frame, phases } } };
  }
  const aligned = reply.binary;
  if ('document' in reply.result && 'mesh_binary_views' in reply.result) {
    return {
      ok: true,
      result: { ...reply.result, mesh: unpackMesh(reply.result.mesh_binary_views, aligned) },
    };
  }

  if ('discretization_layer' in reply.result) {
    return {
      ok: true,
      result: {
        discretization_layer: hydrateDiscretizationLayer(reply.result.discretization_layer, aligned),
      },
    };
  }

  if ('octree_grid' in reply.result) {
    return {
      ok: true,
      result: {
        octree_grid: hydrateOctreeGrid(reply.result.octree_grid, aligned),
      },
    };
  }

  if (!('result_frame' in reply.result)) return reply;

  // Objects returned through the context bridge may be frozen. Clone only
  // metadata that needs mutation, never the payload.
  const source = reply.result.result_frame;
  const frame = { ...source, phases: source.phases && { ...source.phases } };
  const phases = (frame.phases ?? {}) as Record<string, RawPhaseWithViews>;
  for (const [key, raw] of Object.entries(phases)) {
    const phase = { ...raw };
    phases[key] = phase;
    const views = phase.binary_views;
    if (!views) continue;
    for (const span of [
      views.positions,
      views.particle_ids,
      ...Object.values(views.scalars),
      ...(views.triangles ? [views.triangles] : []),
    ]) {
      if (
        !Array.isArray(span) ||
        span.length !== 2 ||
        !span.every((n) => Number.isSafeInteger(n) && n >= 0)
      )
        throw new Error('结果帧索引无效。');
    }
    const [posOff, posLen] = views.positions;
    const [idsOff, idsLen] = views.particle_ids;
    if (
      posLen !== 3 * idsLen ||
      (phase.total_points != null && phase.total_points !== idsLen) ||
      Object.values(views.scalars).some(([, len]) => len !== idsLen) ||
      (views.triangles && views.triangles[1] % 3)
    )
      throw new Error('结果帧列长度不匹配。');
    phase.positions = readFloat32View(aligned, posOff, posLen);
    phase.particle_ids = readUint32View(aligned, idsOff, idsLen);
    if (views.triangles) {
      const [triOff, triLen] = views.triangles;
      phase.triangles = readUint32View(aligned, triOff, triLen);
    }
    const hydratedScalars: Record<string, Float32Array> = Object.create(null);
    for (const [scalarKey, [off, len]] of Object.entries(views.scalars)) {
      hydratedScalars[scalarKey] = readFloat32View(aligned, off, len);
    }
    phase.scalars = hydratedScalars;
    delete phase.binary_views;
  }
  const compDomain = frame.computational_domain as
    | {
        grid?: {
          edges_binary_view?: BinaryViewSpan;
          edges_m?: Float32Array | number[];
          leaf_boxes_binary_view?: CadBinaryViewDescriptor | BinaryViewSpan;
          leaf_boxes_m?: Float32Array;
        };
      }
    | undefined;
  const edgeSpan = compDomain?.grid?.edges_binary_view;
  const leafSpan = extractDescriptorSpan(compDomain?.grid?.leaf_boxes_binary_view);
  if (compDomain?.grid && (Array.isArray(edgeSpan) || leafSpan)) {
    // Detach grid arrays into independent ArrayBuffers so retaining grid geometry
    // can never pin a large multi-phase particle frame ArrayBuffer in memory.
    const grid = { ...compDomain.grid };
    if (Array.isArray(edgeSpan) && edgeSpan.length === 2) {
      const [eOff, eLen] = edgeSpan;
      grid.edges_m = readFloat32View(aligned, eOff, eLen, true);
      delete grid.edges_binary_view;
    }
    if (leafSpan) {
      const [lOff, lLen] = leafSpan;
      grid.leaf_boxes_m = readFloat32View(aligned, lOff, lLen, true);
      delete grid.leaf_boxes_binary_view;
    }
    frame.computational_domain = { ...compDomain, grid };
  }
  return { ok: true, result: { result_frame: frame } };
}
