# Unified Implicit MPM Solver Inputs (`mpm.unified.implicit`)

All physical parameters are strictly in **SI units** (`m`, `kg`, `s`, `Pa`, `N`). Never dump full raw JSON schemas up front; query focused sections via `get_solver_profile(section="summary"|"coupled"|"solid"|"fluid"|"rigids"|"boundary"|"grid"|"udf")`.

---

## 1. World-Coordinate Asset & `compose_solver_case` Rules

- `compose_solver_case` and `prepare_precision_cad_solver_assets` export particle `.npz` distributions in **world coordinates (metres)** with `domain_origin_m = [0.0, 0.0, 0.0]`.
- Never manually subtract `grid.origin_m` from exported particle positions.
- Ensure the background `grid` bounding box (`origin_m` to `origin_m + lengths_m`, or `axes_m` extremes) encloses all particle and rigid-body motion envelopes with adequate clearance.
- Bind uploaded `.npz` assets with `"asset:<role>"` matching the exact `role` returned by `register_solver_asset`.
- **`compose_solver_case` canonical parameters**:
  - `grid_mode`: `"octree" | "uniform" | "orthogonal"` (default `"octree"`), plus optional `grid_override` object.
  - `parts[]`: `{feature_ids, role: "deformable" | "fluid" | "rigid", name?, material?, motion?, initial_velocity_m_s?: [vx, vy, vz], particles_per_axis?: 2 | [2, 2, 2]}` with nested `material.mohr_coulomb: {phi_deg, psi_deg, cohesion_pa, tensile_strength_pa?}`.
  - `loads.geostatic`: `{"enable": true, "k0": 0.5, "rebalance_time": 0.2}` (plus optional `surface_z`, `surface_effective_pressure_pa`, `rebalance_min_time`, `rebalance_damping`, `rebalance_mean_velocity_tolerance`, `rebalance_consecutive_checks`; note `rebalance_time > 0` requires coupled `mpm + fluid`).

---

## 2. Minimal Copy-Pasteable Case Templates

### 2.1 Pure Solid Elastoplastic Slope with Geostatic Initialization & Explicit Octree AMR
```json
{
  "schema_version": 1,
  "name": "solid_slope_geostatic_octree",
  "grid": {
    "kind": "octree",
    "cells": [12, 6, 8],
    "lengths_m": [6.0, 3.0, 4.0],
    "origin_m": [0.0, 0.0, 0.0],
    "max_level": 2,
    "adapt": {
      "mode": "explicit",
      "every_steps": 5,
      "buffer_cells": 1,
      "hysteresis_ratio": 0.5,
      "split_particles": true,
      "solid_particles": {
        "level": 2,
        "min_plastic_strain": 0.01
      }
    }
  },
  "loads": {
    "gravity_m_s2": [0.0, 0.0, -9.81],
    "geostatic": {"enable": true, "k0": 0.5, "surface_z": 4.0}
  },
  "boundary": {
    "walls": ["x_sides", "y_sides", "z_min"]
  },
  "time": {
    "end_s": 1.0,
    "initial_dt_s": 0.002,
    "max_dt_s": 0.01
  },
  "mpm": {
    "material": {
      "model": "mohr_coulomb",
      "density_kg_m3": 1900.0,
      "E_pa": 2.5e7,
      "nu": 0.3,
      "mohr_coulomb": {
        "phi_deg": 28.0,
        "psi_deg": 0.0,
        "cohesion_pa": 5000.0,
        "tensile_strength_pa": 1000.0
      }
    },
    "initial": {
      "kind": "distribution",
      "file": "asset:soil_slope"
    }
  },
  "output": {
    "frame_count": 20,
    "csv_history": true,
    "write_vtu": false
  }
}
```
- Octree cells maintain 2:1 face-edge-corner balance. Static `grid.refinement[]` works with `adapt: false`.
- Size base cells according to domain-wide feature scales. Explicit `grid.refinement` or `grid.adapt` can resolve local high-gradient regions as needed.
- Implicit time-step selection depends on loading variation, contact displacement and the time scales of interest.

