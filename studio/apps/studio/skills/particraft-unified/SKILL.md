---
name: particraft-unified
description: Import existing solver cases in one step via import_solver_case, or build 3D CAD models with particraft_cad.sdk and compose/validate unified implicit GPU MPM simulations via compose_solver_case (mpm.unified.implicit), plus quantitative post-processing with show_solver_result and particraft_plot.
---

# PartiCraft Unified CAD & Implicit GPU MPM Skill

Use this skill for importing existing MPM case packages, 3D parametric CAD modeling, solid/fluid/poromechanical MPM simulation setup, 6-DOF rigid-body contact, arbitrary inflow/outflow ports, and quantitative post-processing in PartiCraft (`mpm.unified.implicit`).

---

## 0. Fast Routing Table (Choose First — Never Rebuild Existing Cases)

| Scenario | Mandatory First Step | Prohibited Action |
| :--- | :--- | :--- |
| **Path 0 — Existing `.json` / `.yaml` input file or reference case directory** (with `.npz`/`.stl`/`.csv`/UDF companion files) | Immediately call **`import_solver_case(case_path=..., validate=True)`** in one step. It reads the case verbatim, auto-registers sibling assets, and validates ready for `submit_solver_job`. | **NEVER** rebuild geometry with CAD, re-voxelize particles, or hand-transcribe long JSON from scratch. |
| **Path 1 — New 3D modeling-to-simulation from scratch** | Build CAD (`mm`) with `Scene.publish()` → assemble & validate in one call with **`compose_solver_case(..., validate=True)`** → `submit_solver_job` only for an authorized solve. | Do **not** dump full raw JSON schemas into context. |

### Viewport Visibility, Background Tasks & Evidence Rules
- **Preview**: Keep grid and particles hidden unless requested. Preserve `view_links` for successful `input_preview.ok` or `discretization_preview.generated`. Report failed, missing or stale previews accurately.
- **Contact grading**: Only for requested near-contact refinement with a coarser far field. Preserve explicit grids and ordinary validated workflows. After `get_solver_profile`, use `compose_solver_case` with current document_id, expected_revision, role-separated parts, grid_mode="orthogonal", spacing_mm, particles_per_axis, validate=false and contact_grading={"estimate_only":true}. Do not mix explicit axes, rigid overrides or differing particle spacings. Check grid_plan.cells, candidate_upper_bound, candidate_budget, sweep and thin features. Stop on over_budget. After confirmation repeat unchanged with estimate_only=false. For requested inspection pass `preview_request` unchanged to `show_solver_input_preview`. Match session, document, revision and input_sha256. `preview_requested` only queues a view. Distinguish particles from sampled_particles and actual rendered counts. Report error/display_error or stale inputs. Never submit drafts or unified-input-* identities. Check physics and obtain a current validation_id first.
- **Initial geostatic equilibration (`stage: "equilibrating"`)**: When `get_solver_job` reports `stage: "equilibrating"` (or `progress_phase: "equilibrating"`), inform the user honestly that initial geostatic equilibration is in progress and report its equilibration step count, equilibration time, and RMS velocity convergence progress (do not mistake it for main-phase `0%` stall).
- **Background Python incremental polling (`wait_seconds` + `since_seq`)**: For async `run_project_python` tasks, wait efficiently with `wait_seconds=15~30` and pass `since_seq=<last_seq>` so each check returns only incremental log/status deltas. **NEVER** tight-poll in rapid loops (`wait_seconds=0`) or repeatedly fetch full logs from the beginning.
- **On-demand historical evidence (`read_session_evidence`)**: When earlier tool receipts fold large logs, images, or script sources into `artifact://history/...` `refs[]`, call `read_session_evidence(handle=..., start=..., end=...)` to read only the required byte/character page on demand instead of re-running scripts or pasting full raw outputs.
- **Lossless on-demand quantitative queries (`get_solver_results`)**: To read field extrema/quantiles/L2 norms, track specific `particle_ids` or spatial `point_m` probes, or extract cross-frame time series, call **`get_solver_results(query="stats"|"probe"|"time_series", phase=..., field_id=..., ...)`** directly (supports `frame`, `component`, `particle_ids`, `point_m`, `radius_m`, `k_nearest`, `frames`/`stride`, `metric`, and `save_csv_path` for `particraft_plot`). Do **not** launch `run_project_python` just to inspect single-field statistics, probes, or standard time series, and never substitute viewport-decimated `float32` buffers for quantitative conclusions.

