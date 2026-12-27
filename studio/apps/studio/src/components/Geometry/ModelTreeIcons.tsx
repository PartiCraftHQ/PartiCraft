import { MessageSquareQuote } from 'lucide-react';
import type { CadDocument, CadFeature } from '../../geometry/precisionCad';

export type ModelTreeIconKind =
  | 'document'
  | 'origin'
  | 'geometry'
  | 'solid_group'
  | 'fluid_group'
  | 'assembly'
  | 'instance'
  | 'box'
  | 'cube'
  | 'plate_hole'
  | 'cylinder'
  | 'sphere'
  | 'cone'
  | 'wedge'
  | 'torus'
  | 'ellipsoid'
  | 'plane'
  | 'sketch'
  | 'sketch_rect'
  | 'sketch_circle'
  | 'sketch_poly'
  | 'extrude'
  | 'revolve'
  | 'loft'
  | 'sweep'
  | 'boolean_fuse'
  | 'boolean_cut'
  | 'boolean_common'
  | 'fillet'
  | 'chamfer'
  | 'offset_face'
  | 'transform'
  | 'pattern'
  | 'shell'
  | 'brep'
  | 'faces_group'
  | 'face_planar'
  | 'face_hole'
  | 'domain'
  | 'grid'
  | 'mesh'
  | 'solid_particles'
  | 'fluid_particles'
  | 'particles';

const NUMBER_FORMATTER = new Intl.NumberFormat('en-US', { maximumFractionDigits: 2 });

function fmt(value: unknown): string | null {
  return typeof value === 'number' && Number.isFinite(value) ? NUMBER_FORMATTER.format(value) : null;
}

/** Resolve an unmistakable CAD icon kind for any feature definition. */
export function resolveFeatureIconKind(feature: CadFeature): ModelTreeIconKind {
  const kind = String(feature.kind || '').toLowerCase();
  const hint = `${feature.id ?? ''} ${typeof feature.label === 'string' ? feature.label : ''}`.toLowerCase();

  if (kind === 'boolean') {
    const op = String(feature.operation || '').toLowerCase();
    if (op === 'cut' || op === 'subtract' || op === 'difference') return 'boolean_cut';
    if (op === 'common' || op === 'intersect' || op === 'intersection') return 'boolean_common';
    return 'boolean_fuse';
  }
  if (kind === 'sketch') {
    const profile = String(feature.profile || '').toLowerCase();
    if (profile === 'circle') return 'sketch_circle';
    if (profile === 'rectangle' || profile === 'rect') return 'sketch_rect';
    if (profile === 'polygon') return 'sketch_poly';
    return 'sketch';
  }
  if (kind === 'box') {
    if (/(wedge|slope|ramp|bevel|斜坡|楔)/.test(hint)) return 'wedge';
    const w = feature.width_mm;
    const d = feature.depth_mm;
    const h = feature.height_mm;
    if (typeof w === 'number' && w === d && d === h) return 'cube';
    return 'box';
  }
  if (kind === 'cylinder') return 'cylinder';
  if (kind === 'sphere') return 'sphere';
  if (kind === 'cone') return 'cone';
  if (kind === 'wedge' || kind === 'prism') return 'wedge';
  if (kind === 'torus') return 'torus';
  if (kind === 'ellipsoid') return 'ellipsoid';
  if (kind === 'plane') return 'plane';
  if (kind === 'extrude') {
    if (/(wedge|slope|ramp|斜坡|滑坡|楔)/.test(hint)) return 'wedge';
    if (/(plate|bore|hole|孔板)/.test(hint)) return 'plate_hole';
    return 'extrude';
  }
  if (kind === 'revolve') return 'revolve';
  if (kind === 'loft') return 'loft';
  if (kind === 'sweep') return 'sweep';
  if (kind === 'fillet') return 'fillet';
  if (kind === 'chamfer') return 'chamfer';
  if (kind === 'offset_face') return 'offset_face';
  if (kind === 'transform') return 'transform';
  if (kind === 'pattern') return 'pattern';
  if (kind === 'shell') return 'shell';
  if (kind === 'assembly') return 'assembly';
  if (kind === 'brep') {
    if (/(sphere|orb|ball|球)/.test(hint)) return 'sphere';
    if (/(cylinder|pipe|tube|柱|筒)/.test(hint)) return 'cylinder';
    if (/(cone|frustum|锥)/.test(hint)) return 'cone';
    if (/(torus|ring|环)/.test(hint)) return 'torus';
    if (/(wedge|slope|ramp|滑坡|斜坡|楔)/.test(hint)) return 'wedge';
    return 'brep';
  }
  return 'geometry';
}

export function resolveDocumentIconKind(document: CadDocument): ModelTreeIconKind {
  if (document.model_type === 'rectangular_through_hole_plate') return 'plate_hole';
  const features = Array.isArray(document.parameters.features) ? document.parameters.features : [];
  if (features.some((f) => f.kind === 'assembly')) return 'assembly';
  if (features.length === 1) return resolveFeatureIconKind(features[0]!);
  if (document.model_type === 'surface_mesh') return 'brep';
  return 'document';
}

export function resolveFaceIconKind(faceId: string): ModelTreeIconKind {
  const lower = faceId.toLowerCase();
  if (lower.includes('hole') || lower.includes('cyl') || lower.includes('bore')) return 'face_hole';
  return 'face_planar';
}

export function resolveFeaturePhase(feature: {
  id?: string;
  label?: string;
  phase?: string;
  material?: string;
}): 'solid' | 'fluid' | 'rigid' | null {
  const raw = typeof feature.phase === 'string' ? feature.phase.toLowerCase() : '';
  if (raw === 'fluid' || raw === 'water' || raw === 'liquid') return 'fluid';
  if (raw === 'rigid') return 'rigid';
  if (raw === 'solid') return 'solid';
  const mat = typeof feature.material === 'string' ? feature.material.toLowerCase() : '';
  if (mat && /(water|fluid|liquid|seawater|oil|brine|水|流体|液)/.test(mat)) return 'fluid';
  return null;
}