### 2.1b Moving rigid body with adaptive refinement and coarsening
```json
{
  "schema_version": 1,
  "name": "rigid_moving_octree_coarsen",
  "grid": {
    "kind": "octree",
    "cells": [24, 10, 8],
    "lengths_m": [2.4, 1.0, 0.8],
    "origin_m": [0.0, 0.0, 0.0],
    "max_level": 3,
    "adapt": {
      "mode": "explicit",
      "every_steps": 5,
      "buffer_cells": 1,
      "hysteresis_ratio": 0.5,
      "split_particles": true,
      "contact_zones": [
        {
          "rigid": "body",
          "near_media_only": true,
          "media_clearance_m": 0.08,
          "bands": [
            {"level": 1, "distance_m": 0.40},
            {"level": 2, "distance_m": 0.22},
            {"level": 3, "distance_m": 0.10}
          ]
        }
      ],
      "solid_particles": {
        "level": 2,
        "min_plastic_strain": 0.02
      }
    }
  },
  "loads": {
    "gravity_m_s2": [0.0, 0.0, -9.81]
  },
  "boundary": {
    "walls": ["x_sides", "y_sides", "z_min"]
  },
  "time": {
    "end_s": 2.0,
    "initial_dt_s": 0.002,
    "max_dt_s": 0.01
  },
  "mpm": {
    "material": {
      "model": "drucker_prager",
      "density_kg_m3": 1600.0,
      "E_pa": 1.2e7,
      "nu": 0.3,
      "drucker_prager": {
        "phi_deg": 32.0,
        "psi_deg": 0.0,
        "cohesion_pa": 500.0
      }
    },
    "initial": {
      "kind": "box",
      "bounds_m": [0.0, 0.0, 0.0, 2.4, 1.0, 0.35],
      "npp_cell": [2, 2, 2]
    }
  },
  "rigids": [
    {
      "id": "body",
      "mesh": "asset:body_mesh",
      "surface_mode": "closed",
      "friction_coefficient": 0.45,
      "initial_pose": {
        "translation_m": [0.0, 0.0, 0.0],
        "quaternion_wxyz": [1.0, 0.0, 0.0, 0.0]
      },
      "motion": {
        "kind": "dynamic",
        "mass_kg": 18.0,
        "inertia_kg_m2": [0.35, 0.48, 0.35],
        "free_translation_axes": ["x", "z"],
        "free_rotation_axes": ["y"],
        "velocity_m_s": [0.4, 0.0, 0.0],
        "angular_velocity_rad_s": [0.0, 2.5, 0.0]
      }
    }
  ],
  "output": {
    "frame_count": 40,
    "csv_history": true,
    "write_vtu": false
  }
}
```
- `contact_zones` tracks the moving surface. `buffer_cells` extends the active region. Inactive cells can coarsen unless another criterion such as `solid_particles.min_plastic_strain` remains active.
- Locked degrees of freedom have zero initial velocity. `motion.kind: "controller"` supports closed-loop control.

