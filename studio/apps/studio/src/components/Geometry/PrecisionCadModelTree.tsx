import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Check,
  ChevronDown,
  ChevronRight,
  Eye,
  EyeOff,
  Info,
  Pin,
  PinOff,
  RotateCcw,
  Search,
  X,
} from 'lucide-react';
import { ParticleDotsIcon } from '../DeliverableFileIcon';
import { HintTooltip } from '../ui/Tooltip';
import { defineMessages, useIntl } from '../../i18n';
import type {
  CadAppliedDataset,
  CadDocument,
  CadFeature,
} from '../../geometry/precisionCad';
import { computeBodyKeys } from './cadEntityStats';
import {
  CiteQuoteIcon,
  CuteModelingTreeIcon,
  ModelTreeIcon,
  classifyFeaturePhase,
  formatFeatureSummary,
  resolveDocumentIconKind,
  resolveFeatureIconKind,
  resolveFeaturePhase,
} from './ModelTreeIcons';
import { datasetPath, hasGridTopology, type PrecisionCadLayers } from './PrecisionCadPreprocessing';
import type { PrecisionCadMesh } from './PrecisionCadViewport';

const messages = defineMessages({
  modelTree: { id: 'precisionCad.modelTree', defaultMessage: 'Model tree' },
  featureModel: { id: 'precisionCad.featureModel', defaultMessage: 'Feature model' },
  geometryGroup: { id: 'precisionCad.geometryGroup', defaultMessage: 'Geometry features' },
  rigidGeometryGroup: { id: 'mpm.viewer.solidRigid', defaultMessage: 'Rigid' },
  solidGeometryGroup: { id: 'precisionCad.solidGeometryGroup', defaultMessage: 'Solid' },
  fluidGeometryGroup: { id: 'precisionCad.fluidGeometryGroup', defaultMessage: 'Fluid' },
  preprocessGroup: {
    id: 'precisionCad.preprocessGroup',
    defaultMessage: 'Particles & discretization',
  },
  searchPlaceholder: {
    id: 'precisionCad.treeSearchPlaceholder',
    defaultMessage: 'Filter features, particles, mesh…',
  },
  filterAll: { id: 'precisionCad.filterAll', defaultMessage: 'All' },
  filterGeometry: { id: 'precisionCad.filterGeometry', defaultMessage: 'Geometry' },
  filterParticles: { id: 'precisionCad.filterParticles', defaultMessage: 'Particles' },
  filterMesh: { id: 'precisionCad.filterMesh', defaultMessage: 'Grid & Mesh' },
  expandAll: { id: 'precisionCad.expandAll', defaultMessage: 'Expand all' },
  collapseAll: { id: 'precisionCad.collapseAll', defaultMessage: 'Collapse all' },
  showAllLayers: { id: 'precisionCad.showAllLayers', defaultMessage: 'Show all' },
  particlesOnly: { id: 'precisionCad.particlesOnly', defaultMessage: 'Particles only' },
  toggleBody: { id: 'precisionCad.toggleBody', defaultMessage: 'Toggle CAD body visibility' },
  toggleSolidGroup: {
    id: 'precisionCad.toggleSolidGroup',
    defaultMessage: 'Toggle solid geometry visibility',
  },
  toggleFluidGroup: {
    id: 'precisionCad.toggleFluidGroup',
    defaultMessage: 'Toggle fluid geometry visibility',
  },
  hideEntity: { id: 'precisionCad.hideEntity', defaultMessage: 'Hide entity' },
  showEntity: { id: 'precisionCad.showEntity', defaultMessage: 'Show entity' },
  citeEntity: { id: 'precisionCad.citeEntity', defaultMessage: 'Cite to chat' },
  treeContextCite: { id: 'precisionCad.treeContextCite', defaultMessage: 'Cite' },
  treeContextProperties: { id: 'precisionCad.treeContextProperties', defaultMessage: 'Properties' },
  treeContextHide: { id: 'precisionCad.treeContextHide', defaultMessage: 'Hide' },
  treeContextRestoreCurrent: {
    id: 'precisionCad.treeContextRestoreCurrent',
    defaultMessage: 'Restore this hidden',
  },
  treeContextRestoreAll: {
    id: 'precisionCad.treeContextRestoreAll',
    defaultMessage: 'Restore all hidden',
  },
  toggleGrid: { id: 'precisionCad.toggleGrid', defaultMessage: 'Toggle Cartesian grid' },
  pinTree: { id: 'precisionCad.pinTree', defaultMessage: 'Pin model tree open' },
  unpinTree: { id: 'precisionCad.unpinTree', defaultMessage: 'Unpin model tree' },
  solidParticles: { id: 'precisionCad.solidParticlesNode', defaultMessage: 'Solid particles' },
  fluidParticles: { id: 'precisionCad.fluidParticlesNode', defaultMessage: 'Fluid particles' },
  isolateSolid: { id: 'precisionCad.isolateSolid', defaultMessage: 'Isolate solid' },
  isolateFluid: { id: 'precisionCad.isolateFluid', defaultMessage: 'Isolate fluid' },
  cartesianGrid: { id: 'precisionCad.grid', defaultMessage: 'Cartesian grid' },
  rectilinearGrid: { id: 'precisionCad.rectilinearGrid', defaultMessage: 'Rectilinear grid' },
  octreeGrid: { id: 'precisionCad.octreeGrid', defaultMessage: 'Octree grid' },
  tetrahedralMesh: { id: 'precisionCad.tetrahedralMesh', defaultMessage: 'Tetrahedral mesh' },
  gridCellsCount: {
    id: 'precisionCad.gridCellsCount',
    defaultMessage: '{cells, number} cells',
  },
  meshCounts: {
    id: 'precisionCad.treeMeshCompact',
    defaultMessage: '{nodes, number} pts · {elements, number} tet',
  },
  plateBaseFeature: { id: 'precisionCad.plateBaseFeature', defaultMessage: 'Base plate block' },
  plateHoleFeature: { id: 'precisionCad.plateHoleFeature', defaultMessage: 'Through-hole cut' },
  revealDataset: { id: 'precisionCad.revealDataset', defaultMessage: 'Show dataset files' },
  noMatches: {
    id: 'precisionCad.treeNoMatches',
    defaultMessage: 'No items match your filter.',
  },
  box: { id: 'precisionCad.box', defaultMessage: 'Box' },
  cylinder: { id: 'precisionCad.cylinder', defaultMessage: 'Cylinder' },
  sphere: { id: 'precisionCad.sphere', defaultMessage: 'Sphere' },
  cone: { id: 'precisionCad.cone', defaultMessage: 'Cone' },
  wedge: { id: 'precisionCad.wedge', defaultMessage: 'Wedge' },
  torus: { id: 'precisionCad.torus', defaultMessage: 'Torus' },
  ellipsoid: { id: 'precisionCad.ellipsoid', defaultMessage: 'Ellipsoid' },
  plane: { id: 'precisionCad.plane', defaultMessage: 'Datum plane' },
  sketch: { id: 'precisionCad.sketch', defaultMessage: 'Sketch' },
  extrude: { id: 'precisionCad.extrude', defaultMessage: 'Extrude' },
  revolve: { id: 'precisionCad.revolve', defaultMessage: 'Revolve' },
  loft: { id: 'precisionCad.loft', defaultMessage: 'Loft' },
  sweep: { id: 'precisionCad.sweep', defaultMessage: 'Sweep' },
  boolean: { id: 'precisionCad.boolean', defaultMessage: 'Boolean' },
  transform: { id: 'precisionCad.transform', defaultMessage: 'Translate' },
  pattern: { id: 'precisionCad.pattern', defaultMessage: 'Pattern' },
  shell: { id: 'precisionCad.shell', defaultMessage: 'Shell' },
  fillet: { id: 'precisionCad.fillet', defaultMessage: 'Fillet' },
  chamfer: { id: 'precisionCad.chamfer', defaultMessage: 'Chamfer' },
  assembly: { id: 'precisionCad.assembly', defaultMessage: 'Assembly' },
  brep: { id: 'precisionCad.importedFeature', defaultMessage: 'Imported shape' },
  offset_face: { id: 'precisionCad.offsetFaceFeature', defaultMessage: 'Face offset' },
  treeVolumeFooter: {
    id: 'precisionCad.treeVolumeFooter',
    defaultMessage: 'Volume {volume} mm³',
  },
});

