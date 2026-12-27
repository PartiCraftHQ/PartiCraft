import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, expect, it, vi } from 'vitest';
import { IntlTestWrapper } from '../i18n/test-utils';
import type { Message, MessageContent } from '../types/message';
import { ChatState } from '../types/chatState';
import { acpForkSession } from '../acp/sessions';
import { AppEvents } from '../constants/events';
import ProgressiveMessageList from './ProgressiveMessageList';
import { acpChatSessionActions, acpChatSessionStore } from '../acp/chatSessionStore';
import { requestAcpPermission } from '../acp/permissionRequests';
import { getAnyToolConfirmationData, getPendingToolConfirmationIds } from '../types/message';
import ToolApprovalButtons from './ToolApprovalButtons';
import { hasPendingTurnDecision } from './AssistantTurn';
import { finishWorkTiming } from '../utils/workTiming';
import { formatMessageTimestamp } from '../utils/timeUtils';

vi.mock('../acp/sessions', () => ({ acpForkSession: vi.fn() }));
vi.mock('./MarkdownContent', () => ({
  default: ({ content }: { content: string }) => <p>{content}</p>,
}));
const metadata = { userVisible: true, agentVisible: true };
function message(
  id: string,
  text: string,
  channel?: 'commentary' | 'final',
  role: Message['role'] = 'assistant'
): Message {
  return {
    id,
    role,
    created: 1,
    content: [{ type: 'text', text }],
    metadata: { ...metadata, messageChannel: channel },
  };
}
const user = message('user', 'Prepare my model', undefined, 'user');

it('resumes a budget-paused prompt without waiting for a tool response', async () => {
  const sessionId = 'budget-paused';
  const toolCallId = 'token-budget-abcd';
  acpChatSessionActions.startPromptAttempt(sessionId, 'attempt-1');
  const response = requestAcpPermission({
    sessionId,
    toolCall: { toolCallId, title: 'token_budget_confirmation' },
    options: [{ kind: 'allow_once', optionId: 'continue', name: 'Continue' }],
  });
  const before = acpChatSessionStore.getSnapshot(sessionId)!;
  expect(before.chatState).toBe(ChatState.WaitingForUserInput);
  expect(hasPendingTurnDecision(before.messages)).toBe(true);
  const data = getAnyToolConfirmationData(before.messages[0])!;
  render(<ToolApprovalButtons data={{ ...data, prompt: undefined, sessionId }} />, {
    wrapper: IntlTestWrapper,
  });
  fireEvent.click(screen.getByRole('button', { name: 'Continue' }));
  const after = acpChatSessionStore.getSnapshot(sessionId)!;
  expect(getPendingToolConfirmationIds(after.messages).size).toBe(0);
  expect(hasPendingTurnDecision(after.messages)).toBe(false);
  expect(after.chatState).toBe(ChatState.Streaming);
  expect(getAnyToolConfirmationData(after.messages[0])).toMatchObject({
    decision: 'allow_once', isSubmitted: true,
  });
  expect(hasPendingTurnDecision(before.messages)).toBe(true);
  expect(await response).toMatchObject({ outcome: { optionId: 'continue' } });
  acpChatSessionActions.deleteSnapshot(sessionId);
});

