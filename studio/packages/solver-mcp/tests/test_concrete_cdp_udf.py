"""CDP material point checks and optional solver CLI / CUDA integration."""
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import unittest

import numpy as np

ROOT = Path(__file__).resolve().parents[3]
FILE = ROOT / "examples/udf-constitutive-and-postprocess/concrete_cdp_udf.py"
sys.path.insert(0, str(ROOT / "contracts/solver_public"))
try:
    from unified_mpm_sdk import ConstitutiveContext, UDFCutbackError
    LAW, = runpy.run_path(str(FILE))["PLUGINS"]
finally:
    sys.path.pop(0)

E, NU = 30e9, .2
TABLES = dict(compression=dict(inelastic_strain=[0, .0008, .002, .004],
                               nominal_stress=[30e6, 36e6, 28e6, 12e6], damage=[0, .05, .25, .65]),
              tension=dict(cracking_strain=[0, .0001, .0004, .0012],
                           nominal_stress=[3e6, 2.4e6, 1.2e6, .3e6], damage=[0, .15, .55, .9]))


def evaluate(de, previous=None, xp=np, **params):
    de = xp.atleast_2d(xp.asarray(de))
    stress, history = (xp.zeros_like(de), None) if previous is None else (previous.stress, previous.history)
    return LAW.evaluate(ConstitutiveContext(de, None, stress, stress, None, None, None, history,
                        .01, E, NU, E/(3-6*NU), E/(2+2*NU), LAW.validate_parameters(params), xp))


def test_tables():
    for changes in (dict(cracking_strain=[0, .1, .08, .2]), dict(damage=[0, .1, .1, 1]),
                    dict(nominal_stress=[0, 1]), dict(damage=[0, .2, .1, .2]),
                    dict(cracking_strain=[0, 1e-6, .0004, .0012])):
        with np.testing.assert_raises(ValueError):
            LAW.validate_parameters(dict(E_pa=E, tension=TABLES["tension"] | changes))
    with np.testing.assert_raises(UDFCutbackError):
        evaluate([.01, .01, .01, 0, 0, 0], dilation_angle_deg=0)


def test_uniaxial_envelopes_and_recovery():
    for i, name in enumerate(("tension", "compression")):
        table = TABLES[name]
        x, stress, damage = map(np.asarray, table.values())
        effective = (-1)**i*stress/(1-damage)
        plastic = x - damage*abs(effective)/E
        # Use the principal plastic flow to impose zero transverse stress at each knot.
        psi = np.tan(np.pi/6)
        f = effective/np.hypot(effective, .1*psi*3e6)
        lateral = -NU*effective/E + plastic*(psi/3-f/2)/abs(psi/3+f)
        de = np.column_stack((effective/E+(-1)**i*plastic, lateral, lateral, np.zeros((4, 3))))
        out = evaluate(de, **TABLES)
        np.testing.assert_allclose(out.stress[:,0], (-1)**i*stress, rtol=1e-9)
        np.testing.assert_allclose(out.stress[:,1:], 0, atol=1e-5)
        np.testing.assert_allclose(out.history[:,i], plastic, atol=1e-13)
        np.testing.assert_allclose(out.history[:,i+2], damage, atol=1e-10)
        if i == 0:
            reverse = np.outer((-1e6-effective)/E, [1, -NU, -NU, 0, 0, 0])
            closed = evaluate(reverse, out, compression_recovery=1.)
            np.testing.assert_allclose(closed.stress[:,0], -1e6, rtol=1e-9)
            np.testing.assert_allclose(closed.history[:,2], damage, atol=1e-10)
            np.testing.assert_allclose(closed.history[:,4], 0, atol=1e-10)


def test_biaxial_strength_and_viscosity():
    de = np.outer([1.16, 1.161], [-.0008, -.0008, .0004, 0, 0, 0])
    out = evaluate(de)
    np.testing.assert_allclose(out.stress[0,:2], -1.16*30e6)
    assert out.history[0,1] == 0 < out.history[1,1]
    visc = evaluate(de, viscosity=.01)
    np.testing.assert_allclose(visc.history[:,:2], .5*out.history[:,:2])
    trial = np.outer([-1.16*30e6, -1.161*30e6], [1, 1, 0, 0, 0, 0])
    eff = lambda a: a.stress/(1-a.history[:,4:])
    np.testing.assert_allclose(eff(visc), .5*(trial+eff(out)), atol=1e-6)


def test_viscous_and_damaged_unloading_tangents():
    M = np.sqrt([1, 1, 1, 2, 2, 2])
    de = np.array([[0., 0., 0., .0003, .0001, -.0006]])
    for previous, strain in ((None, de), (evaluate(de), -.12*de)):
        def update(e):
            return evaluate(e, previous, viscosity=.007)
        out = update(strain)
        assert callable(out.tangent_6x6) and out.tangent_convention == "mandel"
        fd = np.vstack([(update(strain+d).stress-update(strain-d).stress)[0]*M/2e-9
                        for d in 1e-9*np.eye(6)/M]).T
        assert np.linalg.norm(out.tangent_6x6()[0]-fd) < 1e-6*np.linalg.norm(fd)


def _cuda():
    if os.environ.get("CUDA_VISIBLE_DEVICES") in ("-1", ""):
        return None
    try:
        import cupy as cp
    except ImportError:
        return None
    return cp if cp.is_available() else None


def test_gpu_parity():
    cp = _cuda()
    if cp is None:
        raise unittest.SkipTest("No CUDA device")
    de = np.random.default_rng(42).uniform(-.005, .005, (257, 6))
    cpu, gpu = None, None
    for strain, mu in ((de, 0), (-.17*de, .007)):
        cpu = evaluate(strain, cpu, viscosity=mu)
        gpu = evaluate(strain, gpu, cp, viscosity=mu)
        for ref, val in ((cpu.stress, gpu.stress), (cpu.history, gpu.history),
                         (cpu.tangent_6x6(), gpu.tangent_6x6())):
            assert val.flags.c_contiguous and val.dtype == np.float64
            error = abs(ref-val.get()).max(axis=0)/abs(ref).max(axis=0)
            assert error.max() < 1e-10


def test_solver_selftest():
    cli = ROOT / ".local/runtime/unified-solver/mpm-solver.exe"
    if not cli.is_file():
        cli = shutil.which("mpm-solver")
    if not cli:
        raise unittest.SkipTest("Install mpm-solver to run udf-selftest")
    for args, env in (([], dict(os.environ, CUDA_VISIBLE_DEVICES="-1")),
                      (["--E-pa", str(E), "--nu", str(NU)], os.environ)):
        result = json.loads(subprocess.check_output([cli, "udf-selftest", FILE, *args], env=env))
        checks = {c["name"]: c for c in result["checks"]}
        assert result["ok"] and result["cpu_checked"] and all(c["passed"] for c in checks.values())
        assert checks["consistent_tangent_fd"]["max_rel_error"] < 1e-6
        assert float(checks["rigid_rotation_objectivity"]["detail"].split(" = ")[1].split()[0]) < 1e-11
        if args and _cuda() is not None:
            assert result["gpu_checked"]
        if result["gpu_checked"]:
            assert checks["nan_safety_and_gpu_throughput"]["batch_size"] == 4096
