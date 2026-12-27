"""Ordinary Python preprocessing APIs, independent of a solver and CAD GUI."""
__all__ = [
    "build_axis",
    "validate_axis",
    "GenerationCancelled",
    "generate_discretization",
    "CpuOctreeForest",
    "build_octree_from_unified_spec",
    "octree_leaf_wireframe",
    "sample_octree_box_positions",
    "build_boundary_ports_preview",
    "octree_port_refinement_hints",
    "classify_boundary_ports",
]


def __getattr__(name):
    # Resource/cancellation checks need no array engine. Preserve the public
    # numerical API while loading NumPy only when that API is actually used.
    if name in ('build_axis', 'validate_axis'):
        from . import axes
        value = getattr(axes, name)
    elif name in ('GenerationCancelled', 'generate_discretization'):
        from . import generate
        value = getattr(generate, name)
    elif name in (
        'CpuOctreeForest',
        'build_octree_from_unified_spec',
        'octree_leaf_wireframe',
        'sample_octree_box_positions',
    ):
        from . import octree_preview
        value = getattr(octree_preview, name)
    elif name in (
        'build_boundary_ports_preview',
        'octree_port_refinement_hints',
        'classify_boundary_ports',
    ):
        from . import boundary_ports
        value = getattr(boundary_ports, name)
    else:
        raise AttributeError(name)
    globals()[name] = value
    return value


def __dir__():
    return sorted(set(globals()) | set(__all__))
