# Literature-reference case suite

Water-bearing cases use HE2024 MAC projection, three-layer normal velocity
extension, particle shifting, and material-surface-layer velocity projection.
Coupled cases use the nodal/MAC adjoint solid-volume map.

The four benchmark cases are:

| Short name | Case file | Limit/coupling | Reference output |
| --- | --- | --- | --- |
| `soil_column` | `chen2025_fig10_granular_collapse.yaml` | pure solid | final surface and failure line |
| `dam_break` | `lobovsky2014_dam_break.yaml` | pure water | lower-right wall impact pressure |
| `submarine_landslide` | `submerged_incline_landslide_5p5.yaml` | solid-water coupling | solid and free-surface profiles at 0.4/0.8 s |
| `roy_pile` | `ma2024_fig9_conventional_pile_quarter.yaml` | saturated pile penetration | Roy et al. EPWP at three depths |

Validate or run a benchmark case with the standalone solver CLI (or import the YAML case through Studio / `/solver/v1`):

```powershell
mpm-solver.exe validate lobovsky2014_dam_break.yaml
mpm-solver.exe run lobovsky2014_dam_break.yaml --out out/dam_break
```
