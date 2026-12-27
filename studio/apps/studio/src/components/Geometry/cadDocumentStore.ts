import type { CadDisplay, CadDocument, CadPreviewRigidMesh } from '../../geometry/precisionCad';
import { computeBodyKeys } from './cadEntityStats';
import type { PrecisionCadMesh } from './PrecisionCadViewport';

export interface CadDocumentMeta {
  document: CadDocument;
  measurements: { volume_mm3: number };
  movable_face_ids?: string[];
  import?: CadDisplay['import'];
  /** Deduplicated face IDs in first-seen order (lightweight metadata; never stores per-triangle arrays). */
  uniqueFaceIds: string[];
  /** Deduplicated body keys in first-seen order for the model tree. */
  uniqueBodyKeys: string[];
  /** Triangle & vertex counts for lightweight diagnostics without holding heavy buffers in React state. */
  vertexCount: number;
  triangleCount: number;
  /** Monotonic generation incremented on every publish or clear. */
  generation: number;
}

export interface CadLayerBuffers {
  key: string;
  gridLeafBoxesM: Float32Array | null;
  solidPositionsM: Float32Array | null;
  fluidPositionsM: Float32Array | null;
  binaryRigids: CadPreviewRigidMesh[] | null;
}

function extractUniqueFaceIds(mesh: PrecisionCadMesh): string[] {
  if (mesh.faces?.table && mesh.faces.keys) {
    const { table, keys } = mesh.faces;
    const seen = new Uint8Array(table.length);
    const ordered: string[] = [];
    for (let i = 0; i < keys.length; i++) {
      const idx = keys[i];
      if (idx < table.length && !seen[idx]) {
        seen[idx] = 1;
        ordered.push(table[idx]);
      }
    }
    return ordered;
  }
  const seen = new Set<string>();
  const ordered: string[] = [];
  for (let i = 0; i < mesh.face_ids.length; i++) {
    const face = mesh.face_ids[i];
    if (!seen.has(face)) {
      seen.add(face);
      ordered.push(face);
    }
  }
  return ordered;
}

function extractUniqueBodyKeys(mesh: PrecisionCadMesh): string[] {
  const triCount = mesh.indices ? Math.floor(mesh.indices.length / 3) : mesh.triangles.length;
  if (triCount === 0) return [];
  if (mesh.instances?.table && mesh.instances.keys && mesh.instances.keys.length === triCount) {
    const { table, keys } = mesh.instances;
    const seen = new Uint8Array(table.length);
    const ordered: string[] = [];
    let hasUninstanced = false;
    for (let i = 0; i < keys.length; i++) {
      const idx = keys[i];
      if (idx >= table.length || !table[idx]) {
        hasUninstanced = true;
        break;
      }
      if (!seen[idx]) {
        seen[idx] = 1;
        ordered.push(`instance:${table[idx]}`);
      }
    }
    if (!hasUninstanced && ordered.length > 0) return ordered;
  }
  const keys = computeBodyKeys(mesh);
  const seen = new Set<string>();
  const ordered: string[] = [];
  for (let i = 0; i < keys.length; i++) {
    const k = keys[i];
    if (k && !seen.has(k)) {
      seen.add(k);
      ordered.push(k);
    }
  }
  return ordered;
}

/**
 * External non-React viewport data store for Precision CAD geometry and discretization buffers.
 *
 * Keeps multi-megabyte TypedArrays (`vertices_f64`, `triangles_u32`, `face_ids`,
 * `leaf_boxes_m`, `positions_m`, binary rigid meshes) strictly outside React `useState`
 * so UI state updates never traverse or retain heavy geometry buffers across renders.
 */
export class CadDocumentStore {
  private currentDisplay: CadDisplay | null = null;
  private currentMeta: CadDocumentMeta | null = null;
  private generation = 0;
  private layerBuffers: CadLayerBuffers = {
    key: '',
    gridLeafBoxesM: null,
    solidPositionsM: null,
    fluidPositionsM: null,
    binaryRigids: null,
  };
  private layerGeneration = 0;
  private readonly listeners = new Set<() => void>();

  subscribe(listener: () => void): () => void {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  }

  private notify(): void {
    for (const listener of this.listeners) {
      listener();
    }
  }

