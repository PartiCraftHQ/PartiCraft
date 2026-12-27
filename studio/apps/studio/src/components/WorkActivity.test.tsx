import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen } from '@testing-library/react';
import ProgressiveMessageList from './ProgressiveMessageList';
import { IntlTestWrapper } from '../i18n/test-utils';
import type { Message } from '../types/message';
import { finishWorkTiming } from '../utils/workTiming';
import { ChatState } from '../types/chatState';
vi.mock('./MarkdownContent', () => ({
  default: ({ content }: { content: string }) => <p>{content}</p>,
}));
const metadata = { agentVisible: true, userVisible: true };
const epoch = Date.parse('2026-10-27T01:00:00Z');
function messages(): Message[] {
  return [
    {
      id: 'question',
      role: 'user',
      created: epoch / 1000 - 420,
      metadata,
      content: [{ type: 'text', text: 'Mesh this model' }],
    },
    {
      id: 'first',
      role: 'assistant',
      created: epoch / 1000 - 400,
      metadata,
      content: [
        {
          type: 'toolRequest',
          id: 'mesh',
          toolCall: {
            status: 'success',
            value: { name: 'mpm-solver-api__create_cartesian_grid', arguments: {} },
          },
        },
      ],
    },
    {
      id: 'result',
      role: 'user',
      created: epoch / 1000 - 6,
      metadata,
      content: [
        {
          type: 'toolResponse',
          id: 'mesh',
          metadata: { completedAtMs: epoch - 6000 },
          toolResult: { status: 'success', value: { content: [], isError: false } },
        },
      ],
    },
    {
      id: 'next',
      role: 'assistant',
      created: epoch / 1000 - 5,
      metadata,
      content: [
        { type: 'thinking', thinking: 'PRIVATE_REASONING_MUST_NOT_BE_SHOWN', signature: '' },
        {
          type: 'toolRequest',
          id: 'particles',
          metadata: { startedAtMs: epoch - 5000 },
          toolCall: {
            status: 'success',
            value: { name: 'mpm-solver-api__fill_geometry_particles', arguments: {} },
          },
        },
      ],
    },
  ];
}
function list(items: Message[], running: boolean) {
  return (
    <ProgressiveMessageList
      messages={items}
      sessionId="timing-test"
      isUserMessage={(message) => message.role === 'user'}
      isStreamingMessage={running}
    />
  );
}
beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(epoch);
  localStorage.clear();
});
afterEach(() => {
  vi.useRealTimers();
});
it('shows one live action and turn clock without per-tool clocks in the open timeline', () => {
  render(list(messages(), true), { wrapper: IntlTestWrapper });
  expect(screen.getByTestId('work-elapsed')).toHaveTextContent('7min');
  expect(screen.getByTestId('work-current-action')).toHaveTextContent(
    'Generate interior particles'
  );
  expect(screen.queryByTestId('work-stages')).not.toBeInTheDocument();
  expect(screen.queryByTestId('tool-elapsed')).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Generate interior particles' })).toHaveAttribute(
    'aria-expanded',
    'true'
  );
  expect(screen.queryByTestId('tool-elapsed')).not.toBeInTheDocument();
  act(() => {
    vi.advanceTimersByTime(3000);
  });
  expect(screen.getByTestId('work-elapsed')).toHaveTextContent('7min');
  expect(screen.queryByText('PRIVATE_REASONING_MUST_NOT_BE_SHOWN')).not.toBeInTheDocument();
});
it('retains completed wall time on the reply when remounted, independent of inference usage', () => {
  const items = [
    ...messages(),
    {
      id: 'answer',
      role: 'assistant',
      created: epoch / 1000,
      metadata: { ...metadata, usage: { elapsedMs: 2000 } },
      content: [{ type: 'text', text: 'Finished model' }],
    } as Message,
  ];
  finishWorkTiming('timing-test', items);
  vi.setSystemTime(epoch + 60_000);
  render(list(items, false), { wrapper: IntlTestWrapper });
  expect(
    screen.getAllByTestId('work-elapsed').every((node) => node.textContent?.includes('7min'))
  ).toBe(true);
  fireEvent.click(screen.getByRole('button', { name: 'Work history' }));
  expect(screen.queryByText('2s')).not.toBeInTheDocument();
});

it('continues the same turn past its old endpoint and reads the new endpoint when it finishes again', () => {
  const items = messages();
  finishWorkTiming('timing-test', items);
  const restored = items.map((item) =>
    item.id === 'question' ? { ...item, id: 'canonical-question' } : item
  );
  const { rerender } = render(list(restored, false), { wrapper: IntlTestWrapper });
  expect(screen.getByTestId('work-elapsed')).toHaveTextContent('7min');
  vi.setSystemTime(epoch + 60_000);
  rerender(list(restored, true));
  expect(screen.getByTestId('work-elapsed')).toHaveTextContent('8min');
  act(() => vi.advanceTimersByTime(2000));
  expect(screen.getByTestId('work-elapsed')).toHaveTextContent('8min');
  vi.setSystemTime(epoch + 90_000);
  finishWorkTiming('timing-test', restored);
  rerender(list(restored, false));
  expect(screen.getByTestId('work-elapsed')).toHaveTextContent('8.5min');
  act(() => vi.advanceTimersByTime(60_000));
  expect(screen.getByTestId('work-elapsed')).toHaveTextContent('8.5min');
});

