import { useEffect, useState } from 'react';
import { useIntl, defineMessages } from '../../i18n';
import type {
  CadAppliedDataset,
  CadDiscretizationPreview,
  CadDocument,
  CadRequest,
  CadResult,
} from '../../geometry/precisionCad';

const messages = defineMessages({
  tools: { id: 'precisionCad.preprocessTools', defaultMessage: 'Grid, particles and mesh' },
  type: { id: 'precisionCad.preprocessType', defaultMessage: 'Dataset' },
  grid: { id: 'precisionCad.grid', defaultMessage: 'Cartesian grid' },
  particles: { id: 'precisionCad.particles', defaultMessage: 'Interior particles' },
  mesh: { id: 'precisionCad.tetrahedralMesh', defaultMessage: 'Tetrahedral mesh' },
  showGrid: { id: 'precisionCad.showGrid', defaultMessage: 'Background grid' },
  showParticles: { id: 'precisionCad.showParticles', defaultMessage: 'Show particles' },
  showSolidParticles: {
    id: 'precisionCad.showSolidParticles',
    defaultMessage: 'Solid particles',
  },
  showFluidParticles: {
    id: 'precisionCad.showFluidParticles',
    defaultMessage: 'Fluid particles',
  },
  gridSummary: {
    id: 'precisionCad.gridSummary',
    defaultMessage: '{cells, number} grid cells · {particles, number} particles',
  },
  meshSummary: {
    id: 'precisionCad.meshSummary',
    defaultMessage: '{nodes, number} nodes · {elements, number} tetrahedra',
  },
  sampleSummary: {
    id: 'precisionCad.particleSampleSummary',
    defaultMessage: 'Showing {visible, number} of {total, number} particles',
  },
  reveal: { id: 'precisionCad.revealDataset', defaultMessage: 'Show dataset files' },
  previewUnavailable: {
    id: 'precisionCad.previewUnavailable',
    defaultMessage: 'Dataset preview is unavailable.',
  },
});

export type PrecisionCadLayers = {
  documentId: string;
  revision: number;
  preview: CadDiscretizationPreview;
  showDomain: boolean;
  showGrid: boolean;
  showParticles: boolean;
  showSolidParticles: boolean;
  showFluidParticles: boolean;
};

export function datasetPath(dataset: CadAppliedDataset): string {
  return dataset.kind === 'discretization' ? dataset.manifest_path : dataset.mesh_path;
}

