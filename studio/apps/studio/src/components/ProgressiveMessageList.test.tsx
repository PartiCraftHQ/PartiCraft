import userEvent from '@testing-library/user-event';
import { StrictMode } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen } from '@testing-library/react';
import type { ImageData, Message, MessageContent } from '../types/message';
import { IntlTestWrapper } from '../i18n/test-utils';
import ProgressiveMessageList from './ProgressiveMessageList';
import type { PromptActivity } from '../types/chatActivity';
import { ChatState } from '../types/chatState';

const renderCounts = vi.hoisted(() => new Map<string, number>());
const messageUpdateCallbacks = vi.hoisted(
  () =>
    new Map<
      string,
      | ((
          messageId: string,
          newContent: string,
          editType: 'fork' | 'edit',
          retainedImages: ImageData[]
        ) => void)
      | undefined
    >()
);

vi.mock('./AssistantMessage', () => ({
  default: ({
    message,
    galleryImages,
  }: {
    message: Message;
    galleryImages?: { key: string; src: string }[];
  }) => {
    const id = message.id ?? 'missing-id';
    renderCounts.set(id, (renderCounts.get(id) ?? 0) + 1);
    return (
      <div>
        {id}
        {galleryImages?.map((image) => (
          <img key={image.key} src={image.src} alt="delivered" />
        ))}
      </div>
    );
  },
}));

vi.mock('./UserMessage', () => ({
  default: ({
    message,
    onMessageUpdate,
  }: {
    message: Message;
    onMessageUpdate?: (
      messageId: string,
      newContent: string,
      editType: 'fork' | 'edit',
      retainedImages: ImageData[]
    ) => void;
  }) => {
    const id = message.id ?? 'missing-id';
    renderCounts.set(id, (renderCounts.get(id) ?? 0) + 1);
    messageUpdateCallbacks.set(id, onMessageUpdate);
    return <div>{id}</div>;
  },
}));

vi.mock('./McpApps/McpAppRenderer', () => ({
  default: () => <div data-testid="interactive-tool-app">Interactive choice</div>,
}));

const visibleMetadata: Message['metadata'] = { agentVisible: true, userVisible: true };
const append = vi.fn();
const isUserMessage = (message: Message) => message.role === 'user';

function message(id: string, role: Message['role'], content: MessageContent[]): Message {
  return { id, role, created: 1, content, metadata: visibleMetadata };
}

function cloneMessages(messages: Message[]): Message[] {
  return messages.map((item) => ({
    ...item,
    content: item.content.map((content) => ({ ...content })),
    metadata: { ...item.metadata },
  }));
}

function toolRequest(id: string): MessageContent {
  return {
    type: 'toolRequest',
    id,
    toolCall: {
      status: 'success',
      value: { name: 'test_tool', arguments: {} },
    },
  };
}

function toolResponse(id: string): MessageContent {
  return {
    type: 'toolResponse',
    id,
    toolResult: {
      status: 'success',
      value: { content: [{ type: 'text', text: 'complete' }], isError: false },
    },
  };
}

function renderList(messages: Message[]) {
  return render(
    <ProgressiveMessageList
      messages={messages}
      sessionId="test-session"
      append={append}
      isUserMessage={isUserMessage}
    />,
    { wrapper: IntlTestWrapper }
  );
}