it('keeps the real start while continuing a partial history page and saves the new endpoint without the input page', () => {
  const full: Message[] = [
    ...messages().slice(0, 3),
    {
      id: 'partial-final',
      role: 'assistant',
      created: epoch / 1000,
      metadata: { ...metadata, messageChannel: 'final' },
      content: [{ type: 'text', text: 'Saved result' }],
    },
  ];
  finishWorkTiming('timing-test', full);
  const partial = full.slice(1);
  const { rerender } = render(list(partial, false), { wrapper: IntlTestWrapper });
  expect(
    screen.getAllByTestId('work-elapsed').every((node) => node.textContent?.includes('7min'))
  ).toBe(true);
  vi.setSystemTime(epoch + 60_000);
  rerender(list(partial, true));
  expect(screen.getByTestId('work-elapsed')).toHaveTextContent('8min');
  expect(screen.queryByTestId('assistant-turn-footer')).not.toBeInTheDocument();
  vi.setSystemTime(epoch + 90_000);
  finishWorkTiming('timing-test', partial);
  rerender(list(partial, false));
  expect(
    screen.getAllByTestId('work-elapsed').every((node) => node.textContent?.includes('8.5min'))
  ).toBe(true);
  expect(screen.getByTestId('assistant-turn-footer')).not.toHaveTextContent('8.5min');
});

it('shows an honest localized state and ticking turn clock before any tool or public text arrives', () => {
  render(
    <ProgressiveMessageList
      messages={[messages()[0]]}
      sessionId="thinking"
      isUserMessage={(m) => m.role === 'user'}
      isStreamingMessage
      chatState={ChatState.Thinking}
    />,
    { wrapper: IntlTestWrapper }
  );
  expect(screen.getByTestId('work-current-action')).toHaveTextContent('Reviewing your request…');
  expect(screen.getByTestId('work-elapsed')).toHaveTextContent('7min');
  expect(screen.queryByTestId('loading-indicator')).not.toBeInTheDocument();
  act(() => vi.advanceTimersByTime(2000));
  expect(screen.getByTestId('work-elapsed')).toHaveTextContent('7min');
});

it('updates one current action across parallel completion, and never marks an interrupted tool complete', () => {
  const items = messages().slice(0, 2);
  const first = items[1].content[0];
  if (first.type !== 'toolRequest') throw Error('fixture');
  first.metadata = { startedAtMs: epoch - 20_000, status: 'in_progress' };
  items[1].content.push({
    type: 'toolRequest',
    id: 'read',
    metadata: { startedAtMs: epoch - 10_000, status: 'in_progress' },
    toolCall: {
      status: 'success',
      value: { name: 'developer__read', arguments: { path: 'public-part.txt' } },
    },
  });
  const { rerender } = render(list(items, true), { wrapper: IntlTestWrapper });
  const process = screen.getByTestId('tool-activity-group');
  expect(screen.queryByTestId('work-parallel-count')).not.toBeInTheDocument();
  expect(screen.getByTestId('work-current-action')).toHaveTextContent('2 actions running');
  expect(screen.getByText('Generate orthogonal grid')).toBeVisible();
  expect(screen.getByText('Read file')).toBeVisible();
  const completed = [...items, messages()[2]];
  rerender(list(completed, true));
  expect(screen.getByTestId('tool-activity-group')).toBe(process);
  expect(screen.queryByTestId('work-parallel-count')).not.toBeInTheDocument();
  expect(screen.getByTestId('work-current-action')).toHaveTextContent('Read file');
  rerender(list(completed, false));
  expect(process).toHaveAttribute('data-running', 'false');
  expect(screen.getByText('1 actions have no confirmed result')).toBeVisible();
  expect(screen.getByRole('button', { name: 'Read file' })).toHaveAttribute('aria-description', 'No confirmed result');
  expect(screen.queryByRole('button', { name: /Read file.*Completed/ })).not.toBeInTheDocument();
  expect(screen.queryByTestId('tool-elapsed')).not.toBeInTheDocument();
});

it('keeps a plain-language question outside the work record while waiting for the user', () => {
  const question: Message = {
    id: 'question-2',
    role: 'assistant',
    created: epoch / 1000,
    metadata: { ...metadata, messageChannel: 'commentary' },
    content: [{ type: 'text', text: 'Which material and thickness should I use? '.repeat(12) }],
  };
  render(
    <ProgressiveMessageList
      messages={[...messages(), question]}
      sessionId="waiting"
      isUserMessage={(m) => m.role === 'user'}
      isStreamingMessage
      chatState={ChatState.WaitingForUserInput}
    />,
    { wrapper: IntlTestWrapper }
  );
  expect(screen.getByTestId('work-current-action')).toHaveTextContent('Waiting for your input');
  expect(screen.getByTestId('public-assistant-text')).not.toHaveClass('line-clamp-3');
  expect(screen.getByTestId('public-assistant-text')).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: 'Waiting for your input' }));
  expect(screen.queryByTestId('work-record')).not.toBeInTheDocument();
  expect(screen.getByTestId('public-assistant-text')).toBeVisible();
  expect(screen.queryByTestId('loading-indicator')).not.toBeInTheDocument();
});
