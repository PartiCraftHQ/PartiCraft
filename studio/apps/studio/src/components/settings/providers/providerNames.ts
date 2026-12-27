import { defineMessages } from '../../../i18n';

const names: Readonly<Record<string, string>> = {
  anthropic: 'Anthropic',
  custom_deepseek: 'DeepSeek',
  zhipu: 'GLM',
  google: 'Google',
  chatgpt_codex: 'GPT-Codex',
  xai: 'Grok',
  moonshot: 'Kimi',
  openai: 'OpenAI API',
  particraft_compatible: 'PartiCraft Compatible',
};

export const subscriptionName = defineMessages({
  label: { id: 'providerSelector.codexSubscription', defaultMessage: 'GPT-Codex (Subscription)' },
}).label;

export function supportedProviderName(id: string): string | undefined {
  return Object.hasOwn(names, id) ? names[id] : undefined;
}
