import type { MessageDescriptor } from 'react-intl';
import { defineMessages } from '../../i18n';

export type ShowcaseCaseId = 'shear' | 'wake';

export interface ShowcaseCaseSpec {
  id: ShowcaseCaseId;
  fileName: string;
  yaml: string;
  promptMessage: MessageDescriptor;
}

const showcasePromptMessages = defineMessages({
  shearPrompt: {
    id: 'hub.showcase.shearPrompt',
    defaultMessage:
      'Run the attached Kelvin–Helmholtz shear-layer benchmark (256×1×256, periodic-x ngsolve_kh), then display the vorticity and velocity fields.',
  },
  wakePrompt: {
    id: 'hub.showcase.wakePrompt',
    defaultMessage:
      'Run the attached DFG 2D-2 cylinder wake benchmark (880×1×164, end_s 8.0): create the fixed cylinder along Y (center [200, 5, 200] mm, radius 50 mm, length 30 mm), register it as "rigid_cylinder", then validate and submit.',
  },
});

const KELVIN_HELMHOLTZ_YAML = `# PartiCraft Showcase Case: Kelvin-Helmholtz Shear Layer Instability (Periodic NGSolve Benchmark)
# Format: Unified Implicit 3D GPU MPM Solver (schema_version "1.1", SI units)
# Uses periodic-x FFT incompressible MAC projection (PeriodicLiquid) and divergence-free
# ngsolve_kh two-mode shear perturbation matching the welcome showcase animation.
schema_version: "1.1"
solver: coupled
name: kelvin-helmholtz-instability

grid:
  kind: uniform
  cells: [256, 1, 256]
  lengths_m: [1.0, 0.00390625, 1.0]
  origin_m: [0.0, 0.0, 0.0]

fluid:
  material:
    model: newtonian
    density_kg_m3: 1.0
    dynamic_viscosity_pa_s: 0.000035714285714285714
  initial:
    kind: box
    bounds_m: [0.0, 0.0, 0.0, 1.0, 0.00390625, 1.0]
    npp_cell: [2, 1, 2]
  flow:
    initial_profile: ngsolve_kh
  free_surface:
    z_m: 1.0
    particle_shifting_strength: 0.0

boundary:
  periodic: [x]
  faces:
    - {plane: y_min, kind: slip}
    - {plane: y_max, kind: slip}
    - {plane: z_min, kind: slip}
    - {plane: z_max, kind: slip}

loads:
  gravity_m_s2: [0.0, 0.0, 0.0]

time:
  end_s: 2.0
  initial_dt_s: 0.002
  max_dt_s: 0.01

output:
  frame_count: 57
  csv_history: true
  write_vtu: false
`;

const FLOW_PAST_CYLINDER_YAML = `# PartiCraft Showcase Case: DFG 2D-2 Flow Past a Circular Cylinder (Von Karman Vortex Street, Re=100)
# Format: Unified Implicit 3D GPU MPM Solver (schema_version "1.1", SI units)
# Authentic DFG 2D-2 benchmark resolution: 880x1x164 uniform grid (dx=2.5 mm), npp_cell=[4, 1, 4], end_s=8.0 s.
# Rigid cylinder CAD dimensions (mm): cylinder along Y, center=(200, 5, 200), y in [-10, 20], radius=50, length=30.
# (Spans 10 mm past both y=0 and y=10 mm slip boundaries so end caps cleanly clear the fluid slab.)
# Export rigid_surface.npz via prepare_precision_cad_solver_assets(role="rigid") and register as role="rigid_cylinder".
schema_version: "1.1"
solver: coupled
name: flow-past-cylinder

grid:
  kind: uniform
  cells: [880, 1, 164]
  lengths_m: [2.2, 0.01, 0.41]
  origin_m: [0.0, 0.0, 0.0]

fluid:
  material:
    model: newtonian
    density_kg_m3: 1.0
    dynamic_viscosity_pa_s: 0.001
  initial:
    kind: box
    bounds_m: [0.0, 0.0, 0.0, 2.2, 0.01, 0.41]
    npp_cell: [4, 1, 4]
  free_surface:
    z_m: 0.41
    particle_shifting_strength: 0.0

rigids:
  - id: cylinder
    mesh: "asset:rigid_cylinder"
    surface_mode: closed
    friction_coefficient: 0.0
    motion:
      kind: fixed

boundary:
  faces:
    - plane: x_min
      kind: inlet
      velocity_m_s: [1.5, 0.0, 0.0]
      profile: parabolic
      profile_axis: z
    - plane: x_max
      kind: outlet
      outlet_mode: dfg_traction
    - {plane: z_min, kind: wall}
    - {plane: z_max, kind: wall}
    - {plane: y_min, kind: slip}
    - {plane: y_max, kind: slip}

loads:
  gravity_m_s2: [0.0, 0.0, 0.0]

time:
  end_s: 8.0
  initial_dt_s: 0.004
  max_dt_s: 0.004

output:
  frame_count: 41
  csv_history: true
  write_vtu: false

advanced:
  coupled:
    observations:
      phase_extrema: true
`;

export const SHOWCASE_CASES: Record<ShowcaseCaseId, ShowcaseCaseSpec> = {
  shear: {
    id: 'shear',
    fileName: 'kelvin_helmholtz_instability.yaml',
    yaml: KELVIN_HELMHOLTZ_YAML,
    promptMessage: showcasePromptMessages.shearPrompt,
  },
  wake: {
    id: 'wake',
    fileName: 'flow_past_cylinder.yaml',
    yaml: FLOW_PAST_CYLINDER_YAML,
    promptMessage: showcasePromptMessages.wakePrompt,
  },
};
