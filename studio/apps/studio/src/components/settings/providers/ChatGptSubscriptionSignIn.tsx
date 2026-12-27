import { useEffect, useRef, useState } from 'react';
import { LogIn } from 'lucide-react';
import { codexPlanBadge, saveCodexPlanBadge, useProviderAccounts, type AccountSummary } from '../../../acp/providerAccounts';
import { acpConnectChatGptSubscription } from '../../../acp/providers';
import { chatGptWorkspaceScopeDenied, formatAcpError } from '../../../acp/errors';
import { defineMessages, useIntl } from '../../../i18n';
import type { ProviderDetails } from '../../../types/providers';
import { Button } from '../../ui/button';

const i18n = defineMessages({
  continueWithChatGpt: {
    id: 'providerConfigForm.continueWithChatGpt',
    defaultMessage: 'Continue with ChatGPT',
  },
  switchAccount: {
    id: 'chatGptSubscription.switchAccount',
    defaultMessage: 'Switch account',
  },
  reauthorize: {
    id: 'chatGptSubscription.reauthorize',
    defaultMessage: 'Reauthorize current account',
  },
  waiting: {
    id: 'chatGptSubscription.waiting',
    defaultMessage: 'Complete sign-in in your browser…',
  },
  cancelSignIn: {
    id: 'chatGptSubscription.cancelSignIn',
    defaultMessage: 'Cancel sign-in',
  },
  cancellingSignIn: {
    id: 'chatGptSubscription.cancellingSignIn',
    defaultMessage: 'Cancelling sign-in...',
  },
  workspaceDenied: {
    id: 'chatGptSubscription.workspaceDenied',
    defaultMessage:
      'OpenAI denied access to this workspace. Retry in your browser with the intended ChatGPT account and an authorized workspace. If access is still denied, ask the workspace administrator or app owner to grant access.',
  },
  requestId: {
    id: 'chatGptSubscription.requestId',
    defaultMessage: 'Request ID {requestId}',
  },
});

type Props = {
  configured: boolean;
  onSignedIn: (provider: ProviderDetails) => void | Promise<void>;
  onPendingChange?: (pending: boolean) => void;
};

type Attempt = ReturnType<typeof acpConnectChatGptSubscription> & {
  cancellation?: Promise<boolean>;
};

export function CodexAccountLabel({ account }: { account: AccountSummary }) {
  const identity = account.email || account.name || 'ChatGPT';
  return (
    <span className="flex min-w-0 items-center gap-1.5">
      <span className="truncate" title={identity}>{identity}</span>
      <span className="shrink-0 rounded bg-background-tertiary px-1.5 py-0.5 font-mono text-[10px] font-semibold uppercase tracking-wider text-text-secondary">
        {codexPlanBadge(account)}
      </span>
    </span>
  );
}

export default function ChatGptSubscriptionSignIn({
  configured,
  onSignedIn,
  onPendingChange,
}: Props) {
  const intl = useIntl();
  const active = useRef<Attempt | null>(null);
  const [pending, setPending] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const [error, setError] = useState('');
  const account = useProviderAccounts(configured).chatgpt_codex;
  const [savingBadge, setSavingBadge] = useState(false);

  async function selectBadge(badge: string) {
    setSavingBadge(true);
    setError('');
    try {
      await saveCodexPlanBadge(badge);
    } catch (failure) {
      setError(formatAcpError(failure));
    } finally {
      setSavingBadge(false);
    }
  }

  useEffect(
    () => () => {
      const attempt = active.current;
      active.current = null;
      if (attempt) void (attempt.cancellation ?? attempt.cancel()).catch(() => {});
    },
    []
  );

  function finish(attempt: Attempt) {
    if (active.current !== attempt) return;
    active.current = null;
    setPending(false);
    setCancelling(false);
    onPendingChange?.(false);
  }

  async function signIn(newAccount: boolean) {
    if (active.current) return;
    const attempt: Attempt = acpConnectChatGptSubscription(newAccount);
    active.current = attempt;
    setError('');
    setPending(true);
    onPendingChange?.(true);
    try {
      const account = await attempt.result;
      if (active.current === attempt) await onSignedIn(account);
    } catch (failure) {
      const cancelled = await attempt.cancellation?.catch(() => false);
      if (!cancelled && active.current === attempt) {
        const denied = chatGptWorkspaceScopeDenied(failure);
        setError(
          denied
            ? [
                intl.formatMessage(i18n.workspaceDenied),
                denied.errorCode,
                denied.requestId &&
                  intl.formatMessage(i18n.requestId, { requestId: denied.requestId }),
              ]
                .filter(Boolean)
                .join('\n')
            : formatAcpError(failure)
        );
      }
    } finally {
      finish(attempt);
    }
  }

  async function cancelSignIn() {
    const attempt = active.current;
    if (!attempt || attempt.cancellation) return;
    setCancelling(true);
    setError('');
    try {
      attempt.cancellation = attempt.cancel();
      if (await attempt.cancellation) finish(attempt);
    } catch (failure) {
      if (active.current === attempt) setError(formatAcpError(failure));
    } finally {
      attempt.cancellation = undefined;
      if (active.current === attempt) setCancelling(false);
    }
  }

  return (
    <div className="flex flex-col items-center gap-3 py-4">
      {account && (
        <div className="max-w-full text-sm"><CodexAccountLabel account={account} /></div>
      )}
      {account?.planDetected === false && !pending && (
        <div className="flex flex-wrap items-center gap-1">
          {['CODEX', 'PLUS', 'PRO', 'PRO MAX', 'TEAM'].map((badge) => (
            <button
              type="button"
              key={badge}
              aria-pressed={codexPlanBadge(account) === badge}
              disabled={savingBadge}
              className="rounded-full px-2 py-1 font-mono text-xs text-text-secondary hover:bg-background-secondary aria-pressed:bg-background-tertiary aria-pressed:text-text-primary"
              onClick={() => void selectBadge(badge)}
            >
              {badge}
            </button>
          ))}
        </div>
      )}
      {pending ? (
        <>
          <p role="status" className="text-center text-sm text-text-secondary">
            {intl.formatMessage(i18n.waiting)}
          </p>
          <Button type="button" variant="outline" onClick={cancelSignIn} disabled={cancelling}>
            {intl.formatMessage(cancelling ? i18n.cancellingSignIn : i18n.cancelSignIn)}
          </Button>
        </>
      ) : (
        <div className="flex flex-wrap justify-center gap-2">
          <Button type="button" size="lg" onClick={() => signIn(configured)}>
            <LogIn size={20} aria-hidden="true" />
            {intl.formatMessage(configured ? i18n.switchAccount : i18n.continueWithChatGpt)}
          </Button>
          {configured && (
            <Button type="button" size="lg" variant="outline" onClick={() => signIn(false)}>
              {intl.formatMessage(i18n.reauthorize)}
            </Button>
          )}
        </div>
      )}
      {error && (
        <p
          role="alert"
          className="w-full whitespace-pre-wrap break-words border border-border-primary p-3 text-sm"
        >
          {error}
        </p>
      )}
    </div>
  );
}