it('keeps different partial-history turns distinct through repeated prepends', () => {
  const a = message('answer-a', 'First answer', 'final');
  const b = message('answer-b', 'Second answer', 'final');
  const c = message('answer-c', 'Third answer', 'final');
  const q1 = message('input-a', 'First question', undefined, 'user');
  const q2 = message('input-b', 'Second question', undefined, 'user');
  const q3 = message('input-c', 'Third question', undefined, 'user');
  const view = (items: Message[]) => (
    <ProgressiveMessageList
      messages={items}
      sessionId="paging-replies"
      isUserMessage={(m) => m.role === 'user'}
    />
  );
  const { rerender, container } = render(view([c]), { wrapper: IntlTestWrapper });
  rerender(view([b, q3, c]));
  rerender(view([a, q2, b, q3, c]));
  rerender(view([q1, a, q2, b, q3, c]));
  expect(screen.getAllByText('First answer')).toHaveLength(1);
  expect(screen.getAllByText('Second answer')).toHaveLength(1);
  expect(screen.getAllByText('Third answer')).toHaveLength(1);
  expect(
    [...container.querySelectorAll('[data-message-id]')].map((node) =>
      node.getAttribute('data-message-id')
    )
  ).toEqual(['input-a', 'answer-a', 'input-b', 'answer-b', 'input-c', 'answer-c']);
});
function tool(id: string, response = false, name = 'mpm-solver-api__run_native_geometry'): Message {
  const content: MessageContent = response
    ? {
        type: 'toolResponse',
        id,
        toolResult: {
          status: 'success',
          value: { content: [{ type: 'text', text: 'Actual tool result' }] },
        },
      }
    : {
        type: 'toolRequest',
        id,
        toolCall: {
          status: 'success',
          value: {
            name,
            arguments: { title: 'ARBITRARY_ENGLISH_TITLE' },
          },
        },
      };
  return {
    ...message(`${id}-${response ? 'result' : 'request'}`, ''),
    role: response ? 'user' : 'assistant',
    content: [content],
  };
}
function list(messages: Message[], running = false, state?: ChatState) {
  return (
    <ProgressiveMessageList
      messages={messages}
      sessionId="turn-session"
      isUserMessage={(m) => m.role === 'user'}
      isStreamingMessage={running}
      chatState={state}
    />
  );
}
beforeEach(() => {
  vi.clearAllMocks();
  localStorage.clear();
});

it('keeps an in-flight recovery diagnostic in the process and folds it after a later final answer', () => {
  const failure = message('recovering-error', 'Original context budget diagnostic', 'commentary');
  failure.metadata.messageError = true;
  const notice = message('compacting', '', 'commentary');
  notice.content = [
    {
      type: 'systemNotification',
      notificationType: 'inlineMessage',
      msg: 'Compacting',
      data: { operation: 'context_compaction', phase: 'started' },
    },
  ];
  const final = message('recovered-final', 'Loaded the existing grid and particles.', 'final');
  const { rerender } = render(list([user, failure, notice], true, ChatState.Streaming), {
    wrapper: IntlTestWrapper,
  });
  expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  expect(screen.getByText('Process diagnostic')).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: 'View diagnostic' }));
  expect(screen.getByTestId('public-error-diagnostic')).toHaveTextContent(
    'Original context budget diagnostic'
  );
  rerender(list([user, failure, notice, final]));
  expect(screen.getByText('Loaded the existing grid and particles.')).toBeVisible();
  expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Work history' })).toHaveAttribute(
    'aria-expanded',
    'false'
  );
  fireEvent.click(screen.getByRole('button', { name: 'Work history' }));
  expect(screen.getByTestId('public-error-diagnostic')).toHaveTextContent(
    'Original context budget diagnostic'
  );
});

it('does not let a recovered diagnostic hide a later terminal error or change an older failed turn', () => {
  const first = message('old-failure', 'Old diagnostic', 'commentary');
  first.metadata.messageError = true;
  const nextUser = message('next-user', 'Try the existing data', undefined, 'user');
  const recovery = message('recovery-failure', 'Context diagnostic', 'commentary');
  recovery.metadata.messageError = true;
  const final = message('intermediate-final', 'Recovery completed.', 'final');
  const last = message('terminal-error', 'Terminal diagnostic', 'commentary');
  last.metadata.messageError = true;
  render(list([user, first, nextUser, recovery, final, last]), { wrapper: IntlTestWrapper });
  expect(screen.getAllByRole('alert')).toHaveLength(2);
  expect(screen.getByRole('button', { name: 'Work history' })).toHaveAttribute(
    'aria-expanded',
    'false'
  );
  expect(screen.queryByText('Context diagnostic')).not.toBeInTheDocument();
});

