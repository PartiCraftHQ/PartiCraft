import type { ServiceTier } from '../../../acp/providers';

export function effortLabel(effort?: string | null) {
  if (!effort) return '';
  return effort.replace(/[_-]/g, ' ').replace(/\b[a-z]/g, (letter) => letter.toUpperCase());
}

export function ModelLabel({ name, effort, serviceTier }: {
  name: string;
  effort?: string | null;
  serviceTier?: ServiceTier;
}) {
  return (
    <span className="text-text-primary">
      {name}
      {serviceTier === 'priority' && (
        <span className="ml-1.5 font-medium text-text-secondary">Fast</span>
      )}
      {effort && (
        <span className="ml-1.5 font-normal text-text-secondary">{effortLabel(effort)}</span>
      )}
    </span>
  );
}