/** Classify any geometry feature into a geometry phase for Level-2 grouping under Geometry features. */
export function classifyFeaturePhase(feature: CadFeature): 'solid' | 'fluid' | 'rigid' {
  const direct = resolveFeaturePhase(feature);
  if (direct) return direct;
  if (feature.kind === 'assembly' && Array.isArray(feature.instances) && feature.instances.length > 0) {
    const allFluid = feature.instances.every((inst) => resolveFeaturePhase(inst) === 'fluid');
    if (allFluid) return 'fluid';
    if (feature.instances.every(inst => resolveFeaturePhase(inst) === 'rigid')) return 'rigid';
  }
  return 'solid';
}

export function formatFeatureSummary(feature: CadFeature): string | null {
  const kind = feature.kind;
  if (kind === 'box') {
    const dims = [fmt(feature.width_mm), fmt(feature.depth_mm), fmt(feature.height_mm)].filter(
      Boolean
    );
    if (dims.length === 3) return `${dims.join(' × ')} mm`;
  }
  if (kind === 'cylinder') {
    const r = fmt(feature.radius_mm);
    const h = fmt(feature.height_mm);
    if (r && h) return `R${r} · H${h} mm`;
  }
  if (kind === 'sphere') {
    const r = fmt(feature.radius_mm);
    if (r) return `R${r} mm`;
  }
  if (kind === 'cone') {
    const r1 = fmt(feature.radius1_mm);
    const r2 = fmt(feature.radius2_mm);
    const h = fmt(feature.height_mm);
    if (r1 && r2 && h) return `R${r1}→${r2} · H${h} mm`;
  }
  if (kind === 'extrude') {
    const d = fmt(feature.distance_mm);
    const profile = typeof feature.profile === 'string' ? feature.profile : '';
    if (d && profile) return `${profile} · ${d} mm`;
    if (d) return `${d} mm`;
  }
  if (kind === 'revolve') {
    const a = fmt(feature.angle_deg);
    if (a) return `${a}°`;
  }
  if (kind === 'boolean') {
    const op = typeof feature.operation === 'string' ? feature.operation : '';
    const left = typeof feature.left === 'string' ? feature.left : '';
    const right = typeof feature.right === 'string' ? feature.right : '';
    if (op && left && right) {
      const sym = op === 'cut' ? '−' : op === 'common' ? '∩' : '∪';
      return `${left} ${sym} ${right}`;
    }
  }
  if (kind === 'fillet') {
    const r = fmt(feature.radius_mm);
    if (r) return `R${r} mm`;
  }
  if (kind === 'chamfer' || kind === 'offset_face') {
    const d = fmt(feature.distance_mm);
    if (d) return `${d} mm`;
  }
  if (kind === 'transform' && Array.isArray(feature.translation_mm)) {
    const t = feature.translation_mm.map(fmt).filter(Boolean);
    if (t.length === 3) return `Δ(${t.join(', ')})`;
  }
  if (kind === 'assembly' && Array.isArray(feature.instances)) {
    return `${feature.instances.length} ×`;
  }
  if (kind === 'sketch') {
    const plane = typeof feature.plane === 'string' ? feature.plane.toUpperCase() : '';
    const profile = typeof feature.profile === 'string' ? feature.profile : '';
    if (plane && profile) return `${plane} · ${profile}`;
  }
  if (kind === 'loft' && Array.isArray(feature.profiles)) {
    return `${feature.profiles.length} sections`;
  }
  return null;
}

const ACCENT_AMBER = '#f59e0b';
const ACCENT_CYAN = '#38bdf8';
const ACCENT_TEAL = '#2dd4bf';

export function ModelTreeIcon({
  kind,
  className = 'h-4 w-4 shrink-0',
}: {
  kind: ModelTreeIconKind;
  className?: string;
}) {
  return (
    <svg
      viewBox="0 0 20 20"
      fill="none"
      xmlns="http://www.w3.org/2000/svg"
      className={className}
      aria-hidden="true"
      data-icon-kind={kind}
    >
      {renderGlyph(kind)}
    </svg>
  );
}