describe('ProgressiveMessageList render isolation', () => {
  beforeEach(() => {
    renderCounts.clear();
    messageUpdateCallbacks.clear();
    append.mockClear();
  });

  it('folds consecutive tool calls across response messages into one process row', () => {
    renderList([
      message('request-a', 'assistant', [toolRequest('a')]),
      message('response-a', 'user', [toolResponse('a')]),
      message('request-b', 'assistant', [toolRequest('b')]),
      message('response-b', 'user', [toolResponse('b')]),
      message('final-answer', 'assistant', [{ type: 'text', text: 'Done' }]),
    ]);
    expect(screen.getAllByTestId('tool-activity-group')).toHaveLength(1);
    expect(screen.queryByText('request-a')).not.toBeInTheDocument();
    expect(screen.queryByText('request-b')).not.toBeInTheDocument();
    expect(screen.getByText('final-answer')).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: 'Work history' }));
    const sequence = screen.getByRole('button', { name: 'Run tool ×2' });
    expect(sequence).toHaveAttribute('aria-expanded', 'false');
    fireEvent.click(sequence);
    expect(screen.getAllByRole('button', { name: /Run tool/ })).toHaveLength(3);
    expect(screen.getByTestId('work-record')).toBeVisible();
  });

  it('shows a boundary result before its input page arrives, then pairs it once and keeps the final reply node', () => {
    const response = message('response', 'user', [toolResponse('cross-page')]);
    const answer = message('answer', 'assistant', [{ type: 'text', text: 'Done' }]);
    const { rerender } = renderList([response, answer]);
    expect(screen.getByText('Load the earlier tool input')).toBeVisible();
    const answerNode = screen.getByText('answer');
    rerender(
      <ProgressiveMessageList
        messages={[message('request', 'assistant', [toolRequest('cross-page')]), response, answer]}
        sessionId="test-session"
        append={append}
        isUserMessage={isUserMessage}
      />
    );
    expect(screen.queryByText('Load the earlier tool input')).not.toBeInTheDocument();
    expect(screen.getByText('answer')).toBe(answerNode);
    expect(screen.getAllByTestId('tool-activity-group')).toHaveLength(1);
  });

  it('keeps one gallery image and mounts interactive results with their original input after crossing a page', () => {
    const response = message('boundary-response', 'user', [
      {
        type: 'toolResponse',
        id: 'cross-page',
        toolResult: {
          status: 'success',
          value: {
            content: [
              {
                type: 'image',
                mimeType: 'image/png',
                data: 'dGVzdA==',
                _meta: { 'particraft/presentation': 'deliverable' },
              },
            ],
            _meta: {
              ui: { resourceUri: 'ui://postprocessing' },
              extensionName: 'example',
              toolName: 'postprocessing',
            },
          },
        },
      },
    ]);
    const answer = message('answer', 'assistant', [{ type: 'text', text: 'Done' }]);
    const { rerender } = renderList([response, answer]);
    const image = screen.getByRole('img');
    expect(image).toBeVisible();
    expect(screen.queryByTestId('interactive-tool-app')).not.toBeInTheDocument();
    rerender(
      <ProgressiveMessageList
        messages={[message('input', 'assistant', [toolRequest('cross-page')]), response, answer]}
        sessionId="test-session"
        append={append}
        isUserMessage={isUserMessage}
      />
    );
    expect(screen.getAllByRole('img')).toEqual([image]);
    expect(screen.getAllByTestId('interactive-tool-app')).toHaveLength(1);
  });

  it('keeps pending approvals outside the collapsed process', () => {
    renderList([
      message('pending-request', 'assistant', [toolRequest('pending')]),
      message('confirmation', 'assistant', [
        {
          type: 'actionRequired',
          data: {
            actionType: 'toolConfirmation',
            id: 'pending',
            toolName: 'test_tool',
            arguments: {},
            prompt: 'Please confirm',
          },
        },
      ]),
    ]);
    expect(screen.queryByTestId('tool-activity-group')).not.toBeInTheDocument();
    expect(screen.getByText('pending-request')).toBeVisible();
    expect(screen.getByText('confirmation')).toBeVisible();
  });

  it('keeps one process node through streaming preambles, tools, images and final text', () => {
    const user = message('user', 'user', [{ type: 'text', text: 'Make a chart' }]);
    const live = (messages: Message[], streaming = true) => (
      <ProgressiveMessageList
        messages={messages}
        sessionId="test-session"
        isUserMessage={isUserMessage}
        isStreamingMessage={streaming}
      />
    );
    const { rerender } = render(live([user]), { wrapper: IntlTestWrapper });
    const process = screen.getByTestId('tool-activity-group');
    const header = screen.getByRole('button', { name: 'Preparing a response…' });
    const preamble = message('preamble', 'assistant', [
      { type: 'text', text: 'Preparing the chart' },
    ]);
    rerender(live([user, preamble]));
    expect(screen.getByTestId('tool-activity-group')).toBe(process);
    expect(screen.getByText('preamble')).toBeVisible();
    expect(process).toContainElement(screen.getByText('preamble'));
    const preambleNode = screen.getByText('preamble');
    preamble.metadata = { ...visibleMetadata, messageChannel: 'commentary' };
    const request = message('preamble', 'assistant', [...preamble.content, toolRequest('plot')]);
    request.metadata = { ...visibleMetadata, messageChannel: 'commentary' };
    rerender(live([user, request]));
    expect(screen.getByTestId('tool-activity-group')).toBe(process);
    expect(screen.getByText('preamble')).toBe(preambleNode);
    expect(process.querySelector('button')).toBe(header);
    expect(header).toHaveClass('pc-work-heading');
    const response = message('result', 'user', [
      {
        type: 'toolResponse',
        id: 'plot',
        toolResult: {
          status: 'success',
          value: {
            content: [
              {
                type: 'image',
                mimeType: 'image/png',
                data: 'dGVzdA==',
                _meta: { 'particraft/presentation': 'deliverable' },
              },
            ],
            isError: false,
          },
        },
      },
    ]);
    const middle = message('middle', 'assistant', [{ type: 'text', text: 'Adding labels' }]);
    middle.metadata = { ...visibleMetadata, messageChannel: 'commentary' };
    const second = message('second', 'assistant', [toolRequest('labels')]);
    rerender(live([user, request, response, middle, second]));
    expect(screen.getAllByTestId('tool-activity-group')).toEqual([process]);
    expect(screen.getByRole('img')).toBeVisible();
    expect(screen.getByText('middle')).toBeVisible();
    fireEvent.click(header);
    expect(screen.queryByRole('img')).not.toBeInTheDocument();
    expect(screen.queryByText('middle')).not.toBeInTheDocument();
    fireEvent.click(header);
    expect(screen.getByRole('img')).toBeVisible();
    expect(screen.getByText('middle')).toBeVisible();
    const final = message('final', 'assistant', [{ type: 'text', text: 'Here is the chart' }]);
    const messages = [
      user,
      request,
      response,
      middle,
      second,
      message('labels-result', 'user', [toolResponse('labels')]),
      final,
    ];
    rerender(live(messages));
    expect(screen.getByText('final')).toBeVisible();
    expect(screen.getByRole('img')).toBeVisible();
    rerender(live(messages, false));
    expect(screen.getByTestId('tool-activity-group')).toBe(process);
    expect(screen.getByText('final')).toBeVisible();
    expect(screen.getByRole('img')).toBeVisible();
    const reply = screen.getByTestId('assistant-reply-with-images');
    expect(reply).toContainElement(screen.getByText('final'));
    expect(reply).toContainElement(screen.getByRole('img'));
    expect(
      screen.getByText('final').compareDocumentPosition(screen.getByRole('img')) &
        Node.DOCUMENT_POSITION_FOLLOWING
    ).toBeTruthy();
  });

  it('keeps failures visible and interactive tool choices outside a collapsed live process', () => {
    render(
      <ProgressiveMessageList
        sessionId="test-session"
        isUserMessage={isUserMessage}
        isStreamingMessage
        messages={[
          message('user', 'user', [{ type: 'text', text: 'Choose a method' }]),
          message('request-a', 'assistant', [toolRequest('a')]),
          message('response-a', 'user', [
            {
              type: 'toolResponse',
              id: 'a',
              toolResult: { status: 'error', error: 'Unavailable' },
            },
          ]),
          message('request-b', 'assistant', [toolRequest('b')]),
          message('response-b', 'user', [
            {
              type: 'toolResponse',
              id: 'b',
              toolResult: {
                status: 'success',
                value: {
                  content: [],
                  isError: false,
                  _meta: {
                    ui: { resourceUri: 'ui://choice' },
                    extensionName: 'example',
                    toolName: 'choice',
                  },
                },
              },
            },
          ]),
        ]}
      />,
      { wrapper: IntlTestWrapper }
    );
    expect(screen.queryByRole('button', { name: /failed actions/ })).not.toBeInTheDocument();
    expect(screen.queryByText('Unavailable')).not.toBeInTheDocument();
    expect(screen.getByTestId('interactive-tool-app')).toBeVisible();
    expect(screen.queryByText('request-a')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Run tool ×2' }));
    const failed = screen.getAllByRole('button', { name: 'Run tool' })[0];
    expect(failed).toHaveAttribute('aria-description', 'Failed');
    fireEvent.click(failed);
    fireEvent.click(screen.getByRole('button', { name: 'Technical details' }));
    expect(screen.getByText('Unavailable')).toBeVisible();
  });

  it('ignores hidden operational context as a user turn or process boundary', () => {
    const user = message('user', 'user', [{ type: 'text', text: 'Prepare the chart' }]);
    const request = message('request-a', 'assistant', [toolRequest('a')]);
    const list = (messages: Message[]) => (
      <ProgressiveMessageList
        sessionId="test-session"
        isUserMessage={isUserMessage}
        isStreamingMessage
        messages={messages}
      />
    );
    const { rerender } = render(list([user, request]), { wrapper: IntlTestWrapper });
    const process = screen.getByTestId('tool-activity-group');
    const hidden = {
      ...message('hidden-context', 'user', [{ type: 'text', text: 'Operational context' }]),
      metadata: { agentVisible: true, userVisible: false },
    };
    rerender(list([user, request, message('response-a', 'user', [toolResponse('a')]), hidden]));
    expect(screen.getAllByTestId('tool-activity-group')).toEqual([process]);
    expect(process).toHaveAttribute('data-running', 'true');
    rerender(
      list([
        user,
        request,
        message('response-a', 'user', [toolResponse('a')]),
        hidden,
        message('request-b', 'assistant', [toolRequest('b')]),
      ])
    );
    expect(screen.getAllByTestId('tool-activity-group')).toEqual([process]);
    expect(process).toHaveAttribute('data-running', 'true');
  });

  it('keeps an elicitation visible while the preceding process stays collapsed', () => {
    render(
      <ProgressiveMessageList
        sessionId="test-session"
        isUserMessage={isUserMessage}
        isStreamingMessage
        messages={[
          message('user', 'user', [{ type: 'text', text: 'Prepare the model' }]),
          message('tool', 'assistant', [toolRequest('a')]),
          message('response', 'user', [toolResponse('a')]),
          message('question', 'assistant', [
            {
              type: 'actionRequired',
              data: {
                actionType: 'elicitation',
                id: 'question',
                message: 'Which material?',
                requested_schema: {},
              },
            },
          ]),
        ]}
      />,
      { wrapper: IntlTestWrapper }
    );
    expect(screen.getByText('question')).toBeVisible();
    expect(screen.getAllByTestId('tool-activity-group')).toHaveLength(1);
  });

  it('does not rerender historical rows from cloned equivalent messages', () => {
    const messages = [
      message('assistant-1', 'assistant', [{ type: 'text', text: 'First' }]),
      message('user-1', 'user', [{ type: 'text', text: 'Continue' }]),
      message('assistant-2', 'assistant', [{ type: 'text', text: 'Streaming' }]),
    ];
    const { rerender } = renderList(messages);

    rerender(
      <ProgressiveMessageList
        messages={cloneMessages(messages)}
        sessionId="test-session"
        append={append}
        isUserMessage={isUserMessage}
      />
    );

    expect(renderCounts).toEqual(
      new Map([
        ['assistant-1', 1],
        ['user-1', 1],
        ['assistant-2', 1],
      ])
    );

    const updatedMessages = cloneMessages(messages);
    updatedMessages[2].content = [{ type: 'text', text: 'Streaming update' }];
    rerender(
      <ProgressiveMessageList
        messages={updatedMessages}
        sessionId="test-session"
        append={append}
        isUserMessage={isUserMessage}
      />
    );

    expect(renderCounts).toEqual(
      new Map([
        ['assistant-1', 1],
        ['user-1', 1],
        ['assistant-2', 2],
      ])
    );
  });

  it('rerenders the matching request row when a tool response arrives', () => {
    const messages = [
      message('tool-request', 'assistant', [toolRequest('tool-1')]),
      message('unrelated', 'assistant', [{ type: 'text', text: 'Unrelated' }]),
      message('tool-response', 'user', []),
    ];
    const { rerender } = renderList(messages);
    fireEvent.click(screen.getByRole('button', { name: 'Work history' }));
    const record = screen.getByTestId('work-record');
    fireEvent.click(screen.getByRole('button', { name: /Run tool/ }));
    fireEvent.click(screen.getByRole('button', { name: 'Technical details' }));
    const unrelated = screen.getByText('unrelated');
    const updatedMessages = cloneMessages(messages);
    updatedMessages[2].content = [toolResponse('tool-1')];

    rerender(
      <ProgressiveMessageList
        messages={updatedMessages}
        sessionId="test-session"
        append={append}
        isUserMessage={isUserMessage}
      />
    );

    expect(screen.getByTestId('work-record')).toBe(record);
    expect(screen.getByText('complete')).toBeVisible();
    expect(screen.getByText('unrelated')).toBe(unrelated);
    expect(renderCounts.get('unrelated')).toBe(1);
  });

  it('preserves the message update callback', () => {
    const onMessageUpdate = vi.fn();
    render(
      <ProgressiveMessageList
        messages={[message('user-1', 'user', [{ type: 'text', text: 'Original' }])]}
        sessionId="test-session"
        append={append}
        isUserMessage={isUserMessage}
        onMessageUpdate={onMessageUpdate}
      />,
      { wrapper: IntlTestWrapper }
    );
    const retainedImages: ImageData[] = [{ data: 'image', mimeType: 'image/png' }];

    messageUpdateCallbacks.get('user-1')?.('user-1', 'Updated', 'fork', retainedImages);

    expect(onMessageUpdate).toHaveBeenCalledWith('user-1', 'Updated', 'fork', retainedImages);
  });
});

