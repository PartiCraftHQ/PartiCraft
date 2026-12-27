"""Default presentation of Unified MPM public fields. Never prune manifests."""


def default_result_field(dataset_id, field):
    phase = dataset_id.removeprefix('vtu:')
    key = (field.get('semantics', {}).get('source_key') or field['id'].rsplit('.', 1)[-1]).lower()
    if phase in ('rigid', 'rigid_surface'):
        return key in {'velocity', 'velocity_m_per_s', 'velocity_m_s', 'velocity_magnitude',
                       'displacement', 'displacement_m', 'displacement_magnitude'}
    if phase in ('solid', 'water', 'fluid'):
        if key in {'mass', 'mass_kg', 'volume', 'volume_m3'}:
            return False
        if phase == 'solid' and key in {'stress_mean', 'stress_mean_pa'}:
            return False
    return True
