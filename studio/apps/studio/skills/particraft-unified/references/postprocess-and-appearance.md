# Post-Processing, Quantitative Plotting & Motion Appearance

---

## 1. Viewing 3D Simulation Results

1. **Inspect Result Manifest**: call `get_solver_results(job_id=...)` for a compact spatial-first summary (use `query="fields"`, `query="artifacts"`, or `query="samples"` on demand).
   For a failed or interrupted job, obtain `diagnostic_artifacts` from `get_solver_job` and use `download_solver_artifacts(job_id=..., artifact_ids=[...])` even when the manifest is unavailable. Keep the original error and fault ID. Describe partial results as partial.
2. **Display in 3D Viewport**: call `show_solver_result(job_id=...)`. Registration confirms a display request. Only report a rendered frame after the viewport confirms the requested job, revision and frame. `.npz` snapshots natively render solid, fluid, rigid bodies, and dynamic octree meshes without enabling `write_vtu`.
3. **Adjust Layers & Fields**: use `set_result_view(layers=[{"dataset_id": "solid", "visible": true, "coloring": "scalar", "field_id": "displacement"}])` or `coloring: "solid"` for neutral color. Use `frame="first"|"last"` to align all layers by physical time.
4. **Query Rigid Contact Forces**: use `query_solver_contact_forces(source_path=..., mode="summary_time_series"|"face_breakdown"|"point_probe"|"profile")` or inspect downloaded `rigid_contact_summary.csv` and `rigid_face_group_forces.csv` (`fn_*` = true solver normal force, `ft_*` = true Coulomb friction force).

---

## 2. Reading Snapshot `.npz` & History CSVs in `run_project_python`

- Snapshot arrays (`solid_state.npz`, `water_state.npz`, `rigid_state.npz`) are pickle-free (`np.load(path, allow_pickle=False)`):
  - Particle coordinates key: `coordinates` (shape `(N, 3)`, metres).
  - Common fields: `displacement`, `velocity`, `pressure`, `stress`, `strain`, `equiv_plastic_strain`.
  - Custom solid UDF state variables (`HistoryVar`): exported automatically in `solid_state.npz` as `udf_history` (`(N, H)` `float32`) and `udf_history_names` (`(H,)` string array).
- Zero-internal-dependency SDK readers: use `unified_mpm_sdk.read_compact_frame(output_dir, step_or_index=..., phase="solid"|"fluid", fields=..., as_pcbf=False)` and `unified_mpm_sdk.read_octree_leaves(output_dir, step_or_index=..., as_pcbf=False)` (pure NumPy/stdlib; works directly in `run_project_python` and external scripts).
- Time-history CSV (`history.csv`): standard time column is **`time_s`**. Pass downloaded CSV paths directly to `plot_result_curve(source=...)` or load with `numpy`/`csv` in `run_project_python`.

---

## 3. Publication-Grade Plotting with `particraft_plot`

`particraft_plot`, `matplotlib`, `numpy`, `scipy`, and `PIL` are pre-installed in `run_project_python`. Always save deliverable plots to `reports/<name>.png` (300 DPI) and present them with `inspect_project_image(path="reports/<name>.png", presentation="deliverable")`:

```python
import numpy as np
import particraft_plot as pp

t = np.linspace(0.0, 1.0, 100)
force_kn = 12.5 * (1.0 - np.exp(-3.0 * t))

pp.line_chart(
    {"垂直贯入阻力": (t, force_kn)},
    title="贯入阻力时程曲线",
    xlabel="时间 t (s)",
    ylabel="法向接触力 Fn (kN)",
    annotate_peaks=True,
    output="reports/penetration_force.png",
)
```

Available high-level helpers: `line_chart`, `bar_chart`, `scatter_chart`, `dual_axis`, `heatmap`, `histogram`, `multi_panel`, `apply_theme`, `figure`, `save_figure`.

### Synchronized GIF Animation Export
When exporting GIF animations from Python, match physical time spacing and Studio playback speed (`1x` baseline `180 ms/step`, `10 ms` quantization) via:
```python
pp.save_gif(frames, "reports/evolution.gif", frame_times=times_s, speed=1.0)
```
or use `export_result_video` for viewport recordings.

---

## 4. Independent Motion Preview & Result Appearance Bundles

- `show_motion_preview(appearance_path=...)` and `set_motion_preview(frame="last", playing=false)` display kinematic rigid-body pose sequences (`schema: "particraft-motion-preview/v1"`, `units: "m"`) without running a solver job.
- `show_solver_result(appearance_path=...)` attaches auxiliary visual geometry (`schema: "particraft-result-appearance/v1"`, `units: "m"`) alongside physical simulation results.
- Transform convention for appearance items: `world_vertex_m = rotation @ reference_vertex_m + center_m`, where `rotation` is a `3x3` orthogonal matrix and `center_m` is in metres.
