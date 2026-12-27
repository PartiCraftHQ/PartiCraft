import type {
  BoundaryPort,
  BoundaryPortArrow,
  BoundaryPortMesh,
  BoundaryPortRole,
} from '../components/Simulation/boundaryPorts';

export type { BoundaryPort, BoundaryPortArrow, BoundaryPortMesh, BoundaryPortRole };

export type CadSelection = {
  document_id: string;
  expected_revision: number;
  face_id: string;
};

export type CadPlateParameters = {
  width_mm: number;
  depth_mm: number;
  thickness_mm: number;
  hole_radius_mm: number;
};

export type CadParticlePhase = 'solid' | 'fluid' | 'water';
export type CadAssemblyInstance = {
  id: string;
  source: string;
  label?: string;
  phase?: CadParticlePhase | 'rigid';
  material?: string;
  color_rgb?: number[];
  translation_mm?: number[];
  rotation?: unknown;
  [key: string]: unknown;
};
export type CadFeature = {
  id: string;
  kind: string;
  modeling_kind?: string;
  label?: string;
  operation?: string;
  profile?: string;
  phase?: CadParticlePhase | 'rigid';
  material?: string;
  color_rgb?: number[];
  instances?: CadAssemblyInstance[];
  [key: string]: unknown;
};
export type CadBinaryViewDescriptor = {
  offset: number;
  length: number;
  nbytes: number;
  dtype: string;
  shape: number[];
  unit?: string;
};
export type CadParticlePhaseSummary = {
  particles_mm?: number[][];
  positions_m?: Float32Array;
  total_particles: number;
  particle_stride?: number;
  label?: string;
};
export type CadGridKind = 'uniform' | 'orthogonal' | 'rectilinear' | 'octree';
export type CadRigidSource = {
  document_id: string;
  revision: number;
  feature_ids: string[];
};
export type CadPreviewRigidMeta = {
  cad_source?: CadRigidSource;
  id: string;
  label?: string;
  vertex_count?: number;
  triangle_count?: number;
};
export type CadPreviewRigidMesh = {
  cad_source?: CadRigidSource;
  id: string;
  label?: string;
  vertices_mm?: number[];
  vertices_m?: Float32Array;
  triangles: number[] | Uint32Array;
};
type CadAssetRef = { part_id?: string; asset_sha256?: string; receipt?: string };
type CadSamplingCounts = {
  unsampled_solid_count?: number;
  no_candidate_solid_count?: number;
  boundary_only_solid_count?: number;
  no_strict_interior_solid_count?: number;
};
export type CadDiagnostics = CadSamplingCounts & {
  sampling_basis?: string;
  sampling_partial?: boolean;
  affected_part_count?: number;
  parts?: (CadAssetRef & CadSamplingCounts & {
    unsampled_solid_indices?: number[];
    boundary_only_solid_indices?: number[];
    no_strict_interior_solid_indices?: number[];
    no_candidate_solid_indices?: number[];
  })[];
  section_group_count?: number;
  section_level_count?: number;
  section_issue?: string;
  sections?: (CadAssetRef & {
    solid_index?: number;
    axis?: number;
    level_count?: number;
    levels_mm?: number[];
  })[];
};

