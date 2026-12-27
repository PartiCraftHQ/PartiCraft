"""Single-file self-contained Tier-2 solid constitutive UDF example.

Demonstrates an isotropic linear-elastic solid with scalar strain-softening
damage stored in a per-particle ``HistoryVar`` (exported to ``udf_history``).
Uses only ``unified_mpm_sdk`` and ``ctx.xp`` so it runs identically on CPU
(``xp=numpy`` during selftest) and GPU (``xp=cupy`` during simulation).
"""
from __future__ import annotations

from typing import Any

from unified_mpm_sdk import (
    ConstitutiveContext,
    ConstitutiveOutput,
    ConstitutivePlugin,
    HistoryVar,
    isotropic_elastic_mandel,
    mandel_from_tensor6,
    tensor6_from_mandel,
)


class ScalarDamageElasticPlugin(ConstitutivePlugin):
    """Isotropic linear elasticity with monotone scalar damage history."""

    plugin_id = "example_scalar_damage_elastic"
    revision = "1.0.0"
    history_vars = (
        HistoryVar(name="damage", initial=0.0, unit="1"),
        HistoryVar(name="eq_strain", initial=0.0, unit="1"),
    )
    nonsymmetric = False

    def validate_parameters(self, params: dict[str, Any]) -> dict[str, Any]:
        eps_0 = float(params.get("damage_threshold", 0.02))
        d_max = float(params.get("max_damage", 0.6))
        if eps_0 <= 0.0:
            raise ValueError("damage_threshold must be > 0.")
        if not (0.0 <= d_max < 0.95):
            raise ValueError("max_damage must lie in [0, 0.95).")
        return {"damage_threshold": eps_0, "max_damage": d_max}

    def evaluate(self, ctx: ConstitutiveContext) -> ConstitutiveOutput:
        xp = ctx.xp
        n_pts = int(ctx.d_strain.shape[0])
        eps_0 = float(ctx.params.get("damage_threshold", 0.02))
        d_max = float(ctx.params.get("max_damage", 0.6))

        if ctx.history_n is not None:
            damage_n = xp.asarray(ctx.history_n[:, 0], dtype=xp.float64)
            eq_prev = xp.asarray(ctx.history_n[:, 1], dtype=xp.float64)
        else:
            damage_n = xp.zeros((n_pts,), dtype=xp.float64)
            eq_prev = xp.zeros((n_pts,), dtype=xp.float64)

        d_eps_m = mandel_from_tensor6(ctx.d_strain, xp=xp)
        d_eq = xp.sqrt(xp.sum(d_eps_m * d_eps_m, axis=-1))
        eq_new = eq_prev + d_eq

        # Keep stiffness strictly positive and smooth; use previous-step damage
        # so the incremental elastic tangent is exact in the elastic trial step.
        scale = xp.clip(1.0 - damage_n, 1.0 - d_max, 1.0)
        C_el = isotropic_elastic_mandel(ctx.E_pa, ctx.nu, xp=xp)
        d_sig_m = (d_eps_m @ C_el.T) * scale[:, None]
        stress_new = ctx.stress_rot + tensor6_from_mandel(d_sig_m, xp=xp)
        tangent = C_el[None, :, :] * scale[:, None, None]

        damage_cand = xp.clip((eq_new - eps_0) / (5.0 * eps_0), 0.0, d_max)
        damage_new = xp.maximum(damage_n, damage_cand)
        history_new = xp.stack([damage_new, eq_new], axis=-1)

        return ConstitutiveOutput(
            stress=stress_new,
            tangent_6x6=tangent,
            history=history_new,
            tangent_convention="mandel",
        )


PLUGINS = (ScalarDamageElasticPlugin(),)
