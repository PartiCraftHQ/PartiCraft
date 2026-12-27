import { agentHistoryPage } from '../agentHistory';
import { expect, it, vi } from 'vitest';
import { toast } from 'react-toastify';
import ProgressiveMessageList from '../../components/ProgressiveMessageList';
import { render, screen } from '@testing-library/react';
import { createAcpSessionNotificationAdapter as create } from '../sessionNotificationAdapter';
import { AssistantTurn, summarizeTurnUsage } from '../../components/AssistantTurn';
import { IntlTestWrapper } from '../../i18n/test-utils';

type Adapter = ReturnType<typeof create>;
function chunk(a: Adapter, messageId: string, text = 'x', totalTokens?: number) {
  a.apply({
    sessionId: 's',
    update: {
      sessionUpdate: messageId.startsWith('u') ? 'user_message_chunk' : 'agent_message_chunk',
      messageId,
      content: { type: 'text', text },
      _meta: { particraft: totalTokens === undefined ? {} : { usage: { totalTokens } } },
    },
  });
}
function end(a: Adapter, state: string, usage: unknown, reason = 'credits_exhausted') {
  a.apply({
    sessionId: 's',
    update: {
      sessionUpdate: 'session_info_update',
      _meta: {
        particraft: {
          turnStatus: { state, reason, userMessageId: 'u', runId: 'r' },
          usage,
          usageBreakdown: { estimatedInputTokens: 337 },
        },
      },
    },
  });
}
it('keeps early and late exact tails session-local and replaces them with the run snapshot', () => {
  const a = create(),
    b = create();
  for (const entry of [a, b]) chunk(entry, 'u');
  chunk(a, 'a', '', 23);
  for (const entry of [a, b]) chunk(entry, 'a');
  expect(a.getMessages()[1].metadata.usage?.totalTokens).toBe(23);
  expect(b.getMessages()[1].metadata.usage).toBeUndefined();
  chunk(a, 'u2');
  chunk(a, 'a2');
  end(a, 'failed', { totalTokens: 46 });
  end(a, 'failed', { totalTokens: 46 });
  chunk(a, 'a', '', 23);
  const rows = a.getMessages();
  expect(rows.map((m) => m.id)).toEqual(['u', 'a', 'turn-notice-r', 'u2', 'a2']);
  expect(summarizeTurnUsage(rows.slice(0, 3))?.totalTokens).toBe(46);
  expect(summarizeTurnUsage(rows.slice(3))).toBeNull();
});
it.each([null, { totalTokens: 0 }, { totalTokens: 23 }])(
  'replays notice-only usage %j',
  (usage) => {
    const a = create();
    end(a, 'failed', usage);
    chunk(a, 'u');
    end(a, 'failed', usage);
    const messages = a.getMessages();
    expect(messages).toHaveLength(2);
    expect(messages[1].content[0]).toMatchObject({ notificationType: 'creditsExhausted' });
    render(
      <AssistantTurn messages={messages} sessionId="s" running={false} waiting={false}>
        <span />
      </AssistantTurn>,
      { wrapper: IntlTestWrapper }
    );
    const footer = screen.queryByTestId('assistant-turn-metadata');
    if (usage) {
      expect(footer).toHaveTextContent(usage.totalTokens + ' tokens');
      expect(footer).not.toHaveTextContent(/估算|estimated|337/i);
    } else expect(footer).toBeNull();
    expect(messages[0].metadata.turnUsage?.[0].estimatedInputTokens).toBe(337);
  }
);

it('reopens cancelled runs and preserves successful legacy tails without a terminal snapshot', () => {
  const user = {
    sessionUpdate: 'user_message_chunk',
    messageId: 'u',
    content: { type: 'text', text: 'x' },
  };
  const body = { ...user, sessionUpdate: 'agent_message_chunk', messageId: 'a' };
  const tail = {
    ...body,
    content: { type: 'text', text: '' },
    _meta: { particraft: { usage: { totalTokens: 23 } } },
  };
  const terminal = {
    sessionUpdate: 'session_info_update',
    _meta: {
      particraft: {
        turnStatus: {
          userMessageId: 'u',
          runId: 'r',
          state: 'cancelled',
          reason: 'user_cancelled',
        },
        usage: { totalTokens: 46, cacheReadTokens: 5 },
      },
    },
  };
  const reopen = (updates: object[]) =>
    agentHistoryPage({
      sessionId: 's',
      cwd: '/',
      _meta: { historyPage: { updates } },
    })!.messages;
  const error = vi.spyOn(toast, 'error');
  const disconnected = { ...terminal, _meta: { particraft: { turnStatus: {
    ...terminal._meta.particraft.turnStatus, state: 'missing_reply', reason: 'stream_disconnected',
  } } } };
  const replay = (updates: object[]) => <ProgressiveMessageList messages={reopen(updates)}
    sessionId="s" isUserMessage={m => m.role === 'user'} />;
  const { rerender } = render(replay([user, disconnected, disconnected]), { wrapper: IntlTestWrapper });
  expect(screen.getByRole('alert')).toHaveTextContent(/连接已中断|Connection lost/);
  expect(screen.getByRole('alert')).not.toHaveTextContent(/已保留|核对|未自动重试|kept|retried/i);
  rerender(replay([user, terminal]));
  expect(screen.queryByRole('alert')).toBeNull();
  expect(error).not.toHaveBeenCalled();
  error.mockRestore();
  const cancelled = reopen([user, terminal, terminal]);
  expect(cancelled).toHaveLength(2);
  expect(cancelled[1].content[0]).toMatchObject({ msg: expect.stringMatching(/取消|cancelled/i) });
  expect(summarizeTurnUsage(cancelled)?.totalTokens).toBe(46);
  expect(summarizeTurnUsage(reopen([user, body, tail, tail]))?.totalTokens).toBe(23);
  expect(summarizeTurnUsage(reopen([user, body, tail, terminal, tail]))?.totalTokens).toBe(46);
});

it('isolates pending receipts across rebuild and disposal, including legacy notice-only usage', () => {
  const a = create();
  chunk(a, 'u');
  chunk(a, 'a', '', 23);
  const rebuilt = create(a.getMessages(), new Map(), a.pending);
  const fresh = create();
  chunk(fresh, 'u');
  chunk(fresh, 'a');
  chunk(rebuilt, 'a');
  expect(summarizeTurnUsage(fresh.getMessages())).toBeNull();
  expect(summarizeTurnUsage(rebuilt.getMessages())?.totalTokens).toBe(23);
  const legacy = create();
  chunk(legacy, 'u');
  end(legacy, 'missing_reply', undefined, 'stream_disconnected');
  legacy.applyPartiCraft({
    sessionId: 's',
    update: { sessionUpdate: 'message_usage', usage: { totalTokens: 91 } },
  });
  expect(summarizeTurnUsage(legacy.getMessages())?.totalTokens).toBe(91);
});
