import { ArrowLeftRight, ArrowRight } from 'lucide-react';
import { defineMessages, useIntl } from '../i18n';
import ProviderLogo from './settings/providers/modal/subcomponents/ProviderLogo';
import { getModelDisplayName } from './settings/models/predefinedModelsUtils';

const i18n = defineMessages({
  switched: {
    id: 'modelSwitchDivider.switched',
    defaultMessage: 'Model switched',
  },
  pending: {
    id: 'modelSwitchDivider.pending',
    defaultMessage: 'Model switch pending',
  },
  thinkingSwitched: {
    id: 'modelSwitchDivider.thinkingSwitched',
    defaultMessage: 'Thinking depth switched',
  },
  thinkingPending: {
    id: 'modelSwitchDivider.thinkingPending',
    defaultMessage: 'Thinking depth switch pending',
  },
  depthOff: { id: 'modelSwitchDivider.depthOff', defaultMessage: 'Off' },
  depthLow: { id: 'modelSwitchDivider.depthLow', defaultMessage: 'Low' },
  depthMedium: { id: 'modelSwitchDivider.depthMedium', defaultMessage: 'Medium' },
  depthHigh: { id: 'modelSwitchDivider.depthHigh', defaultMessage: 'High' },
  depthMax: { id: 'modelSwitchDivider.depthMax', defaultMessage: 'Max' },
});

export interface ModelSwitchIdentity {
  provider: string;
  model: string;
  thinkingEffort?: string;
}

function inferProviderFromModel(model: string): string {
  const lower = model.trim().toLowerCase();
  if (!lower) return 'default';
  if (lower.includes('deepseek')) return 'custom_deepseek';
  if (lower.includes('claude') || lower.includes('anthropic')) return 'anthropic';
  if (lower.includes('gemini') || lower.includes('google')) return 'google';
  if (lower.includes('kimi') || lower.includes('moonshot')) return 'moonshot';
  if (lower.includes('glm') || lower.includes('zhipu')) return 'zhipu';
  if (lower.includes('grok') || lower.includes('xai')) return 'xai';
  if (lower.includes('minimax')) return 'minimax';
  if (
    lower.startsWith('gpt-') ||
    lower.startsWith('o1') ||
    lower.startsWith('o3') ||
    lower.startsWith('o4') ||
    lower.includes('codex')
  ) {
    return 'openai';
  }
  return 'default';
}

export function normalizeProviderForLogo(provider: string | null | undefined, model?: string): string {
  const raw = (provider ?? '').trim().toLowerCase();
  if (!raw) return inferProviderFromModel(model ?? '');
  if (raw === 'deepseek') return 'custom_deepseek';
  if (raw === 'gemini') return 'google';
  if (raw === 'kimi') return 'moonshot';
  if (raw === 'glm' || raw === 'bigmodel') return 'zhipu';
  if (raw === 'codex') return 'chatgpt_codex';
  if (raw === 'claude') return 'anthropic';
  return raw;
}

export function normalizeThinkingEffort(effort: string | null | undefined): string | undefined {
  const normalized = (effort ?? '').trim().toLowerCase();
  return normalized || undefined;
}

export function normalizeModelIdentity(
  provider: string | null | undefined,
  model: string | null | undefined,
  thinkingEffort?: string | null
): ModelSwitchIdentity | null {
  const normalizedModel = (model ?? '').trim();
  if (!normalizedModel) return null;
  const normalizedProvider = normalizeProviderForLogo(provider, normalizedModel);
  const normalizedEffort = normalizeThinkingEffort(thinkingEffort);
  return {
    provider: normalizedProvider,
    model: normalizedModel,
    ...(normalizedEffort ? { thinkingEffort: normalizedEffort } : {}),
  };
}

export function isSameModelAndProvider(
  a: ModelSwitchIdentity | null | undefined,
  b: ModelSwitchIdentity | null | undefined
): boolean {
  if (!a || !b) return false;
  return (
    a.model.trim().toLowerCase() === b.model.trim().toLowerCase() &&
    normalizeProviderForLogo(a.provider, a.model) ===
      normalizeProviderForLogo(b.provider, b.model)
  );
}