---

## 1. Path 1 — 3-Step Golden Workflow (New 3D Modeling)

Follow these 3 steps when creating a new model from scratch. Do **not** dump full raw JSON schemas into context.

1. **Step 1 — Import or publish 3D geometry (`mm`)**
   - `import_precision_cad_geometry` imports `.stl` and `.obj` surface meshes and directly produces and registers rigid `.npz` assets (returning `document_asset` and `unified_case_snippet`); do not call `prepare_precision_cad_solver_assets` on surface assets that have no `document_id`.
   - Multi-part assemblies, sweeps, smooth surfaces, or helical surfaces: run `run_project_python(title=...)` using `particraft_cad.sdk` (`Scene`, `box`, `cylinder`, `cone`, `sphere`, `spline_wire`, `extrude_polygon`, `extrude_spline`, `loft_sections` with `ruled=False, smooth_profile=True` for smooth transitions, `revolve_polygon`, `revolve_spline`, `helical_blade`, `fillet`, `chamfer`, `fuse`, `cut`) and call `scene.publish(...)`.
   - Simple parametric plates or feature models: call `create_precision_cad_plate` or `create_precision_cad_model`.
   - All CAD dimensions are in **millimetres (`mm`)**.

2. **Step 2 — Assemble & Validate Case in One Call (`compose_solver_case`)**
   - Call **`compose_solver_case`** with `parts[]` (`feature_ids`, `role: "deformable" | "fluid" | "rigid"`, `name`, SI `material` with nested `mohr_coulomb.*`, `motion`, `initial_velocity_m_s`, `particles_per_axis` as a positive integer or `[2, 2, 2]`), `grid_mode: "octree" | "uniform" | "orthogonal"` (default `"octree"`), optional `grid_override`, `boundary`, `loads`, `coupling`, `time`, `output`, and `validate: true`.
   - `compose_solver_case` automatically:
     1. Locks the latest published CAD document and revision;
     2. Exports rigid surfaces first, then deformable/fluid particle distributions in world coordinates (`mm -> m`), generating globally unique asset roles and applying rigid exclusion to prevent initial penetration;
     3. Registers all `.npz` files with `register_solver_asset`;
     4. Builds a canonical SI `UnifiedCase` (`schema_version: "1.1"`, `grid.kind: "octree"` with hardware-enforced 2:1 face-edge-corner balancing and explicit `grid.refinement` / `grid.adapt` rules when `max_level >= 1`, or static zero-level `max_level: 0`) bound to `"asset:<role>"`;
     5. Runs `validate_solver_input` and returns a ready-to-submit `validation_id`, `parameters`, `assets`, and `input_preview`.
   - **Prefer the official octree graded particle seeding pipeline**: When `grid.kind: "octree"` is paired with `grid.particle_refinement` or `grid.refinement`, `compose_solver_case` (and `prepare_precision_cad_solver_assets`) **natively seeds multi-level graded particles on complex BRep deformable bodies over a 2:1 balanced octree and auto-binds the viewport preview**. Prefer this official pipeline over hand-written offline `.npz` sampling scripts. If a custom external `.npz` is genuinely needed, world-coordinate `positions` MUST pair with `domain_origin_m = [0, 0, 0]` — never double-add the grid origin.
   - For advanced manual overrides, query `get_solver_profile(section="summary"|"coupled"|"solid"|"fluid"|"rigids"|"boundary"|"grid"|"udf")` and call `prepare_precision_cad_solver_assets` → `register_solver_asset` → `validate_solver_input`.

