import { useEffect, useState, useSyncExternalStore } from 'react';
import { defineMessages, useIntl } from '../i18n';
import {
  dismissInterruptedPythonContinuation,
  getInterruptedPythonContinuation,
  refreshInterruptedPythonContinuation,
  resumeInterruptedPythonContinuation,
  subscribeInterruptedPythonContinuations,
} from '../acp/jobContinuation';
import { ChatState } from '../types/chatState';

const i18n = defineMessages({
  title: {
    id: 'chat.pythonContinuation.interruptedTitle',
    defaultMessage: 'Background Python task finished',
  },
  description: {
    id: 'chat.pythonContinuation.interruptedDescription',
    defaultMessage: 'Task {taskId} ({status}).',
  },
  resume: {
    id: 'chat.pythonContinuation.resume',
    defaultMessage: 'Continue & summarize',
  },
  dismiss: {
    id: 'chat.pythonContinuation.dismiss',
    defaultMessage: 'Dismiss',
  },
  manualPrompt: {
    id: 'chat.pythonContinuation.manualPrompt',
    defaultMessage:
      'Please inspect the finished background Python task {taskId} (status: {status}) and summarize its results.',
  },
});

interface InterruptedPythonBannerProps {
  sessionId: string;
  isActiveSession: boolean;
  chatState: ChatState;
  onSubmitPrompt: (text: string) => Promise<boolean | void>;
}

export function InterruptedPythonBanner({
  sessionId,
  isActiveSession,
  chatState,
  onSubmitPrompt,
}: InterruptedPythonBannerProps) {
  const intl = useIntl();
  const [submitting, setSubmitting] = useState(false);

  const interrupted = useSyncExternalStore(
    subscribeInterruptedPythonContinuations,
    () => getInterruptedPythonContinuation(sessionId),
    () => undefined
  );

  useEffect(() => {
    if (!isActiveSession || !sessionId) return;
    void refreshInterruptedPythonContinuation(sessionId);
  }, [isActiveSession, sessionId]);

  if (!interrupted || interrupted.session !== sessionId) return null;

  const canResume = chatState === ChatState.Idle && !submitting;

  const handleResume = async () => {
    if (!canResume) return;
    setSubmitting(true);
    try {
      await resumeInterruptedPythonContinuation(sessionId, onSubmitPrompt, (event) =>
        intl.formatMessage(i18n.manualPrompt, {
          taskId: event.task,
          status: event.status,
        })
      );
    } finally {
      setSubmitting(false);
    }
  };

  const handleDismiss = () => {
    if (submitting) return;
    void dismissInterruptedPythonContinuation(sessionId);
  };

  return (
    <div
      role="status"
      data-testid="interrupted-python-banner"
      className="mb-2 flex flex-wrap items-center justify-between gap-3 rounded-[2px] border border-border-primary bg-background-secondary px-3 py-2 text-xs text-text-primary"
    >
      <div className="min-w-0 flex-1">
        <div className="font-medium text-text-primary">{intl.formatMessage(i18n.title)}</div>
        <p className="mt-0.5 truncate font-mono text-xs leading-[1.45] tabular-nums text-text-secondary">
          {intl.formatMessage(i18n.description, {
            taskId: interrupted.task,
            status: interrupted.status,
          })}
        </p>
      </div>
      <div className="flex shrink-0 items-center gap-2">
        <button
          type="button"
          onClick={() => void handleResume()}
          disabled={!canResume}
          className="cursor-pointer rounded-[2px] border border-[var(--pc-accent)] bg-transparent px-2.5 py-1 text-xs font-medium text-text-primary transition-colors hover:bg-background-tertiary disabled:cursor-not-allowed disabled:opacity-50"
        >
          {intl.formatMessage(i18n.resume)}
        </button>
        <button
          type="button"
          onClick={handleDismiss}
          disabled={submitting}
          className="cursor-pointer rounded-[2px] border border-border-primary bg-transparent px-2.5 py-1 text-xs text-text-secondary transition-colors hover:bg-background-tertiary hover:text-text-primary disabled:cursor-not-allowed disabled:opacity-50"
        >
          {intl.formatMessage(i18n.dismiss)}
        </button>
      </div>
    </div>
  );
}