function renderGlyph(kind: ModelTreeIconKind) {
  switch (kind) {
    case 'document':
      return (
        <>
          <path
            d="M4.2 2.6h7.4L15.8 6.8v10a.7.7 0 0 1-.7.7H4.9a.7.7 0 0 1-.7-.7V3.3a.7.7 0 0 1 .7-.7Z"
            fill="currentColor"
            fillOpacity="0.08"
            stroke="currentColor"
            strokeWidth="1.3"
            strokeLinejoin="round"
          />
          <path d="M11.6 2.6v4.2h4.2" stroke="currentColor" strokeWidth="1.25" strokeLinejoin="round" />
          {/* Precision L-stepped mini CAD mark */}
          <path
            d="M6.8 9.2h3.1v2.6h3.3v3.1H6.8V9.2Z"
            fill="currentColor"
            fillOpacity="0.2"
            stroke="currentColor"
            strokeWidth="1.15"
            strokeLinejoin="round"
          />
        </>
      );

    case 'origin':
      return (
        <>
          <path d="M9.5 11.6V3.4" stroke="#3b82f6" strokeWidth="1.45" strokeLinecap="round" />
          <path d="m7.7 5.1 1.8-1.9 1.8 1.9" stroke="#3b82f6" strokeWidth="1.3" strokeLinecap="round" strokeLinejoin="round" />
          <path d="M9.5 11.6 3.7 15.6" stroke="#ef4444" strokeWidth="1.45" strokeLinecap="round" />
          <path d="m3.6 13.4-.2 2.4 2.4-.1" stroke="#ef4444" strokeWidth="1.25" strokeLinecap="round" strokeLinejoin="round" />
          <path d="M9.5 11.6 16.1 15.3" stroke="#22c55e" strokeWidth="1.45" strokeLinecap="round" />
          <path d="m14.2 15.8 2.2-.3-.5-2.2" stroke="#22c55e" strokeWidth="1.25" strokeLinecap="round" strokeLinejoin="round" />
          <circle cx="9.5" cy="11.6" r="1.55" fill="currentColor" />
        </>
      );

    case 'geometry':
      /* Machined L-stepped CAD solid mark (matches CadPartIcon Option A family) */
      return (
        <>
          <path d="M3.2 6.4 9.2 3.0 13.1 5.2 7.1 8.6Z" fill="currentColor" fillOpacity="0.22" />
          <path d="M7.1 12.1 13.1 8.7 16.8 10.8 10.8 14.2Z" fill="currentColor" fillOpacity="0.14" />
          <path
            d="M3.2 6.4 9.2 3.0 13.1 5.2V8.7L16.8 10.8V13.8L10.8 17.2 3.2 12.9V6.4Z"
            stroke="currentColor"
            strokeWidth="1.35"
            strokeLinejoin="round"
          />
          <path
            d="M3.2 6.4 7.1 8.6V12.1L10.8 14.2V17.2M7.1 8.6 13.1 5.2M7.1 12.1 13.1 8.7M10.8 14.2 16.8 10.8"
            stroke="currentColor"
            strokeWidth="1.15"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        </>
      );

    case 'solid_group':
      /* Chamfered engineering solid cross-section block with technical hatching */
      return (
        <>
          <path
            d="M3.4 4.4A1.2 1.2 0 0 1 4.6 3.2h8.1l3.9 3.9v8.3a1.2 1.2 0 0 1-1.2 1.2H4.6a1.2 1.2 0 0 1-1.2-1.2V4.4Z"
            fill={ACCENT_AMBER}
            fillOpacity="0.13"
            stroke={ACCENT_AMBER}
            strokeWidth="1.35"
            strokeLinejoin="round"
          />
          <path
            d="M5.6 14.4 13.4 6.6M5.6 10.2 10.2 5.6M9.8 14.4 14.4 9.8"
            stroke={ACCENT_AMBER}
            strokeOpacity="0.72"
            strokeWidth="1.2"
            strokeLinecap="round"
          />
        </>
      );

    case 'fluid_group':
      /* Clean hydrodynamic fluid domain with dual wave contours */
      return (
        <>
          <rect
            x="3.2"
            y="3.4"
            width="13.6"
            height="13.2"
            rx="2.2"
            fill={ACCENT_CYAN}
            fillOpacity="0.1"
            stroke={ACCENT_CYAN}
            strokeWidth="1.3"
          />
          <path
            d="M3.4 9.4c1.8-1.5 3.6-1.5 5.4 0s3.6 1.5 5.4 0c.9-.75 1.7-1 2.4-.9v6.1a2 2 0 0 1-2 2H5.4a2 2 0 0 1-2-2V9.4Z"
            fill={ACCENT_CYAN}
            fillOpacity="0.22"
          />
          <path
            d="M4.6 9.3c1.6-1.3 3.2-1.3 4.8 0s3.2 1.3 4.8 0c.4-.35.8-.6 1.2-.7"
            stroke={ACCENT_CYAN}
            strokeWidth="1.35"
            strokeLinecap="round"
          />
          <path
            d="M5.2 12.9c1.5-1.1 3-1.1 4.5 0s3 1.1 4.5 0"
            stroke={ACCENT_CYAN}
            strokeOpacity="0.75"
            strokeWidth="1.2"
            strokeLinecap="round"
          />
        </>
      );

    case 'box':
      /* Oblique cabinet-projection rectangular slab (clean front face + bevel, no hexagon cube) */
      return (
        <>
          <path
            d="M2.8 7.6 6.2 4.4h11l-3.4 3.2H2.8Z"
            fill="currentColor"
            fillOpacity="0.22"
          />
          <path
            d="M13.8 7.6 17.2 4.4v8.2l-3.4 3.2V7.6Z"
            fill="currentColor"
            fillOpacity="0.1"
          />
          <rect
            x="2.8"
            y="7.6"
            width="11"
            height="8.2"
            rx="0.6"
            fill="currentColor"
            fillOpacity="0.14"
            stroke="currentColor"
            strokeWidth="1.3"
            strokeLinejoin="round"
          />
          <path
            d="M2.8 7.6 6.2 4.4h11v8.2l-3.4 3.2M13.8 7.6l3.4-3.2"
            stroke="currentColor"
            strokeWidth="1.3"
            strokeLinejoin="round"
          />
        </>
      );

    case 'cube':
      /* Precision chamfered square engineering block with datum corner mark */
      return (
        <>
          <path
            d="M4.2 6.8 7.0 4.0h8.8v8.8l-2.8 2.8H4.2V6.8Z"
            fill="currentColor"
            fillOpacity="0.12"
            stroke="currentColor"
            strokeWidth="1.3"
            strokeLinejoin="round"
          />
          <rect
            x="4.2"
            y="6.8"
            width="8.8"
            height="8.8"
            fill="currentColor"
            fillOpacity="0.14"
            stroke="currentColor"
            strokeWidth="1.3"
            strokeLinejoin="round"
          />
          <path d="M13.0 6.8 15.8 4.0" stroke="currentColor" strokeWidth="1.25" strokeLinecap="round" />
          <path d="M6.8 11.2h3.6M8.6 9.4v3.6" stroke="currentColor" strokeOpacity="0.55" strokeWidth="1.1" strokeLinecap="round" />
        </>
      );

    case 'plate_hole':
      /* Technical rectangular plate with precision circular through-bore & centerlines */
      return (
        <>
          <rect
            x="2.8"
            y="4.4"
            width="14.4"
            height="11.2"
            rx="1.6"
            fill="currentColor"
            fillOpacity="0.14"
            stroke="currentColor"
            strokeWidth="1.3"
          />
          <circle
            cx="10"
            cy="10"
            r="3.0"
            fill="var(--color-background-primary, #09090b)"
            stroke="currentColor"
            strokeWidth="1.3"
          />
          <path
            d="M10 5.6v1.1M10 13.3v1.1M5.6 10h1.1M13.3 10h1.1"
            stroke={ACCENT_AMBER}
            strokeWidth="1.2"
            strokeLinecap="round"
          />
        </>
      );

    case 'cylinder':
      return (
        <>
          <path
            d="M4.8 5.6v8.8c0 1.65 2.33 2.8 5.2 2.8s5.2-1.15 5.2-2.8V5.6"
            fill="currentColor"
            fillOpacity="0.12"
            stroke="currentColor"
            strokeWidth="1.3"
          />
          <ellipse
            cx="10"
            cy="5.6"
            rx="5.2"
            ry="2.2"
            fill="currentColor"
            fillOpacity="0.22"
            stroke="currentColor"
            strokeWidth="1.3"
          />
          <path d="M7.8 7.7v9.1" stroke="currentColor" strokeOpacity="0.32" strokeWidth="1.05" />
        </>
      );

    case 'sphere':
      return (
        <>
          <circle
            cx="10"
            cy="10"
            r="6.8"
            fill="currentColor"
            fillOpacity="0.13"
            stroke="currentColor"
            strokeWidth="1.3"
          />
          <ellipse
            cx="10"
            cy="10"
            rx="6.8"
            ry="2.4"
            stroke="currentColor"
            strokeOpacity="0.58"
            strokeWidth="1.1"
          />
          <ellipse
            cx="10"
            cy="10"
            rx="2.8"
            ry="6.8"
            stroke="currentColor"
            strokeOpacity="0.45"
            strokeWidth="1.05"
          />
        </>
      );

    case 'cone':
      return (
        <>
          <path
            d="M10 3.0 3.8 14.8c0 1.45 2.78 2.4 6.2 2.4s6.2-.95 6.2-2.4L10 3.0Z"
            fill="currentColor"
            fillOpacity="0.14"
            stroke="currentColor"
            strokeWidth="1.3"
            strokeLinejoin="round"
          />
          <path
            d="M3.8 14.8c1.6 1.2 3.8 1.8 6.2 1.8s4.6-.6 6.2-1.8"
            stroke="currentColor"
            strokeOpacity="0.55"
            strokeWidth="1.1"
          />
        </>
      );

    case 'wedge':
      return (
        <>
          <path d="M3.2 14.8 11.0 4.4l5.8 7.2-7.8 4.8-5.8-1.6Z" fill="currentColor" fillOpacity="0.2" />
          <path
            d="M3.2 14.8 11.0 4.4l5.8 7.2v3.1l-7.8 1.7-5.8-1.6Zm7.8-10.4-2.0 12.0m0 0 7.8-4.8"
            stroke="currentColor"
            strokeWidth="1.25"
            strokeLinejoin="round"
          />
        </>
      );

    case 'torus':
      return (
        <>
          <path
            d="M2.6 10.2c0-3 3.3-5.2 7.4-5.2s7.4 2.2 7.4 5.2-3.3 5.2-7.4 5.2-7.4-2.2-7.4-5.2Zm4.4 0c0 1.1 1.35 1.9 3 1.9s3-.8 3-1.9-1.35-1.9-3-1.9-3 .8-3 1.9Z"
            fill="currentColor"
            fillOpacity="0.18"
            fillRule="evenodd"
            stroke="currentColor"
            strokeWidth="1.25"
          />
          <path d="M4.6 11.6c2.0 1.7 8.8 1.7 10.8 0" stroke="currentColor" strokeOpacity="0.5" strokeWidth="1.05" />
        </>
      );

    case 'ellipsoid':
      return (
        <g transform="rotate(-26 10 10)">
          <ellipse
            cx="10"
            cy="10"
            rx="7.4"
            ry="4.4"
            fill="currentColor"
            fillOpacity="0.14"
            stroke="currentColor"
            strokeWidth="1.3"
          />
          <ellipse cx="10" cy="10" rx="3.1" ry="4.4" stroke="currentColor" strokeOpacity="0.5" strokeWidth="1.05" />
          <path d="M2.6 10h14.8" stroke="currentColor" strokeOpacity="0.45" strokeWidth="1.05" />
        </g>
      );

    case 'plane':
      return (
        <>
          <path
            d="M2.8 12.6 10.4 5.2l6.8 3.4-7.6 7.4-6.8-3.4Z"
            fill="currentColor"
            fillOpacity="0.14"
            stroke="currentColor"
            strokeWidth="1.25"
            strokeLinejoin="round"
          />
          <path d="M6.6 8.9 13.4 12.3M6.2 14.3l7.6-7.4" stroke="currentColor" strokeOpacity="0.45" strokeWidth="1.05" />
        </>
      );

    case 'sketch':
    case 'sketch_rect':
      return (
        <>
          <rect
            x="3.6"
            y="4.2"
            width="12.8"
            height="11.6"
            rx="1.2"
            fill={ACCENT_AMBER}
            fillOpacity="0.1"
            stroke={ACCENT_AMBER}
            strokeWidth="1.25"
            strokeDasharray="2.4 1.6"
          />
          <rect x="6.5" y="7.1" width="7" height="5.8" rx="0.6" stroke="currentColor" strokeWidth="1.2" />
          <circle cx="3.6" cy="4.2" r="1.2" fill={ACCENT_AMBER} />
          <circle cx="16.4" cy="15.8" r="1.2" fill={ACCENT_AMBER} />
        </>
      );

    case 'sketch_circle':
      return (
        <>
          <circle
            cx="10"
            cy="10"
            r="6.2"
            fill={ACCENT_AMBER}
            fillOpacity="0.1"
            stroke="currentColor"
            strokeWidth="1.3"
          />
          <path d="M10 10 14.6 7.4" stroke={ACCENT_AMBER} strokeWidth="1.3" strokeLinecap="round" />
          <circle cx="10" cy="10" r="1.3" fill={ACCENT_AMBER} />
        </>
      );

    case 'sketch_poly':
      return (
        <>
          <path
            d="M4.2 14.8 5.6 6.2 12.4 4.2l4.2 6.0-3.2 5.6-9.2-1.0Z"
            fill={ACCENT_AMBER}
            fillOpacity="0.12"
            stroke="currentColor"
            strokeWidth="1.25"
            strokeLinejoin="round"
          />
          <circle cx="5.6" cy="6.2" r="1.15" fill={ACCENT_AMBER} />
          <circle cx="12.4" cy="4.2" r="1.15" fill={ACCENT_AMBER} />
          <circle cx="16.6" cy="10.2" r="1.15" fill={ACCENT_AMBER} />
        </>
      );

    case 'extrude':
      /* Clean base profile slab + vertical extrusion rails + upward arrow (no hexagon cube) */
      return (
        <>
          <path
            d="M3.4 13.6 6.4 11.4h10.2l-3.0 2.2v3.0H3.4v-3.0Z"
            fill="currentColor"
            fillOpacity="0.16"
            stroke="currentColor"
            strokeWidth="1.25"
            strokeLinejoin="round"
          />
          <path d="M13.6 13.6v3.0l3.0-2.2v-3.0" stroke="currentColor" strokeWidth="1.2" strokeLinejoin="round" />
          <path d="M4.6 10.6V6.8M15.4 10.2V6.8" stroke="currentColor" strokeOpacity="0.45" strokeDasharray="1.8 1.5" strokeWidth="1.1" strokeLinecap="round" />
          <path d="M10 11.2V3.2M7.4 5.8 10 3.1l2.6 2.7" stroke={ACCENT_AMBER} strokeWidth="1.45" strokeLinecap="round" strokeLinejoin="round" />
        </>
      );

    case 'revolve':
      return (
        <>
          <path d="M10 2.6v14.8" stroke="currentColor" strokeOpacity="0.5" strokeDasharray="2 2" strokeWidth="1.15" />
          <path
            d="M5.4 5.6h3.0v8.0H5.4z"
            fill="currentColor"
            fillOpacity="0.2"
            stroke="currentColor"
            strokeWidth="1.2"
            strokeLinejoin="round"
          />
          <path
            d="M12.8 6.4c2.6.8 4.2 2.3 4.2 4.0 0 2.3-3.1 4.1-7.0 4.1-3.2 0-5.9-1.2-6.7-2.9"
            stroke={ACCENT_AMBER}
            strokeWidth="1.4"
            strokeLinecap="round"
          />
          <path d="m14.6 5.0-2.1 1.2 1.3 2.0" stroke={ACCENT_AMBER} strokeWidth="1.3" strokeLinecap="round" strokeLinejoin="round" />
        </>
      );

    case 'loft':
      /* Multi-section lofted hull/body contours (distinctive engineering cross-section profiles) */
      return (
        <>
          <path
            d="M3.4 13.8C4.8 9.2 6.0 6.2 7.0 4.4h6.0c1.0 1.8 2.2 4.8 3.6 9.4-2.2 1.8-4.4 2.5-6.6 2.5s-4.4-.7-6.6-2.5Z"
            fill="currentColor"
            fillOpacity="0.14"
            stroke="currentColor"
            strokeWidth="1.25"
            strokeLinejoin="round"
          />
          <ellipse cx="10" cy="4.4" rx="3.0" ry="1.15" fill="currentColor" fillOpacity="0.22" stroke={ACCENT_AMBER} strokeWidth="1.2" />
          <path d="M5.0 9.6c1.6 1.0 3.3 1.5 5.0 1.5s3.4-.5 5.0-1.5" stroke="currentColor" strokeOpacity="0.55" strokeWidth="1.1" />
          <path d="M3.4 13.8c2.2 1.1 4.4 1.6 6.6 1.6s4.4-.5 6.6-1.6" stroke="currentColor" strokeOpacity="0.7" strokeWidth="1.1" />
        </>
      );

    case 'sweep':
      return (
        <>
          <path
            d="M3.4 15.8c6.2 0 3.2-8.6 11.0-10.2l1.8 2.8c-5.4 1.4-3.2 8.2-9.8 9.0Z"
            fill="currentColor"
            fillOpacity="0.18"
            stroke="currentColor"
            strokeWidth="1.25"
            strokeLinejoin="round"
          />
          <path d="M4.8 15.0c6.2-.6 3.4-7.6 11.4-9.8" stroke={ACCENT_AMBER} strokeWidth="1.4" strokeLinecap="round" />
          <path d="m14.1 3.7 2.5.9-.9 2.5" stroke={ACCENT_AMBER} strokeWidth="1.25" strokeLinecap="round" strokeLinejoin="round" />
        </>
      );

    case 'boolean_fuse':
      /* Clean orthographic Boolean Union */
      return (
        <>
          <path
            d="M3.2 8.2a1.2 1.2 0 0 1 1.2-1.2h3.4V4.4a1.2 1.2 0 0 1 1.2-1.2h6.6a1.2 1.2 0 0 1 1.2 1.2v6.6a1.2 1.2 0 0 1-1.2 1.2h-3.4v3.4a1.2 1.2 0 0 1-1.2 1.2H4.4a1.2 1.2 0 0 1-1.2-1.2V8.2Z"
            fill="currentColor"
            fillOpacity="0.18"
            stroke="currentColor"
            strokeWidth="1.3"
            strokeLinejoin="round"
          />
          <path d="M7.8 7.0h4.4v5.2" stroke={ACCENT_TEAL} strokeOpacity="0.85" strokeDasharray="1.8 1.5" strokeWidth="1.15" />
        </>
      );

    case 'boolean_cut':
      /* Clean orthographic Boolean Difference (solid base + dashed cut tool) */
      return (
        <>
          <path
            d="M3.2 7.2a1.2 1.2 0 0 1 1.2-1.2h4.2v4.6a1 1 0 0 0 1 1h4.6v4.0a1.2 1.2 0 0 1-1.2 1.2H4.4a1.2 1.2 0 0 1-1.2-1.2V7.2Z"
            fill="currentColor"
            fillOpacity="0.18"
            stroke="currentColor"
            strokeWidth="1.3"
            strokeLinejoin="round"
          />
          <rect
            x="8.6"
            y="3.2"
            width="8.2"
            height="8.2"
            rx="1.2"
            fill={ACCENT_AMBER}
            fillOpacity="0.14"
            stroke={ACCENT_AMBER}
            strokeWidth="1.25"
            strokeDasharray="2.2 1.5"
          />
        </>
      );

    case 'boolean_common':
      return (
        <>
          <rect
            x="3.0"
            y="6.8"
            width="8.6"
            height="8.6"
            rx="1.2"
            stroke="currentColor"
            strokeOpacity="0.5"
            strokeWidth="1.15"
            strokeDasharray="2 1.5"
          />
          <rect
            x="8.4"
            y="4.4"
            width="8.6"
            height="8.6"
            rx="1.2"
            stroke="currentColor"
            strokeOpacity="0.5"
            strokeWidth="1.15"
            strokeDasharray="2 1.5"
          />
          <rect
            x="8.4"
            y="6.8"
            width="3.2"
            height="6.2"
            rx="0.6"
            fill={ACCENT_AMBER}
            fillOpacity="0.32"
            stroke={ACCENT_AMBER}
            strokeWidth="1.25"
          />
        </>
      );

    case 'fillet':
      return (
        <>
          <path
            d="M4.2 16.2V4.6h6.2c3.4 0 5.4 2.0 5.4 5.4v6.2H4.2Z"
            fill="currentColor"
            fillOpacity="0.14"
            stroke="currentColor"
            strokeWidth="1.25"
            strokeLinejoin="round"
          />
          <path d="M10.4 4.6c3.4 0 5.4 2.0 5.4 5.4" stroke={ACCENT_AMBER} strokeWidth="2.0" strokeLinecap="round" />
        </>
      );

    case 'chamfer':
      return (
        <>
          <path
            d="M4.2 16.2V4.4h7.2l4.4 4.4v7.4H4.2Z"
            fill="currentColor"
            fillOpacity="0.14"
            stroke="currentColor"
            strokeWidth="1.25"
            strokeLinejoin="round"
          />
          <path d="M11.4 4.4 15.8 8.8" stroke={ACCENT_AMBER} strokeWidth="2.0" strokeLinecap="round" />
        </>
      );

    case 'offset_face':
      /* Parallel face offset shift */
      return (
        <>
          <rect x="3.2" y="4.2" width="4.4" height="11.6" rx="1" fill="currentColor" fillOpacity="0.14" stroke="currentColor" strokeWidth="1.25" />
          <rect x="11.2" y="4.2" width="4.4" height="11.6" rx="1" fill={ACCENT_AMBER} fillOpacity="0.18" stroke={ACCENT_AMBER} strokeWidth="1.25" />
          <path d="M7.8 10h3.0m-1.2-1.5L11.0 10l-1.4 1.5" stroke={ACCENT_AMBER} strokeWidth="1.25" strokeLinecap="round" strokeLinejoin="round" />
        </>
      );

    case 'transform':
      /* Rigid translation with dashed origin ghost */
      return (
        <>
          <rect
            x="3.0"
            y="9.4"
            width="6.4"
            height="6.4"
            rx="1.1"
            stroke="currentColor"
            strokeOpacity="0.45"
            strokeWidth="1.15"
            strokeDasharray="2 1.5"
          />
          <rect
            x="10.4"
            y="3.8"
            width="6.4"
            height="6.4"
            rx="1.1"
            fill="currentColor"
            fillOpacity="0.18"
            stroke="currentColor"
            strokeWidth="1.25"
          />
          <path d="M6.4 9.2 10.2 5.4M8.0 5.4h2.2v2.2" stroke={ACCENT_AMBER} strokeWidth="1.35" strokeLinecap="round" strokeLinejoin="round" />
        </>
      );

    case 'pattern':
      return (
        <>
          <rect x="3.2" y="3.6" width="5.4" height="5.4" rx="1" fill="currentColor" fillOpacity="0.2" stroke="currentColor" strokeWidth="1.2" />
          <rect x="11.4" y="3.6" width="5.4" height="5.4" rx="1" fill="currentColor" fillOpacity="0.14" stroke="currentColor" strokeWidth="1.2" />
          <rect x="3.2" y="11.4" width="5.4" height="5.4" rx="1" fill="currentColor" fillOpacity="0.14" stroke="currentColor" strokeWidth="1.2" />
          <rect x="11.4" y="11.4" width="5.4" height="5.4" rx="1" fill={ACCENT_AMBER} fillOpacity="0.22" stroke={ACCENT_AMBER} strokeWidth="1.2" />
        </>
      );

    case 'shell':
      /* Thin-walled hollow shell cross-section */
      return (
        <>
          <rect
            x="3.2"
            y="3.6"
            width="13.6"
            height="12.8"
            rx="2.0"
            fill="currentColor"
            fillOpacity="0.14"
            stroke="currentColor"
            strokeWidth="1.3"
          />
          <rect
            x="6.2"
            y="6.4"
            width="7.6"
            height="7.2"
            rx="1.0"
            fill="var(--color-background-primary, #09090b)"
            stroke={ACCENT_AMBER}
            strokeWidth="1.25"
          />
        </>
      );

    case 'assembly':
      /* Precision modular multi-component assembly (interlocking blocks + alignment datum) */
      return (
        <>
          <rect
            x="3.0"
            y="3.4"
            width="6.8"
            height="6.0"
            rx="1.2"
            fill="currentColor"
            fillOpacity="0.2"
            stroke="currentColor"
            strokeWidth="1.3"
          />
          <rect
            x="10.2"
            y="10.6"
            width="6.8"
            height="6.0"
            rx="1.2"
            fill={ACCENT_AMBER}
            fillOpacity="0.18"
            stroke={ACCENT_AMBER}
            strokeWidth="1.3"
          />
          <rect
            x="3.0"
            y="11.8"
            width="4.8"
            height="4.8"
            rx="1.0"
            fill="currentColor"
            fillOpacity="0.12"
            stroke="currentColor"
            strokeWidth="1.2"
          />
          <path
            d="M12.6 4.4h3.2v3.2M12.2 8.0l3.6-3.6"
            stroke="currentColor"
            strokeOpacity="0.6"
            strokeWidth="1.2"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        </>
      );

    case 'instance':
      /* Clean linked component instance (stepped block + top-right reference arrow) */
      return (
        <>
          <path
            d="M3.4 8.2h5.2v3.0h5.0v5.0H3.4V8.2Z"
            fill="currentColor"
            fillOpacity="0.15"
            stroke="currentColor"
            strokeWidth="1.25"
            strokeLinejoin="round"
          />
          <path
            d="M11.6 4.2h4.4v4.4M16.0 4.2l-4.6 4.6"
            stroke={ACCENT_AMBER}
            strokeWidth="1.35"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        </>
      );

    case 'brep':
      /* Smooth parametric B-Rep / NURBS surface patch with UV isoparms */
      return (
        <>
          <path
            d="M3.4 6.2c3.2-2.0 6.8 1.6 13.2-1.2v8.8c-6.4 2.8-10.0-.8-13.2 1.2V6.2Z"
            fill="currentColor"
            fillOpacity="0.16"
            stroke="currentColor"
            strokeWidth="1.3"
            strokeLinejoin="round"
          />
          <path
            d="M3.4 10.6c3.2-2.0 6.8 1.6 13.2-1.2"
            stroke={ACCENT_TEAL}
            strokeOpacity="0.85"
            strokeWidth="1.15"
          />
          <path
            d="M10.0 5.7v8.8"
            stroke="currentColor"
            strokeOpacity="0.5"
            strokeWidth="1.1"
          />
        </>
      );

    case 'faces_group':
      return (
        <>
          <path d="M3.4 7.8 10 4.6l6.6 3.2L10 11.0 3.4 7.8Z" fill={ACCENT_AMBER} fillOpacity="0.22" stroke={ACCENT_AMBER} strokeWidth="1.25" strokeLinejoin="round" />
          <path d="M3.4 11.4 10 14.6l6.6-3.2" stroke="currentColor" strokeOpacity="0.65" strokeWidth="1.25" strokeLinecap="round" strokeLinejoin="round" />
        </>
      );

    case 'face_planar':
      return (
        <path
          d="M3.4 12.6 8.4 4.8l8.2 2.4-5.0 7.8-8.2-2.4Z"
          fill={ACCENT_AMBER}
          fillOpacity="0.2"
          stroke={ACCENT_AMBER}
          strokeWidth="1.25"
          strokeLinejoin="round"
        />
      );

    case 'face_hole':
      return (
        <>
          <ellipse cx="10" cy="6.2" rx="4.4" ry="1.9" fill={ACCENT_AMBER} fillOpacity="0.2" stroke={ACCENT_AMBER} strokeWidth="1.2" />
          <path d="M5.6 6.2v7.6c0 1.05 2 1.9 4.4 1.9s4.4-.85 4.4-1.9V6.2" stroke={ACCENT_AMBER} strokeWidth="1.2" strokeDasharray="2 1.4" />
        </>
      );

    case 'domain':
      /* Computational domain outer bounding box wireframe (12-edge frame) */
      return (
        <>
          <path
            d="M3.5 6.8 10 3.3l6.5 3.5v6.4L10 16.7 3.5 13.2V6.8Z"
            stroke={ACCENT_CYAN}
            strokeWidth="1.25"
            strokeLinejoin="round"
          />
          <path
            d="M3.5 6.8 10 10.3l6.5-3.5M10 10.3v6.4"
            stroke={ACCENT_CYAN}
            strokeOpacity="0.65"
            strokeWidth="1.1"
            strokeDasharray="1.8 1.4"
            strokeLinecap="round"
          />
          <circle cx="10" cy="3.3" r="1.05" fill={ACCENT_CYAN} />
          <circle cx="10" cy="16.7" r="1.05" fill={ACCENT_CYAN} />
        </>
      );

    case 'grid':
      /* Clean Cartesian MPM background grid */
      return (
        <>
          <rect x="3.2" y="3.2" width="13.6" height="13.6" rx="1.6" stroke="currentColor" strokeOpacity="0.85" strokeWidth="1.25" />
          <path
            d="M7.7 3.2v13.6M12.3 3.2v13.6M3.2 7.7h13.6M3.2 12.3h13.6"
            stroke="currentColor"
            strokeOpacity="0.55"
            strokeWidth="1.1"
          />
          <circle cx="7.7" cy="7.7" r="1.15" fill={ACCENT_TEAL} />
          <circle cx="12.3" cy="12.3" r="1.15" fill={ACCENT_TEAL} />
        </>
      );

    case 'mesh':
      /* Clean triangulated FEM/surface mesh (Delaunay triangular facets inside rounded frame) */
      return (
        <>
          <rect
            x="3.2"
            y="3.2"
            width="13.6"
            height="13.6"
            rx="1.8"
            fill={ACCENT_TEAL}
            fillOpacity="0.08"
            stroke="currentColor"
            strokeWidth="1.25"
          />
          <path
            d="M3.4 16.4 10.0 9.8 16.6 3.6M3.4 3.6 10.0 9.8 16.6 16.4M10.0 3.2v13.6M3.2 9.8h13.6"
            stroke="currentColor"
            strokeOpacity="0.55"
            strokeWidth="1.05"
          />
          <circle cx="10.0" cy="9.8" r="1.45" fill={ACCENT_TEAL} />
        </>
      );

    case 'solid_particles':
      /* Ordered rigid-body solid particle lattice cluster (amber) */
      return (
        <>
          <circle cx="6.2" cy="6.2" r="1.75" fill={ACCENT_AMBER} />
          <circle cx="11.0" cy="6.2" r="1.75" fill={ACCENT_AMBER} fillOpacity="0.85" />
          <circle cx="14.8" cy="9.4" r="1.55" fill={ACCENT_AMBER} fillOpacity="0.7" />
          <circle cx="5.2" cy="10.8" r="1.7" fill={ACCENT_AMBER} fillOpacity="0.85" />
          <circle cx="10.0" cy="10.8" r="1.9" fill={ACCENT_AMBER} />
          <circle cx="7.6" cy="15.0" r="1.65" fill={ACCENT_AMBER} fillOpacity="0.78" />
          <circle cx="12.8" cy="14.6" r="1.65" fill={ACCENT_AMBER} />
        </>
      );

    case 'fluid_particles':
      /* Flowing hydrodynamic fluid particle stream along dual streamlines (sky cyan) */
      return (
        <>
          <path
            d="M3.4 8.0c2.2-1.8 4.4-1.8 6.6 0s4.4 1.8 6.6 0"
            stroke={ACCENT_CYAN}
            strokeOpacity="0.38"
            strokeWidth="1.1"
            strokeLinecap="round"
          />
          <path
            d="M3.4 13.0c2.2-1.8 4.4-1.8 6.6 0s4.4 1.8 6.6 0"
            stroke={ACCENT_CYAN}
            strokeOpacity="0.38"
            strokeWidth="1.1"
            strokeLinecap="round"
          />
          <circle cx="5.2" cy="7.2" r="1.65" fill={ACCENT_CYAN} />
          <circle cx="10.0" cy="8.2" r="1.8" fill={ACCENT_CYAN} />
          <circle cx="14.8" cy="8.4" r="1.55" fill={ACCENT_CYAN} fillOpacity="0.85" />
          <circle cx="5.6" cy="12.2" r="1.55" fill={ACCENT_CYAN} fillOpacity="0.8" />
          <circle cx="10.4" cy="13.2" r="1.8" fill={ACCENT_CYAN} />
          <circle cx="15.0" cy="13.2" r="1.6" fill={ACCENT_CYAN} />
        </>
      );

    case 'particles':
    default:
      /* Dual-phase micro-dot particle cluster */
      return (
        <>
          <circle cx="6.2" cy="6.2" r="1.7" fill={ACCENT_AMBER} />
          <circle cx="13.4" cy="5.8" r="1.55" fill={ACCENT_CYAN} />
          <circle cx="10.0" cy="10.2" r="1.95" fill={ACCENT_AMBER} fillOpacity="0.9" />
          <circle cx="5.6" cy="13.8" r="1.55" fill={ACCENT_CYAN} fillOpacity="0.85" />
          <circle cx="14.0" cy="13.6" r="1.75" fill={ACCENT_CYAN} />
        </>
      );
  }
}