3. **Step 3 — Submit Async Job & Post-Process**
   - For an authorized solve, call `submit_solver_job(validation_id=..., title=...)` once after successful validation of the unchanged input. For inspection or validation alone, stop before submission. If the receipt is missing, reconcile the existing job and idempotency key before retrying.
   - **Missing local CUDA 12 runtime (`status: "cuda_setup_required"`, `code: "CUDA_RUNTIME_MISSING"`)**: If `submit_solver_job` or `run_simulation` returns `status: "cuda_setup_required"` (`code: "CUDA_RUNTIME_MISSING"`), tell the user plainly that the local GPU solver runtime has not been downloaded yet (about 1.57 GB, supporting automatic speed selection and resumable downloads across Aliyun / Tencent Cloud / Tsinghua TUNA / PyPI mirrors), and ask whether to call `configure_compute_environment(action="setup_cuda")` now to start downloading, or guide them to click one-click download in **Settings → Computing environment** (or configure a remote solver).
   - A queued job is already accepted. After `cancel_solver_job(job_id=...)`, read the returned status and monitor `cancel_requested` until terminal. Report worker exit and device release only when confirmed independently. Preserve failure codes and partial results.
   - Wait for completion with `get_solver_job(job_id=..., wait_seconds=15~30)` (avoid tight polling); report `stage: "equilibrating"` progress and RMS speed when present.
   - Render 3D results in the viewport with `show_solver_result(job_id=...)`, query lossless quantitative extrema/probes/time series directly with `get_solver_results(query="stats"|"probe"|"time_series", ...)` (optionally passing `save_csv_path` to export CSV), and produce quantitative 300 DPI engineering plots in `reports/*.png` using `particraft_plot` + `inspect_project_image(path=..., presentation="deliverable")`.

---

## 2. Hard Units & Canonical Field Invariants

| Quantity | CAD Layer (`particraft_cad`) | Solver Layer (`mpm.unified.implicit`) |
| :--- | :--- | :--- |
| Length / Coordinates | `mm` | `m` (SI; divide by `1000`) |
| Moduli / Stress / Cohesion / Pressure | — | `Pa` (e.g. `20 MPa = 2.0e7`) |
| Density | — | `kg/m³` (water `1000.0`, soil `1800.0`) |
| Time | — | `s` |
| Force | — | `N` |

### Exact Canonical Solver Keys
- **Solid phase (`mpm`)**:
  - `mpm.material.model`: `"linear_elastic" | "neo_hookean" | "j2" | "mohr_coulomb" | "drucker_prager" | "modified_cam_clay" | "saniclay_rh" | "custom"`
  - `mpm.material.E_pa`, `mpm.material.nu`, `mpm.material.density_kg_m3`
  - `mpm.material.mohr_coulomb`: `{phi_deg, psi_deg, cohesion_pa, tensile_strength_pa?}`
  - `mpm.material.drucker_prager`: `{phi_deg, psi_deg, cohesion_pa}` (plus optional $\mu(I)$ inertial keys `mu_s, mu_d, I_0, d_grain, rho_grain`)
  - `mpm.material.custom` (when `model: "custom"`): `{plugin_id, file, parameters?}` (`id` accepted as alias of `plugin_id`; `file` takes `"asset:<role>"` or workspace-relative `.py`)
  - `mpm.initial`: `{kind: "box", bounds_m: [xmin,ymin,zmin,xmax,ymax,zmax], npp_cell: [2,2,2]}` or `{kind: "distribution", file: "asset:<role>"}`
- **Fluid phase (`fluid`)**:
  - `fluid.material`: `{model: "newtonian" | "custom", density_kg_m3: 1000.0, dynamic_viscosity_pa_s: 0.001, bulk_modulus_pa: 2.2e7, custom?: {plugin_id, file, parameters?}}` (`dynamic_viscosity_pa_s` also accepts Tier-1 expressions/tables)
  - `fluid.initial`: `{kind: "box", ...}` or `{kind: "distribution", file: "asset:<role>", velocity_m_s?: [vx,vy,vz]}`
- **Coupling (`coupling`)**:
  - Porous seepage (Biot u-p): `{porosity, permeability_m2, biot_alpha, custom?: {plugin_id, file, parameters?}}` with `0 < porosity <= biot_alpha <= 1` (`permeability_m2` and `forchheimer_per_m` also accept Tier-1 expressions including `porosity`).
  - Impermeable fluid–solid coupling uses `coupling.impermeable: true`.