  /** Publish a new CAD display payload, immediately dropping any previous revision's heavy mesh reference. */
  publish(display: CadDisplay | null): CadDocumentMeta | null {
    this.generation += 1;
    this.currentDisplay = display;
    if (!display) {
      this.currentMeta = null;
      this.clearLayerBuffers();
      this.notify();
      return null;
    }
    const mesh = display.mesh as PrecisionCadMesh;
    const vertexCount = mesh.xyz ? Math.floor(mesh.xyz.length / 3) : mesh.vertices.length;
    const triangleCount = mesh.indices ? Math.floor(mesh.indices.length / 3) : mesh.triangles.length;
    const meta: CadDocumentMeta = {
      document: display.document,
      measurements: display.measurements,
      movable_face_ids: display.movable_face_ids,
      import: display.import,
      uniqueFaceIds: extractUniqueFaceIds(mesh),
      uniqueBodyKeys: extractUniqueBodyKeys(mesh),
      vertexCount,
      triangleCount,
      generation: this.generation,
    };
    this.currentMeta = meta;
    this.clearLayerBuffers();
    this.notify();
    return meta;
  }

  /** Read heavy mesh buffers only when `(documentId, revision, generation)` matches the live store revision. */
  getMesh(
    documentId: string | null,
    revision: number | string | null,
    generation?: number
  ): PrecisionCadMesh | null {
    if (!this.currentDisplay || !this.currentMeta) return null;
    if (documentId == null || revision == null) return null;
    if (this.currentMeta.document.id !== documentId) return null;
    if (this.currentMeta.document.revision !== revision) return null;
    if (generation !== undefined && this.currentMeta.generation !== generation) return null;
    return this.currentDisplay.mesh as PrecisionCadMesh;
  }

  getCurrentDisplay(): CadDisplay | null {
    return this.currentDisplay;
  }

  getMeta(): CadDocumentMeta | null {
    return this.currentMeta;
  }

  getGeneration(): number {
    return this.generation;
  }

  setGridLeafBoxes(key: string, data: Float32Array | null): number {
    if (data && this.layerBuffers.key !== key) {
      this.layerBuffers = {
        key,
        gridLeafBoxesM: data,
        solidPositionsM: null,
        fluidPositionsM: null,
        binaryRigids: null,
      };
    } else {
      if (data) this.layerBuffers.key = key;
      this.layerBuffers.gridLeafBoxesM = data;
    }
    this.layerGeneration += 1;
    return this.layerGeneration;
  }

  setSolidPositions(key: string, data: Float32Array | null): number {
    if (data && this.layerBuffers.key !== key) {
      this.layerBuffers = {
        key,
        gridLeafBoxesM: null,
        solidPositionsM: data,
        fluidPositionsM: null,
        binaryRigids: null,
      };
    } else {
      if (data) this.layerBuffers.key = key;
      this.layerBuffers.solidPositionsM = data;
    }
    this.layerGeneration += 1;
    return this.layerGeneration;
  }

  setFluidPositions(key: string, data: Float32Array | null): number {
    if (data && this.layerBuffers.key !== key) {
      this.layerBuffers = {
        key,
        gridLeafBoxesM: null,
        solidPositionsM: null,
        fluidPositionsM: data,
        binaryRigids: null,
      };
    } else {
      if (data) this.layerBuffers.key = key;
      this.layerBuffers.fluidPositionsM = data;
    }
    this.layerGeneration += 1;
    return this.layerGeneration;
  }

  setBinaryRigids(key: string, data: CadPreviewRigidMesh[] | null): number {
    if (data && this.layerBuffers.key !== key) {
      this.layerBuffers = {
        key,
        gridLeafBoxesM: null,
        solidPositionsM: null,
        fluidPositionsM: null,
        binaryRigids: data,
      };
    } else {
      if (data) this.layerBuffers.key = key;
      this.layerBuffers.binaryRigids = data;
    }
    this.layerGeneration += 1;
    return this.layerGeneration;
  }

  getLayerBuffers(key: string): CadLayerBuffers | null {
    if (!key || this.layerBuffers.key !== key) return null;
    return this.layerBuffers;
  }

  clearLayerBuffers(): number {
    this.layerBuffers = {
      key: '',
      gridLeafBoxesM: null,
      solidPositionsM: null,
      fluidPositionsM: null,
      binaryRigids: null,
    };
    this.layerGeneration += 1;
    return this.layerGeneration;
  }

  /** Immediately drop all heavy geometry & discretization TypedArray references (on switch or unmount). */
  clear(): void {
    this.generation += 1;
    this.currentDisplay = null;
    this.currentMeta = null;
    this.clearLayerBuffers();
    this.notify();
  }
}
