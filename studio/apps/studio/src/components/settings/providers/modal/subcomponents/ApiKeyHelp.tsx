import { ChevronDown } from 'lucide-react';
import { defineMessages, useIntl } from '../../../../../i18n';
import type { ConfigKey } from '../../../../../types/providers';
import { SecureStorageNotice } from './SecureStorageNotice';

const keyPages: Readonly<Record<string, string>> = {
  anthropic: 'https://platform.claude.com/settings/keys',
  custom_deepseek: 'https://platform.deepseek.com/api_keys',
  deepseek: 'https://platform.deepseek.com/api_keys',
  google: 'https://aistudio.google.com/apikey',
  groq: 'https://console.groq.com/keys',
  moonshot: 'https://platform.kimi.com/console/api-keys',
  openai: 'https://platform.openai.com/api-keys',
  xai: 'https://console.x.ai/',
  zhipu: 'https://bigmodel.cn/',
  zhipuai: 'https://bigmodel.cn/',
};

const i18n = defineMessages({
  noApiKey: { id: 'providerConfigForm.noApiKey', defaultMessage: "Don't have an API key?" },
  openConsole: {
    id: 'apiKeyHelp.openConsole',
    defaultMessage: 'Open the <link>provider console</link> and sign in.',
  },
  openGenericConsole: {
    id: 'apiKeyHelp.openGenericConsole',
    defaultMessage: "Sign in to your provider's developer console.",
  },
  create: {
    id: 'apiKeyHelp.create',
    defaultMessage: 'Open the API keys section and create a key.',
  },
  paste: {
    id: 'apiKeyHelp.paste',
    defaultMessage: 'Copy the key and paste it into the field above.',
  },
});

export function isApiKeyField(field: ConfigKey) {
  return field.secret && !field.oauth_flow && /(?:^|_)api_?key$/i.test(field.name);
}

export function ApiKeyHelp({ providerId }: { providerId?: string }) {
  const intl = useIntl();
  const keyPage =
    providerId && Object.hasOwn(keyPages, providerId) ? keyPages[providerId] : undefined;

  return (
    <div className="mt-3 space-y-2 text-sm text-text-secondary">
      <SecureStorageNotice />
      <details className="group">
        <summary className="flex w-fit cursor-pointer list-none items-center gap-1.5 rounded text-text-primary focus-visible:outline focus-visible:outline-2">
          <ChevronDown aria-hidden="true" size={14} className="-rotate-90 group-open:rotate-0" />
          {intl.formatMessage(i18n.noApiKey)}
        </summary>
        <ol className="ml-6 mt-2 list-decimal space-y-1">
          <li>
            {keyPage
              ? intl.formatMessage(i18n.openConsole, {
                  link: (children) => (
                    <a
                      href={keyPage}
                      className="underline hover:text-text-primary"
                      onClick={(event) => {
                        event.preventDefault();
                        window.electron.openExternal(keyPage);
                      }}
                    >
                      {children}
                    </a>
                  ),
                })
              : intl.formatMessage(i18n.openGenericConsole)}
          </li>
          <li>{intl.formatMessage(i18n.create)}</li>
          <li>{intl.formatMessage(i18n.paste)}</li>
        </ol>
      </details>
    </div>
  );
}