- **Rigid bodies (`rigids[]`)**:
  - `{id, mesh: "asset:<role>", surface_mode: "closed", friction_coefficient, initial_pose: {translation_m: [0,0,0], quaternion_wxyz: [1,0,0,0]}, motion: {kind: "fixed" | "constant_velocity" | "translation_path" | "pose_table" | "dynamic" | "controller", mass_kg?, density_kg_m3?, inertia_kg_m2?, velocity_m_s?, angular_velocity_rad_s?, controller?: {plugin_id, file, parameters?}, ...}}`
- **Grid (`grid`)**:
  - Default recommended: `grid: {kind: "octree", cells: [nx,ny,nz], lengths_m: [Lx,Ly,Lz], origin_m: [x0,y0,z0], max_level: L}` (`L` in `0..12`). The kernel **strictly enforces hardware-level 2:1 face-edge-corner neighborhood balancing** at every refinement step. `max_level: 0` (as well as `uniform` and `orthogonal`) runs on the static zero-level fast path and requires no `refinement`/`adapt` rules.
  - **Multilevel octrees (`max_level >= 1`)** use explicit `grid.refinement[]` (`bounds_m`, `cylinder`, `sphere`, `elevation_band`/`slab`) or `grid.adapt` (`mode: "explicit"`). Dynamic criteria include
    - Moving surface distance bands `contact_zones` (`bands: [{level, distance_m}]`, `near_media_only`, `media_clearance_m`), `rigid_tip`, lookahead `buffer_cells` and update interval `every_steps`. Cells can coarsen when criteria clear.
    - Plastic deformation and motion tracking via `solid_particles` (`min_plastic_strain` / `min_speed_m_s`).
    - Velocity hysteresis `speed_m_s` + `release_speed_m_s`;
    - Bounded free-surface tracking `liquid_surface` (`steep_level`, constrained by explicit spatial bounds/cylinder so far-field still water stays coarse);
    - Conservative fine-cell dynamic particle splitting `split_particles: true` (prevents empty fine cells; coarsened zones do not merge particles).
    - `adapt: false` disables dynamic remeshing while retaining static `grid.refinement[]`.
  - Size base cells according to domain-wide feature scales. Explicit `grid.refinement` or `grid.adapt` can resolve local high-gradient regions as needed.
  - Also supports `kind: "uniform"` and `kind: "orthogonal"` (`axes_m: {x, y, z}`).
- **Boundary (`boundary`)**:
  - `boundary.walls`: e.g. `["x_sides", "y_sides", "z_min"]` (`x_min|x_max|y_min|y_max|z_min|z_max`).
  - `boundary.inlets[]` & `boundary.outlets[]`: supported across `octree`, `orthogonal`, and `uniform` for exterior plane windows (`plane` + `bounds_m` / `center_m`+`radius_m` / `polygon_2d_m`) and interior arbitrary ports (`shape: "disk"|"rect"|"box"|"cylinder"|"sphere"|"polygon_prism"`).
  - Never use `boundary.fluxes` for free-surface water jets (`boundary.fluxes` is strictly porous Darcy seepage).
- **Loads (`loads`)**:
  - `loads.gravity_m_s2: [0.0, 0.0, -9.81]`
  - `loads.geostatic: {enable: true, k0: 0.5, rebalance_time: 0.2}` (optional `surface_z`; `rebalance_time` applies to coupled `mpm + fluid` equilibration, while pure-solid cases use `{enable: true, k0: 0.5, surface_z?: ...}`) for geotechnical slopes and staged excavation (or initial gravity equilibrium followed by `stages[].reset_displacement: true`).
- **Time (`time`)**:
  - Implicit time-step selection depends on loading variation, contact displacement and the time scales of interest.
- **Output (`output`)**:
  - `output: {frame_count: 20, csv_history: true, write_vtu: false}` Use either `frame_count` (integer ≥ 2) or `time_interval` (positive seconds). Omit `csv_history` or set it to `true`. Do not use `every_steps`. `contact_csv_stride` is a positive integer for rigid contact CSV only. NPZ snapshots drive the viewport. Enable `write_vtu` only for additional VTU files.

### 2.1 Solver Capabilities & Hard Boundaries (Supported vs. Hard Boundaries)