it('interleaves live public updates and adjacent tool runs, merging only uninterrupted identical names', () => {
  const lead = message('timeline-lead', 'First inspect the model.', 'commentary');
  const first = tool('read-1', false, 'load_skill');
  const { rerender, container } = render(list([user, lead, first], true), {
    wrapper: IntlTestWrapper,
  });
  const record = screen.getByTestId('work-record');
  const firstSequence = screen.getByTestId('work-tool-sequence');
  const firstDisclosure = within(firstSequence).getByRole('button');
  fireEvent.click(firstDisclosure);
  fireEvent.click(within(firstSequence).getByRole('button', { name: 'Technical details' }));
  const originalDiagnostic = within(firstSequence).getByText('load_skill');
  const second = tool('read-2', false, 'load_skill');
  const firstResult = tool('read-1', true);
  const items = [user, lead, first, firstResult, second, tool('read-2', true)];
  rerender(list(items, true));
  expect(screen.getByTestId('work-tool-sequence')).toBe(firstSequence);
  const merged = within(firstSequence).getByRole('button', { name: 'Read interface documentation ×2' });
  expect(merged).toHaveAttribute('aria-expanded', 'false');
  fireEvent.click(merged);
  // Aggregation must retain a diagnostic that was already opened while streaming.
  expect(within(firstSequence).getByText('load_skill')).toBe(originalDiagnostic);
  expect(originalDiagnostic).toBeVisible();
  const middle = message('timeline-middle', 'Now build the geometry.', 'commentary');
  const later = [
    ...items,
    middle,
    tool('read-3', false, 'load_skill'),
    tool('build'),
    tool('read-4', false, 'load_skill'),
  ];
  rerender(list(later, true));
  expect(screen.getByTestId('work-record')).toBe(record);
  expect(screen.getAllByTestId('work-tool-sequence')).toHaveLength(4);
  const order = () =>
    [...record.querySelectorAll('[data-message-id], [data-testid="work-tool-sequence"]')]
      .filter(
        (node) => node.hasAttribute('data-message-id') || node.hasAttribute('data-tool-call-ids')
      )
      .map(
        (node) =>
          node.getAttribute('data-message-id') ??
          JSON.parse(node.getAttribute('data-tool-call-ids')!)
      );
  const expected = [
    'timeline-lead',
    ['read-1', 'read-2'],
    'timeline-middle',
    ['read-3'],
    ['build'],
    ['read-4'],
  ];
  expect(order()).toEqual(expected);
  expect(container.querySelectorAll('[data-message-id="timeline-middle"]')).toHaveLength(1);
  const done = [
    ...later,
    tool('read-3', true),
    tool('build', true),
    tool('read-4', true),
    message('timeline-final', 'Finished.', 'final'),
  ];
  rerender(list(done));
  expect(screen.queryByTestId('work-record')).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Work history' }));
  const restored = screen.getByTestId('work-record');
  expect(
    [...restored.querySelectorAll('[data-message-id], [data-testid="work-tool-sequence"]')].map(
      (node) =>
        node.getAttribute('data-message-id') ?? JSON.parse(node.getAttribute('data-tool-call-ids')!)
    )
  ).toEqual(expected);
});

