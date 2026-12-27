import { useState, useEffect } from 'react';
import { Button } from './ui/button';
import type { Permission } from '../types/permissions';
import { resolveAcpPermissionRequest } from '../acp/permissionRequests';
import { defineMessages, useIntl } from '../i18n';

const i18n = defineMessages({
  allowOnce: {
    id: 'toolApprovalButtons.allowOnce',
    defaultMessage: 'Allow Once',
  },
  alwaysAllow: {
    id: 'toolApprovalButtons.alwaysAllow',
    defaultMessage: 'Always Allow',
  },
  deny: {
    id: 'toolApprovalButtons.deny',
    defaultMessage: 'Deny',
  },
  allowedOnce: {
    id: 'toolApprovalButtons.allowedOnce',
    defaultMessage: 'Allowed once',
  },
  alwaysAllowed: {
    id: 'toolApprovalButtons.alwaysAllowed',
    defaultMessage: 'Always allowed',
  },
  denied: {
    id: 'toolApprovalButtons.denied',
    defaultMessage: 'Denied',
  },
  deniedOnce: {
    id: 'toolApprovalButtons.deniedOnce',
    defaultMessage: 'Denied once',
  },
  cancelled: {
    id: 'toolApprovalButtons.cancelled',
    defaultMessage: 'Cancelled',
  },
  staleApprovalRequest: {
    id: 'toolApprovalButtons.staleApprovalRequest',
    defaultMessage: 'This approval request is no longer active.',
  },
  tokenBudgetContinue: {
    id: 'toolApprovalButtons.tokenBudget.continue',
    defaultMessage: 'Continue',
  },
  tokenBudgetMuteSession: {
    id: 'toolApprovalButtons.tokenBudget.muteSession',
    defaultMessage: 'Do not ask again in this chat',
  },
  tokenBudgetPauseAndSummarize: {
    id: 'toolApprovalButtons.tokenBudget.pauseAndSummarize',
    defaultMessage: 'Pause and summarize',
  },
  tokenBudgetContinued: {
    id: 'toolApprovalButtons.tokenBudget.continued',
    defaultMessage: 'Chose to continue',
  },
  tokenBudgetMutedSession: {
    id: 'toolApprovalButtons.tokenBudget.mutedSession',
    defaultMessage: 'Do not ask again in this chat',
  },
  tokenBudgetPausedAndSummarized: {
    id: 'toolApprovalButtons.tokenBudget.pausedAndSummarized',
    defaultMessage: 'Paused and summarized',
  },
});

function isTokenBudgetToolName(fullName: string): boolean {
  const delimiterIndex = fullName.lastIndexOf('__');
  const shortName = delimiterIndex === -1 ? fullName : fullName.substring(delimiterIndex + 2);
  return shortName === 'token_budget_confirmation';
}

const globalApprovalState = new Map<
  string,
  {
    decision: Permission | null;
    isClicked: boolean;
  }
>();

export interface ToolApprovalData {
  generation?: string;
  id: string;
  toolName: string;
  prompt?: string;
  sessionId: string;
  isClicked?: boolean;
  decision?: Permission;
  isSubmitted?: boolean;
}

export default function ToolApprovalButtons({ data }: { data: ToolApprovalData }) {
  const intl = useIntl();
  const { generation, id, toolName, prompt, sessionId, isClicked: initialIsClicked } = data;
  const approvalStateKey = generation ?? id;

  const storedState = globalApprovalState.get(approvalStateKey);
  const submitted = Boolean(data.decision || data.isSubmitted);
  const [decision, setDecision] = useState<Permission | null>(data.decision ?? storedState?.decision ?? null);
  const [isClicked, setIsClicked] = useState(submitted || (storedState?.isClicked ?? initialIsClicked ?? false));
  const [approvalError, setApprovalError] = useState<string | null>(null);

  const setResolvedDecision = (action: Permission) => {
    setDecision(action);
    setIsClicked(true);
    setApprovalError(null);
  };

  useEffect(() => {
    const currentState = globalApprovalState.get(approvalStateKey);
    setDecision(data.decision ?? currentState?.decision ?? null);
    setIsClicked(submitted || (currentState?.isClicked ?? initialIsClicked ?? false));
    setApprovalError(null);
  }, [approvalStateKey, initialIsClicked, data.decision, submitted]);

  useEffect(() => {
    globalApprovalState.set(approvalStateKey, { decision, isClicked });
  }, [approvalStateKey, decision, isClicked]);

  const handleAction = async (action: Permission) => {
    try {
      if (resolveAcpPermissionRequest(sessionId, id, generation, action)) {
        setResolvedDecision(action);
      } else {
        setApprovalError(intl.formatMessage(i18n.staleApprovalRequest));
      }
    } catch (err) {
      console.error('Error confirming tool action:', err);
    }
  };

  const isTokenBudget = isTokenBudgetToolName(toolName);

  if (submitted && !decision) return null;
  if (isClicked && decision) {
    if (isTokenBudget) {
      const tokenBudgetStatusMessages: Record<Permission, string> = {
        allow_once: intl.formatMessage(i18n.tokenBudgetContinued),
        always_allow: intl.formatMessage(i18n.tokenBudgetMutedSession),
        always_deny: intl.formatMessage(i18n.tokenBudgetPausedAndSummarized),
        deny_once: intl.formatMessage(i18n.tokenBudgetPausedAndSummarized),
        cancel: intl.formatMessage(i18n.cancelled),
      };
      return (
        <p className="text-sm text-muted-foreground mt-2">{tokenBudgetStatusMessages[decision]}</p>
      );
    }

    const statusMessages: Record<Permission, string> = {
      allow_once: intl.formatMessage(i18n.allowedOnce),
      always_allow: intl.formatMessage(i18n.alwaysAllowed),
      always_deny: intl.formatMessage(i18n.denied),
      deny_once: intl.formatMessage(i18n.deniedOnce),
      cancel: intl.formatMessage(i18n.cancelled),
    };
    return (
      <p className="text-sm text-muted-foreground mt-2">
        {toolName} - {statusMessages[decision]}
      </p>
    );
  }

  return (
    <>
      <div className="flex flex-wrap items-center gap-2 mt-2">
        <Button
          className="rounded-full"
          variant="secondary"
          onClick={() => handleAction('allow_once')}
        >
          {intl.formatMessage(isTokenBudget ? i18n.tokenBudgetContinue : i18n.allowOnce)}
        </Button>
        {(!prompt || isTokenBudget) && (
          <Button
            className="rounded-full"
            variant="secondary"
            onClick={() => handleAction('always_allow')}
          >
            {intl.formatMessage(isTokenBudget ? i18n.tokenBudgetMuteSession : i18n.alwaysAllow)}
          </Button>
        )}
        <Button className="rounded-full" variant="outline" onClick={() => handleAction('deny_once')}>
          {intl.formatMessage(isTokenBudget ? i18n.tokenBudgetPauseAndSummarize : i18n.deny)}
        </Button>
      </div>
      {approvalError && (
        <p className="text-sm text-red-500 mt-2" role="alert">
          {approvalError}
        </p>
      )}
    </>
  );
}