| Domain | Supported (Native `mpm.unified.implicit`) | Hard Boundaries (Not Supported / Explicit Limits) |
| :--- | :--- | :--- |
| **Solid Constitutive** | 7 built-in models (`linear_elastic`, `neo_hookean`, `j2`, `mohr_coulomb` incl. `tensile_strength_pa`, `drucker_prager` incl. $\mu(I)$ granular flow, `modified_cam_clay`, `saniclay_rh`) + `custom` GPU UDF. | No fracture-energy ($G_c$) discrete crack propagation or fragment separation (`mpm.split` is geometric subdivision only). |
| **Fluid & Coupling** | Weakly compressible `newtonian` + non-Newtonian `custom` UDF; Biot u-p porous seepage (`coupling.{porosity, permeability_m2, biot_alpha}` with dry skeleton density $\rho_d = (1 - n_0)\rho_s$, never $\rho_s$ or saturated density); impermeable FSI (`coupling.impermeable: true`); multi-solid friction (`mpm.contact.enabled: true`). | Isothermal mechanics/FSI only — no built-in heat conduction, thermal/ice-water phase change, or chemical reaction PDE coupling. |
| **Octree & Grids** | Hardware-enforced 2:1 face-edge-corner balanced octree (`max_level: 0..12`); static `grid.refinement[]` (`bounds_m`, `cylinder`, `sphere`, `elevation_band`/`slab`); explicit dynamic `grid.adapt` (`mode: "explicit"`, `contact_zones`, `rigid_tip`, `buffer_cells`, wake auto-coarsening, `solid_particles.min_plastic_strain`, `speed_m_s`/`release_speed_m_s`, bounded `liquid_surface`, `split_particles: true`); `uniform` / `orthogonal` zero-level static fast path. | Blind black-box auto-AMR (`first_principles` / `universal` / `auto`, bare `adapt: true`) is disabled (`OCTREE_AUTO_AMR_DISABLED` / `OCTREE_REFINEMENT_REQUIRED`); automatic refinement triggered by contact pressure gradient is not supported. |
| **6-DOF Rigid Bodies** | `fixed`, `constant_velocity` (incl. time formulas & eccentric rotation `angular_velocity_rad_s` + `rotation_center_m`), `translation_path`, `pose_table`, `dynamic` (`free_translation_axes` / `free_rotation_axes`), and closed-loop `controller` UDF. | Under `dynamic`, initial velocity on any constrained (locked) DOF **must be `0`**. For mixed constant-speed propulsion + free gravity sinkage, release the propulsion/sinkage axes or use `motion.kind: "controller"`. |
| **Boundaries & Staging** | Exterior plane windows & interior arbitrary `boundary.inlets[]` / `boundary.outlets[]` across `uniform`, `orthogonal`, and `octree`; `loads.geostatic` + `stages[].reset_displacement: true`; `seepage_faces`, `wave_zones`, `viscous_absorbing`. | `periodic` boundaries are restricted strictly to zero-level (`max_level: 0`) uniform pure-fluid boxes. |
| **Secondary Dev (UDF)** | Tier-1 inline expressions & lookup tables; Tier-2 Python/CuPy GPU plugins (`unified_mpm_sdk` / `particraft_udf_sdk`: `ConstitutivePlugin`, `RheologyPlugin`, `CouplingLawPlugin`, `RigidControllerPlugin`) with automatic 9-DOF tangent & objectivity self-test. | Sandbox forbids internal closed-source solver imports and OS/network/dynamic execution APIs. |

---

## 3. Minimal Copy-Pasteable Templates