it('keeps preparation, progress, user-role tool responses and final segments in one frame, with one footer only when the whole turn ends', async () => {
  const { rerender, container } = render(list([user], true), { wrapper: IntlTestWrapper });
  const turn = screen.getByTestId('assistant-turn');
  const userCopy = within(
    container.querySelector('[data-message-id="user"]') as HTMLElement
  ).getByRole('button', { name: 'Copy' });
  expect(userCopy.textContent).toBe('');
  expect(userCopy.parentElement).toHaveClass(
    'opacity-0',
    'group-hover:opacity-100',
    'focus-within:opacity-100'
  );
  expect(within(turn).getByTestId('work-current-action')).toHaveTextContent('Preparing a response');
  expect(screen.queryByTestId('assistant-turn-footer')).not.toBeInTheDocument();
  const progress = message('progress', 'The real model is ready.', 'commentary');
  const partial = message('final-1', 'First complete section', 'final');
  const items = [user, progress, tool('a'), tool('a', true), partial];
  rerender(list(items, true));
  expect(screen.getAllByTestId('assistant-turn')).toEqual([turn]);
  expect(screen.getByText('The real model is ready.')).toBeVisible();
  expect(screen.queryByTestId('assistant-turn-footer')).not.toBeInTheDocument();
  expect(container.querySelector('.agent-message-bubble')).toBeNull();
  expect(screen.getByRole('button', { name: /Preparing a response/ })).toHaveAttribute(
    'aria-expanded',
    'true'
  );
  expect(screen.getByTestId('work-record')).toBeVisible();
  const last = message(
    'final-2-same-second',
    'Last section\n' + 'Complete uncut detail. '.repeat(100).trim(),
    'final'
  );
  const completed = [...items, last];
  rerender(list(completed));
  expect(screen.getAllByTestId('assistant-turn')).toEqual([turn]);
  expect(screen.queryByTestId('work-record')).not.toBeInTheDocument();
  expect(
    screen.queryByText(progress.content[0].type === 'text' ? progress.content[0].text : '')
  ).not.toBeInTheDocument();
  expect(screen.getByText('First complete section')).toBeVisible();
  expect(
    container.querySelector(
      '[data-message-id="final-2-same-second"] [data-testid="public-assistant-text"]'
    )?.textContent
  ).toBe(last.content[0].type === 'text' ? last.content[0].text : '');
  expect(screen.getAllByTestId('assistant-turn-footer')).toHaveLength(1);
  const actions = screen.getByTestId('assistant-message-actions');
  expect(actions).toHaveAttribute('data-source-message-id', 'final-2-same-second');
  expect(actions.firstElementChild).toBe(screen.getByTestId('assistant-reply-time'));
  const buttons = within(actions).getAllByRole('button');
  expect(buttons).toHaveLength(3);
  expect(
    buttons.every(
      (button) =>
        !button.textContent &&
        !button.title &&
        Boolean(button.getAttribute('data-tooltip')) &&
        Boolean(button.getAttribute('aria-label'))
    )
  ).toBe(true);
  expect(actions.parentElement).toHaveClass(
    'opacity-0',
    'group-hover/turn-footer:opacity-100',
    'focus-within:opacity-100'
  );
  fireEvent.click(within(actions).getByRole('button', { name: 'Copy' }));
  await waitFor(() =>
    expect(navigator.clipboard.writeText).toHaveBeenCalledWith(
      `First complete section\n\n${(last.content[0] as { text: string }).text}`
    )
  );
  vi.mocked(acpForkSession).mockResolvedValue('exact-branch');
  const forked = vi.fn();
  window.addEventListener(AppEvents.SESSION_FORKED, forked);
  fireEvent.click(within(actions).getByRole('button', { name: 'Branch from here' }));
  await waitFor(() =>
    expect(acpForkSession).toHaveBeenCalledWith('turn-session', undefined, 'final-2-same-second')
  );
  await waitFor(() => expect(forked).toHaveBeenCalledOnce());
  expect((forked.mock.calls[0][0] as CustomEvent).detail).toMatchObject({
    shouldStartAgent: false,
    editedMessage: '',
  });
  window.removeEventListener(AppEvents.SESSION_FORKED, forked);
  fireEvent.click(screen.getByRole('button', { name: /Work history/ }));
  expect(screen.getByTestId('work-record')).toBeVisible();
  rerender(list([...completed]));
  expect(screen.getByTestId('work-record')).toBeVisible();
  rerender(list(completed, true));
  expect(screen.queryByTestId('assistant-turn-footer')).not.toBeInTheDocument();
});

it('copies complete multi-message legacy body after a partial history page arrives, preserving the last real branch ID', async () => {
  const first = message('older-answer', 'Earlier untagged answer '.repeat(70).trim());
  const last = message('latest-answer', 'Last untagged answer');
  const { rerender } = render(list([last]), { wrapper: IntlTestWrapper });
  rerender(list([tool('boundary', true), first, last]));
  expect(screen.getAllByTestId('assistant-turn')).toHaveLength(1);
  expect(screen.getByText('Load the earlier tool input')).toBeVisible();
  fireEvent.click(
    within(screen.getByTestId('assistant-message-actions')).getByRole('button', { name: 'Copy' })
  );
  await waitFor(() =>
    expect(navigator.clipboard.writeText).toHaveBeenCalledWith(
      `${(first.content[0] as { text: string }).text}\n\nLast untagged answer`
    )
  );
  expect(screen.getByTestId('assistant-message-actions')).toHaveAttribute(
    'data-source-message-id',
    'latest-answer'
  );
});