### 2.2 Coupled Solid–Fluid (Porous Seepage vs. Impermeable FSI)
```json
{
  "schema_version": "1.1",
  "name": "coupled_fsi",
  "grid": {
    "kind": "octree",
    "cells": [16, 8, 8],
    "lengths_m": [4.0, 2.0, 2.0],
    "origin_m": [0.0, 0.0, 0.0],
    "max_level": 2,
    "refinement": [
      {
        "level": 2,
        "bounds_m": [1.5, 0.0, 0.0, 2.3, 2.0, 1.2]
      }
    ],
    "adapt": {
      "mode": "explicit",
      "every_steps": 5,
      "buffer_cells": 1,
      "split_particles": true,
      "liquid_surface": {
        "level": 1,
        "steep_level": 2,
        "bounds_m": [0.0, 0.0, 0.0, 3.0, 2.0, 1.4]
      }
    }
  },
  "loads": {
    "gravity_m_s2": [0.0, 0.0, -9.81]
  },
  "boundary": {
    "walls": ["x_min", "y_sides", "z_min"],
    "outlets": [
      {
        "name": "downstream_open",
        "plane": "x_max",
        "outlet_mode": "pressure_zero",
        "unidirectional": true
      }
    ]
  },
  "time": {
    "end_s": 1.5,
    "initial_dt_s": 0.001,
    "max_dt_s": 0.005
  },
  "mpm": {
    "material": {
      "model": "neo_hookean",
      "density_kg_m3": 1200.0,
      "E_pa": 5.0e6,
      "nu": 0.35
    },
    "initial": {
      "kind": "box",
      "bounds_m": [1.8, 0.0, 0.0, 1.95, 2.0, 0.9],
      "npp_cell": [2, 2, 2]
    }
  },
  "fluid": {
    "material": {
      "model": "newtonian",
      "density_kg_m3": 1000.0,
      "dynamic_viscosity_pa_s": 0.001,
      "bulk_modulus_pa": 2.2e7
    },
    "initial": {
      "kind": "box",
      "bounds_m": [0.0, 0.0, 0.0, 1.2, 2.0, 1.0],
      "npp_cell": [2, 2, 2]
    }
  },
  "coupling": {
    "impermeable": true
  },
  "output": {
    "frame_count": 30,
    "csv_history": true,
    "write_vtu": false
  }
}
```
- For **porous soil seepage** (Biot u-p), omit `impermeable: true` and provide `{"porosity": 0.4, "permeability_m2": 1.0e-8, "biot_alpha": 1.0}` (`0 < porosity <= biot_alpha <= 1`). Remember to set `mpm.material.density_kg_m3` to the **dry skeleton bulk density** $\rho_d = (1 - n_0)\rho_s$ (e.g. quartz sand $\rho_s = 2650\,\mathrm{kg/m^3}, n_0 = 0.4 \Rightarrow 1590\,\mathrm{kg/m^3}$), never the mineral grain density or saturated density.
- For **impermeable structures** blocking/displacing water, set `coupling.impermeable: true`.

### 2.3 Rigid Bodies (`rigids[]`) — Initial Pose, Prescribed Velocity & 6-DOF Dynamics
```json
{
  "rigids": [
    {
      "id": "driven_body",
      "mesh": "asset:body_mesh",
      "surface_mode": "closed",
      "friction_coefficient": 0.25,
      "initial_pose": {
        "translation_m": [0.0, 0.0, 0.0],
        "quaternion_wxyz": [1.0, 0.0, 0.0, 0.0]
      },
      "motion": {
        "kind": "constant_velocity",
        "velocity_m_s": [0.0, 0.0, -0.4]
      }
    },
    {
      "id": "retaining_block",
      "mesh": "asset:block_mesh",
      "surface_mode": "closed",
      "friction_coefficient": 0.3,
      "initial_pose": {
        "translation_m": [1.5, 0.5, 0.0],
        "quaternion_wxyz": [1.0, 0.0, 0.0, 0.0]
      },
      "motion": {
        "kind": "dynamic",
        "mass_kg": 450.0,
        "inertia_kg_m2": [18.0, 22.0, 15.0]
      }
    }
  ]
}
```
- `quaternion_wxyz` uses scalar-first `(w, x, y, z)` order (`[1, 0, 0, 0]` = identity).
- Do not double-apply a CAD world placement: if `rigid_surface.npz` vertices are already in world coordinates, keep `initial_pose.translation_m: [0, 0, 0]` and `quaternion_wxyz: [1, 0, 0, 0]`.
- `constant_velocity` accepts numeric arrays or Tier-1 time expressions `f(t)` (`sin`, `cos`, `min`, `max`, `clip`, `where`, `pi`).
- Canonical raw `UnifiedCase` 6-DOF motion uses `"kind": "dynamic"` with `"mass_kg"` (or `"density_kg_m3"`) and `"inertia_kg_m2"` (note: `compose_solver_case` also normalizes the high-level alias `"free_6dof"` into `"dynamic"`, whereas raw `UnifiedCase` JSON/YAML requires `"dynamic"` + `"inertia_kg_m2"`). For free-moving walls/structures under fluid or earth thrust, verify sliding balance `mu * (W - F_b)` and overturning moment balance before submission.