export type CadDiscretizationPreview = {
  /** Metre offset for local particle, leaf, and preview rigid coordinates. */
  origin_offset_m?: [number, number, number];
  cad_diagnostics?: CadDiagnostics | null;
  unit: 'mm';
  warnings?: unknown[];
  metadata_only?: boolean;
  grid_kind?: CadGridKind;
  cell_count?: number;
  leaf_count?: number;
  octree_max_level?: number;
  topology_digest?: string;
  bounds_mm?: number[][];
  axes_mm: { x: number[]; y: number[]; z: number[] };
  grid_edges_mm?: number[] | Float32Array;
  leaf_boxes_m?: Float32Array;
  grid_total_edges?: number;
  grid_displayed_edges?: number;
  particles_mm?: number[][];
  total_particles: number;
  particle_stride?: number;
  phases?: {
    solid?: CadParticlePhaseSummary;
    fluid?: CadParticlePhaseSummary;
  };
  rigids?: CadPreviewRigidMesh[];
  rigids_meta?: CadPreviewRigidMeta[];
  boundary_ports?: BoundaryPort[];
};
export type CadDiscretizationLayerResult = {
  /** Metre offset for local particle, leaf, and preview rigid coordinates. */
  origin_offset_m?: [number, number, number];
  layer: 'grid' | 'particles' | 'rigids';
  grid_kind?: CadGridKind;
  leaf_count?: number;
  cell_count?: number;
  octree_max_level?: number;
  topology_digest?: string;
  bounds_mm?: number[][];
  axes_mm?: { x: number[]; y: number[]; z: number[] };
  leaf_boxes_binary_view?: CadBinaryViewDescriptor;
  leaf_boxes_m?: Float32Array;
  phase?: 'solid' | 'fluid' | 'all';
  total_particles?: number;
  positions_binary_view?: CadBinaryViewDescriptor;
  positions_m?: Float32Array;
  phase_ids_binary_view?: CadBinaryViewDescriptor;
  phase_ids?: Uint8Array;
  rigids_binary_views?: Array<{
    cad_source?: CadRigidSource;
    id: string;
    label?: string;
    vertices_m: CadBinaryViewDescriptor;
    triangles: CadBinaryViewDescriptor;
  }>;
  rigids?: CadPreviewRigidMesh[];
};
export type CadOctreeGridResult = {
  /** Metre offset already subtracted from binary leaf_boxes_m. */
  origin_offset_m?: [number, number, number];
  grid_kind?: CadGridKind;
  kind?: CadGridKind;
  leaf_count?: number;
  cell_count?: number;
  max_level?: number;
  topology_digest?: string;
  bounding_box?: number[][];
  axes_m?: { x: number[]; y: number[]; z: number[] };
  leaf_boxes_binary_view?: CadBinaryViewDescriptor;
  leaf_boxes_m?: Float32Array;
};
export type CadAppliedDataset = { document_id: string; revision: number } & (
  | {
      kind: 'discretization';
      manifest_path: string;
      cell_count: number;
      particle_count: number;
      grid_kind?: CadGridKind | string;
      solid_particle_count?: number;
      fluid_particle_count?: number;
      validation_id?: string;
    }
  | { kind: 'mesh'; mesh_path: string; node_count: number; element_count: number }
);
export type CadResultFile = {
  path: string;
  name: string;
  step?: number;
  time?: number;
  time_unit?: string;
};
export type CadPhaseResult = {
  /** Metre offset already subtracted from binary/expanded phase positions. */
  origin_offset_m?: [number, number, number];
  phase: 'solid' | 'rigid' | 'water';
  label: string;
  total_points: number;
  bounding_box: number[][];
  positions: number[] | Float32Array;
  particle_ids: number[] | Uint32Array;
  triangles?: number[] | Uint32Array;
  representation?: 'particles' | 'mesh';
  triangle_count?: number;
  body_count?: number;
  scalars: Record<string, number[] | Float32Array>;
  ranges: Record<string, [number, number]>;
  fields: { key: string; label: string; unit?: string }[];
};
export type CadResultFrame = {
  /** Metre offset already subtracted from binary phase positions and grid edges/leaves. */
  origin_offset_m?: [number, number, number];
  job_id?: string;
  manifest_revision?: string;
  source_path: string;
  points: { particle_id: number; position: number[]; [key: string]: unknown }[];
  total_points: number;
  bounding_box?: number[][];
  ranges: Record<string, [number, number]>;
  fields: { key: string; label: string; unit?: string }[];
  time?: number;
  time_unit?: string;
  step?: number;
  phases?: Partial<Record<'solid' | 'rigid' | 'water', CadPhaseResult>>;
  computational_domain?: Record<string, unknown>;
};

export type CadSurfaceMeshParameters = {
  features: CadFeature[];
  role_tag?: string;
  surface_mode?: string;
  is_closed?: boolean;
  characteristic_thickness_mm?: number;
  [key: string]: unknown;
};

export type CadDocument = {
  id: string;
  revision: number;
  unit: 'mm';
  name?: string;
  label?: string;
} & (
  | { model_type: 'rectangular_through_hole_plate'; parameters: CadPlateParameters }
  | { model_type: 'feature_model'; parameters: { features: CadFeature[] } }
  | { model_type: 'surface_mesh'; parameters: CadSurfaceMeshParameters }
);

export type CadDisplay = {
  document: CadDocument;
  measurements: { volume_mm3: number };
  mesh: { vertices: number[][]; triangles: number[][]; face_ids: string[]; instance_ids?: string[] };
  movable_face_ids?: string[];
  import?: {
    source_path: string; source_sha256: string; format: string;
    retained?: string[]; unmapped?: string[];
  };
};