it('preserves image-only reply branching without a text copy action', () => {
  const image: Message = {
    ...message('actual-image', ''),
    content: [{ type: 'image', data: 'dGVzdA==', mimeType: 'image/png' }],
  };
  render(list([user, image]), { wrapper: IntlTestWrapper });
  const actions = screen.getByTestId('assistant-message-actions');
  expect(actions).toHaveAttribute('data-source-message-id', 'actual-image');
  expect(within(actions).queryByRole('button', { name: 'Copy' })).not.toBeInTheDocument();
  expect(within(actions).getByRole('button', { name: 'Branch from here' })).toBeVisible();
});

it('keeps typed errors localized and diagnostic complete, while stop never invents a successful result', async () => {
  const progress = message('public-progress', 'I loaded the source model.', 'commentary');
  const failure = message(
    'typed-failure',
    'Original English diagnostic\n' + 'Uncut trace line\n'.repeat(200) + 'End diagnostic.',
    'commentary'
  );
  failure.metadata.messageError = true;
  const { rerender } = render(list([user, progress, tool('pending')], true), {
    wrapper: IntlTestWrapper,
  });
  rerender(list([user, progress, tool('pending'), failure]));
  expect(screen.getByTestId('work-record')).toBeVisible();
  expect(screen.getByText('I loaded the source model.')).toBeVisible();
  expect(screen.getByText('1 actions have no confirmed result')).toBeVisible();
  expect(screen.getByRole('alert')).toHaveTextContent('Response interrupted');
  expect(screen.queryByTestId('public-error-diagnostic')).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'View diagnostic' }));
  expect(screen.getByTestId('public-error-diagnostic').textContent).toBe(
    (failure.content[0] as { text: string }).text
  );
  fireEvent.click(
    within(screen.getByTestId('assistant-message-actions')).getByRole('button', { name: 'Copy' })
  );
  await waitFor(() =>
    expect(navigator.clipboard.writeText).toHaveBeenCalledWith(
      (failure.content[0] as { text: string }).text
    )
  );
  expect(screen.queryByRole('button', { name: /Completed/ })).not.toBeInTheDocument();
});

it('keeps each real user turn separate and preserves only the older finished footer during new work', () => {
  const done = message('first-answer', 'Earlier complete answer', 'final');
  const next = message('second-user', 'Continue', undefined, 'user');
  render(list([user, done, next], true), { wrapper: IntlTestWrapper });
  const turns = screen.getAllByTestId('assistant-turn');
  expect(turns).toHaveLength(2);
  expect(within(turns[0]).getByTestId('assistant-message-actions')).toHaveAttribute(
    'data-source-message-id',
    'first-answer'
  );
  expect(within(turns[1]).queryByTestId('assistant-turn-footer')).not.toBeInTheDocument();
});

it('keeps restored pending forms and permissions outside the process and suppresses a finished footer', () => {
  const form = message('form', 'Which material should I use?', 'commentary');
  form.content.push({
    type: 'actionRequired',
    data: {
      actionType: 'elicitation',
      id: 'choice',
      message: 'Choose material',
      requested_schema: {},
    },
  });
  const { rerender } = render(
    list([
      user,
      message(
        'earlier',
        'Model inspected. Which material should be applied? '.repeat(20),
        'commentary'
      ),
      form,
    ]),
    { wrapper: IntlTestWrapper }
  );
  expect(screen.getByText('Which material should I use?')).toBeVisible();
  expect(
    document.querySelector('[data-message-id="earlier"] [data-testid="public-assistant-text"]')
  ).not.toHaveClass('line-clamp-3');
  expect(screen.queryByTestId('assistant-turn-footer')).not.toBeInTheDocument();
  expect(hasPendingTurnDecision([form])).toBe(true);
  const answered: Message = {
    ...form,
    content: form.content.map((c) => {
      if (c.type !== 'actionRequired' || c.data.actionType !== 'elicitation') return c;
      const submittedData = { ...c.data, isSubmitted: true };
      return { ...c, data: submittedData };
    }),
  };
  expect(hasPendingTurnDecision([answered])).toBe(false);
  const permission = message('permission', 'Confirm this operation', 'commentary');
  permission.content.push({
    type: 'actionRequired',
    data: {
      actionType: 'toolConfirmation',
      id: 'approve',
      toolName: 'native',
      arguments: {},
      prompt: 'Confirm this operation',
    },
  });
  rerender(list([user, permission]));
  expect(screen.queryByTestId('assistant-turn-footer')).not.toBeInTheDocument();
});

