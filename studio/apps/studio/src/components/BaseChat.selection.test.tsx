import type { ComponentProps, ReactNode } from 'react';
import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import BaseChat from './BaseChat';
import { IntlTestWrapper } from '../i18n/test-utils';
import { ChatState } from '../types/chatState';

const chat = vi.hoisted(() => ({
  session: { id: 'selection-session', name: '选区检查', working_dir: '/project/selection' },
  messages: [{ id: 'message-1', role: 'assistant', content: [{ type: 'text', text: 'reply' }], metadata: { userVisible: true } }],
  chatState: 'idle',
  updateSession: vi.fn(),
  handleSubmit: vi.fn(),
}));
vi.mock('../hooks/useChatSession', () => ({ useChatSession: () => chat }));
vi.mock('../hooks/useFileDrop', () => ({
  useFileDrop: () => ({ droppedFiles: [], setDroppedFiles: vi.fn() }),
}));
vi.mock('../hooks/useAutoSubmit', () => ({ useAutoSubmit: vi.fn() }));
vi.mock('../hooks/use-mobile', () => ({ useIsMobile: () => false }));
vi.mock('../hooks/useNavigation', () => ({ useNavigation: () => vi.fn() }));
vi.mock('./Layout/NavigationContext', () => ({ useNavigationContextSafe: () => null }));
vi.mock('react-router', () => ({ useLocation: () => ({}), useNavigate: () => vi.fn() }));
vi.mock('../acp/acpConnection', () => ({
  isAcpRecovering: () => false,
  subscribeToAcpRecovery: () => () => {},
}));
vi.mock('./SessionActionsHeader', () => ({ default: () => null }));
vi.mock('./Layout/MainPanelLayout', () => ({
  MainPanelLayout: ({ children }: { children: ReactNode }) => children,
}));
vi.mock('./conversation/SearchView', () => ({
  SearchView: ({ children }: { children: ReactNode }) => children,
}));
vi.mock('./ui/scroll-area', async () => {
  const { forwardRef } = await import('react');
  return {
    ScrollArea: forwardRef<HTMLDivElement, { children: ReactNode }>(({ children }, ref) => (
      <div ref={ref}>{children}</div>
    )),
  };
});
vi.mock('./ProgressiveMessageList', () => ({
  default: ({ messages }: { messages: typeof chat.messages }) => (
    <div data-testid="slice" data-count={messages.length} data-first={messages[0]?.id}>
      <p data-testid="first-message">{'  位移 |u|（微米）\n第一行  '}</p>
      <p data-testid="second-message">第二条消息：20.11 – 21.80 μm</p>
    </div>
  ),
}));
vi.mock('./ChatInput', () => ({
  default: ({ appendQuote, inputRef }: { appendQuote: string | null; inputRef: React.RefObject<HTMLTextAreaElement> }) => (
    <>
      <textarea ref={inputRef} aria-label="draft" defaultValue="保留的草稿" />
      <output data-testid="received-quote">{appendQuote ?? ''}</output>
    </>
  ),
}));

const props: ComponentProps<typeof BaseChat> = {
  sessionId: 'selection-session',
  isActiveSession: true,
  setChat: vi.fn(),
  suppressEmptyState: true,
  noAutoSubmit: true,
};

function view(active = true) {
  return (
    <IntlTestWrapper>
      <p data-testid="outside-before">外部上方文字</p>
      <BaseChat {...props} isActiveSession={active} />
      <p data-testid="outside-after">外部下方文字</p>
    </IntlTestWrapper>
  );
}

function text(id: string) {
  return screen.getByTestId(id).firstChild!;
}

function select(start: Node, end = start, backwards = false) {
  const selection = window.getSelection()!;
  const range = document.createRange();
  range.setStart(start, 0);
  range.setEnd(end, end.textContent!.length);
  selection.removeAllRanges();
  selection.addRange(range);
  if (backwards) {
    selection.collapse(end, end.textContent!.length);
    selection.extend(start, 0);
  }
  return selection.toString();
}

const originalBounds = Object.getOwnPropertyDescriptor(window.Range.prototype, 'getBoundingClientRect');
beforeEach(() => {
  chat.chatState = ChatState.Idle;
  Object.defineProperty(window.Range.prototype, 'getBoundingClientRect', {
    configurable: true,
    value: () => new window.DOMRect(40, 80, 100, 24),
  });
});
afterEach(() => {
  window.getSelection()?.removeAllRanges();
  if (originalBounds)
    Object.defineProperty(window.Range.prototype, 'getBoundingClientRect', originalBounds);
  else Reflect.deleteProperty(window.Range.prototype, 'getBoundingClientRect');
});

