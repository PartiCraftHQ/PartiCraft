import OpenAILogo from './icons/openai.svg';
import AnthropicLogo from './icons/anthropic.svg';
import GoogleLogo from './icons/google.svg';
import GroqLogo from './icons/groq@3x.png';
import OllamaLogo from './icons/ollama@3x.png';
import DatabricksLogo from './icons/databricks@3x.png';
import OpenRouterLogo from './icons/openrouter@3x.png';
import SnowflakeLogo from './icons/snowflake@3x.png';
import XaiLogo from './icons/xai@3x.png';
import MiniMaxLogo from './icons/minimax@3x.png';
import TanzuLogo from './icons/tanzu@3x.png';
import AzureFoundryLogo from './icons/azure_foundry@3x.png';
import DefaultLogo from './icons/default@3x.png';
import DeepSeekLogo from './icons/deepseek-color.svg';
import KimiLogoMarkup from './icons/kimi-color.svg?raw';
import GlmLogo from './icons/zhipu-color.svg';
import GrokLogo from './icons/grok.svg';
import { defineMessages, useIntl } from '../../../../../i18n';
import { cn } from '../../../../../utils';

const i18n = defineMessages({
  logoAlt: {
    id: 'providerLogo.alt',
    defaultMessage: '{providerName} logo',
  },
});

// Map provider names to their logos
const providerLogos: Record<string, string> = {
  openai: OpenAILogo,
  chatgpt_codex: OpenAILogo,
  anthropic: AnthropicLogo,
  google: GoogleLogo,
  groq: GroqLogo,
  ollama: OllamaLogo,
  databricks: DatabricksLogo,
  openrouter: OpenRouterLogo,
  snowflake: SnowflakeLogo,
  xai: GrokLogo,
  xai_oauth: XaiLogo,
  custom_deepseek: DeepSeekLogo,
  zhipu: GlmLogo,
  minimax: MiniMaxLogo,
  tanzu_ai: TanzuLogo,
  azure_foundry: AzureFoundryLogo,
  default: DefaultLogo,
};

const monochromeLogos = new Set(['openai', 'anthropic', 'google', 'chatgpt_codex', 'xai']);
const unframedLogos = new Set([...monochromeLogos, 'custom_deepseek', 'moonshot', 'zhipu']);

interface ProviderLogoProps {
  providerName: string;
  compact?: boolean;
  className?: string;
}

export default function ProviderLogo({
  providerName,
  compact = false,
  className,
}: ProviderLogoProps) {
  const intl = useIntl();
  // Convert provider name to lowercase and fetch the logo
  const logoKey = providerName.toLowerCase();
  const logo = providerLogos[logoKey] || DefaultLogo;

  const unframed = unframedLogos.has(logoKey);
  const imageTheme = monochromeLogos.has(logoKey)
    ? 'dark:invert'
    : logoKey === 'xai_oauth'
      ? 'invert'
      : '';
  const isKimi = logoKey === 'moonshot';
  // The bundled Kimi SVG uses currentColor for the mark and a fixed blue accent.
  const kimiMark = (
    <span
      className="inline-flex size-full items-center justify-center text-text-primary [&>svg]:size-full"
      aria-hidden="true"
      dangerouslySetInnerHTML={{ __html: KimiLogoMarkup }}
    />
  );

  const mark = isKimi ? (
    kimiMark
  ) : (
    <img src={logo} alt="" className={`size-full object-contain ${imageTheme}`} />
  );

  return (
    <span
      role={compact ? undefined : 'img'}
      aria-hidden={compact || undefined}
      aria-label={compact ? undefined : intl.formatMessage(i18n.logoAlt, { providerName })}
      className={cn(
        'inline-flex shrink-0 items-center justify-center overflow-hidden',
        compact ? 'size-5 rounded-sm' : 'mx-auto mb-2 flex size-12 rounded-full',
        !unframed && 'bg-black',
        className
      )}
    >
      <span
        className={`inline-flex items-center justify-center ${
          compact
            ? unframed
              ? 'size-4/5'
              : 'size-full'
            : unframed || logoKey === 'xai_oauth'
              ? 'size-8'
              : 'size-12'
        }`}
      >
        {mark}
      </span>
    </span>
  );
}