it('keeps a stopped public update visible even when the user collapsed the live work record', () => {
  const progress = message(
    'stopped-progress',
    'The source model is loaded. Particle generation was not confirmed.',
    'commentary'
  );
  const { rerender } = render(list([user, progress, tool('unfinished')], true), {
    wrapper: IntlTestWrapper,
  });
  fireEvent.click(
    screen.getByRole('button', { name: 'Run native modeling script · ARBITRARY_ENGLISH_TITLE' })
  );
  rerender(list([user, progress, tool('unfinished')]));
  expect(
    screen.getByText('The source model is loaded. Particle generation was not confirmed.')
  ).toBeVisible();
  expect(screen.queryByTestId('work-record')).not.toBeInTheDocument();
  expect(screen.getByText('1 actions have no confirmed result')).toBeVisible();
  expect(screen.getByTestId('assistant-message-actions')).toHaveAttribute(
    'data-source-message-id',
    'stopped-progress'
  );
});

it('shows whole-turn elapsed and completion time before icons, updates the endpoint after continuation, and falls back for untimed history', () => {
  const reply = message('answer-time', 'Complete answer', 'final');
  const items = [
    user,
    tool('first-clock'),
    tool('first-clock', true),
    tool('second-clock'),
    tool('second-clock', true),
    reply,
  ];
  const finishAt = (duration: number) => {
    const now = vi.spyOn(Date, 'now').mockReturnValue(user.created * 1000 + duration);
    finishWorkTiming('turn-session', items);
    now.mockRestore();
  };
  finishAt(28_000);
  const completed = user.created + 28;
  const { rerender } = render(list(items), { wrapper: IntlTestWrapper });
  const footer = screen.getByTestId('assistant-turn-footer');
  expect(within(footer).queryByTestId('work-elapsed')).not.toBeInTheDocument();
  expect(screen.getByTestId('assistant-reply-time')).toHaveTextContent(
    formatMessageTimestamp(completed)
  );
  expect(screen.getByTestId('assistant-message-actions').firstElementChild).toBe(
    screen.getByTestId('assistant-reply-time')
  );
  rerender(list(items, true));
  expect(screen.queryByTestId('assistant-turn-footer')).not.toBeInTheDocument();
  finishAt(53_000);
  rerender(list(items));
  expect(
    within(screen.getByTestId('assistant-turn-footer')).getByTestId('assistant-reply-time')
  ).toHaveTextContent(formatMessageTimestamp(user.created + 53));
  localStorage.clear();
  rerender(
    <ProgressiveMessageList
      messages={[reply]}
      sessionId="old-session"
      isUserMessage={(m) => m.role === 'user'}
    />
  );
  expect(screen.getByTestId('assistant-reply-time')).toHaveTextContent(
    formatMessageTimestamp(reply.created)
  );
  expect(
    within(screen.getByTestId('assistant-turn-footer')).queryByTestId('work-elapsed')
  ).not.toBeInTheDocument();
});

