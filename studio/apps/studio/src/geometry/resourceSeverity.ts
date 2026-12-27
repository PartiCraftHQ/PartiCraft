import type { ResourceHealthState } from './types';

const GiB = 1024 ** 3;
export function resourceSeverity(health: ResourceHealthState | null) {
  const classify = (value: ResourceHealthState['memory'], kind: 'memory' | 'disk') => {
    if (
      !value ||
      !Number.isFinite(value.available_bytes) ||
      value.available_bytes < 0 ||
      !Number.isFinite(value.total_bytes) ||
      value.available_bytes > value.total_bytes ||
      !(value.total_bytes > 0)
    )
      return { level: 'unknown', warning: null, critical: null } as const;
    const warning =
      kind === 'memory'
        ? Math.max(GiB, Math.min(value.total_bytes * 0.15, 4 * GiB))
        : Math.max(2 * GiB, Math.min(value.total_bytes * 0.05, 10 * GiB));
    const critical = Math.max(
      0.5 * GiB,
      Math.min(value.total_bytes * (kind === 'memory' ? 0.05 : 0.01), 2 * GiB)
    );
    return {
      level:
        value.available_bytes < critical
          ? 'critical'
          : value.available_bytes < warning
            ? 'warning'
            : 'normal',
      warning,
      critical,
    } as const;
  };
  const memory = classify(health?.memory ?? null, 'memory');
  const disk = classify(health?.disk ?? null, 'disk');
  const gpus = (health?.gpus ?? []).map(card => {
    const pressure = classify(card.available_bytes != null && card.total_bytes != null
      ? { available_bytes: card.available_bytes, total_bytes: card.total_bytes } : null, 'memory');
    return { ...card, level: pressure.level, busy: false };
  });
  const levels = [memory.level, disk.level, ...gpus.map(card => card.level)];
  // Older snapshots may contain an aggregate. It cannot prove that any
  // individual device has enough memory.
  if (!gpus.length || gpus.some(card => card.used_bytes == null || card.utilization == null))
    levels.push('unknown');
  const level = levels.includes('critical') ? 'critical'
    : levels.includes('warning') ? 'warning'
    : levels.includes('unknown') ? 'unknown' : 'normal';
  return { level, memory, disk, gpus, loadWarning: false };
}
