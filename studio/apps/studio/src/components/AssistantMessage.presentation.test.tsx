import { fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import AssistantMessage from './AssistantMessage';
import { IntlTestWrapper } from '../i18n/test-utils';
import type { Message } from '../types/message';

const copy = vi.hoisted(() => vi.fn());
vi.mock('./MarkdownContent', () => ({
  default: ({ content }: { content: string }) => <p>{content}</p>,
}));
vi.mock('./MessageCopyLink', () => ({
  default: ({ text }: { text: string }) => (
    <button onClick={() => copy(text)}>Copy complete text</button>
  ),
}));
const fullText =
  'A public observation. '.repeat(35) + '\nThe full question and final boundary remain available.';
const metadata = { userVisible: true, agentVisible: true };
function reply(channel?: 'commentary' | 'final', text = fullText): Message {
  return {
    id: 'public',
    role: 'assistant',
    created: 1,
    metadata: { ...metadata, ...(channel ? { messageChannel: channel } : {}) },
    content: [{ type: 'text', text }],
  };
}
function show(
  message: Message,
  options: { waiting?: boolean; running?: boolean; streaming?: boolean } = {}
) {
  return render(
    <AssistantMessage
      sessionId="presentation"
      message={message}
      hideTimestamp={false}
      toolStates={[]}
      toolNotifications={[]}
      toolConfirmationShownInline={false}
      append={vi.fn()}
      isStreaming={options.streaming ?? false}
      isTurnRunning={options.running}
      isWaitingForInput={options.waiting}
      toolPresentation="none"
    />,
    { wrapper: IntlTestWrapper }
  );
}
beforeEach(() => copy.mockClear());
describe('public assistant presentation', () => {
  it('renders long commentary in full without duplicate progress actions', () => {
    show(reply('commentary'));
    expect(screen.getByTestId('public-assistant-text')).not.toHaveClass('line-clamp-3');
    expect(screen.getByTestId('public-assistant-text').textContent).toBe(fullText);
    expect(screen.queryByTestId('assistant-message-actions')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Show full update' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Branch from here' })).not.toBeInTheDocument();
  });
  it('shows short commentary naturally without a repeated footer or expansion control', () => {
    show(reply('commentary', 'The model is loaded.'));
    expect(screen.getByText('The model is loaded.')).toBeVisible();
    expect(screen.queryByRole('button')).not.toBeInTheDocument();
  });
  it.each([undefined, 'final'] as const)(
    'preserves long %s public replies and their precise branch/copy actions',
    (channel) => {
      show(reply(channel));
      expect(screen.getByTestId('public-assistant-text')).not.toHaveClass('line-clamp-3');
      expect(screen.getByTestId('public-assistant-text').textContent).toBe(fullText);
      fireEvent.click(screen.getByRole('button', { name: 'Copy complete text' }));
      expect(copy).toHaveBeenCalledWith(fullText);
      expect(screen.getByRole('button', { name: 'Branch from here' })).toBeVisible();
    }
  );
  it('keeps a long public question fully visible while waiting for the user', () => {
    show(reply('commentary'), { waiting: true, running: true });
    expect(screen.getByTestId('public-assistant-text')).not.toHaveClass('line-clamp-3');
    expect(screen.getByTestId('public-assistant-text').textContent).toBe(fullText);
    expect(screen.queryByRole('button', { name: 'Show full update' })).not.toBeInTheDocument();
  });
  it('keeps explicitly marked public errors fully visible as an alert, even if their message also contains commentary', () => {
    const message = reply('commentary');
    message.metadata.messageError = true;
    show(message);
    expect(screen.getByRole('alert')).toHaveTextContent('Response interrupted');
    expect(screen.queryByTestId('public-error-diagnostic')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'View diagnostic' }));
    expect(screen.getByTestId('public-error-diagnostic').textContent).toBe(fullText);
    expect(screen.queryByRole('button', { name: 'Show full update' })).not.toBeInTheDocument();
  });
  it('preserves text alongside tools without showing a premature final footer', () => {
    const message = reply(undefined, 'The imported model has two bodies. Which should I use?');
    message.content.push({
      type: 'toolRequest',
      id: 'tool',
      toolCall: {
        status: 'success',
        value: { name: 'private_internal_tool', arguments: { code: 'RAW_CODE' } },
      },
    });
    show(message, { running: true });
    expect(
      screen.getByText('The imported model has two bodies. Which should I use?')
    ).toBeVisible();
    expect(screen.queryByTestId('assistant-message-actions')).not.toBeInTheDocument();
    expect(screen.queryByText('RAW_CODE')).not.toBeInTheDocument();
  });
});
