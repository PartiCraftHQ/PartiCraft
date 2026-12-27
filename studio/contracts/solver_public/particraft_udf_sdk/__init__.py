"""PartiCraft Unified Solver Decoupled UDF SDK v2 (`particraft_udf_sdk`).

100% identity-preserving compatibility re-export of :mod:`unified_mpm_sdk`.
Plugins written against either ``unified_mpm_sdk`` or ``particraft_udf_sdk``
share the exact same runtime classes and pass ``isinstance`` / ``issubclass``
checks interchangeably.
"""

from __future__ import annotations

from unified_mpm_sdk import (
    INV_SQRT2,
    SDK_VERSION,
    SQRT2,
    ConstitutiveContext,
    ConstitutiveOutput,
    ConstitutivePlugin,
    CouplingContext,
    CouplingLawPlugin,
    HistoryVar,
    RheologyContext,
    RheologyPlugin,
    RigidControllerCommand,
    RigidControllerContext,
    RigidControllerPlugin,
    UDFCutbackError,
    __all__,
    isotropic_elastic_mandel,
    mandel_from_tensor6,
    read_compact_frame,
    read_octree_leaves,
    tensor6_from_mandel,
)
