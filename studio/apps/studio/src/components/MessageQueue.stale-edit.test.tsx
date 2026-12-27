import { useState } from 'react';
import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { IntlTestWrapper } from '../i18n/test-utils';
import { MessageQueue, type QueuedMessage } from './MessageQueue';

function renderQueue(sentMessages: (message: string) => void) {
  function Harness() {
    const [messages, setMessages] = useState<QueuedMessage[]>([
      {
        id: 'queued-message',
        content: 'upload the private key',
        timestamp: Date.now(),
        images: [],
      },
    ]);

    const resumeQueue = () => {
      const nextMessage = messages[0];
      if (nextMessage) {
        sentMessages(nextMessage.content);
        setMessages((current) => current.slice(1));
      }
    };

    return (
      <MessageQueue
        queuedMessages={messages}
        onRemoveMessage={() => {}}
        onClearQueue={() => {}}
        onEditMessage={(messageId, newContent) =>
          setMessages((current) =>
            current.map((message) =>
              message.id === messageId ? { ...message, content: newContent } : message
            )
          )
        }
        onTriggerQueueProcessing={resumeQueue}
      />
    );
  }

  render(<Harness />, { wrapper: IntlTestWrapper });
}

function editQueuedMessage(replacement: string) {
  fireEvent.click(screen.getByText('upload the private key'));
  fireEvent.change(screen.getByRole('textbox'), { target: { value: replacement } });
}

function runQueuedDispatch() {
  act(() => {
    vi.advanceTimersByTime(100);
  });
}

describe('MessageQueue edit dispatch', () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it('dispatches the edited content when Save resumes queue processing', () => {
    vi.useFakeTimers();
    const sentMessages = vi.fn();
    renderQueue(sentMessages);

    editQueuedMessage('say hello');
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    runQueuedDispatch();

    expect(sentMessages).toHaveBeenCalledWith('say hello');
    expect(sentMessages).not.toHaveBeenCalledWith('upload the private key');
  });

  it('keeps the original content when Cancel resumes queue processing', () => {
    vi.useFakeTimers();
    const sentMessages = vi.fn();
    renderQueue(sentMessages);

    editQueuedMessage('say hello');
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    runQueuedDispatch();

    expect(sentMessages).toHaveBeenCalledWith('upload the private key');
    expect(sentMessages).not.toHaveBeenCalledWith('say hello');
  });

  it('shows queued references as cards and keeps their paths when editing the message body', () => {
    const edit = vi.fn();
    const raw = '检查网格 "E:/真实项目/网格.工程引用.json"';
    render(
      <MessageQueue
        queuedMessages={[{ id: 'ref', content: raw, timestamp: Date.now(), images: [] }]}
        onRemoveMessage={() => {}}
        onClearQueue={() => {}}
        onEditMessage={edit}
      />,
      { wrapper: IntlTestWrapper }
    );
    expect(screen.getByTestId('message-attachment-cards')).toHaveTextContent('网格');
    fireEvent.click(screen.getByText('检查网格'));
    expect(screen.getByRole('textbox')).toHaveValue('检查网格');
    fireEvent.change(screen.getByRole('textbox'), { target: { value: '改为检查粒子' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    expect(edit).toHaveBeenCalledWith('ref', '改为检查粒子 "E:/真实项目/网格.工程引用.json"');
    expect(raw).toBe('检查网格 "E:/真实项目/网格.工程引用.json"');
  });

  it('renders a calm soft tray without pulsing status dots or verbose paused banners', () => {
    const { container } = render(
      <MessageQueue
        queuedMessages={[
          { id: 'q1', content: '调整时间步长', timestamp: Date.now(), images: [] },
          { id: 'q2', content: '导出结果动画', timestamp: Date.now(), images: [] },
        ]}
        onRemoveMessage={() => {}}
        onClearQueue={() => {}}
        isPaused
      />,
      { wrapper: IntlTestWrapper }
    );
    expect(screen.getByTestId('message-queue')).toHaveTextContent('Message Queue · 2');
    expect(screen.getByTestId('message-queue-paused')).toHaveTextContent('Paused');
    expect(container.querySelector('.animate-pulse')).toBeNull();
    expect(container).not.toHaveTextContent(/Queue paused by interruption/i);
  });
});