export function isSameModelIdentity(
  a: ModelSwitchIdentity | null | undefined,
  b: ModelSwitchIdentity | null | undefined
): boolean {
  if (!isSameModelAndProvider(a, b)) return false;
  const aEffort = normalizeThinkingEffort(a?.thinkingEffort);
  const bEffort = normalizeThinkingEffort(b?.thinkingEffort);
  if (aEffort && bEffort && aEffort !== bEffort) return false;
  return true;
}

function formatThinkingDepthLabel(
  effort: string | undefined,
  intl: ReturnType<typeof useIntl>
): string | null {
  const normalized = normalizeThinkingEffort(effort);
  if (!normalized) return null;
  switch (normalized) {
    case 'off':
    case 'none':
      return intl.formatMessage(i18n.depthOff);
    case 'low':
      return intl.formatMessage(i18n.depthLow);
    case 'medium':
      return intl.formatMessage(i18n.depthMedium);
    case 'high':
      return intl.formatMessage(i18n.depthHigh);
    case 'max':
    case 'xhigh':
      return intl.formatMessage(i18n.depthMax);
    default:
      return normalized.charAt(0).toUpperCase() + normalized.slice(1);
  }
}

interface ModelSwitchDividerProps {
  from: ModelSwitchIdentity;
  to: ModelSwitchIdentity;
  pending?: boolean;
}

export function ModelSwitchDivider({ from, to, pending = false }: ModelSwitchDividerProps) {
  const intl = useIntl();
  const fromLogo = normalizeProviderForLogo(from.provider, from.model);
  const toLogo = normalizeProviderForLogo(to.provider, to.model);
  const fromLabel = getModelDisplayName(from.model);
  const toLabel = getModelDisplayName(to.model);
  const fromEffort = normalizeThinkingEffort(from.thinkingEffort);
  const toEffort = normalizeThinkingEffort(to.thinkingEffort);
  const modelChanged = !isSameModelAndProvider(from, to);
  const depthChanged = Boolean(fromEffort && toEffort && fromEffort !== toEffort);
  const showDepth = depthChanged || !modelChanged;
  const fromDepth = showDepth ? formatThinkingDepthLabel(fromEffort, intl) : null;
  const toDepth = showDepth ? formatThinkingDepthLabel(toEffort, intl) : null;
  const heading =
    !modelChanged && depthChanged
      ? intl.formatMessage(pending ? i18n.thinkingPending : i18n.thinkingSwitched)
      : intl.formatMessage(pending ? i18n.pending : i18n.switched);

  return (
    <div
      role="separator"
      data-testid={pending ? 'model-switch-divider-pending' : 'model-switch-divider'}
      data-switch-kind={!modelChanged && depthChanged ? 'thinking' : 'model'}
      className="my-4 flex items-center gap-3 select-none"
    >
      <span aria-hidden="true" className="h-px flex-1 bg-border-primary/80" />
      <div className="inline-flex max-w-full flex-wrap items-center justify-center gap-1.5 text-xs text-text-secondary">
        <ArrowLeftRight
          className="h-3.5 w-3.5 shrink-0 text-text-secondary"
          aria-hidden="true"
        />
        <span>{heading}</span>
        <span className="inline-flex items-center gap-1 font-medium text-text-secondary">
          <ProviderLogo providerName={fromLogo} compact className="size-4" />
          <span className="max-w-[14rem] truncate">
            {fromLabel}
            {fromDepth ? ` · ${fromDepth}` : ''}
          </span>
        </span>
        <ArrowRight className="h-3 w-3 shrink-0 text-text-tertiary" aria-hidden="true" />
        <span className="inline-flex items-center gap-1 font-medium text-text-primary">
          <ProviderLogo providerName={toLogo} compact className="size-4" />
          <span className="max-w-[14rem] truncate">
            {toLabel}
            {toDepth ? ` · ${toDepth}` : ''}
          </span>
        </span>
      </div>
      <span aria-hidden="true" className="h-px flex-1 bg-border-primary/80" />
    </div>
  );
}
