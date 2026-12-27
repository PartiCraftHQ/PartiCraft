"""Dimensions of Cartesian dataset fields, including referenced array values.

Source metadata is preserved by the caller and has its own native units. It is
not covered by the dataset's SI coordinate declaration.
"""

_FIELD_UNITS = {
    'grid.axes.*': 'm',
    'grid.bounds': 'm',
    'grid.axis_spacing_m.*': 'm',
    'particles.positions': 'm',
    'particles.sizes': 'm',
    'particles.volumes': 'm3',
    'particles.represented_volume': 'm3',
    'preview.grid_points': 'm',
    'preview.particle_positions': 'm',
    'validation.source_exact_volume': 'm3',
    'validation.represented_volume': 'm3',
    'validation.volume_absolute_error': 'm3',
    'validation.volume_relative_error': '1',
    'timings.*_s': 's',
}


def field_units():
    return dict(_FIELD_UNITS)
