import Model from './modelInterface';

// Helper functions for predefined models - shared across components
export function getPredefinedModelsFromEnv(): Model[] {
  try {
    const envModels = window.appConfig?.get('PARTICRAFT_PREDEFINED_MODELS');
    if (envModels && typeof envModels === 'string') {
      return JSON.parse(envModels) as Model[];
    }
  } catch (error) {
    console.warn('Failed to parse PARTICRAFT_PREDEFINED_MODELS environment variable:', error);
  }
  return [];
}

export function shouldShowPredefinedModels(): boolean {
  return getPredefinedModelsFromEnv().length > 0;
}

export function getModelDisplayName(modelName: string): string {
  const predefinedModels = getPredefinedModelsFromEnv();
  const matchingModel = predefinedModels.find((model) => model.name === modelName);
  return formatModelName(matchingModel?.alias || modelName);
}

export function getProviderDisplayName(modelName: string): string {
  const predefinedModels = getPredefinedModelsFromEnv();
  const matchingModel = predefinedModels.find((model) => model.name === modelName);
  return matchingModel?.subtext || '';
}

const brandNames: Record<string, string> = {
  gpt: 'GPT',
  deepseek: 'DeepSeek',
  openai: 'OpenAI',
  vl: 'VL',
  llm: 'LLM',
  api: 'API',
  ai: 'AI',
  qwq: 'QwQ',
  claude: 'Claude',
  gemini: 'Gemini',
  codex: 'Codex',
};

export function formatModelName(value: string): string {
  const slug = value.trim();
  if (/^[A-Z].*\s/.test(slug) && !/^(gpt|gemini|deepseek|claude|o[134])\b/i.test(slug)) return slug;
  if (/^o[134]-mini$/i.test(slug)) return slug.toUpperCase().slice(0, 2) + '-mini';
  const tokens = slug.split(/[-_\s]+/).filter(Boolean);
  const brand = tokens[0]?.toLowerCase();
  const names = tokens.map((token) => {
    const key = token.toLowerCase();
    if (/^(?:o[134]|[rv]\d+(?:\.\d+)*)$/i.test(token)) return token.toUpperCase();
    if (key === 'pro') return ['gemini', 'gpt', 'deepseek'].includes(brand) ? 'Pro' : 'PRO';
    if (Object.hasOwn(brandNames, key)) return brandNames[key];
    return token.charAt(0).toUpperCase() + token.slice(1);
  });
  if (brand === 'gpt' && /^\d/.test(names[1])) names.splice(0, 2, `GPT-${names[1]}`);
  if (brand === 'claude' && /^\d+$/.test(names[2]) && /^\d$/.test(names[3]))
    names.splice(2, 2, `${names[2]}.${names[3]}`);
  return names.join(' ');
}