it('retains earlier public progress when a follow-up starts a new streaming turn', () => {
  const user = message('first-user', 'user', [{ type: 'text', text: '生成模型' }]);
  const progress = message('earlier-progress', 'assistant', [{ type: 'text', text: '正在建立几何' }]);
  progress.metadata = { ...visibleMetadata, messageChannel: 'commentary' };
  const followUp = message('steering-user', 'user', [{ type: 'text', text: '调整尺寸' }]);
  const latest = message('latest-progress', 'assistant', [{ type: 'text', text: '正在调整尺寸' }]);
  const view = (items: Message[]) => <ProgressiveMessageList messages={items} sessionId="progress-steer" isUserMessage={isUserMessage} isStreamingMessage />;
  const { rerender } = render(view([user, progress]), { wrapper: IntlTestWrapper });
  const firstRecord = screen.getByTestId('tool-activity-group');
  const oldNode = screen.getByText('earlier-progress');
  rerender(view([user, progress, followUp, latest]));
  expect(screen.getByText('earlier-progress')).toBe(oldNode);
  expect(firstRecord).toContainElement(oldNode);
  expect(oldNode).toBeVisible();
  expect(screen.getByText('latest-progress')).toBeVisible();
  expect(screen.getAllByText('earlier-progress')).toHaveLength(1);
});

