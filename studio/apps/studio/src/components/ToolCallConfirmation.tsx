import { ShieldAlert } from 'lucide-react';
import type { ActionRequired } from '../types/message';
import { defineMessages, useIntl } from '../i18n';
import { snakeToTitleCase } from '../utils';
import ToolApprovalButtons from './ToolApprovalButtons';
import { ToolCallArguments, type ToolCallArgumentValue } from './ToolCallArguments';

const i18n = defineMessages({
  allowToolCallWithName: {
    id: 'toolConfirmation.allowToolCallWithName',
    defaultMessage: 'Allow {toolName}?',
  },
  assistantWouldLikeToCallWithName: {
    id: 'toolConfirmation.assistantWouldLikeToCallWithName',
    defaultMessage: "PartiCraft would like to call {toolName}. Allow?",
  },
  tokenBudgetAlertTitle: {
    id: 'toolConfirmation.tokenBudgetAlertTitle',
    defaultMessage: 'Token Consumption Alert',
  },
  tokenBudgetTurnUsageLabel: {
    id: 'toolConfirmation.tokenBudgetTurnUsageLabel',
    defaultMessage: 'Uncached input this turn',
  },
  tokenBudgetThresholdLabel: {
    id: 'toolConfirmation.tokenBudgetThresholdLabel',
    defaultMessage: 'Alert threshold',
  },
});

function extractShortToolName(fullName: string): string {
  const delimiterIndex = fullName.lastIndexOf('__');
  return delimiterIndex === -1 ? fullName : fullName.substring(delimiterIndex + 2);
}

export function isTokenBudgetConfirmationTool(fullName: string): boolean {
  return extractShortToolName(fullName) === 'token_budget_confirmation';
}

function formatToolName(fullName: string): string {
  return snakeToTitleCase(extractShortToolName(fullName));
}

function readPositiveNumber(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0 ? value : null;
}

type ToolConfirmationData = Extract<ActionRequired['data'], { actionType: 'toolConfirmation' }>;

interface ToolConfirmationProps {
  sessionId: string;
  isClicked: boolean;
  actionRequiredContent: ActionRequired & { type: 'actionRequired' };
}

export default function ToolConfirmation({
  sessionId,
  isClicked,
  actionRequiredContent,
}: ToolConfirmationProps) {
  const intl = useIntl();
  const data = actionRequiredContent.data as ToolConfirmationData;
  const { generation, id, toolName, arguments: toolArguments, prompt } = data;
  const isTokenBudget = isTokenBudgetConfirmationTool(toolName);
  const displayName = formatToolName(toolName);
  const rawArgs = (toolArguments ?? {}) as Record<string, unknown>;
  const currentTokens = readPositiveNumber(rawArgs.currentTokens);
  const thresholdTokens = readPositiveNumber(rawArgs.thresholdTokens);

  const headerTitle = isTokenBudget
    ? intl.formatMessage(i18n.tokenBudgetAlertTitle)
    : prompt
      ? intl.formatMessage(i18n.allowToolCallWithName, { toolName: displayName })
      : intl.formatMessage(i18n.assistantWouldLikeToCallWithName, { toolName: displayName });

  return (
    <div
      className={`assistant-message-content bg-surface-raised border border-border-secondary border-l-[3px] ${prompt || isTokenBudget ? 'border-l-border-warning' : 'border-l-accent'} rounded-2xl overflow-hidden shadow-sm`}
    >
      <div className="flex items-center gap-2 border-b border-border-primary/80 bg-background-secondary/75 px-4 py-2.5 text-sm font-medium text-text-primary">
        <ShieldAlert
          className={`h-4 w-4 shrink-0 ${prompt || isTokenBudget ? 'text-text-warning' : 'text-accent'}`}
          aria-hidden="true"
        />
        <span>{headerTitle}</span>
      </div>
      <div className="px-4 py-3 space-y-2.5">
        {prompt && (
          <div className="rounded-lg border border-border-warning/35 bg-background-warning/[0.08] px-3 py-2 text-sm text-text-warning">
            {prompt}
          </div>
        )}
        {isTokenBudget && (currentTokens !== null || thresholdTokens !== null) && (
          <div className="flex flex-wrap items-center gap-x-5 gap-y-1 text-xs text-text-secondary">
            {currentTokens !== null && (
              <span>
                {intl.formatMessage(i18n.tokenBudgetTurnUsageLabel)}:{' '}
                <span className="font-mono tabular-nums text-text-primary">
                  {intl.formatNumber(currentTokens)}
                </span>
              </span>
            )}
            {thresholdTokens !== null && (
              <span>
                {intl.formatMessage(i18n.tokenBudgetThresholdLabel)}:{' '}
                <span className="font-mono tabular-nums text-text-primary">
                  {intl.formatNumber(thresholdTokens)}
                </span>
              </span>
            )}
          </div>
        )}
        {!isTokenBudget && (
          <ToolCallArguments args={toolArguments as Record<string, ToolCallArgumentValue>} />
        )}
        <ToolApprovalButtons
          data={{ generation, id, toolName, prompt: prompt ?? undefined, sessionId, isClicked }}
        />
      </div>
    </div>
  );
}