### 2.4 Arbitrary Inlets & Outlets (`boundary.inlets[]` & `boundary.outlets[]`)
Supported uniformly across `octree`, `orthogonal`, and `uniform` grids:
```json
{
  "boundary": {
    "walls": ["x_min", "y_sides", "z_min"],
    "inlets": [
      {
        "name": "inclined_nozzle",
        "shape": "disk",
        "center_m": [0.3, 0.5, 0.8],
        "normal": [0.7071, 0.0, -0.7071],
        "radius_m": 0.06,
        "flow_rate_m3_s": 0.012,
        "active_time_s": [0.0, 0.5]
      }
    ],
    "outlets": [
      {
        "name": "side_drain",
        "plane": "x_max",
        "center_m": [2.0, 0.5, 0.15],
        "radius_m": 0.08,
        "outlet_mode": "pressure_zero",
        "unidirectional": true
      },
      {
        "name": "interior_sump",
        "shape": "box",
        "bounds_m": [1.6, 0.35, 0.0, 1.85, 0.65, 0.12],
        "outlet_mode": "pressure_specified",
        "pressure_pa": 0.0,
        "unidirectional": true
      }
    ]
  }
}
```
- **Exterior plane ports**: specify `plane` (`x_min|x_max|y_min|y_max|z_min|z_max`) for full-face or local window (`bounds_m`, `center_m`+`radius_m`, or `polygon_2d_m`); local windows coexist with `walls` on the same face.
- **Interior ports**: omit `plane` and specify `shape` (`"disk"|"rect"|"box"|"cylinder"|"sphere"|"polygon_prism"`).
- **Inlet drive**: specify `velocity_m_s` OR `flow_rate_m3_s` (mutually exclusive).
- **Outlet modes**: `"pressure_zero"` (default), `"pressure_specified"` (`pressure_pa`), or `"flow_rate"` (`flow_rate_m3_s`); default `unidirectional: true` blocks backflow.
- Unspecified outer domain faces default to closed slip walls — always declare `boundary.outlets` on open channel downstream ends.

### 2.5 Custom Physics UDFs (`custom` & `controller`)
Bind workspace `.py` scripts exporting `PLUGINS = (MyPlugin(),)` via `"asset:<role>"` or workspace-relative paths (e.g. `"udfs/my_law.py"`):
```json
{
  "mpm": {
    "material": {
      "model": "custom",
      "density_kg_m3": 1800.0,
      "E_pa": 2.0e7,
      "nu": 0.3,
      "custom": {"plugin_id": "my_constitutive", "file": "asset:my_constitutive", "parameters": {"yield_pa": 50000.0}}
    }
  },
  "fluid": {
    "material": {
      "model": "custom",
      "density_kg_m3": 1200.0,
      "dynamic_viscosity_pa_s": 0.05,
      "custom": {"plugin_id": "bingham_slurry", "file": "udfs/bingham.py", "parameters": {"tau_y_pa": 120.0}}
    }
  },
  "coupling": {
    "porosity": 0.4,
    "permeability_m2": 1.0e-9,
    "biot_alpha": 1.0,
    "custom": {"plugin_id": "kc_permeability", "file": "udfs/kc_drag.py", "parameters": {}}
  },
  "rigids": [
    {
      "id": "servo_body",
      "mesh": "asset:body_mesh",
      "surface_mode": "closed",
      "motion": {
        "kind": "controller",
        "density_kg_m3": 7850.0,
        "controller": {"plugin_id": "servo_load", "file": "udfs/servo.py", "parameters": {"target_fz_n": -5000.0}}
      }
    }
  ]
}
```
- `plugin_id` (alias `id`) must match the plugin instance's `plugin_id` in `PLUGINS`.
- Write vectorized code through `ctx.xp` (no top-level `cupy` GPU allocation); raise `UDFCutbackError(msg, max_dt_s=...)` for adaptive step cutback.