describe('truthful live model activity', () => {
  const user = message('live-user', 'user', [{ type: 'text', text: 'Make a model' }]);
  beforeEach(() => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date('2026-11-06T12:00:00Z'));
  });
  afterEach(() => vi.useRealTimers());
  const activity = (phase: PromptActivity['phase'] = 'waiting'): PromptActivity => ({
    sessionId: 'test-session', promptAttemptId: 'live-attempt', phase, lastEventAt: Date.now(),
  });
  const live = (facts: PromptActivity, options: {
    messages?: Message[]; running?: boolean; sessionId?: string; attempt?: string; waiting?: boolean;
  } = {}) => (
    <ProgressiveMessageList
      messages={options.messages ?? [user]}
      sessionId={options.sessionId ?? 'test-session'}
      isUserMessage={isUserMessage}
      isStreamingMessage={options.running ?? true}
      chatState={options.waiting ? ChatState.WaitingForUserInput : ChatState.Streaming}
      promptActivity={facts}
      activePromptAttemptId={options.attempt ?? 'live-attempt'}
    />
  );

  it('keeps one row while real signals change waiting, thinking, writing and tool phases', () => {
    const { rerender } = render(live(activity()), { wrapper: IntlTestWrapper });
    const row = screen.getByTestId('tool-activity-group');
    const latest = screen.getByTestId('work-current-action');
    expect(row).toContainElement(latest);
    expect(latest).toHaveTextContent('Thinking');
    rerender(live(activity('thinking')));
    expect(latest).toHaveTextContent('Thinking');
    rerender(live(activity('compacting')));
    expect(latest).toHaveTextContent('Compacting the conversation');
    rerender(live(activity('context-updated')));
    expect(latest).toHaveTextContent('Conversation context updated');
    rerender(live(activity('responding')));
    expect(latest).toHaveTextContent('Writing the response');
    expect(screen.getByTestId('work-current-action')).toBe(latest);
    rerender(live(activity('thinking'), {
      messages: [user, message('actual-request', 'assistant', [toolRequest('actual-tool')])],
    }));
    expect(screen.getByTestId('work-current-action')).toHaveTextContent('Run tool');
    expect(screen.getByTestId('tool-activity-group')).toBe(row);
    expect(document.body).not.toHaveTextContent('PRIVATE_REASONING');
  });

  it('shows a quiet-model notice after 60 seconds without cancelling or fabricating a tool', () => {
    render(live(activity()), { wrapper: IntlTestWrapper });
    act(() => vi.advanceTimersByTime(59_999));
    expect(screen.queryByTestId('model-activity-quiet')).not.toBeInTheDocument();
    act(() => vi.advanceTimersByTime(1));
    expect(screen.getByTestId('model-activity-quiet')).toHaveTextContent('You can keep waiting or stop');
    expect(screen.getByTestId('tool-activity-group')).toHaveAttribute('data-running', 'true');
    expect(screen.getByTestId('work-current-action')).toHaveTextContent('Thinking');
    expect(screen.queryByText('Run tool')).not.toBeInTheDocument();
  });

  it('renews liveness only when a newer actual event arrives, including hidden thought signals', () => {
    const { rerender } = render(live(activity('thinking')), { wrapper: IntlTestWrapper });
    act(() => vi.advanceTimersByTime(60_000));
    expect(screen.getByTestId('model-activity-quiet')).toBeVisible();
    rerender(live(activity('thinking')));
    expect(screen.queryByTestId('model-activity-quiet')).not.toBeInTheDocument();
    act(() => vi.advanceTimersByTime(59_999));
    expect(screen.queryByTestId('model-activity-quiet')).not.toBeInTheDocument();
    act(() => vi.advanceTimersByTime(1));
    expect(screen.getByTestId('model-activity-quiet')).toBeVisible();
  });

  it('does not reuse a different session or prompt attempt activity', () => {
    const facts = activity('thinking');
    const { rerender } = render(live(facts), { wrapper: IntlTestWrapper });
    act(() => vi.advanceTimersByTime(60_000));
    expect(screen.getByTestId('model-activity-quiet')).toBeVisible();
    rerender(live(facts, { attempt: 'new-attempt' }));
    expect(screen.getByTestId('work-current-action')).not.toHaveTextContent('Thinking');
    expect(screen.queryByTestId('model-activity-quiet')).not.toBeInTheDocument();
    rerender(live(facts, { sessionId: 'another-session' }));
    expect(screen.getByTestId('work-current-action')).not.toHaveTextContent('Thinking');
    expect(screen.queryByTestId('model-activity-quiet')).not.toBeInTheDocument();
  });

  it('keeps user decisions and real tools ahead of a stale model notice', () => {
    const facts = activity('thinking');
    const { rerender } = render(live(facts, { waiting: true }), { wrapper: IntlTestWrapper });
    act(() => vi.advanceTimersByTime(90_000));
    expect(screen.getByTestId('work-current-action')).toHaveTextContent('Waiting for your input');
    expect(screen.queryByTestId('model-activity-quiet')).not.toBeInTheDocument();
    rerender(live(facts, { messages: [user, message('actual', 'assistant', [toolRequest('work')])] }));
    expect(screen.getByTestId('work-current-action')).toHaveTextContent('Run tool');
    expect(screen.queryByTestId('model-activity-quiet')).not.toBeInTheDocument();
  });

  it('unmounts the quiet notice when the prompt stops and starts a fresh waiting period', () => {
    const facts = activity('thinking');
    const { rerender } = render(live(facts), { wrapper: IntlTestWrapper });
    act(() => vi.advanceTimersByTime(60_000));
    expect(screen.getByTestId('model-activity-quiet')).toBeVisible();
    rerender(live(facts, { running: false }));
    expect(screen.queryByTestId('model-activity-quiet')).not.toBeInTheDocument();
    rerender(live({ ...activity(), promptAttemptId: 'new-attempt' }, { attempt: 'new-attempt' }));
    expect(screen.getByTestId('work-current-action')).toHaveTextContent('Thinking');
    expect(screen.queryByTestId('model-activity-quiet')).not.toBeInTheDocument();
  });

  it('starts the quiet interval after a long human confirmation instead of counting the human wait', () => {
    const { rerender } = render(live(activity('responding'), { waiting: true }), { wrapper: IntlTestWrapper });
    act(() => vi.advanceTimersByTime(120_000));
    expect(screen.getByTestId('work-current-action')).toHaveTextContent('Waiting for your input');
    rerender(live(activity('waiting')));
    expect(screen.getByTestId('work-current-action')).toHaveTextContent('Thinking');
    expect(screen.queryByTestId('model-activity-quiet')).not.toBeInTheDocument();
    act(() => vi.advanceTimersByTime(59_999));
    expect(screen.queryByTestId('model-activity-quiet')).not.toBeInTheDocument();
    act(() => vi.advanceTimersByTime(1));
    expect(screen.getByTestId('model-activity-quiet')).toBeVisible();
  });

  it('renders distilled live thinking summary steps as a dot-free indented rail separated from prior tools and clears them when responding', () => {
    const withSummary: PromptActivity = {
      ...activity('thinking'),
      thinkingSummary: {
        current: '规划瓶身轮廓与内部水体结构',
        steps: ['分析塑料水瓶结构需求', '规划瓶身轮廓与内部水体结构'],
      },
    };
    const { rerender } = render(
      live(withSummary, {
        messages: [
          user,
          message('tool-req', 'assistant', [toolRequest('done-tool')]),
          message('tool-res', 'user', [toolResponse('done-tool')]),
        ],
      }),
      { wrapper: IntlTestWrapper }
    );
    const liveStage = screen.getByTestId('work-live-stage');
    expect(liveStage.querySelector('[data-work-icon="think"]')).toBeVisible();
    expect(screen.queryByText('1 step completed')).toBeNull();
    const summaryList = screen.getByTestId('thinking-summary');
    expect(summaryList.tagName).toBe('OL');
    expect(summaryList.querySelector('.rounded-full')).toBeNull();
    expect(liveStage).toContainElement(summaryList);
    expect(screen.getByTestId('work-record')).not.toContainElement(summaryList);
    expect(summaryList).toHaveTextContent('分析塑料水瓶结构需求');
    expect(summaryList).toHaveTextContent('规划瓶身轮廓与内部水体结构');
    expect(summaryList.children).toHaveLength(2);
    fireEvent.click(screen.getByRole('button', { name: 'Thinking…' }));
    expect(screen.queryByTestId('thinking-summary')).toBeNull();
    expect(screen.getByTestId('work-record')).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: 'Thinking…' }));
    expect(screen.getByTestId('thinking-summary')).toBeVisible();

    rerender(live(activity('responding')));
    expect(screen.queryByTestId('thinking-summary')).not.toBeInTheDocument();
  });

  it('applies left-to-right text shimmer only to active ellipsis status labels', () => {
    const { rerender } = render(live(activity('thinking')), { wrapper: IntlTestWrapper });
    const liveAction = screen.getByTestId('work-current-action');
    expect(liveAction).toHaveTextContent('Thinking…');
    expect(liveAction.querySelector('.pc-text-shimmer')).not.toBeNull();

    rerender(live(activity('compacting')));
    expect(screen.getByTestId('work-current-action')).toHaveTextContent(
      'Compacting the conversation…'
    );
    expect(screen.getByTestId('work-current-action').querySelector('.pc-text-shimmer')).not.toBeNull();

    rerender(live(activity('context-updated')));
    expect(screen.getByTestId('work-current-action')).toHaveTextContent(
      'Conversation context updated'
    );
    expect(screen.getByTestId('work-current-action').querySelector('.pc-text-shimmer')).toBeNull();

    rerender(live(activity('thinking'), { waiting: true }));
    expect(screen.getByTestId('work-current-action')).toHaveTextContent('Waiting for your input');
    expect(screen.getByTestId('work-current-action').querySelector('.pc-text-shimmer')).toBeNull();

    rerender(live(activity('thinking')));
    expect(screen.getByTestId('tool-activity-group')).toHaveTextContent('Thinking…');

    rerender(
      live(activity('thinking'), {
        running: false,
        messages: [user, message('tool-req', 'assistant', [toolRequest('done-tool')]), message('tool-res', 'user', [toolResponse('done-tool')])],
      })
    );
    expect(screen.getByRole('button', { name: 'Work history' })).not.toHaveAccessibleDescription();
  });

  it('applies shimmer to active tool group headings without ellipses and loading tool rows/sequences', () => {
    const singleRunning = live(activity('thinking'), {
      running: true,
      messages: [
        user,
        message('tool-run-1', 'assistant', [
          {
            type: 'toolRequest',
            id: 'run-1',
            toolCall: {
              status: 'success',
              value: { name: 'particraft__preview_initial_discretization', arguments: {} },
            },
          },
        ]),
      ],
    });
    const { rerender } = render(singleRunning, { wrapper: IntlTestWrapper });

    // Group heading has no trailing ellipsis but still receives pc-text-shimmer while tool runs
    const heading = screen.getByTestId('work-current-action');
    expect(heading.textContent ?? '').not.toMatch(/[….]+$/);
    expect(heading.querySelector('.pc-text-shimmer')).not.toBeNull();

    const trigger = screen.getByTestId('work-tool-sequence').querySelector('button')!;
    expect(trigger.querySelectorAll('.pc-text-shimmer')).toHaveLength(1);
    expect(trigger).not.toHaveTextContent('Running');
    expect(trigger).toHaveAttribute('aria-description', 'Running');

    rerender(
      live(activity('thinking'), {
        running: true,
        messages: [
          user,
          message('tool-seq-1', 'assistant', [
            {
              type: 'toolRequest',
              id: 'seq-1',
              toolCall: {
                status: 'success',
                value: { name: 'particraft__run_project_script', arguments: { script: 'a.py' } },
              },
            },
          ]),
          message('tool-seq-1-res', 'user', [toolResponse('seq-1')]),
          message('tool-seq-2', 'assistant', [
            {
              type: 'toolRequest',
              id: 'seq-2',
              toolCall: {
                status: 'success',
                value: { name: 'particraft__run_project_script', arguments: { script: 'b.py' } },
              },
            },
          ]),
        ],
      })
    );
    const seq = screen.getByTestId('work-tool-sequence');
    const seqTrigger = seq.querySelector('.pc-work-tool-trigger');
    expect(seqTrigger?.querySelectorAll('.pc-text-shimmer')).toHaveLength(1);
    expect(seqTrigger).not.toHaveTextContent('Running');
    expect(seqTrigger).toHaveAttribute('aria-description', 'Running');
    expect(seq.querySelector('.lucide-chevron-right, [data-testid="work-tool-status"]')).toBeNull();
  });
});