const featureMessages = new Map(
  Object.entries({
    box: messages.box,
    cylinder: messages.cylinder,
    sphere: messages.sphere,
    cone: messages.cone,
    wedge: messages.wedge,
    prism: messages.wedge,
    torus: messages.torus,
    ellipsoid: messages.ellipsoid,
    plane: messages.plane,
    sketch: messages.sketch,
    extrude: messages.extrude,
    revolve: messages.revolve,
    loft: messages.loft,
    sweep: messages.sweep,
    boolean: messages.boolean,
    transform: messages.transform,
    pattern: messages.pattern,
    shell: messages.shell,
    fillet: messages.fillet,
    chamfer: messages.chamfer,
    assembly: messages.assembly,
    brep: messages.brep,
    offset_face: messages.offset_face,
  })
);

type TreeCategory = 'all' | 'geometry' | 'particles' | 'mesh';

type TreeContextMenuState = {
  x: number;
  y: number;
  entityId: string;
  label: string;
  bodyKeys: string[];
  isHidden: boolean;
};

type Props = {
  documents: CadDocument[];
  document: CadDocument;
  rigidFeatureBodies?: ReadonlyMap<string, string[]>;
  mesh?: PrecisionCadMesh | null;
  uniqueBodyKeys?: readonly string[];
  volumeMm3?: number;
  working: boolean;
  datasets: CadAppliedDataset[];
  selectedDatasetPath: string;
  layers: PrecisionCadLayers | null;
  showBody: boolean;
  hiddenBodyIds?: ReadonlySet<string>;
  hiddenFaceIds?: ReadonlySet<string>;
  highlightedEntityId?: string | null;
  onSelectDocument: (documentId: string) => void;
  onToggleBody: () => void;
  onToggleEntityVisibility?: (bodyKeys: string[]) => void;
  onSetEntityHidden?: (bodyKeys: string[], hidden: boolean) => void;
  onRestoreAllHidden?: () => void;
  onHighlightEntity?: (entityId: string | null, bodyKeys: string[]) => void;
  onInspectEntity?: (bodyKeys: string[]) => void;
  onCiteEntity?: (entity: { id: string; label: string }) => void;
  onToggleGrid: () => void;
  onToggleSolidParticles: () => void;
  onToggleFluidParticles: () => void;
  onIsolatePhase: (phase: 'solid' | 'fluid') => void;
  onShowAllLayers: () => void;
  onParticlesOnly: () => void;
};

export function formatDocumentName(
  doc: CadDocument,
  featureModelLabel: string,
  index: number
): string {
  const explicitName = doc.name?.trim() || doc.label?.trim();
  if (explicitName) {
    return explicitName;
  }
  if (doc.model_type === 'rectangular_through_hole_plate') {
    return `${doc.parameters.width_mm} × ${doc.parameters.depth_mm} × ${doc.parameters.thickness_mm} mm`;
  }
  const features = Array.isArray(doc.parameters.features) ? doc.parameters.features : [];
  if (doc.model_type === 'surface_mesh') {
    const firstLabel = features[0]?.label?.trim();
    if (firstLabel) return firstLabel;
  }
  const named = [...features]
    .reverse()
    .find((feat) => typeof feat.label === 'string' && feat.label.trim().length > 0);
  if (named?.label?.trim()) {
    return named.label.trim();
  }
  return `${featureModelLabel} #${index + 1}`;
}

