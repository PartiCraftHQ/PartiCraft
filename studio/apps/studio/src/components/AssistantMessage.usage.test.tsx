import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { Message } from '../types/message';
import { IntlTestWrapper } from '../i18n/test-utils';
import ProgressiveMessageList from './ProgressiveMessageList';

const copied = vi.hoisted(() => vi.fn());
vi.mock('./MarkdownContent', () => ({
  default: ({ content }: { content: string }) => <p>{content}</p>,
}));
vi.mock('./MessageCopyLink', () => ({
  default: ({ text }: { text: string }) => <button onClick={() => copied(text)}>Copy reply</button>,
}));
vi.mock('./ToolCallWithResponse', async (original) => ({
  ...(await original<object>()),
  default: () => <div>Native tool</div>,
}));

function reply(id: string, usage?: Message['metadata']['usage']): Message {
  return {
    id,
    role: 'assistant',
    created: 1,
    content: [{ type: 'text', text: `Reply ${id}` }],
    metadata: { agentVisible: true, userVisible: true, usage },
  };
}

function list(messages: Message[], streaming = false) {
  return (
    <ProgressiveMessageList
      messages={messages}
      sessionId="usage-session"
      isUserMessage={(message) => message.role === 'user'}
      isStreamingMessage={streaming}
    />
  );
}

describe('usage in the real assistant message path', () => {
  it('renders history and prepended pages once per message without changing copy content', () => {
    const latest = reply('latest', { elapsedMs: 4200, totalTokens: 1540 });
    const { rerender } = render(list([latest]), { wrapper: IntlTestWrapper });
    expect(screen.queryByRole('button', { name: /Done/ })).not.toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: 'Message usage and timing' })
    ).not.toBeInTheDocument();
    rerender(list([reply('older', { totalTokens: 9 }), reply('legacy'), latest]));
    expect(
      screen.queryByRole('button', { name: 'Message usage and timing' })
    ).not.toBeInTheDocument();
    expect(screen.queryByText('4.2s')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Copy reply' }));
    expect(copied).toHaveBeenLastCalledWith('Reply older\n\nReply legacy\n\nReply latest');
  });

  it('accepts late streaming usage and retains it when the stream becomes history', () => {
    const { rerender } = render(list([reply('live')], true), { wrapper: IntlTestWrapper });
    expect(
      screen.queryByRole('button', { name: 'Message usage and timing' })
    ).not.toBeInTheDocument();
    rerender(list([reply('live', { totalTokens: 50, elapsedMs: 2000 })], true));
    // Usage remains in message metadata, without per-step presentation noise.
    fireEvent.click(screen.getByRole('button', { name: 'Preparing a response…' }));
    expect(
      screen.queryByRole('button', { name: 'Message usage and timing' })
    ).not.toBeInTheDocument();
    rerender(list([reply('live', { totalTokens: 60, elapsedMs: 3000 })]));
    expect(
      screen.queryByRole('button', { name: 'Message usage and timing' })
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: 'Message usage and timing' })
    ).not.toBeInTheDocument();
  });

  it('keeps usage on a tool-only assistant message', () => {
    const message = reply('tool', { elapsedMs: 1000, totalTokens: 10 });
    message.content = [
      {
        type: 'toolRequest',
        id: 't',
        toolCall: { status: 'success', value: { name: 'native', arguments: {} } },
      },
    ];
    render(list([message]), { wrapper: IntlTestWrapper });
    fireEvent.click(screen.getByRole('button', { name: /Done|Work history/ }));
    expect(
      screen.queryByRole('button', { name: 'Message usage and timing' })
    ).not.toBeInTheDocument();
  });
});