it('retains open records and diagnostic DOM when paging reaches the actual user input of a partial turn', () => {
  const failure = message('history-error', 'Original complete diagnostic', 'commentary');
  failure.metadata.messageError = true;
  const tail = [tool('history'), tool('history', true), failure];
  const { rerender } = render(list(tail), { wrapper: IntlTestWrapper });
  fireEvent.click(screen.getByRole('button', { name: 'Work history' }));
  fireEvent.click(screen.getByRole('button', { name: 'View diagnostic' }));
  const turn = screen.getByTestId('assistant-turn');
  const record = screen.getByTestId('work-record');
  const diagnostic = screen.getByTestId('public-error-diagnostic');
  rerender(list([user, ...tail]));
  expect(screen.getByTestId('assistant-turn')).toBe(turn);
  expect(screen.getByTestId('work-record')).toBe(record);
  expect(screen.getByTestId('public-error-diagnostic')).toBe(diagnostic);
  expect(screen.getByTestId('assistant-message-actions')).toHaveAttribute(
    'data-source-message-id',
    'history-error'
  );
});

it('restores the same real total in the footer and record when SQLite replaces the optimistic user ID, without mixing same-second turns', () => {
  const first = [
    user,
    tool('timed-first'),
    tool('timed-first', true),
    message('stable-final-first', 'First final', 'final'),
  ];
  const secondUser = { ...user, id: 'other-optimistic-user' };
  const second = [
    secondUser,
    tool('timed-second'),
    tool('timed-second', true),
    message('stable-final-second', 'Second final', 'final'),
  ];
  const now = vi.spyOn(Date, 'now').mockReturnValue(user.created * 1000 + 28_000);
  finishWorkTiming('turn-session', first);
  now.mockReturnValue(user.created * 1000 + 53_000);
  finishWorkTiming('turn-session', [...first, ...second]);
  now.mockRestore();
  const live = render(list([...first, ...second]), { wrapper: IntlTestWrapper });
  live.unmount();
  const restored = [...first, ...second].map((item) =>
    item.id === user.id
      ? { ...item, id: 'sqlite-first-user' }
      : item.id === secondUser.id
        ? { ...item, id: 'sqlite-second-user' }
        : item
  );
  render(list(restored), { wrapper: IntlTestWrapper });
  const turns = screen.getAllByTestId('assistant-turn');
  for (const [index, duration] of ['28s', '53s'].entries()) {
    expect(
      within(within(turns[index]).getByTestId('assistant-turn-footer')).queryByTestId(
        'work-elapsed'
      )
    ).not.toBeInTheDocument();
    expect(
      within(within(turns[index]).getByTestId('tool-activity-group')).getByTestId('work-elapsed')
    ).toHaveTextContent(duration);
  }
  expect(within(turns[0]).getByTestId('assistant-message-actions')).toHaveAttribute(
    'data-source-message-id',
    'stable-final-first'
  );
  expect(within(turns[1]).getByTestId('assistant-message-actions')).toHaveAttribute(
    'data-source-message-id',
    'stable-final-second'
  );
});

it('preserves an unsubmitted form value when the prior user page arrives', () => {
  const form: Message = {
    ...message('pending-form', ''),
    content: [
      {
        type: 'actionRequired',
        data: {
          actionType: 'elicitation',
          id: 'material',
          message: 'Choose a material',
          requested_schema: {
            type: 'object',
            properties: { name: { type: 'string', title: 'Material name' } },
          },
        },
      },
    ],
  };
  const submit = vi.fn(async () => true);
  const page = (items: Message[]) => (
    <ProgressiveMessageList
      messages={items}
      sessionId="paged-form"
      isUserMessage={(m) => m.role === 'user'}
      submitElicitationResponse={submit}
    />
  );
  const { rerender } = render(page([form]), { wrapper: IntlTestWrapper });
  const field = screen.getByRole('textbox');
  fireEvent.change(field, { target: { value: 'Aluminum' } });
  rerender(page([user, form]));
  expect(screen.getByRole('textbox')).toBe(field);
  expect(field).toHaveValue('Aluminum');
  expect(screen.queryByTestId('assistant-turn-footer')).not.toBeInTheDocument();
  expect(submit).not.toHaveBeenCalled();
});