describe('ProgressiveMessageList batching', () => {
  const messages = Array.from({ length: 10 }, (_, index) =>
    message(`assistant-${index}`, 'assistant', [{ type: 'text', text: `Message ${index}` }])
  );

  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  function renderBatchedList(onRenderingComplete = vi.fn()) {
    render(
      <StrictMode>
        <IntlTestWrapper>
          <ProgressiveMessageList
            messages={messages}
            sessionId="test-session"
            append={append}
            isUserMessage={isUserMessage}
            batchSize={2}
            batchDelay={20}
            showLoadingThreshold={0}
            onRenderingComplete={onRenderingComplete}
          />
        </IntlTestWrapper>
      </StrictMode>
    );
    return onRenderingComplete;
  }

  it('renders exactly one batch per delay in StrictMode', () => {
    renderBatchedList();

    expect(screen.queryByText('assistant-1')).not.toBeNull();
    expect(screen.queryByText('assistant-2')).toBeNull();

    act(() => vi.advanceTimersByTime(20));
    expect(screen.queryByText('assistant-3')).not.toBeNull();
    expect(screen.queryByText('assistant-4')).toBeNull();

    act(() => vi.advanceTimersByTime(20));
    expect(screen.queryByText('assistant-5')).not.toBeNull();
    expect(screen.queryByText('assistant-6')).toBeNull();
  });

  it('reports completion once after the final batch', () => {
    const onRenderingComplete = renderBatchedList();

    for (let batch = 0; batch < 4; batch++) {
      act(() => vi.advanceTimersByTime(20));
    }
    expect(screen.queryByText('assistant-9')).not.toBeNull();
    expect(onRenderingComplete).not.toHaveBeenCalled();

    act(() => vi.advanceTimersByTime(50));
    expect(onRenderingComplete).toHaveBeenCalledTimes(1);
  });

  it('does not insert the history loading block for live appends in a long conversation', () => {
    const history = Array.from({ length: 60 }, (_, index) =>
      message(`history-${index}`, 'assistant', [{ type: 'text', text: 'Earlier reply' }])
    );
    const list = (messages: Message[]) => (
      <ProgressiveMessageList
        messages={messages}
        sessionId="test-session"
        isUserMessage={isUserMessage}
        batchSize={20}
        batchDelay={20}
      />
    );
    const { rerender } = render(list(history), { wrapper: IntlTestWrapper });
    act(() => vi.advanceTimersByTime(20));
    act(() => vi.advanceTimersByTime(20));
    expect(screen.getByText('history-59')).toBeVisible();
    const appended = message('new-reply', 'assistant', [{ type: 'text', text: 'New reply' }]);
    rerender(list([...history, appended]));
    expect(screen.getByText('new-reply')).toBeVisible();
    expect(screen.queryByText(/Loading messages/)).not.toBeInTheDocument();
  });
});