export function CuteModelingTreeIcon({
  className = 'h-4 w-4 shrink-0',
}: {
  className?: string;
}) {
  return (
    <svg
      viewBox="0 0 20 20"
      fill="none"
      xmlns="http://www.w3.org/2000/svg"
      className={className}
      aria-hidden="true"
      data-testid="cute-modeling-tree-icon"
    >
      {/* Cute rounded three-tier spruce canopy with gentle dual-tone fill */}
      <path
        d="M10 2.5C10.55 2.5 11.05 2.85 11.45 3.45L13.55 6.45C13.95 7.02 13.55 7.8 12.85 7.8H12.2L14.95 10.65C15.42 11.14 15.08 11.95 14.4 11.95H13.55L16.1 14.55C16.58 15.04 16.23 15.85 15.55 15.85H4.45C3.77 15.85 3.42 15.04 3.9 14.55L6.45 11.95H5.6C4.92 11.95 4.58 11.14 5.05 10.65L7.8 7.8H7.15C6.45 7.8 6.05 7.02 6.45 6.45L8.55 3.45C8.95 2.85 9.45 2.5 10 2.5Z"
        fill="currentColor"
        fillOpacity="0.14"
        stroke="currentColor"
        strokeWidth="1.65"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
      {/* Little rounded tree trunk and soft base */}
      <path
        d="M10 15.85V17.9M8 17.9H12"
        stroke="currentColor"
        strokeWidth="1.65"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}

export function CiteQuoteIcon({ className = 'h-3.5 w-3.5' }: { className?: string }) {
  return <MessageSquareQuote className={className} aria-hidden="true" />;
}
