import { useCallback, useEffect, useRef, useState } from 'react';
import { Loader2, LogIn } from 'lucide-react';
import { acpAuthenticateProvider, acpListProviderSecrets } from '../../../acp/providers';
import { defineMessages, useIntl } from '../../../i18n';
import { Button } from '../../ui/button';

const HUGGINGFACE_PROVIDER = 'huggingface';
const HUGGINGFACE_OAUTH_SECRET_ID = 'provider_cache:huggingface';

const i18n = defineMessages({
  title: {
    id: 'huggingFaceSignInPrompt.title',
    defaultMessage: 'Hugging Face',
  },
  signIn: {
    id: 'huggingFaceSignInPrompt.signIn',
    defaultMessage: 'Sign in',
  },
  signingIn: {
    id: 'huggingFaceSignInPrompt.signingIn',
    defaultMessage: 'Signing in...',
  },
  failedToConfigure: {
    id: 'huggingFaceSignInPrompt.retry',
    defaultMessage: 'Hugging Face sign-in did not complete. Try again if you need it.',
  },
});

interface HuggingFaceSignInPromptProps {
  description: string;
  className?: string;
  onSignedIn?: () => void;
}

export default function HuggingFaceSignInPrompt({
  description,
  className,
  onSignedIn,
}: HuggingFaceSignInPromptProps) {
  const intl = useIntl();
  const [loading, setLoading] = useState(true);
  const [loggedIn, setLoggedIn] = useState(false);
  const [signingIn, setSigningIn] = useState(false);
  const [failed, setFailed] = useState(false);
  const mounted = useRef(false);
  const pending = useRef(false);

  const loadStatus = useCallback(async () => {
    setLoading(true);
    try {
      const secrets = await acpListProviderSecrets();
      if (!mounted.current) return;
      const huggingFaceSecret = secrets.find((secret) => secret.id === HUGGINGFACE_OAUTH_SECRET_ID);
      setLoggedIn(Boolean(huggingFaceSecret?.hasSecret && huggingFaceSecret.status !== 'expired'));
    } catch {
      if (mounted.current) setLoggedIn(false);
    } finally {
      if (mounted.current) setLoading(false);
    }
  }, []);

  useEffect(() => {
    mounted.current = true;
    void loadStatus();
    return () => {
      mounted.current = false;
    };
  }, [loadStatus]);

  const signIn = async () => {
    if (pending.current) return;
    pending.current = true;
    setFailed(false);
    setSigningIn(true);
    try {
      await acpAuthenticateProvider(HUGGINGFACE_PROVIDER);
      if (!mounted.current) return;
      setLoggedIn(true);
      onSignedIn?.();
    } catch {
      if (mounted.current) setFailed(true);
    } finally {
      pending.current = false;
      if (mounted.current) setSigningIn(false);
    }
  };

  if (loading || loggedIn) {
    return null;
  }

  return (
    <div
      className={`flex flex-col gap-3 rounded-lg border border-border-subtle bg-background-default p-3 sm:flex-row sm:items-center sm:justify-between ${className ?? ''}`}
    >
      <div className="min-w-0">
        <h4 className="text-sm font-medium text-text-default">{intl.formatMessage(i18n.title)}</h4>
        <p className="mt-1 text-xs text-text-muted">{description}</p>
        {failed && (
          <p role="alert" className="mt-2 text-xs text-text-primary">
            {intl.formatMessage(i18n.failedToConfigure)}
          </p>
        )}
      </div>
      <Button
        type="button"
        variant="outline"
        size="sm"
        className="gap-2 self-start sm:self-auto"
        disabled={signingIn}
        onClick={signIn}
      >
        {signingIn ? <Loader2 className="h-4 w-4 animate-spin" /> : <LogIn className="h-4 w-4" />}
        {signingIn ? intl.formatMessage(i18n.signingIn) : intl.formatMessage(i18n.signIn)}
      </Button>
    </div>
  );
}
