# PartiCraft CAD SDK & Feature Graph Recipes

All CAD geometry coordinates and dimensions are in **millimetres (`mm`)**.

---

## 1. Python SDK (`particraft_cad.sdk`) in `run_project_python`

Import directly inside `run_project_python(title=...)`:

```python
import math
from particraft_cad.sdk import (
    Scene,
    box,
    cylinder,
    cone,
    sphere,
    spline_wire,
    extrude_polygon,
    extrude_spline,
    loft_sections,
    revolve_polygon,
    revolve_spline,
    sweep_profile,
    helical_blade,
    fillet,
    chamfer,
    fuse,
    cut,
)
```

### Core Constructors (`mm`)
- `box(dx, dy, dz, center=(cx, cy, cz))` or `box(dx, dy, dz, origin=(x, y, z))` or `box(p1=(...), p2=(...))`
- `cylinder(r, h, origin=(x, y, z), axis=(0, 0, 1))`
- `cone(r1, r2, h, origin=(x, y, z), axis=(0, 0, 1))`
- `sphere(r, center=(x, y, z))`
- `spline_wire(points, closed=True, plane=None|"xy"|"xz"|"yz", origin=(x, y, z))` — single-edge $C^2$ smooth B-spline `TopoDS_Wire` (auto-deduplicates closing vertex).
- `extrude_polygon([(u0, v0), (u1, v1), ...], dist, plane="xy"|"xz"|"yz", origin=(x, y, z), smooth_profile=False)` / `extrude_spline(points_2d, dist, plane="xy"|"xz"|"yz", origin=(x, y, z))`
- `revolve_polygon([(r0, z0), ...], angle_deg=360.0, plane="xz", axis_origin=(0, 0, 0), axis_dir=(0, 0, 1))` / `revolve_spline(points_2d, angle_deg=360.0, plane="xz", axis_origin=(0, 0, 0), axis_dir=(0, 0, 1))`
- `sweep_profile(profile, spine, solid=True, frenet=True, smooth_profile=False)`
- `helical_blade(inner_radius, outer_radius, pitch, turns, thickness, z_start=0.0)` — helical solid.
- `loft_sections(sections, axis="x"|"y"|"z", ruled=..., smooth_profile=...)` — choose explicitly by geometry category (guard radicals with `math.sqrt(max(0.0, x))`):
  - **Streamlined smooth surfaces (vehicle bodies, wings/airfoils, ship hulls, impellers, fairings, rounded enclosures)**: use `loft_sections(sections, axis="x"|"y"|"z", ruled=False, smooth_profile=True)` (cross-sections are automatically interpolated as single-edge $C^2$ closed B-spline wires with automatic arc-length resampling and phase/winding alignment across mismatched vertex counts, producing crease-free continuous NURBS surfaces), together with `extrude_spline(...)`, `revolve_spline(...)`, `spline_wire(...)`, and edge rounding/beveling via `fillet(shape, radius, axis=..., bounds_mm=...)` / `chamfer(shape, distance, axis=..., bounds_mm=...)`.
  - **Faceted ruled engineering structures**: use `loft_sections(sections, axis="x"|"y"|"z", ruled=True)` (default `smooth_profile=False`).
- Edge modifiers (`mm`):
  - `fillet(shape, radius, axis=None|"x"|"y"|"z", bounds_mm=None)` (or `shape.fillet(...)`) — constant-radius rounding on internal sharp $C^0$ edges, optionally filtered by edge direction `axis` or `bounds_mm=((xmin, ymin, zmin), (xmax, ymax, zmax))`.
  - `chamfer(shape, distance, axis=None|"x"|"y"|"z", bounds_mm=None)` (or `shape.chamfer(...)`) — symmetric beveling with optional `axis` / `bounds_mm` edge selection.
- Boolean & transform methods: `fuse(a, b)`, `cut(a, b)`, `shape.moved(dx, dy, dz)`, `shape.rotated(deg, axis="z"|(0, 0, 1))`, `shape.Volume()`, `shape.Area()`, `shape.Bounds()`.

---

## 2. Two-Stage Live Visualization Pattern

For multi-part engineering assemblies, split into 2 fast stages so the 3D viewport updates progressively:

```python
# Stage 1: Base environment and primary structure
scene = Scene("流固耦合装配")
foundation = box(4000, 2000, 600, origin=(0, 0, 0))
water = box(2400, 2000, 900, origin=(0, 0, 600))
structure = box(600, 2000, 1100, origin=(2400, 0, 600))

scene.add("foundation", foundation, label="地基", material="soil", phase="solid", color="brown")
scene.add("water", water, label="流体域", material="water", phase="fluid", color="ocean")
scene.add("structure", structure, label="主体结构", material="concrete", phase="solid", color="silver")
scene.publish("完成基础结构", export_step=False)
```

```python
# Stage 2: Append detail arrays with zero-copy instancing and export STEP
scene = Scene("流固耦合装配", resume=True)
block_proto = box(180, 180, 180, origin=(0, 0, 0))
for i in range(8):
    scene.add(
        f"armor_{i}",
        block_proto,
        label=f"阵列部件 {i + 1}",
        material="concrete",
        color="gray",
        translation_mm=[2150, 120 + i * 240, 600],
    )
res = scene.publish("完成全部装配")  # writes models/流固耦合装配.step
```

- Keep total instanced parts under `1000`. Do not pass `step=...` inside loops.
- Assign clear ASCII part IDs (e.g. `soil_bed`, `water_body`, `indenter_1`) so `compose_solver_case` can reference them directly via `feature_ids`.

---

## 3. Declarative CAD Tools & Face Selection

- **Single plate / parametric part**: use `create_precision_cad_plate`, `create_precision_cad_model`, or `create_cad_feature_graph` directly.
- **Editing a user-selected viewport face**: always call `get_precision_cad_selection` and `get_precision_cad_document` first, then modify against the returned face ID and `expected_revision`.
- **Watertightness for solver handoff**: rigid bodies entering fluid-rigid or 6-DOF contact MUST be closed watertight solids. Verify non-zero positive `.Volume()` before publishing and handing off to `compose_solver_case`.
