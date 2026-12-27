import { defineMessages, useIntl } from '../../i18n';
import type { CadFeature } from '../../geometry/precisionCad';

const messages = defineMessages({
  features: { id: 'precisionCad.features', defaultMessage: 'Features ({count})' },
  box: { id: 'precisionCad.box', defaultMessage: 'Box' },
  cylinder: { id: 'precisionCad.cylinder', defaultMessage: 'Cylinder' },
  sphere: { id: 'precisionCad.sphere', defaultMessage: 'Sphere' },
  cone: { id: 'precisionCad.cone', defaultMessage: 'Cone' },
  sketch: { id: 'precisionCad.sketch', defaultMessage: 'Sketch' },
  extrude: { id: 'precisionCad.extrude', defaultMessage: 'Extrude' },
  revolve: { id: 'precisionCad.revolve', defaultMessage: 'Revolve' },
  loft: { id: 'precisionCad.loft', defaultMessage: 'Loft' },
  sweep: { id: 'precisionCad.sweep', defaultMessage: 'Sweep' },
  boolean: { id: 'precisionCad.boolean', defaultMessage: 'Boolean' },
  transform: { id: 'precisionCad.transform', defaultMessage: 'Translate' },
  fillet: { id: 'precisionCad.fillet', defaultMessage: 'Fillet' },
  chamfer: { id: 'precisionCad.chamfer', defaultMessage: 'Chamfer' },
  assembly: { id: 'precisionCad.assembly', defaultMessage: 'Assembly' },
  brep: { id: 'precisionCad.importedFeature', defaultMessage: 'Imported shape' },
  offset_face: { id: 'precisionCad.offsetFaceFeature', defaultMessage: 'Face offset' },
});

const featureLabels = new Map(Object.entries(messages));

export function PrecisionCadFeatures({ features }: { features: CadFeature[] }) {
  const { formatMessage } = useIntl();
  if (!features.length) return null;
  return (
    <details className="shrink-0 rounded border border-border-primary px-2 py-1">
      <summary className="cursor-pointer select-none">
        {formatMessage(messages.features, { count: features.length })}
      </summary>
      <ol className="mt-1 max-h-36 space-y-1 overflow-auto">
        {features.map(({ id, kind, label }) => {
          const message = featureLabels.get(kind);
          const name =
            typeof label === 'string' && label.trim()
              ? label
              : message
                ? formatMessage(message)
                : kind;
          return (
            <li key={id} className="truncate" title={id}>
              {name}
            </li>
          );
        })}
      </ol>
    </details>
  );
}