### 3.1 One-Step `compose_solver_case` (Multi-Part Coupled / Rigid Contact)
```json
{
  "title": "刚性压头贯入饱和土体",
  "parts": [
    {
      "feature_ids": ["soil_domain"],
      "role": "deformable",
      "name": "soil_bed",
      "material": {
        "model": "mohr_coulomb",
        "density_kg_m3": 1800.0,
        "E_pa": 2.0e7,
        "nu": 0.3,
        "mohr_coulomb": {"phi_deg": 30.0, "psi_deg": 0.0, "cohesion_pa": 1000.0}
      },
      "particles_per_axis": [2, 2, 2]
    },
    {
      "feature_ids": ["water_layer"],
      "role": "fluid",
      "name": "pore_water",
      "material": {
        "model": "newtonian",
        "density_kg_m3": 1000.0,
        "dynamic_viscosity_pa_s": 0.001,
        "bulk_modulus_pa": 2.2e7
      },
      "initial_velocity_m_s": [0.0, 0.0, 0.0],
      "particles_per_axis": [2, 2, 2]
    },
    {
      "feature_ids": ["indenter_body"],
      "role": "rigid",
      "name": "indenter",
      "motion": {"kind": "constant_velocity", "velocity_m_s": [0.0, 0.0, -0.5]}
    }
  ],
  "grid_mode": "octree",
  "boundary": {"walls": ["x_sides", "y_sides", "z_min"]},
  "loads": {
    "gravity_m_s2": [0.0, 0.0, -9.81],
    "geostatic": {"enable": true, "k0": 0.5, "rebalance_time": 0.2}
  },
  "coupling": {"porosity": 0.4, "permeability_m2": 1.0e-9, "biot_alpha": 1.0},
  "time": {"end_s": 0.5, "initial_dt_s": 0.001, "max_dt_s": 0.005},
  "output": {"frame_count": 20, "csv_history": true, "write_vtu": false},
  "validate": true
}
```
- `grid_mode` accepts `"octree" | "uniform" | "orthogonal"` (default `"octree"`); pass `grid_override` when customizing explicit grid dimensions, `max_level`, static `refinement[]`, or explicit `adapt` (`mode: "explicit"`).
- Implicit time-step selection depends on loading variation, contact displacement and the time scales of interest.
- `particles_per_axis` (both top-level and per-part) accepts either a positive integer (e.g. `2`) or a 3-tuple `[2, 2, 2]`.
- Deformable and fluid parts accept `name` and optional `initial_velocity_m_s: [vx, vy, vz]`.

### 3.2 Geometry and coupled boundary conditions
- Geometry dimensions and surface thickness come from the model, independently of grid spacing.
- `fuse(a, b)` forms the Boolean union of solid features.
- **Eccentric rotation & 6-DOF dynamic rigid bodies**: Set `angular_velocity_rad_s` directly on rotating rigid bodies (optionally specifying `rotation_center_m`), and use `motion: {"kind": "dynamic", "density_kg_m3": ..., "velocity_m_s": ...}` for 6-DOF bodies (`compose_solver_case` automatically aligns the rotation axis to the centroid and integrates exact volume, mass, and `inertia_kg_m2`).
- `coupling.impermeable` describes impermeable interfaces. Porous coupling uses `permeability_m2`. `loads.geostatic` supports initial stress equilibration.

---

## 4. Secondary Development: Tier-1 Expressions & Tier-2 Python/CuPy UDF Recipes

### 4.1 Tier-1 Inline Expressions & Lookup Tables (Zero-Code)
- Loads, velocities (`velocity_m_s`, `angular_velocity_rad_s`), forces/torques, `dynamic_viscosity_pa_s`, `permeability_m2`, and `forchheimer_per_m` accept inline formula strings, `{"expr": "..."}`, or piecewise-linear `{"table": [[x0, y0], ...], "var": "t"}`.
- **Supported variables**: base `x, y, z, t, dt, step, p, rho, gamma_dot, eps_v, eps_p`; porous coupling adds `porosity`; rigid controllers add `px, py, pz, vx, vy, vz, wx, wy, wz, fx, fy, fz, tx, ty, tz, fn, ft`.
- **Supported functions**: `sin, cos, tan, asin, acos, atan, atan2, sinh, cosh, tanh, exp, log, log10, sqrt, abs, min, max, clip, where, step, ramp` (`pi`, `e`).