it('localizes typed compaction in the process while keeping untyped and critical notices visible without guessing their text', () => {
  const notice = (id: string, operation?: string, phase?: string): Message => ({
    ...message(id, ''),
    content: [
      {
        type: 'systemNotification',
        notificationType: 'inlineMessage',
        msg: 'Original English status diagnostic',
        ...(operation ? { data: { operation, phase } } : {}),
      },
    ],
  });
  const started = notice('compact-start', 'context_compaction', 'started');
  const { rerender } = render(list([user, started], true), { wrapper: IntlTestWrapper });
  expect(screen.getByTestId('work-current-action')).toHaveTextContent(
    'Compacting the conversation'
  );
  expect(screen.queryByText('Original English status diagnostic')).not.toBeInTheDocument();
  expect(screen.getAllByText('Compacting the conversation…')).toHaveLength(1);
  const completed = notice('compact-end', 'context_compaction', 'completed');
  const liveStatus = screen.getByTestId('work-current-action');
  rerender(list([user, started, completed], true));
  expect(screen.getByTestId('work-current-action')).toBe(liveStatus);
  expect(liveStatus).toHaveTextContent('Conversation context updated');
  expect(screen.queryByText('Compacting the conversation…')).not.toBeInTheDocument();
  rerender(list([user, started, completed, message('after-compact', 'Complete result', 'final')]));
  expect(screen.queryByText('Conversation context updated')).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Work history' }));
  expect(screen.getByText('Conversation context updated')).toBeVisible();
  expect(screen.queryByText('Compacting the conversation…')).not.toBeInTheDocument();
  expect(screen.queryByText('Original English status diagnostic')).not.toBeInTheDocument();
  rerender(
    list([
      user,
      started,
      completed,
      message('after-compact', 'Complete result', 'final'),
      notice('critical', 'stop_hook_block_cap'),
    ])
  );
  expect(screen.getByRole('alert')).toHaveTextContent('This turn ended at the retry limit. View the diagnostic.');
  fireEvent.click(screen.getByText('View diagnostic'));
  expect(screen.getByText('Original English status diagnostic')).toBeInTheDocument();
  rerender(list([user, notice('unknown')]));
  expect(screen.getByText('Original English status diagnostic')).toBeVisible();
});

it('shows turn token usage alongside the reply timestamp inside the hover footer', () => {
  const stepMessage = message('step-1', 'Inspecting geometry', 'commentary');
  stepMessage.metadata.usage = { inputTokens: 400, outputTokens: 100, totalTokens: 500 };
  const reply = message('answer-usage', 'Model complete.', 'final');
  reply.metadata.usage = { inputTokens: 600, outputTokens: 140, totalTokens: 740 };

  render(list([user, stepMessage, reply]), { wrapper: IntlTestWrapper });
  const footer = screen.getByTestId('assistant-turn-footer');
  const actions = within(footer).getByTestId('assistant-message-actions');
  expect(actions.firstElementChild).toBe(within(footer).getByTestId('assistant-reply-time'));
  const tokens = within(footer).getByTestId('assistant-reply-tokens');
  expect(tokens).toHaveTextContent('1.2k tokens');
  expect(footer).not.toHaveTextContent(/tokens reported|已回传/);
  expect(tokens).not.toHaveAttribute('title');
  expect(tokens).toHaveAttribute('data-tooltip', expect.stringContaining('1,240 tokens'));
  expect(within(actions).getAllByRole('button')).toHaveLength(3);
});

it('renders the recorded effort independently of the current picker selection', () => {
  const reply = message('answer-model', 'Complete.', 'final');
  reply.metadata.usage = { elapsedMs: 4500 };
  reply.metadata.inference = { provider: 'openai', requestedModel: 'gpt-6.3-astra', thinkingEffort: 'high' };
  render(list([user, reply]), { wrapper: IntlTestWrapper });
  const info = screen.getByTestId('assistant-turn-metadata');
  expect(info).toHaveTextContent(/High · 4\.5 s$/);
  expect(within(info).getByText('GPT-6.3 Astra')).toHaveClass('text-text-primary');
  expect(within(info).getByText('High')).toHaveClass('text-text-secondary', 'font-normal', 'ml-1.5');
});
