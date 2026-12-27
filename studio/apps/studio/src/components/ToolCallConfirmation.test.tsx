import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { IntlTestWrapper } from '../i18n/test-utils';
import type { ActionRequired } from '../types/message';
import ToolCallConfirmation from './ToolCallConfirmation';

vi.mock('./ToolApprovalButtons', () => ({
  default: ({ data }: { data: { generation?: string } }) => (
    <div data-testid="approval-buttons" data-generation={data.generation} />
  ),
}));

const securityPrompt = 'This command sends a local file to a remote service.';

const actionRequiredContent = {
  type: 'actionRequired',
  data: {
    actionType: 'toolConfirmation',
    generation: 'permission-generation-1',
    id: 'request-1',
    toolName: 'developer__shell',
    arguments: {
      command: 'upload /home/alice/private.txt to files.example.test',
    },
    prompt: securityPrompt,
  },
} as ActionRequired & { type: 'actionRequired' };

describe('ToolCallConfirmation', () => {
  it('shows the concrete tool arguments before approval', () => {
    render(
      <ToolCallConfirmation
        sessionId="session-1"
        isClicked={false}
        actionRequiredContent={actionRequiredContent}
      />,
      { wrapper: IntlTestWrapper }
    );

    expect(screen.getByText('command')).toBeInTheDocument();
    expect(screen.getByText(/upload \/home\/alice\/private\.txt/)).toBeInTheDocument();
    expect(screen.getByTestId('approval-buttons')).toHaveAttribute(
      'data-generation',
      'permission-generation-1'
    );
  });

  it('shows the security prompt before approval', () => {
    render(
      <ToolCallConfirmation
        sessionId="session-1"
        isClicked={false}
        actionRequiredContent={actionRequiredContent}
      />,
      { wrapper: IntlTestWrapper }
    );

    expect(screen.getByText(securityPrompt)).toBeInTheDocument();
    expect(screen.getByTestId('approval-buttons')).toBeInTheDocument();
  });

  it('renders dedicated Token Consumption Alert card without raw ToolCallArguments for token_budget_confirmation', () => {
    const tokenBudgetAction = {
      type: 'actionRequired',
      data: {
        actionType: 'toolConfirmation',
        generation: 'budget-gen-1',
        id: 'token-budget-1234',
        toolName: 'token_budget_confirmation',
        arguments: {
          thresholdTokens: 300000,
          currentTokens: 342500,
        },
        prompt: '当前对话 Token 消耗已超 300K（本轮已消耗 342.5K），是否继续？',
      },
    } as ActionRequired & { type: 'actionRequired' };

    render(
      <ToolCallConfirmation
        sessionId="session-1"
        isClicked={false}
        actionRequiredContent={tokenBudgetAction}
      />,
      { wrapper: IntlTestWrapper }
    );

    expect(screen.getByText('Token Consumption Alert')).toBeInTheDocument();
    expect(screen.queryByText(/Token Budget Confirmation/i)).not.toBeInTheDocument();
    expect(
      screen.getByText('当前对话 Token 消耗已超 300K（本轮已消耗 342.5K），是否继续？')
    ).toBeInTheDocument();
    expect(screen.getByText(/Uncached input this turn/)).toBeInTheDocument();
    expect(screen.getByText('342,500')).toBeInTheDocument();
    expect(screen.getByText('300,000')).toBeInTheDocument();
    // Raw argument keys must not be rendered as a code/argument table.
    expect(screen.queryByText('thresholdTokens')).not.toBeInTheDocument();
    expect(screen.queryByText('currentTokens')).not.toBeInTheDocument();
  });
});