---

## 3. Capability Boundaries & Diagnostics

### 3.1 Supported Capabilities Summary
- **2:1 Balanced Adaptive Octree (`grid.kind: "octree"`, `max_level: 0..12`)**: Hardware-level face-edge-corner 2:1 neighborhood balancing is always guaranteed; `max_level: 0`, `uniform`, and `orthogonal` share the static zero-level fast path. Explicit `grid.refinement[]` (`bounds_m`, `cylinder`, `sphere`, `elevation_band`/`slab`) and `grid.adapt` (`mode: "explicit"`, `contact_zones`, `rigid_tip`, `buffer_cells`, wake auto-coarsening, `solid_particles.min_plastic_strain`/`min_speed_m_s`, `speed_m_s`/`release_speed_m_s`, bounded `liquid_surface` with `steep_level`, `split_particles: true`) are natively supported.
- **Materials, Contact & Coupling**: 7 built-in solid constitutive laws (`linear_elastic`, `neo_hookean`, `j2`, `mohr_coulomb`, `drucker_prager` incl. $\mu(I)$, `modified_cam_clay`, `saniclay_rh`) + `custom` UDF; `newtonian` + `custom` fluid; Biot u-p porous seepage ($\rho_d = (1-n_0)\rho_s$) and impermeable FSI (`coupling.impermeable: true`); multi-solid frictional contact (`mpm.contact.enabled: true`); 6-DOF `dynamic` rigid bodies (locked DOF initial velocity must be `0`; mixed propulsion + free sinkage via `free_translation_axes`/`free_rotation_axes` or `motion.kind: "controller"`); universal exterior/interior `boundary.inlets[]` & `boundary.outlets[]`; `loads.geostatic` + `stages[].reset_displacement: true`; Tier-1 expressions & Tier-2 GPU UDF plugins.

### 3.2 Hard Boundaries (Explicitly Not Supported)
- **Disabled Blind Auto-AMR & No Pressure-Gradient Trigger**: Black-box auto-AMR modes (`first_principles`, `universal`, `auto`, and bare `adapt: true`) are disabled (`OCTREE_AUTO_AMR_DISABLED` / `OCTREE_REFINEMENT_REQUIRED`), and automatic mesh refinement triggered by contact pressure gradient is not supported.
- **Brittle Fracture Boundary**: `mpm.split` is purely geometric particle subdivision to maintain interpolation quality under large deformation; it is **not** a fracture-energy ($G_c$) crack-propagation or fragment-separation model. State this boundary clearly for brittle fracture tasks.
- **Isothermal Mechanics Only**: No built-in heat conduction, thermal/ice-water phase change, or chemical reaction PDE coupling.
- **Periodic Boundary Scope**: `periodic` boundaries are restricted strictly to zero-level (`max_level: 0`) uniform pure-fluid boxes.

### 3.3 Output & Validation Diagnostics
- **Output Format**: Keep `output.write_vtu: false` whenever `mpm` is present; `.npz` snapshots directly feed 3D viewport rendering and Python post-processing. `frame_count` and `time_interval` are mutually exclusive.
- **Validation Corrections**: If `validate_solver_input` fails, inspect `field_corrections[]` and `warnings[]` returned in the receipt and fix the exact reported path. If `WORKER_CRASHED` occurs, inspect subprocess/UDF/memory diagnostics rather than mutating valid schema keys.