export function PrecisionCadModelTree({
  documents,
  document: model,
  rigidFeatureBodies,
  mesh = null,
  uniqueBodyKeys: providedBodyKeys,
  volumeMm3,
  working,
  datasets,
  selectedDatasetPath,
  layers,
  showBody,
  hiddenBodyIds,
  hiddenFaceIds,
  highlightedEntityId = null,
  onSelectDocument,
  onToggleBody,
  onToggleEntityVisibility,
  onSetEntityHidden,
  onRestoreAllHidden,
  onHighlightEntity,
  onInspectEntity,
  onCiteEntity,
  onToggleGrid,
  onToggleSolidParticles,
  onToggleFluidParticles,
  onIsolatePhase,
  onShowAllLayers,
  onParticlesOnly,
}: Props) {
  const intl = useIntl();
  const containerRef = useRef<HTMLDivElement>(null);
  const contextMenuRef = useRef<HTMLDivElement>(null);
  const searchRef = useRef<HTMLInputElement>(null);
  const leaveTimerRef = useRef<number | null>(null);

  const [hovered, setHovered] = useState(false);
  const [pinned, setPinned] = useState(false);
  const [searchFocused, setSearchFocused] = useState(false);
  const [search, setSearch] = useState('');
  const [category, setCategory] = useState<TreeCategory>('all');
  const [citedId, setCitedId] = useState<string | null>(null);
  const [treeContextMenu, setTreeContextMenu] = useState<TreeContextMenuState | null>(null);
  const [expanded, setExpanded] = useState<{
    geometry: boolean;
    rigid: boolean;
    solid: boolean;
    fluid: boolean;
    particles: boolean;
  }>({
    geometry: true,
    rigid: true,
    solid: true,
    fluid: true,
    particles: true,
  });

  const isOpen = hovered || pinned || searchFocused || Boolean(treeContextMenu);
  const totalHiddenCount = (hiddenBodyIds?.size ?? 0) + (hiddenFaceIds?.size ?? 0) + (showBody ? 0 : 1);

  useEffect(() => {
    return () => {
      if (leaveTimerRef.current !== null) window.clearTimeout(leaveTimerRef.current);
    };
  }, []);

  useEffect(() => {
    if (!isOpen) return undefined;
    const handlePointerDown = (event: MouseEvent) => {
      const target = event.target as Node;
      if (contextMenuRef.current && contextMenuRef.current.contains(target)) {
        return;
      }
      setTreeContextMenu(null);
      if (containerRef.current && !containerRef.current.contains(target)) {
        setPinned(false);
        setHovered(false);
        setSearchFocused(false);
      }
    };
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        if (treeContextMenu) {
          setTreeContextMenu(null);
          return;
        }
        setPinned(false);
        setHovered(false);
        setSearchFocused(false);
      }
    };
    window.addEventListener('mousedown', handlePointerDown);
    window.addEventListener('keydown', handleKeyDown);
    return () => {
      window.removeEventListener('mousedown', handlePointerDown);
      window.removeEventListener('keydown', handleKeyDown);
    };
  }, [isOpen, treeContextMenu]);

  const clearLeaveTimer = () => {
    if (leaveTimerRef.current !== null) {
      window.clearTimeout(leaveTimerRef.current);
      leaveTimerRef.current = null;
    }
  };

  const handleMouseEnter = () => {
    clearLeaveTimer();
    setHovered(true);
  };

  const handleMouseLeave = () => {
    clearLeaveTimer();
    leaveTimerRef.current = window.setTimeout(() => {
      setHovered(false);
    }, 220);
  };

  const activeDataset = useMemo(
    () => datasets.find((item) => datasetPath(item) === selectedDatasetPath) ?? datasets[0] ?? null,
    [datasets, selectedDatasetPath]
  );

  const meshDatasets = useMemo(
    () =>
      datasets.filter(
        (item): item is Extract<CadAppliedDataset, { kind: 'mesh' }> => item.kind === 'mesh'
      ),
    [datasets]
  );

  const discretizationDatasets = useMemo(
    () =>
      datasets.filter(
        (item): item is Extract<CadAppliedDataset, { kind: 'discretization' }> =>
          item.kind === 'discretization'
      ),
    [datasets]
  );

  const activeDiscretization =
    activeDataset?.kind === 'discretization'
      ? activeDataset
      : (discretizationDatasets[0] ?? null);

  const featureItems = useMemo<CadFeature[]>(() => {
    if (model.model_type === 'feature_model' || model.model_type === 'surface_mesh') {
      return Array.isArray(model.parameters.features) ? model.parameters.features : [];
    }
    return [
      {
        id: 'plate_base',
        kind: 'box',
        label: intl.formatMessage(messages.plateBaseFeature),
        width_mm: model.parameters.width_mm,
        depth_mm: model.parameters.depth_mm,
        height_mm: model.parameters.thickness_mm,
      },
      {
        id: 'plate_hole',
        kind: 'cylinder',
        label: intl.formatMessage(messages.plateHoleFeature),
        radius_mm: model.parameters.hole_radius_mm,
        height_mm: model.parameters.thickness_mm,
      },
    ];
  }, [intl, model]);

  const { uniqueBodyKeys, bodyKeySet } = useMemo(() => {
    if (providedBodyKeys) {
      return {
        uniqueBodyKeys: [...providedBodyKeys],
        bodyKeySet: new Set(providedBodyKeys),
      };
    }
    if (!mesh || mesh.triangles.length === 0) {
      return { uniqueBodyKeys: [] as string[], bodyKeySet: new Set<string>() };
    }
    const keys = computeBodyKeys(mesh);
    const ordered: string[] = [];
    const seen = new Set<string>();
    for (const k of keys) {
      if (k && !seen.has(k)) {
        seen.add(k);
        ordered.push(k);
      }
    }
    return { uniqueBodyKeys: ordered, bodyKeySet: seen };
  }, [mesh, providedBodyKeys]);

  const instanceKeysBySource = useMemo(() => {
    const map = new Map<string, string[]>();
    for (const feat of featureItems) {
      if (feat.kind === 'assembly' && Array.isArray(feat.instances)) {
        for (const inst of feat.instances) {
          const key = `instance:${inst.id}`;
          if (!bodyKeySet.has(key)) continue;
          const list = map.get(inst.source) ?? [];
          if (!list.includes(key)) list.push(key);
          map.set(inst.source, list);
        }
      }
    }
    return map;
  }, [bodyKeySet, featureItems]);

  const resolveInstanceBodyKeys = useCallback(
    (instId: string, instSource: string): string[] => {
      const direct = `instance:${instId}`;
      if (bodyKeySet.has(direct)) return [direct];
      const bySource = `instance:${instSource}`;
      if (bodyKeySet.has(bySource)) return [bySource];
      return uniqueBodyKeys.length > 0 ? uniqueBodyKeys : [direct];
    },
    [bodyKeySet, uniqueBodyKeys]
  );

  const resolveFeatureBodyKeys = useCallback(
    (feature: CadFeature): string[] => {
      // A combined world surface has one visibility state for all source features.
      const bound = rigidFeatureBodies?.get(feature.id);
      if (bound) return bound;
      if (feature.kind === 'assembly' && Array.isArray(feature.instances) && feature.instances.length > 0) {
        const keys = new Set<string>();
        for (const inst of feature.instances) {
          for (const k of resolveInstanceBodyKeys(inst.id, inst.source)) keys.add(k);
        }
        return Array.from(keys);
      }
      const direct = `instance:${feature.id}`;
      if (bodyKeySet.has(direct)) return [direct];
      const referenced = instanceKeysBySource.get(feature.id);
      if (referenced && referenced.length > 0) return referenced;
      return uniqueBodyKeys.length > 0 ? uniqueBodyKeys : [direct];
    },
    [bodyKeySet, instanceKeysBySource, resolveInstanceBodyKeys, uniqueBodyKeys, rigidFeatureBodies]
  );

  const isKeysHidden = useCallback(
    (keys: string[]): boolean => {
      if (!showBody) return true;
      if (!hiddenBodyIds || hiddenBodyIds.size === 0 || keys.length === 0) return false;
      return keys.every((key) => hiddenBodyIds.has(key));
    },
    [hiddenBodyIds, showBody]
  );

  const triggerVisibilityToggle = useCallback(
    (keys: string[]) => {
      if (onToggleEntityVisibility) {
        onToggleEntityVisibility(keys);
      } else {
        onToggleBody();
      }
    },
    [onToggleBody, onToggleEntityVisibility]
  );

  const { solidCount, fluidCount, cellCount } = useMemo(() => {
    const pSolid = layers?.preview.phases?.solid?.total_particles;
    const pFluid = layers?.preview.phases?.fluid?.total_particles;
    const hasExplicitPhasePreview = typeof pSolid === 'number' || typeof pFluid === 'number';
    let sCount = 0;
    let fCount = 0;
    if (hasExplicitPhasePreview) {
      sCount = pSolid ?? 0;
      fCount = pFluid ?? 0;
    } else if (layers?.preview.total_particles) {
      const hasFluidFeature = featureItems.some((item) => resolveFeaturePhase(item) === 'fluid');
      const hasSolidFeature = featureItems.some((item) => resolveFeaturePhase(item) === 'solid');
      if (hasFluidFeature && !hasSolidFeature) fCount = layers.preview.total_particles;
      else sCount = layers.preview.total_particles;
    } else if (activeDiscretization) {
      if (
        typeof activeDiscretization.solid_particle_count === 'number' ||
        typeof activeDiscretization.fluid_particle_count === 'number'
      ) {
        sCount = activeDiscretization.solid_particle_count ?? 0;
        fCount = activeDiscretization.fluid_particle_count ?? 0;
      } else if (activeDiscretization.particle_count > 0) {
        sCount = activeDiscretization.particle_count;
      }
    }
    const cells = layers?.preview.leaf_count ?? layers?.preview.cell_count ?? activeDiscretization?.cell_count ?? 0;
    return { solidCount: sCount, fluidCount: fCount, cellCount: cells };
  }, [activeDiscretization, featureItems, layers]);

  const normalizedQuery = search.trim().toLowerCase();

  const resolveFeatureDisplayName = useCallback(
    (feature: CadFeature) => {
      if (typeof feature.label === 'string' && feature.label.trim()) return feature.label;
      const msg = featureMessages.get(feature.kind);
      return msg ? intl.formatMessage(msg) : feature.kind;
    },
    [intl]
  );

  const geometryPhase = useCallback((feature: CadFeature) =>
    rigidFeatureBodies?.has(feature.id) ? 'rigid' : classifyFeaturePhase(feature), [rigidFeatureBodies]);

  const filteredFeatures = useMemo(() => {
    if (category !== 'all' && category !== 'geometry') return [];
    if (!normalizedQuery) return featureItems;
    const solidLabel = intl.formatMessage(messages.solidGeometryGroup).toLowerCase();
    const fluidLabel = intl.formatMessage(messages.fluidGeometryGroup).toLowerCase();
    return featureItems.filter((feature) => {
      const name = resolveFeatureDisplayName(feature).toLowerCase();
      const summary = (formatFeatureSummary(feature) ?? '').toLowerCase();
      const classifiedPhase = geometryPhase(feature);
      const phaseText = classifiedPhase === 'rigid'
        ? 'rigid ' + intl.formatMessage(messages.rigidGeometryGroup).toLowerCase()
        : classifiedPhase === 'fluid' ? `${classifiedPhase} ${fluidLabel}` : `${classifiedPhase} ${solidLabel}`;
      const instanceMatch = Array.isArray(feature.instances)
        ? feature.instances.some(
            (inst) =>
              inst.id.toLowerCase().includes(normalizedQuery) ||
              inst.source.toLowerCase().includes(normalizedQuery) ||
              (typeof inst.label === 'string' &&
                inst.label.toLowerCase().includes(normalizedQuery))
          )
        : false;
      return (
        name.includes(normalizedQuery) ||
        feature.id.toLowerCase().includes(normalizedQuery) ||
        feature.kind.toLowerCase().includes(normalizedQuery) ||
        summary.includes(normalizedQuery) ||
        phaseText.includes(normalizedQuery) ||
        instanceMatch
      );
    });
  }, [category, featureItems, intl, normalizedQuery, resolveFeatureDisplayName, geometryPhase]);

  const { solidFeatures, fluidFeatures, rigidFeatures } = useMemo(() => {
    const solid: CadFeature[] = [];
    const fluid: CadFeature[] = [];
    const rigid: CadFeature[] = [];
    for (const feature of filteredFeatures) {
      const phase = geometryPhase(feature);
      if (phase === 'rigid') rigid.push(feature);
      else if (phase === 'fluid') fluid.push(feature);
      else solid.push(feature);
    }
    return { solidFeatures: solid, fluidFeatures: fluid, rigidFeatures: rigid };
  }, [filteredFeatures, geometryPhase]);

  const { solidGroupBodyKeys, fluidGroupBodyKeys, rigidGroupBodyKeys } = useMemo(() => {
    const solidKeys = new Set<string>();
    const fluidKeys = new Set<string>();
    const rigidKeys = new Set<string>();
    for (const feat of featureItems) {
      if (feat.kind === 'assembly' && Array.isArray(feat.instances) && feat.instances.length > 0) {
        for (const inst of feat.instances) {
          const instPhase = resolveFeaturePhase(inst) ?? geometryPhase(feat);
          const keys = resolveInstanceBodyKeys(inst.id, inst.source);
          for (const k of keys) {
            if (instPhase === 'rigid') rigidKeys.add(k);
            else if (instPhase === 'fluid') fluidKeys.add(k);
            else solidKeys.add(k);
          }
        }
      } else {
        const phase = geometryPhase(feat);
        const keys = resolveFeatureBodyKeys(feat);
        for (const k of keys) {
          if (phase === 'rigid') rigidKeys.add(k);
          else if (phase === 'fluid') fluidKeys.add(k);
          else solidKeys.add(k);
        }
      }
    }
    return {
      rigidGroupBodyKeys: Array.from(rigidKeys),
      solidGroupBodyKeys: Array.from(solidKeys),
      fluidGroupBodyKeys: Array.from(fluidKeys),
    };
  }, [featureItems, resolveFeatureBodyKeys, resolveInstanceBodyKeys, geometryPhase]);

  const showParticlesSection =
    (category === 'all' || category === 'particles' || category === 'mesh') &&
    (Boolean(layers) || datasets.length > 0);

  const activeGridKind = layers?.preview.grid_kind ?? activeDiscretization?.grid_kind;
  const activeGridMessage =
    activeGridKind === 'octree'
      ? messages.octreeGrid
      : activeGridKind === 'orthogonal' || activeGridKind === 'rectilinear'
        ? messages.rectilinearGrid
        : messages.cartesianGrid;
  const activeGridLabel = intl.formatMessage(activeGridMessage);

  const showGridRow =
    (category === 'all' || category === 'mesh') &&
    Boolean(layers || activeDiscretization) &&
    (!normalizedQuery ||
      activeGridLabel.toLowerCase().includes(normalizedQuery) ||
      intl.formatMessage(messages.cartesianGrid).toLowerCase().includes(normalizedQuery) ||
      'grid'.includes(normalizedQuery) ||
      'octree'.includes(normalizedQuery));

  const showSolidRow =
    (category === 'all' || category === 'particles') &&
    solidCount > 0 &&
    (!normalizedQuery ||
      intl.formatMessage(messages.solidParticles).toLowerCase().includes(normalizedQuery) ||
      'solid'.includes(normalizedQuery));

  const showFluidRow =
    (category === 'all' || category === 'particles') &&
    fluidCount > 0 &&
    (!normalizedQuery ||
      intl.formatMessage(messages.fluidParticles).toLowerCase().includes(normalizedQuery) ||
      'fluid'.includes(normalizedQuery) ||
      'water'.includes(normalizedQuery));

  const filteredMeshes = useMemo(() => {
    if (category !== 'all' && category !== 'mesh') return [];
    if (!normalizedQuery) return meshDatasets;
    const label = intl.formatMessage(messages.tetrahedralMesh).toLowerCase();
    return meshDatasets.filter(
      (m) => label.includes(normalizedQuery) || m.mesh_path.toLowerCase().includes(normalizedQuery)
    );
  }, [category, intl, meshDatasets, normalizedQuery]);

  const handleCite = useCallback(
    (id: string, label: string) => {
      onCiteEntity?.({ id, label });
      setCitedId(id);
      window.setTimeout(() => setCitedId((prev) => (prev === id ? null : prev)), 1100);
    },
    [onCiteEntity]
  );

  const handleSelectRow = useCallback(
    (entityId: string, bodyKeys: string[]) => {
      if (!onHighlightEntity) return;
      if (highlightedEntityId === entityId) {
        onHighlightEntity(null, []);
      } else {
        onHighlightEntity(entityId, bodyKeys);
      }
    },
    [highlightedEntityId, onHighlightEntity]
  );

  const handleRowContextMenu = useCallback(
    (
      event: React.MouseEvent,
      entityId: string,
      label: string,
      bodyKeys: string[],
      isHidden: boolean
    ) => {
      event.preventDefault();
      event.stopPropagation();
      onHighlightEntity?.(entityId, bodyKeys);
      const menuW = 196;
      const menuH = 196;
      const vw = typeof window !== 'undefined' ? window.innerWidth : 1280;
      const vh = typeof window !== 'undefined' ? window.innerHeight : 800;
      const x = Math.max(8, Math.min(event.clientX, vw - menuW - 8));
      const y = Math.max(8, Math.min(event.clientY, vh - menuH - 8));
      setTreeContextMenu({ x, y, entityId, label, bodyKeys, isHidden });
    },
    [onHighlightEntity]
  );

  const solidVisible = layers?.showSolidParticles ?? false;
  const fluidVisible = layers?.showFluidParticles ?? false;
  const gridVisible = layers?.showGrid ?? false;
  const hasAnyParticles = solidCount > 0 || fluidCount > 0;
  const treeTitle = intl.formatMessage(messages.modelTree);

  const hasVisibleMatches =
    filteredFeatures.length > 0 ||
    showGridRow ||
    showSolidRow ||
    showFluidRow ||
    filteredMeshes.length > 0;

  return (
    <div
      ref={containerRef}
      data-testid="cad-model-tree"
      className="no-drag pointer-events-auto relative"
      onMouseEnter={handleMouseEnter}
      onMouseLeave={handleMouseLeave}
    >
      {/* Floating Model Tree Pill Trigger (aligned with top-right viewport controls) */}
      <button
        type="button"
        role="combobox"
        aria-label={treeTitle}
        aria-expanded={isOpen}
        disabled={working}
        onClick={() => {
          setPinned((prev) => !prev);
          setHovered(true);
        }}
        className="viewport-panel viewport-button viewport-border viewport-text inline-flex h-7 items-center gap-1.5 rounded-full border px-3 text-xs font-medium shadow-xs backdrop-blur-md transition-colors outline-none focus-visible:ring-2 focus-visible:ring-ring"
      >
        <CuteModelingTreeIcon className="h-4 w-4 shrink-0" />
        <span className="truncate">{treeTitle}</span>
        <ChevronDown
          className={`h-3.5 w-3.5 shrink-0 opacity-75 transition-transform duration-150 ${
            isOpen ? 'rotate-180 opacity-100' : ''
          }`}
        />
      </button>

      {/* Floating Model Tree Popover */}
      <div
        data-testid="cad-model-tree-dropdown"
        aria-hidden={!isOpen}
        className={isOpen ? 'absolute left-0 top-full z-30 pt-1.5' : 'hidden'}
      >
        <div className="viewport-panel viewport-border viewport-text flex max-h-[min(64vh,440px)] w-[288px] max-w-[min(86vw,320px)] flex-col overflow-hidden rounded-2xl border text-sm shadow-xl backdrop-blur-xl">
          {/* Header + Search + Pin + Category Pills */}
          <div className="viewport-border space-y-1.5 border-b px-2.5 py-2">
            <div className="flex items-center justify-between gap-2 pb-0.5">
              <div className="flex min-w-0 items-center gap-1.5">
                <CuteModelingTreeIcon className="h-4 w-4 shrink-0 opacity-90" />
                <span className="truncate text-sm font-semibold tracking-tight">{treeTitle}</span>
              </div>
              <HintTooltip
                content={intl.formatMessage(pinned ? messages.unpinTree : messages.pinTree)}
                side="bottom"
              >
                <button
                  type="button"
                  onClick={() => {
                    setPinned((prev) => {
                      const next = !prev;
                      if (!next) setHovered(false);
                      return next;
                    });
                  }}
                  aria-label={intl.formatMessage(pinned ? messages.unpinTree : messages.pinTree)}
                  aria-pressed={pinned}
                  className={`viewport-border flex h-6 w-6 shrink-0 items-center justify-center rounded-lg border transition-colors ${
                    pinned
                      ? 'viewport-soft opacity-100'
                      : 'viewport-button border-transparent opacity-70 hover:opacity-100'
                  }`}
                >
                  {pinned ? <PinOff className="h-3.5 w-3.5" /> : <Pin className="h-3.5 w-3.5" />}
                </button>
              </HintTooltip>
            </div>
            <div className="flex items-center gap-1.5">
              <div className="viewport-soft viewport-border flex min-w-0 flex-1 items-center gap-1.5 rounded-lg border px-2 py-1 focus-within:border-[var(--viewport-accent,#2563eb)]">
                <Search className="h-3.5 w-3.5 shrink-0 opacity-60" />
                <input
                  ref={searchRef}
                  type="text"
                  value={search}
                  onFocus={() => setSearchFocused(true)}
                  onBlur={() => setSearchFocused(false)}
                  onChange={(e) => setSearch(e.currentTarget.value)}
                  placeholder={intl.formatMessage(messages.searchPlaceholder)}
                  className="min-w-0 flex-1 bg-transparent text-xs placeholder:opacity-55 focus:outline-none"
                />
                {search && (
                  <button
                    type="button"
                    onClick={() => setSearch('')}
                    className="rounded p-0.5 opacity-65 hover:opacity-100"
                  >
                    <X className="h-3 w-3" />
                  </button>
                )}
              </div>
            </div>

            <div className="flex flex-wrap items-center justify-between gap-1">
              <div className="flex flex-wrap items-center gap-1">
                {(
                  [
                    ['all', messages.filterAll],
                    ['geometry', messages.filterGeometry],
                    ['particles', messages.filterParticles],
                    ['mesh', messages.filterMesh],
                  ] as const
                ).map(([key, msg]) => (
                  <button
                    key={key}
                    type="button"
                    onClick={() => setCategory(key)}
                    className={`rounded-md px-1.5 py-0.5 text-xs font-medium transition-colors ${
                      category === key
                        ? 'viewport-soft viewport-border border font-semibold'
                        : 'viewport-button opacity-75 hover:opacity-100'
                    }`}
                  >
                    {intl.formatMessage(msg)}
                  </button>
                ))}
              </div>
              <div className="flex items-center gap-1">
                <button
                  type="button"
                  onClick={() =>
                    setExpanded({ geometry: true, rigid: true, solid: true, fluid: true, particles: true })
                  }
                  className="viewport-button rounded viewport-muted px-1.5 py-0.5 text-xs hover:text-[var(--viewport-text)]"
                >
                  {intl.formatMessage(messages.expandAll)}
                </button>
                <button
                  type="button"
                  onClick={() =>
                    setExpanded({ geometry: false, rigid: false, solid: false, fluid: false, particles: false })
                  }
                  className="viewport-button rounded viewport-muted px-1.5 py-0.5 text-xs hover:text-[var(--viewport-text)]"
                >
                  {intl.formatMessage(messages.collapseAll)}
                </button>
              </div>
            </div>

            {hasAnyParticles && (
              <div className="flex items-center gap-1.5 pt-0.5">
                <button
                  type="button"
                  onClick={onShowAllLayers}
                  className="viewport-soft viewport-border viewport-button inline-flex items-center gap-1 rounded-md border px-1.5 py-0.5 text-xs transition-colors"
                >
                  <Eye className="h-3 w-3" />
                  {intl.formatMessage(messages.showAllLayers)}
                </button>
                <button
                  type="button"
                  onClick={onParticlesOnly}
                  className="viewport-soft viewport-border viewport-button inline-flex items-center gap-1 rounded-md border px-1.5 py-0.5 text-xs transition-colors"
                >
                  <ParticleDotsIcon className="h-3 w-3 text-amber-500 dark:text-amber-400" />
                  {intl.formatMessage(messages.particlesOnly)}
                </button>
              </div>
            )}
          </div>

          {/* Multi-version selector when follow-up turns created V1, V2, ... */}
          {documents.length > 1 && (
            <div className="viewport-border border-b px-2 py-1.5" data-testid="cad-version-list">
              <div className="space-y-0.5">
                {documents.map((doc, idx) => {
                  const selected = doc.id === model.id;
                  return (
                    <button
                      key={doc.id}
                      type="button"
                      disabled={working}
                      onClick={() => onSelectDocument(doc.id)}
                      className={`flex w-full items-center gap-1.5 rounded-md px-1.5 py-1 text-left transition-colors ${
                        selected
                          ? 'viewport-soft font-medium'
                          : 'viewport-button opacity-80 hover:opacity-100'
                      }`}
                    >
                      <ModelTreeIcon
                        kind={resolveDocumentIconKind(doc)}
                        className="h-3.5 w-3.5 shrink-0"
                      />
                      <span className="min-w-0 flex-1 truncate">
                        {formatDocumentName(doc, intl.formatMessage(messages.featureModel), idx)}
                      </span>
                      <span className="viewport-muted font-mono text-xs">V{idx + 1}</span>
                      {selected && <Check className="h-3 w-3 shrink-0 text-amber-500" />}
                    </button>
                  );
                })}
              </div>
            </div>
          )}

          {/* Hierarchical Tree Body */}
          <div className="min-h-0 flex-1 space-y-1 overflow-y-auto px-2 py-1.5">
            {/* Geometry Features Branch (Level 1) -> Solid & Fluid (Level 2) */}
            {(category === 'all' || category === 'geometry') && (
              <div>
                <div className="viewport-button flex items-center gap-1 rounded-md px-1 py-1">
                  <button
                    type="button"
                    onClick={() =>
                      setExpanded((prev) => ({ ...prev, geometry: !prev.geometry }))
                    }
                    className="flex min-w-0 flex-1 items-center gap-1.5 text-left font-medium"
                  >
                    {expanded.geometry ? (
                      <ChevronDown className="h-3.5 w-3.5 shrink-0 opacity-65" />
                    ) : (
                      <ChevronRight className="h-3.5 w-3.5 shrink-0 opacity-65" />
                    )}
                    <ModelTreeIcon kind="geometry" className="h-4 w-4 shrink-0 opacity-85" />
                    <span className="truncate">{intl.formatMessage(messages.geometryGroup)}</span>
                    <span className="viewport-soft ml-1 rounded px-1 text-xs opacity-80 tabular-nums">
                      {filteredFeatures.length}
                    </span>
                  </button>
                </div>

                {expanded.geometry && (
                  <div className="viewport-border ml-3 mt-0.5 space-y-1 border-l pl-2">
                    {(
                      [
                        {
                          key: 'solid' as const,
                          testId: 'cad-tree-solid-group',
                          eyeTestId: 'cad-tree-toggle-solid-visibility',
                          icon: 'solid_group' as const,
                          label: intl.formatMessage(messages.solidGeometryGroup),
                          toggleLabel: intl.formatMessage(messages.toggleSolidGroup),
                          items: solidFeatures,
                          bodyKeys: solidGroupBodyKeys,
                          isOpen: expanded.solid,
                        },
                        {
                          key: 'fluid' as const,
                          testId: 'cad-tree-fluid-group',
                          eyeTestId: 'cad-tree-toggle-fluid-visibility',
                          icon: 'fluid_group' as const,
                          label: intl.formatMessage(messages.fluidGeometryGroup),
                          toggleLabel: intl.formatMessage(messages.toggleFluidGroup),
                          items: fluidFeatures,
                          bodyKeys: fluidGroupBodyKeys,
                          isOpen: expanded.fluid,
                        },
                        {
                          key: 'rigid' as const,
                          testId: 'cad-tree-rigid-group',
                          eyeTestId: 'cad-tree-toggle-rigid-visibility',
                          icon: 'solid_group' as const,
                          label: intl.formatMessage(messages.rigidGeometryGroup),
                          toggleLabel: intl.formatMessage(messages.toggleBody),
                          items: rigidFeatures,
                          bodyKeys: rigidGroupBodyKeys,
                          isOpen: expanded.rigid,
                        },
                      ] as const
                    )
                      .filter((group) => (!normalizedQuery && group.key !== 'rigid') || group.items.length > 0)
                      .map((group) => {
                        const groupHidden =
                          group.bodyKeys.length > 0 ? isKeysHidden(group.bodyKeys) : !showBody;
                        const groupHasEntities =
                          group.items.length > 0 || group.bodyKeys.length > 0;

                        return (
                          <div key={group.key} data-testid={group.testId}>
                            <div className="viewport-button flex items-center gap-1 rounded-md px-1 py-1">
                              <button
                                type="button"
                                onClick={() =>
                                  setExpanded((prev) => ({
                                    ...prev,
                                    [group.key]: !prev[group.key],
                                  }))
                                }
                                className={`flex min-w-0 flex-1 items-center gap-1.5 text-left font-medium ${
                                  group.items.length === 0 ? 'opacity-55' : ''
                                }`}
                              >
                                {group.isOpen && group.items.length > 0 ? (
                                  <ChevronDown className="h-3 w-3 shrink-0 opacity-65" />
                                ) : (
                                  <ChevronRight className="h-3 w-3 shrink-0 opacity-65" />
                                )}
                                <ModelTreeIcon kind={group.icon} className="h-3.5 w-3.5 shrink-0" />
                                <span className="truncate text-sm">{group.label}</span>
                                <span className="viewport-soft ml-1 rounded px-1 text-xs opacity-80 tabular-nums">
                                  {group.items.length}
                                </span>
                              </button>
                              <HintTooltip content={group.toggleLabel} side="top">
                                <button
                                  type="button"
                                  data-testid={group.eyeTestId}
                                  disabled={!groupHasEntities}
                                  onClick={() => triggerVisibilityToggle(group.bodyKeys)}
                                  aria-label={group.toggleLabel}
                                  aria-pressed={!groupHidden}
                                  className={`viewport-button rounded p-0.5 transition-opacity disabled:pointer-events-none disabled:opacity-30 ${
                                    groupHidden
                                      ? 'opacity-55 hover:opacity-100'
                                      : 'opacity-75 hover:opacity-100'
                                  }`}
                                >
                                  {groupHidden ? (
                                    <EyeOff className="h-3.5 w-3.5" />
                                  ) : (
                                    <Eye className="h-3.5 w-3.5" />
                                  )}
                                </button>
                              </HintTooltip>
                            </div>

                            {group.isOpen && group.items.length > 0 && (
                              <ol className="viewport-border ml-2.5 mt-0.5 space-y-0.5 border-l pl-2">
                                {group.items.map((feature) => {
                                  const iconKind = resolveFeatureIconKind(feature);
                                  const label = resolveFeatureDisplayName(feature);
                                  const summary = formatFeatureSummary(feature);
                                  const isAssembly =
                                    feature.kind === 'assembly' &&
                                    Array.isArray(feature.instances) &&
                                    feature.instances.length > 0;
                                  const featBodyKeys = resolveFeatureBodyKeys(feature);
                                  const featHidden = isKeysHidden(featBodyKeys);
                                  const featHighlighted = highlightedEntityId === feature.id;

                                  return (
                                    <li key={feature.id} className="space-y-0.5">
                                      <div
                                        data-testid={`cad-tree-feature-row-${feature.id}`}
                                        data-highlighted={featHighlighted ? 'true' : 'false'}
                                        onClick={() => handleSelectRow(feature.id, featBodyKeys)}
                                        onContextMenu={(event) =>
                                          handleRowContextMenu(
                                            event,
                                            feature.id,
                                            label,
                                            featBodyKeys,
                                            featHidden
                                          )
                                        }
                                        className={`viewport-button group flex cursor-pointer items-center gap-1 rounded-md px-1.5 py-1 transition-colors ${
                                          featHighlighted
                                            ? 'bg-amber-500/15 ring-1 ring-amber-500/50'
                                            : ''
                                        }`}
                                      >
                                        <ModelTreeIcon
                                          kind={iconKind}
                                          className={`h-4 w-4 shrink-0 ${featHidden ? 'opacity-45' : ''}`}
                                        />
                                        <HintTooltip content={feature.id} side="top">
                                          <span
                                            className={`min-w-0 flex-1 truncate ${featHidden ? 'opacity-45 line-through' : ''}`}
                                          >
                                            {label}
                                          </span>
                                        </HintTooltip>
                                        {summary && (
                                          <span className="shrink-0 viewport-muted font-mono text-xs">
                                            {summary}
                                          </span>
                                        )}
                                        <div
                                          className="flex shrink-0 items-center gap-0.5"
                                          onClick={(e) => e.stopPropagation()}
                                        >
                                          <HintTooltip
                                            content={intl.formatMessage(
                                              featHidden ? messages.showEntity : messages.hideEntity
                                            )}
                                            side="top"
                                          >
                                            <button
                                              type="button"
                                              data-testid={`cad-tree-entity-visibility-${feature.id}`}
                                              onClick={() => triggerVisibilityToggle(featBodyKeys)}
                                              aria-label={`${intl.formatMessage(
                                                featHidden ? messages.showEntity : messages.hideEntity
                                              )}: ${label}`}
                                              aria-pressed={!featHidden}
                                              className={`rounded p-0.5 transition-opacity hover:opacity-100 focus:opacity-100 ${
                                                featHidden
                                                  ? 'opacity-85'
                                                  : 'opacity-45 group-hover:opacity-85'
                                              }`}
                                            >
                                              {featHidden ? (
                                                <EyeOff className="h-3 w-3" />
                                              ) : (
                                                <Eye className="h-3 w-3" />
                                              )}
                                            </button>
                                          </HintTooltip>
                                          <HintTooltip content={intl.formatMessage(messages.citeEntity)} side="top">
                                            <button
                                              type="button"
                                              data-testid={`cad-tree-cite-${feature.id}`}
                                              onClick={() => handleCite(feature.id, label)}
                                              aria-label={`${intl.formatMessage(messages.citeEntity)}: ${label}`}
                                              className="rounded p-0.5 opacity-45 transition-opacity hover:opacity-100 group-hover:opacity-85 focus:opacity-100"
                                            >
                                              {citedId === feature.id ? (
                                                <Check className="h-3 w-3 text-emerald-500" />
                                              ) : (
                                                <CiteQuoteIcon className="h-3 w-3" />
                                              )}
                                            </button>
                                          </HintTooltip>
                                        </div>
                                      </div>

                                      {isAssembly && (
                                        <ul className="viewport-border ml-3 space-y-0.5 border-l pl-2">
                                          {feature.instances!.map((inst) => {
                                            const instLabel =
                                              typeof inst.label === 'string' && inst.label
                                                ? inst.label
                                                : inst.id;
                                            const instKeys = resolveInstanceBodyKeys(
                                              inst.id,
                                              inst.source
                                            );
                                            const instHidden = isKeysHidden(instKeys);
                                            const instHighlighted = highlightedEntityId === inst.id;

                                            return (
                                              <li
                                                key={inst.id}
                                                data-testid={`cad-tree-instance-row-${inst.id}`}
                                                data-highlighted={instHighlighted ? 'true' : 'false'}
                                                onClick={() => handleSelectRow(inst.id, instKeys)}
                                                onContextMenu={(event) =>
                                                  handleRowContextMenu(
                                                    event,
                                                    inst.id,
                                                    instLabel,
                                                    instKeys,
                                                    instHidden
                                                  )
                                                }
                                                className={`viewport-button group flex cursor-pointer items-center gap-1 rounded px-1.5 py-0.5 transition-colors ${
                                                  instHighlighted
                                                    ? 'bg-amber-500/15 ring-1 ring-amber-500/50'
                                                    : ''
                                                }`}
                                              >
                                                <ModelTreeIcon
                                                  kind="instance"
                                                  className={`h-3.5 w-3.5 shrink-0 ${instHidden ? 'opacity-40' : 'opacity-75'}`}
                                                />
                                                <HintTooltip content={inst.id} side="top">
                                                  <span
                                                    className={`min-w-0 flex-1 truncate ${instHidden ? 'opacity-45 line-through' : 'opacity-90'}`}
                                                  >
                                                    {instLabel}
                                                  </span>
                                                </HintTooltip>
                                                <div
                                                  className="flex shrink-0 items-center gap-0.5"
                                                  onClick={(e) => e.stopPropagation()}
                                                >
                                                  <HintTooltip
                                                    content={intl.formatMessage(
                                                      instHidden
                                                        ? messages.showEntity
                                                        : messages.hideEntity
                                                    )}
                                                    side="top"
                                                  >
                                                    <button
                                                      type="button"
                                                      data-testid={`cad-tree-entity-visibility-${inst.id}`}
                                                      onClick={() => triggerVisibilityToggle(instKeys)}
                                                      aria-label={`${intl.formatMessage(
                                                        instHidden
                                                          ? messages.showEntity
                                                          : messages.hideEntity
                                                      )}: ${instLabel}`}
                                                      aria-pressed={!instHidden}
                                                      className={`rounded p-0.5 transition-opacity hover:opacity-100 focus:opacity-100 ${
                                                        instHidden
                                                          ? 'opacity-85'
                                                          : 'opacity-45 group-hover:opacity-85'
                                                      }`}
                                                    >
                                                      {instHidden ? (
                                                        <EyeOff className="h-3 w-3" />
                                                      ) : (
                                                        <Eye className="h-3 w-3" />
                                                      )}
                                                    </button>
                                                  </HintTooltip>
                                                  <HintTooltip content={intl.formatMessage(messages.citeEntity)} side="top">
                                                    <button
                                                      type="button"
                                                      data-testid={`cad-tree-cite-${inst.id}`}
                                                      onClick={() => handleCite(inst.id, instLabel)}
                                                      aria-label={`${intl.formatMessage(messages.citeEntity)}: ${instLabel}`}
                                                      className="rounded p-0.5 opacity-45 transition-opacity hover:opacity-100 group-hover:opacity-85 focus:opacity-100"
                                                    >
                                                      {citedId === inst.id ? (
                                                        <Check className="h-3 w-3 text-emerald-500" />
                                                      ) : (
                                                        <CiteQuoteIcon className="h-3 w-3" />
                                                      )}
                                                    </button>
                                                  </HintTooltip>
                                                </div>
                                              </li>
                                            );
                                          })}
                                        </ul>
                                      )}
                                    </li>
                                  );
                                })}
                              </ol>
                            )}
                          </div>
                        );
                      })}
                  </div>
                )}
              </div>
            )}

            {/* Particles, Grid & Mesh Discretization Branch */}
            {showParticlesSection && (
              <div>
                <div className="viewport-button flex items-center gap-1 rounded-md px-1 py-1">
                  <button
                    type="button"
                    onClick={() =>
                      setExpanded((prev) => ({ ...prev, particles: !prev.particles }))
                    }
                    className="flex min-w-0 flex-1 items-center gap-1.5 text-left font-medium"
                  >
                    {expanded.particles ? (
                      <ChevronDown className="h-3.5 w-3.5 shrink-0 opacity-65" />
                    ) : (
                      <ChevronRight className="h-3.5 w-3.5 shrink-0 opacity-65" />
                    )}
                    <ModelTreeIcon kind="particles" className="h-4 w-4 shrink-0" />
                    <span className="truncate">
                      {intl.formatMessage(messages.preprocessGroup)}
                    </span>
                  </button>
                </div>

                {expanded.particles && (
                  <div className="viewport-border ml-3 mt-0.5 space-y-0.5 border-l pl-2">
                    {/* Solid Particles Node */}
                    {showSolidRow && (
                      <div className="viewport-button group flex items-center gap-1.5 rounded-md px-1.5 py-1">
                        <ModelTreeIcon kind="solid_particles" className="h-4 w-4 shrink-0" />
                        <span className="min-w-0 flex-1 truncate">
                          {intl.formatMessage(messages.solidParticles)}
                        </span>
                        <span className="rounded bg-amber-500/15 px-1.5 py-0.25 font-mono text-xs text-amber-700 tabular-nums dark:text-amber-400">
                          {intl.formatNumber(solidCount)}
                        </span>
                        {fluidCount > 0 && (
                          <HintTooltip content={intl.formatMessage(messages.isolateSolid)} side="top">
                            <button
                              type="button"
                              onClick={() => onIsolatePhase('solid')}
                              className="rounded border border-amber-500/35 px-1 py-0.25 text-xs text-amber-700 opacity-0 transition-opacity hover:bg-amber-500/15 group-hover:opacity-100 focus:opacity-100 dark:text-amber-400"
                            >
                              {intl.formatMessage(messages.isolateSolid)}
                            </button>
                          </HintTooltip>
                        )}
                        <button
                          type="button"
                          onClick={onToggleSolidParticles}
                          aria-label={intl.formatMessage(messages.solidParticles)}
                          aria-pressed={solidVisible}
                          className={`rounded p-0.5 transition-colors ${
                            solidVisible
                              ? 'text-amber-600 dark:text-amber-400'
                              : 'opacity-50 hover:opacity-100'
                          }`}
                        >
                          {solidVisible ? (
                            <Eye className="h-3.5 w-3.5" />
                          ) : (
                            <EyeOff className="h-3.5 w-3.5" />
                          )}
                        </button>
                      </div>
                    )}

                    {/* Fluid Particles Node */}
                    {showFluidRow && (
                      <div className="viewport-button group flex items-center gap-1.5 rounded-md px-1.5 py-1">
                        <ModelTreeIcon kind="fluid_particles" className="h-4 w-4 shrink-0" />
                        <span className="min-w-0 flex-1 truncate">
                          {intl.formatMessage(messages.fluidParticles)}
                        </span>
                        <span className="rounded bg-sky-500/15 px-1.5 py-0.25 font-mono text-xs text-sky-700 tabular-nums dark:text-sky-400">
                          {intl.formatNumber(fluidCount)}
                        </span>
                        {solidCount > 0 && (
                          <HintTooltip content={intl.formatMessage(messages.isolateFluid)} side="top">
                            <button
                              type="button"
                              onClick={() => onIsolatePhase('fluid')}
                              className="rounded border border-sky-500/35 px-1 py-0.25 text-xs text-sky-700 opacity-0 transition-opacity hover:bg-sky-500/15 group-hover:opacity-100 focus:opacity-100 dark:text-sky-400"
                            >
                              {intl.formatMessage(messages.isolateFluid)}
                            </button>
                          </HintTooltip>
                        )}
                        <button
                          type="button"
                          onClick={onToggleFluidParticles}
                          aria-label={intl.formatMessage(messages.fluidParticles)}
                          aria-pressed={fluidVisible}
                          className={`rounded p-0.5 transition-colors ${
                            fluidVisible
                              ? 'text-sky-600 dark:text-sky-400'
                              : 'opacity-50 hover:opacity-100'
                          }`}
                        >
                          {fluidVisible ? (
                            <Eye className="h-3.5 w-3.5" />
                          ) : (
                            <EyeOff className="h-3.5 w-3.5" />
                          )}
                        </button>
                      </div>
                    )}

                    {/* Cartesian Grid Node */}
                    {showGridRow && (
                      <div className="viewport-button flex items-center gap-1.5 rounded-md px-1.5 py-1">
                        <ModelTreeIcon kind="grid" className="h-4 w-4 shrink-0 opacity-80" />
                        <span className="min-w-0 flex-1 truncate">
                          {activeGridLabel}
                        </span>
                        {cellCount > 0 && (
                          <span className="viewport-muted font-mono text-xs tabular-nums">
                            {intl.formatMessage(messages.gridCellsCount, { cells: cellCount })}
                          </span>
                        )}
                        <button
                          type="button"
                          disabled={!layers || !hasGridTopology(layers.preview)}
                          onClick={onToggleGrid}
                          aria-label={intl.formatMessage(messages.toggleGrid)}
                          aria-pressed={gridVisible}
                          className={`rounded p-0.5 transition-colors ${
                            gridVisible
                              ? 'text-teal-600 dark:text-teal-400'
                              : 'opacity-50 hover:opacity-100'
                          }`}
                        >
                          {gridVisible ? (
                            <Eye className="h-3.5 w-3.5" />
                          ) : (
                            <EyeOff className="h-3.5 w-3.5" />
                          )}
                        </button>
                      </div>
                    )}

                    {/* Tetrahedral Mesh Nodes */}
                    {filteredMeshes.map((meshDs) => (
                      <div
                        key={meshDs.mesh_path}
                        className="viewport-button flex items-center gap-1.5 rounded-md px-1.5 py-1"
                      >
                        <ModelTreeIcon kind="mesh" className="h-4 w-4 shrink-0 opacity-80" />
                        <span className="min-w-0 flex-1 truncate">
                          {intl.formatMessage(messages.tetrahedralMesh)}
                        </span>
                        <span className="viewport-muted font-mono text-xs">
                          {intl.formatMessage(messages.meshCounts, {
                            nodes: meshDs.node_count,
                            elements: meshDs.element_count,
                          })}
                        </span>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            )}

            {!hasVisibleMatches && (
              <p className="viewport-muted px-2 py-3 text-center">
                {intl.formatMessage(messages.noMatches)}
              </p>
            )}
          </div>

          {/* Footer metadata */}
          {typeof volumeMm3 === 'number' && (
            <div className="viewport-border flex items-center justify-between gap-2 border-t viewport-muted px-2.5 py-1.5 text-xs">
              <span className="truncate">
                {intl.formatMessage(messages.treeVolumeFooter, {
                  volume: intl.formatNumber(volumeMm3, { maximumFractionDigits: 3 }),
                })}
              </span>
            </div>
          )}
        </div>
      </div>

      {/* Feature / Instance Right-Click Context Menu */}
      {treeContextMenu && (
        <div
          ref={contextMenuRef}
          role="menu"
          data-testid="cad-tree-context-menu"
          onMouseDown={(e) => e.stopPropagation()}
          onContextMenu={(e) => e.preventDefault()}
          style={{ left: treeContextMenu.x, top: treeContextMenu.y }}
          className="no-drag pointer-events-auto fixed z-50 w-[192px] overflow-hidden rounded-xl border border-border-secondary bg-background-primary/96 p-1 text-xs text-text-primary shadow-2xl backdrop-blur-xl"
        >
          <button
            type="button"
            role="menuitem"
            onClick={() => {
              handleCite(treeContextMenu.entityId, treeContextMenu.label);
              setTreeContextMenu(null);
            }}
            className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left transition-colors hover:bg-background-hover"
          >
            <CiteQuoteIcon className="h-3.5 w-3.5 shrink-0 text-text-secondary" />
            <span className="truncate">{intl.formatMessage(messages.treeContextCite)}</span>
          </button>
          <button
            type="button"
            role="menuitem"
            disabled={!onInspectEntity || treeContextMenu.bodyKeys.length === 0}
            onClick={() => {
              onInspectEntity?.(treeContextMenu.bodyKeys);
              setTreeContextMenu(null);
            }}
            className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left transition-colors hover:bg-background-hover disabled:pointer-events-none disabled:opacity-40"
          >
            <Info className="h-3.5 w-3.5 shrink-0 text-text-secondary" />
            <span className="truncate">{intl.formatMessage(messages.treeContextProperties)}</span>
          </button>
          <div className="my-1 border-t border-border-primary/80" />
          <button
            type="button"
            role="menuitem"
            disabled={treeContextMenu.isHidden}
            onClick={() => {
              if (onSetEntityHidden) {
                onSetEntityHidden(treeContextMenu.bodyKeys, true);
              } else {
                triggerVisibilityToggle(treeContextMenu.bodyKeys);
              }
              setTreeContextMenu(null);
            }}
            className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left transition-colors hover:bg-background-hover disabled:pointer-events-none disabled:opacity-40"
          >
            <EyeOff className="h-3.5 w-3.5 shrink-0 text-text-secondary" />
            <span className="truncate">{intl.formatMessage(messages.treeContextHide)}</span>
          </button>
          <button
            type="button"
            role="menuitem"
            disabled={!treeContextMenu.isHidden}
            onClick={() => {
              if (onSetEntityHidden) {
                onSetEntityHidden(treeContextMenu.bodyKeys, false);
              } else {
                triggerVisibilityToggle(treeContextMenu.bodyKeys);
              }
              setTreeContextMenu(null);
            }}
            className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left transition-colors hover:bg-background-hover disabled:pointer-events-none disabled:opacity-40"
          >
            <Eye className="h-3.5 w-3.5 shrink-0 text-text-secondary" />
            <span className="truncate">
              {intl.formatMessage(messages.treeContextRestoreCurrent)}
            </span>
          </button>
          <div className="my-1 border-t border-border-primary/80" />
          <button
            type="button"
            role="menuitem"
            disabled={totalHiddenCount === 0}
            onClick={() => {
              onRestoreAllHidden?.();
              setTreeContextMenu(null);
            }}
            className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left transition-colors hover:bg-background-hover disabled:pointer-events-none disabled:opacity-40"
          >
            <RotateCcw className="h-3.5 w-3.5 shrink-0 text-text-secondary" />
            <span className="min-w-0 flex-1 truncate">
              {intl.formatMessage(messages.treeContextRestoreAll)}
            </span>
            {totalHiddenCount > 0 && (
              <span className="rounded bg-background-tertiary px-1.5 py-0.25 font-mono text-xs text-text-secondary tabular-nums">
                {totalHiddenCount}
              </span>
            )}
          </button>
        </div>
      )}
    </div>
  );
}