export function PrecisionCadPreprocessing({
  document,
  datasets,
  request,
  onLayers,
  selectedDatasetPath,
  layers: controlledLayers,
  onErrorChange,
}: {
  document: CadDocument;
  datasets: CadAppliedDataset[];
  request: (
    request: Extract<CadRequest, { action: 'get_discretization_preview' }>
  ) => Promise<CadResult>;
  onLayers: (layers: PrecisionCadLayers | null) => void;
  onReveal?: (path: string) => void;
  selectedDatasetPath?: string;
  onSelectDatasetPath?: (path: string) => void;
  layers?: PrecisionCadLayers | null;
  onErrorChange?: (error: string) => void;
}) {
  const { formatMessage } = useIntl();
  const [loaded, setLoaded] = useState<{ path: string; layers: PrecisionCadLayers } | null>(null);
  const [error, setError] = useState('');
  const dataset =
    (selectedDatasetPath
      ? datasets.find((item) => datasetPath(item) === selectedDatasetPath)
      : undefined) ??
    datasets.find((item) => item.kind === 'discretization' && (item.particle_count ?? 0) > 0) ??
    datasets.find((item) => item.kind === 'discretization') ??
    datasets[0];
  const manifestPath = dataset?.kind === 'discretization' ? dataset.manifest_path : undefined;
  const internalLayers = loaded?.path === manifestPath ? loaded?.layers : undefined;
  const { id, revision } = document;
  const layers =
    controlledLayers &&
    controlledLayers.documentId === id &&
    controlledLayers.revision === revision &&
    manifestPath
      ? controlledLayers
      : internalLayers;

  const commitLayers = (next: PrecisionCadLayers) => {
    if (dataset) setLoaded({ path: datasetPath(dataset), layers: next });
    onLayers(next);
  };

  useEffect(() => {
    let current = true;
    setError('');
    onErrorChange?.('');
    setLoaded(null);
    onLayers(null);
    if (manifestPath) {
      void request({
        action: 'get_discretization_preview',
        document_id: id,
        expected_revision: revision,
        manifest_path: manifestPath,
        metadata_only: true,
      })
        .then((result) => {
          if (!current) return;
          if (!('preview' in result)) {
            const message = formatMessage(messages.previewUnavailable);
            setError(message);
            onErrorChange?.(message);
            return;
          }
          const next: PrecisionCadLayers = {
            documentId: id,
            revision,
            preview: result.preview,
            showDomain: true,
            showGrid: false,
            showSolidParticles: false,
            showFluidParticles: false,
            showParticles: false,
          };
          setLoaded({ path: manifestPath, layers: next });
          onLayers(next);
        })
        .catch((cause: unknown) => {
          if (current) {
            const message = cause instanceof Error ? cause.message : String(cause);
            setError(message);
            onErrorChange?.(message);
          }
        });
    }
    return () => {
      current = false;
    };
  }, [formatMessage, id, manifestPath, onErrorChange, onLayers, request, revision]);

  if (!dataset) return null;
  const solidTotal = layers?.preview.phases?.solid?.total_particles ?? 0;
  const fluidTotal = layers?.preview.phases?.fluid?.total_particles ?? 0;
  const hasBothPhases = solidTotal > 0 && fluidTotal > 0;

  return (
    <details className="shrink-0 rounded-lg border border-border-primary bg-background-secondary/35 px-2.5 py-1.5 text-xs">
      <summary className="cursor-pointer select-none font-medium text-text-secondary transition-colors hover:text-text-primary">
        {formatMessage(messages.tools)}
      </summary>
      <div className="mt-2 space-y-2">
        <p role="status" className="text-text-secondary">
          {dataset.kind === 'mesh'
            ? formatMessage(messages.meshSummary, {
                nodes: dataset.node_count,
                elements: dataset.element_count,
              })
            : formatMessage(messages.gridSummary, {
                cells: layers?.preview.leaf_count ?? layers?.preview.cell_count ?? dataset.cell_count,
                particles: layers?.preview.total_particles ?? dataset.particle_count,
              })}
        </p>
        {layers && (
          <div className="flex flex-wrap gap-x-3 gap-y-2">
            <label className="flex items-center gap-1.5">
              <input
                type="checkbox"
                checked={layers.showGrid}
                onChange={(event) =>
                  commitLayers({ ...layers, showGrid: event.currentTarget.checked })
                }
              />
              {formatMessage(messages.showGrid)}
            </label>
            {layers.preview.total_particles > 0 && (
              <label className="flex items-center gap-1.5">
                <input
                  type="checkbox"
                  checked={layers.showParticles}
                  onChange={(event) => {
                    const checked = event.currentTarget.checked;
                    commitLayers({
                      ...layers,
                      showParticles: checked,
                      showSolidParticles: checked,
                      showFluidParticles: checked,
                    });
                  }}
                />
                {formatMessage(messages.showParticles)}
              </label>
            )}
            {hasBothPhases && (
              <>
                <label className="flex items-center gap-1.5">
                  <input
                    type="checkbox"
                    checked={layers.showSolidParticles}
                    onChange={(event) => {
                      const checked = event.currentTarget.checked;
                      commitLayers({
                        ...layers,
                        showSolidParticles: checked,
                        showParticles: checked || layers.showFluidParticles,
                      });
                    }}
                  />
                  <span className="inline-block size-2 rounded-full bg-amber-500" />
                  {formatMessage(messages.showSolidParticles)}
                </label>
                <label className="flex items-center gap-1.5">
                  <input
                    type="checkbox"
                    checked={layers.showFluidParticles}
                    onChange={(event) => {
                      const checked = event.currentTarget.checked;
                      commitLayers({
                        ...layers,
                        showFluidParticles: checked,
                        showParticles: checked || layers.showSolidParticles,
                      });
                    }}
                  />
                  <span className="inline-block size-2 rounded-full bg-sky-400" />
                  {formatMessage(messages.showFluidParticles)}
                </label>
              </>
            )}
          </div>
        )}
        {error && (
          <p role="alert" className="text-text-danger">
            {error}
          </p>
        )}
      </div>
    </details>
  );
}

// Legacy previews can omit counts. Only an explicit empty topology rules out a grid.
export function hasGridTopology(preview: CadDiscretizationPreview): boolean {
  return (preview.leaf_count ?? preview.cell_count) !== 0;
}