describe('the actual BaseChat conversation-selection entry', () => {
  it('does not focus its composer when a background window finishes loading', async () => {
    vi.useFakeTimers();
    const hasFocus = vi.spyOn(document, 'hasFocus').mockReturnValue(false);
    const focus = vi.spyOn(HTMLTextAreaElement.prototype, 'focus');
    try {
      render(view());
      await act(async () => { vi.advanceTimersByTime(120); });
      expect(focus).not.toHaveBeenCalled();
    } finally {
      hasFocus.mockRestore(); focus.mockRestore(); vi.useRealTimers();
    }
  });

  it('still focuses a ready composer in the foreground conversation', async () => {
    vi.useFakeTimers();
    const hasFocus = vi.spyOn(document, 'hasFocus').mockReturnValue(true);
    const focus = vi.spyOn(HTMLTextAreaElement.prototype, 'focus');
    try {
      render(view());
      await act(async () => { vi.advanceTimersByTime(120); });
      expect(focus).toHaveBeenCalledOnce();
    } finally {
      hasFocus.mockRestore(); focus.mockRestore(); vi.useRealTimers();
    }
  });
  it('allows one selection across multiple messages in the current conversation', () => {
    render(view());
    select(text('first-message'), text('second-message'));
    window.getSelection()!.getRangeAt(0).setStart(text('first-message'), 2);
    const exact = window.getSelection()!.toString();
    fireEvent.mouseUp(document);
    fireEvent.mouseDown(screen.getByRole('button', { name: 'Reference in chat' }));
    expect(screen.getByTestId('received-quote').textContent).toBe(exact);
    expect(screen.getByRole('textbox', { name: 'draft' })).toHaveValue('保留的草稿');
  });

  it('preserves selected leading/trailing whitespace and line breaks', () => {
    render(view());
    const exact = select(text('first-message'));
    fireEvent.mouseUp(document);
    fireEvent.mouseDown(screen.getByRole('button', { name: 'Reference in chat' }));
    expect(screen.getByTestId('received-quote').textContent).toBe(exact);
  });

  it('does not create a quote for a whitespace-only selection', () => {
    render(view());
    select(text('first-message'));
    window.getSelection()!.getRangeAt(0).setEnd(text('first-message'), 2);
    fireEvent.mouseUp(document);
    expect(screen.queryByRole('button', { name: 'Reference in chat' })).toBeNull();
    expect(screen.getByTestId('received-quote').textContent).toBe('');
  });

  it.each(['after', 'before'] as const)(
    'rejects a selection extending %s the conversation',
    (side) => {
      render(view());
      if (side === 'after') select(text('first-message'), text('outside-after'));
      else select(text('outside-before'), text('second-message'), true);
      expect(window.getSelection()!.anchorNode).toBe(
        text(side === 'after' ? 'first-message' : 'second-message')
      );
      fireEvent.mouseUp(document);
      expect(screen.queryByRole('button', { name: 'Reference in chat' })).toBeNull();
    }
  );

  it('revalidates the full current range at activation even before selectionchange is delivered', () => {
    render(view());
    select(text('first-message'));
    fireEvent.mouseUp(document);
    const button = screen.getByRole('button', { name: 'Reference in chat' });
    select(text('outside-after'));
    fireEvent.mouseDown(button);
    expect(screen.getByTestId('received-quote').textContent).toBe('');
    expect(screen.queryByRole('button', { name: 'Reference in chat' })).toBeNull();
  });

  it('dismisses the button when a selection becomes external or collapses', () => {
    render(view());
    select(text('first-message'));
    fireEvent.mouseUp(document);
    select(text('outside-after'));
    fireEvent(document, new Event('selectionchange'));
    expect(screen.queryByRole('button', { name: 'Reference in chat' })).toBeNull();
    select(text('first-message'));
    fireEvent.mouseUp(document);
    window.getSelection()!.collapseToStart();
    fireEvent(document, new Event('selectionchange'));
    expect(screen.queryByRole('button', { name: 'Reference in chat' })).toBeNull();
  });

  it('does not leave a stale quote button when a mounted conversation is hidden and shown again', () => {
    const result = render(view());
    select(text('first-message'));
    fireEvent.mouseUp(document);
    result.rerender(view(false));
    expect(screen.queryByRole('button', { name: 'Reference in chat' })).toBeNull();
    act(() => window.getSelection()!.removeAllRanges());
    result.rerender(view(true));
    expect(screen.queryByRole('button', { name: 'Reference in chat' })).toBeNull();
    expect(screen.getByTestId('received-quote').textContent).toBe('');
  });
});

it('reopens cached long transcripts at the tail and expands one page without losing live rows', async () => {
  const original = chat.messages;
  chat.messages = Array.from({ length: 10000 }, (_, i) => ({
    ...original[0],
    id: String(i),
    role: i % 2 === 0 ? 'user' : 'assistant',
    content: [{ type: 'text', text: String(i) }],
  }));
  try {
    const { rerender } = render(view());
    const slice = screen.getByTestId('slice');
    expect(slice).toHaveAttribute('data-first', '9994');
    expect(slice).toHaveAttribute('data-count', '6');
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: /earlier|\u66f4\u65e9/i })); });
    expect(slice).toHaveAttribute('data-first', '9988');
    expect(slice).toHaveAttribute('data-count', '12');
    chat.messages = [...chat.messages, original[0]];
    rerender(view());
    expect(slice).toHaveAttribute('data-count', '13');
    rerender(view(false));
    rerender(view());
    expect(screen.getByTestId('slice')).toHaveAttribute('data-first', '9994');
  } finally {
    chat.messages = original;
  }
});