export type FrameFields = Record<'solid' | 'water' | 'rigid', string>;
export type FrameRequest = {
  action: 'get_result_frame';
  source_path: string;
  viewer?: string;
  job_id?: string;
  manifest_revision?: string;
  phase_fields?: FrameFields;
  include_grid?: boolean;
  prefetch?: boolean;
  max_packet_bytes?: number;
};

export type DiscretizationLayerRequest = {
  action: 'get_discretization_layer';
  document_id: string;
  expected_revision?: number;
  manifest_path?: string;
  validation_id?: string;
  layer: 'grid' | 'particles' | 'rigids';
  phase?: 'solid' | 'fluid' | 'all';
  binary?: boolean;
  max_packet_bytes?: number;
  viewer?: string;
};

export type ResultOctreeGridRequest = {
  action: 'get_result_octree_grid';
  source_path: string;
  frame_index?: number;
  step?: number;
  job_id?: string;
  manifest_revision?: string;
  binary?: boolean;
  max_packet_bytes?: number;
  viewer?: string;
};

export type CadRequest =
  | { action: 'workspace_state' }
  | { action: 'get_document'; document_id: string; revision?: number }
  | { action: 'get_selection' }
  | ({ action: 'select_face'; face_id: string | null } & Omit<CadSelection, 'face_id'>)
  | {
      action: 'get_discretization_preview';
      document_id: string;
      expected_revision: number;
      manifest_path: string;
      metadata_only?: boolean;
    }
  | DiscretizationLayerRequest
  | ResultOctreeGridRequest
  | FrameRequest;

export type CadLiveStep = {
  id: string;
  label: string;
  status: 'running' | 'completed' | 'failed' | string;
  timestamp?: string;
  document_id?: string;
  revision?: number;
};

export type CadLiveStatus = {
  status: 'running' | 'completed' | 'failed' | string;
  title?: string;
  updated_at?: string;
  steps?: CadLiveStep[];
  stdout_lines?: string[];
  document_id?: string;
  revision?: number;
};

export type CadRenderMode = 'solid' | 'wireframe' | 'section';

export type CadViewTarget = {
  documentId?: string;
  revision?: number;
  name?: string;
  mode?: CadRenderMode;
};

export type CadViewRequest = {
  render_mode?: CadRenderMode;
  document_id?: string;
  revision?: number;
  nonce: string;
  created_at_ms?: number;
  manifest_path?: string;
  show_domain?: boolean;
  show_grid?: boolean;
  show_solid_particles?: boolean;
  show_fluid_particles?: boolean;
};

export type CadResult =
  | CadDisplay
  | {
      documents: CadDocument[];
      selection: CadSelection | null;
      datasets?: CadAppliedDataset[];
      live_status?: CadLiveStatus | null;
      view_request?: CadViewRequest | null;
    }
  | { selection: CadSelection | null }
  | { preview: CadDiscretizationPreview }
  | { discretization_layer: CadDiscretizationLayerResult }
  | { octree_grid: CadOctreeGridResult }
  | { result_frame: CadResultFrame };

export type CadReply =
  | { ok: true; result: CadResult; binary?: ArrayBuffer; binaryMetadataBytes?: number }
  | { ok: false; error: { code: string; message: string; details?: unknown }; cancelled?: true };

export type ImportedResultSeriesPayload = {
  selectedSample?: import('./nativeFields').SampleIndex;
  selected_frame_path?: string;
  materialization?: 'on_demand' | 'complete';
  manifest_complete?: boolean;
  ready_frame_count?: number;
  kind?: 'vtu' | 'unified-dual-phase';
  title?: string;
  job_id?: string;
  manifest_revision?: string;
  frames: CadResultFile[];
};

export type FrameIdentity = Pick<CadResultFrame, 'source_path' | 'job_id' | 'manifest_revision'>;

export interface PrecisionCadApi {
  cancelDocument?: () => void;
  verifyFrame?: (directory: string, sessionId: string, identity: FrameIdentity) => Promise<boolean>;
  prunePrefetch?: (viewer: string) => void;
  releaseFrames?: (viewer: string) => void;
  available: () => Promise<boolean>;
  independent: () => Promise<boolean>;
  importResults: (directory: string, sessionId: string) => Promise<ImportedResultSeriesPayload | null>;
  readResults?: (directory: string, sessionId: string, targetJobId?: string | null, viewer?: string, revision?: string) => Promise<ImportedResultSeriesPayload | null>;
  request: (directory: string, sessionId: string, request: CadRequest) => Promise<CadReply>;
}