describe('work history disclosures', () => {
  const input = message('input', 'user', [{ type: 'text', text: 'Check' }]);
  const final = { ...message('reply', 'assistant', [{ type: 'text', text: 'Result' }]),
    metadata: { ...visibleMetadata, messageChannel: 'final' as const } };
  const call = (id: string, name = 'read', args: Record<string, string> = {}) =>
    message('request-' + id, 'assistant', [{
      type: 'toolRequest', id,
      toolCall: { status: 'success', value: { name, arguments: args } },
    }]);
  const result = (id: string) => message('result-' + id, 'user', [toolResponse(id)]);
  const view = (items: Message[], running = false, sessionId = 'one') => (
    <ProgressiveMessageList messages={[input, ...items]} sessionId={sessionId}
      isUserMessage={isUserMessage} isStreamingMessage={running} />
  );

  it('does not add a record to a streaming final answer or its saved form', () => {
    const { rerender } = render(view([final], true), { wrapper: IntlTestWrapper });
    expect(screen.queryByTestId('tool-activity-group')).toBeNull();
    rerender(view([final]));
    expect(screen.queryByTestId('tool-activity-group')).toBeNull();
    expect(screen.getByText('reply')).toBeVisible();
  });

  it('counts unique confirmed successes and keeps failed attempts inspectable after retry', () => {
    const request = call('a');
    const replay = { ...request, id: 'replayed' };
    const error = message('failed', 'user', [{
      type: 'toolResponse', id: 'a', toolResult: { status: 'error', error: 'Original failure' },
    }]);
    const { rerender } = render(view([request, replay], true), { wrapper: IntlTestWrapper });
    expect(screen.getAllByText('Read file')).toHaveLength(1);
    expect(screen.getAllByTestId('work-tool-sequence')).toHaveLength(1);
    expect(screen.queryByText(/step completed/)).toBeNull();
    rerender(view([request, replay, error, call('b'), result('b'), final]));
    expect(screen.queryByText('1 step completed')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Work history' }));
    fireEvent.click(screen.getByRole('button', { name: 'Read file ×2' }));
    const [failed, retry] = screen.getAllByRole('button', { name: 'Read file' });
    expect(failed).toHaveAttribute('aria-description', 'Failed');
    expect(retry).not.toHaveAttribute('aria-description');
    expect(document.querySelector('[data-work-icon="retry"]')).toBeVisible();
  });

  const failure = (id: string) => message('error-' + id, 'user', [{
    type: 'toolResponse', id, toolResult: { status: 'error', error: 'Failure ' + id },
  }]);
  const history = (length: number, errors = [0]) =>
    Array.from({ length }, (_, index) => [
      call(String(index), index % 2 ? 'read' : 'web_search'),
      errors.includes(index) ? failure(String(index)) : result(String(index)),
    ]).flat();
  const earlierFailures = () => screen.queryByRole('button', { name: /Show earlier failures/ });
  const sequences = () => screen.getAllByTestId('work-tool-sequence');

  it('keeps distinct searches and progress in one chronological history', () => {
    const searches = Array.from({ length: 5 }, (_, index) => {
      const id = String(index);
      return [call(id, 'studio__web_search', { query: 'coast ' + id }), result(id)];
    }).flat();
    const progress = {
      ...message('stage', 'assistant', [{ type: 'text', text: 'Next phase' }]),
      metadata: { ...visibleMetadata, messageChannel: 'commentary' as const },
    };
    const build = call('model', 'run_project_python', { title: 'Build model' });
    render(view([...searches, progress, build, result('model'), final]), { wrapper: IntlTestWrapper });
    const header = screen.getByRole('button', { name: 'Work history' });
    fireEvent.click(header);
    expect(header.querySelector('.pc-work-fold svg')).toBeVisible();
    expect(screen.getAllByRole('button', { name: /Search the web · coast/ })).toHaveLength(5);
    const rows = screen.getByTestId('work-record').querySelector('.pc-work-history')!.children;
    expect(rows[5]).toHaveTextContent('stage');
    expect(rows[6]).toHaveTextContent('Build model');
  });

  it.each([11, 12, 13])('tracks the first failure across a %i-entry page', (length) => {
    render(view(history(length), true), { wrapper: IntlTestWrapper });
    expect(sequences()).toHaveLength(Math.min(length, 12));
    if (length === 13) {
      expect(earlierFailures()).toHaveTextContent('Show earlier failures (1)');
      fireEvent.click(earlierFailures()!);
      expect(sequences()[0]).toContainElement(document.activeElement as HTMLElement);
    }
    expect(earlierFailures()).toBeNull();
    expect(sequences()[0].querySelector('[data-work-icon="alert"]')).toBeVisible();
    expect(sequences()).toHaveLength(length);
  });

  it('keeps a streamed failure reachable through completion, collapse and search', async () => {
    const { rerender } = render(view(history(12), true), { wrapper: IntlTestWrapper });
    expect(sequences()[0].querySelector('[data-work-icon="alert"]')).toBeVisible();
    rerender(view(history(13), true));
    const button = earlierFailures()!;
    button.focus();
    await userEvent.setup().keyboard('{Enter}');
    const trigger = sequences()[0].querySelector('button')!;
    expect(trigger).toHaveAttribute('aria-description', 'Failed');
    expect(trigger).not.toHaveTextContent('Failed');
    expect(trigger).toHaveFocus();
    fireEvent.click(trigger);
    rerender(view([...history(16), final]));
    expect(trigger).toHaveAttribute('aria-expanded', 'true');
    expect(screen.queryByText('15 steps completed')).toBeNull();
    const toggle = screen.getByRole('button', { name: 'Work history' });
    fireEvent.click(toggle);
    expect(screen.queryByText(/failed actions/)).not.toBeInTheDocument();
    fireEvent.click(toggle);
    expect(sequences()[0].querySelector('[data-work-icon="alert"]')).toBeVisible();
    fireEvent(screen.getByTestId('tool-activity-group'), new Event('reveal-work-history'));
    expect(sequences()).toHaveLength(16);
    expect(earlierFailures()).toBeNull();
  });

  it.each([true, false])('counts only hidden failures with a visible failure = %s', async (recent) => {
    const errors = recent ? [0, 5, 17, 28] : [0, 5, 17];
    render(view([...history(30, errors), final]), { wrapper: IntlTestWrapper });
    await screen.findByText('reply');
    fireEvent.click(screen.getByRole('button', { name: 'Work history' }));
    expect(earlierFailures()).toHaveTextContent('Show earlier failures (3)');
    fireEvent.click(earlierFailures()!);
    expect(sequences()).toHaveLength(15);
    expect(sequences().slice(0, 3).map(row => row.dataset.toolCallIds)).toEqual(['["0"]', '["5"]', '["17"]']);
    fireEvent.click(screen.getByRole('button', { name: 'Show earlier entries' }));
    expect(sequences()).toHaveLength(26);
    expect(earlierFailures()).toBeNull();
    fireEvent(screen.getByTestId('tool-activity-group'), new Event('reveal-work-history'));
    expect(sequences()).toHaveLength(30);
  });

  it('reveals a bounded page even when every earlier action failed', async () => {
    const errors = Array.from({ length: 25 }, (_, i) => i);
    render(view([...history(37, errors), final]), { wrapper: IntlTestWrapper });
    await screen.findByText('reply');
    fireEvent.click(screen.getByRole('button', { name: 'Work history' }));
    expect(earlierFailures()).toHaveTextContent('Show earlier failures (25)');
    fireEvent.click(earlierFailures()!);
    expect(sequences()).toHaveLength(24);
    expect(earlierFailures()).toHaveTextContent('Show earlier failures (13)');
    fireEvent.click(screen.getByRole('button', { name: 'Show earlier entries' }));
    expect(sequences()).toHaveLength(36);
    expect(earlierFailures()).toHaveTextContent('Show earlier failures (1)');
  });

  it('counts failed calls within a single hidden sequence', () => {
    render(view([call('a'), failure('a'), call('b'), failure('b'), ...history(12, [])], true),
      { wrapper: IntlTestWrapper });
    expect(earlierFailures()).toHaveTextContent('Show earlier failures (2)');
    fireEvent.click(earlierFailures()!);
    expect(sequences()).toHaveLength(13);
    expect(screen.getByRole('button', { name: /Read file ×2/ })).toHaveFocus();
  });

  it('does not flag recovered attempts when their sequence leaves the page', () => {
    render(view([call('a'), failure('a'), call('b'), result('b'), ...history(12, [])], true),
      { wrapper: IntlTestWrapper });
    expect(earlierFailures()).toBeNull();
    expect(screen.queryByText('13 steps completed')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Show earlier entries' }));
    fireEvent.click(screen.getByRole('button', { name: /Read file ×2/ }));
    expect(screen.getAllByRole('button', { name: 'Read file' })[0]).toHaveAttribute('aria-description', 'Failed');
  });

  it('pages backward, preserves the window on reopen and resets it for a different session', async () => {
    const rows = Array.from({ length: 29 }, (_, i) => [
      call(String(i), i % 2 ? 'developer__read' : 'unknown_operation'), result(String(i)),
    ]).flat();
    const { rerender } = render(view([...rows, final]), { wrapper: IntlTestWrapper });
    await screen.findByText('reply');
    const toggle = screen.getByRole('button', { name: 'Work history' });
    fireEvent.click(toggle);
    expect(screen.getAllByTestId('work-tool-sequence')).toHaveLength(12);
    fireEvent.click(screen.getByRole('button', { name: 'Show earlier entries' }));
    expect(screen.getAllByTestId('work-tool-sequence')).toHaveLength(24);
    fireEvent.click(toggle);
    fireEvent.click(toggle);
    expect(screen.getAllByTestId('work-tool-sequence')).toHaveLength(24);
    rerender(view([...rows, final], false, 'two'));
    expect(screen.queryByTestId('work-record')).toBeNull();
    fireEvent(screen.getByTestId('tool-activity-group'), new Event('reveal-work-history'));
    const entries = screen.getAllByTestId('work-tool-sequence');
    expect(entries).toHaveLength(29);
    expect(entries[0]).toHaveAttribute('data-work-messages', '["request-0"]');
    expect(entries[0].querySelector('[data-work-icon="work"]')).toBeVisible();
    expect(entries[1].querySelector('[data-work-icon="read"]')).toBeVisible();
  });
});