### 4.2 Tier-2 Python/CuPy Plugins (`unified_mpm_sdk` / `particraft_udf_sdk`)
Write a `.py` plugin in the project workspace exporting `PLUGINS = (MyPlugin(),)` from `unified_mpm_sdk` (or 100%-compatible alias `particraft_udf_sdk`):
- **`ConstitutivePlugin`**: solid constitutive law (`mpm.material.model: "custom"`, `custom: {plugin_id, file, parameters?}`). `initialize_state(params, positions_m, xp)` receives world coordinates; `evaluate(ctx) -> ConstitutiveOutput` uses tensor-shear Voigt order `[xx, yy, zz, xy, xz, yz]` ($\sigma_{xy}, \Delta\varepsilon_{xy}$, not $2\varepsilon_{xy}$) and **Mandel 6×6 consistent tangent** (`tangent_convention="mandel"`, helpers `isotropic_elastic_mandel`, `mandel_from_tensor6`, `tensor6_from_mandel`).
- **`RheologyPlugin`**: non-Newtonian fluid viscosity (`fluid.material.model: "custom"`, `custom: {plugin_id, file, parameters?}`). `effective_viscosity(ctx)` evaluates per octree leaf on local $\dot{\gamma} = \sqrt{2\mathbf{D}:\mathbf{D}}$ and $p^+$ (Galilean invariant).
- **`CouplingLawPlugin`**: porous drag/permeability law (`coupling.custom: {plugin_id, file, parameters?}`). `permeability_and_forchheimer(ctx) -> (k_eff, f_eff)` applies across interior and porous interface zones.
- **`RigidControllerPlugin`**: closed-loop 6-DOF actuator (`rigids[].motion: {kind: "controller", controller: {plugin_id, file, parameters?}, mass_kg? | density_kg_m3?, inertia_kg_m2?, ...}`). `compute_command(ctx) -> RigidControllerCommand` outputs force, torque, or target velocities.
- **Mandatory coding rules**:
  - **Device-agnostic `ctx.xp`**: perform all array math with `ctx.xp` (CuPy on GPU, NumPy during CPU preflight). Do **not** import `cupy` or allocate GPU tensors at module top level, `__init__`, or `validate_parameters`.
  - **Adaptive step cutback**: any plugin may raise `UDFCutbackError(msg, max_dt_s=...)` to trigger state rollback and step-size cutback retry.
  - **Sandbox boundary**: never import closed-source solver internals or dynamic/OS/network APIs (`importlib`, `__import__`, `sys.modules`, `subprocess`, `ctypes`, `socket`, `eval`, `exec`).

### 4.3 Standard Agent Submission & Post-Processing Pipeline
1. **Write plugin**: save `.py` (e.g. `udfs/my_law.py`) in the project workspace.
2. **Bind & validate**: optionally call `register_solver_asset(path="udfs/my_law.py", role="my_law")` or reference `"asset:<role>"` / workspace-relative `"udfs/my_law.py"` directly in `compose_solver_case` / `validate_solver_input` (UDF `.py` assets are auto-bound/uploaded). Validation automatically triggers `udf-selftest` (9-DOF finite-difference consistent tangent check, rigid-body rotation objectivity, and zero-strain NaN precheck).
3. **Run**: execute via `submit_solver_job(validation_id=..., title=...)` (or `run_simulation`).
4. **Post-process custom history & snapshots**:
   - Solid `HistoryVar` declarations are automatically exported in `solid_state.npz` as `udf_history` (`(N, H)` `float32`) and `udf_history_names` (`(H,)` string array).
   - Read compact `<f4` / PCBF v1 frames and lossless octree leaves in `run_project_python` or external scripts with zero internal solver dependencies via `unified_mpm_sdk.read_compact_frame(output_dir, ...)` and `unified_mpm_sdk.read_octree_leaves(output_dir, ...)`.

---

## 5. Detailed References (Read On Demand)

- [Unified Solver Inputs & Physics Templates](references/unified-solver-inputs.md) — Complete SI templates for pure solid, coupled FSI, impermeable FSI, 6-DOF rigid contact, geostatic staging, and arbitrary inlets/outlets.
- [CAD SDK & Feature Model Recipes](references/cad-sdk-recipes.md) — `particraft_cad.sdk` constructors, two-stage live publishing, instancing, and face selection.
- [Post-Processing, Plotting & Motion Appearance](references/postprocess-and-appearance.md) — `show_solver_result`, `particraft_plot`, `.npz`/CSV schemas, contact force queries, GIF export, and kinematic appearance bundles.
