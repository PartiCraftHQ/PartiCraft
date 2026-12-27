export type RoutingPolicy = 'manual' | 'smart';
export type RoutingProfile = 'quick' | 'analyze' | 'refine' | 'deep';
export type RoutingReason =
  | 'task_started'
  | 'analysis_needed'
  | 'complex_constraints'
  | 'geometry_diagnosis'
  | 'manual_selection';

/** Public routing facts only. No prompt, provider secret or private reasoning. */
export interface SmartRoutingState {
  policy: RoutingPolicy;
  available: boolean;
  profile: RoutingProfile | null;
  modelId: string | null;
  thinkingEffort: string | null;
  reason: RoutingReason | null;
  logicalTaskId: string | null;
  routeRevision: number;
  promotionCount: number;
}

/** Capability identity only; an arbitrary compatible endpoint is not DeepSeek. */
export function isDeepSeekRoutingProvider(config: {
  engine: string;
  catalogProviderId?: string | null;
  apiUrl?: string;
}): boolean {
  if (!['openai', 'openai_compatible'].includes(config.engine)) return false;
  if (config.catalogProviderId === 'deepseek') return true;
  try {
    const endpoint = new URL(config.apiUrl ?? '');
    return (
      endpoint.protocol === 'https:' &&
      endpoint.hostname === 'api.deepseek.com' &&
      !endpoint.username &&
      !endpoint.password
    );
  } catch {
    return false;
  }
}

function record(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

export function parseSmartRouting(value: unknown): SmartRoutingState | undefined {
  if (
    !record(value) ||
    !['manual', 'smart'].includes(String(value.policy)) ||
    typeof value.available !== 'boolean' ||
    !Number.isSafeInteger(value.routeRevision) ||
    Number(value.routeRevision) < 0 ||
    !Number.isSafeInteger(value.promotionCount) ||
    Number(value.promotionCount) < 0 ||
    !(
      value.profile === null ||
      ['quick', 'analyze', 'refine', 'deep'].includes(String(value.profile))
    ) ||
    !(value.thinkingEffort === null || typeof value.thinkingEffort === 'string') ||
    !(value.modelId === null || typeof value.modelId === 'string') ||
    !(value.logicalTaskId === null || typeof value.logicalTaskId === 'string')
  )
    return undefined;
  const reasons: RoutingReason[] = [
    'task_started',
    'analysis_needed',
    'complex_constraints',
    'geometry_diagnosis',
    'manual_selection',
  ];
  return {
    policy: value.policy as RoutingPolicy,
    available: value.available,
    profile: value.profile as RoutingProfile | null,
    modelId: value.modelId,
    thinkingEffort: value.thinkingEffort as SmartRoutingState['thinkingEffort'],
    reason: reasons.includes(value.reason as RoutingReason)
      ? (value.reason as RoutingReason)
      : null,
    logicalTaskId: value.logicalTaskId,
    routeRevision: Number(value.routeRevision),
    promotionCount: Number(value.promotionCount),
  };
}

export function smartRoutingFromUpdate(update: { _meta?: unknown }): SmartRoutingState | undefined {
  if (!record(update._meta)) return undefined;
  const meta = record(update._meta.particraft) ? update._meta.particraft : undefined;
  if (!meta) return undefined;
  return parseSmartRouting(meta.smartRouting);
}

export function routingNotice(value: unknown): SmartRoutingState | undefined {
  if (!record(value) || value.operation !== 'smart_routing') return undefined;
  return parseSmartRouting(value.routing);
}
