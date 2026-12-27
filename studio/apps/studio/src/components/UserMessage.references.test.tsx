import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { IntlTestWrapper } from '../i18n/test-utils';
import { createUserMessage } from '../types/message';
import UserMessage from './UserMessage';

vi.mock('./MarkdownContent', () => ({
  default: ({ content }: { content: string }) => <div>{content}</div>,
}));
vi.mock('./MessageCopyLink', () => ({
  default: ({ text }: { text: string }) => <span data-testid="copied-original">{text}</span>,
}));

describe('sent reference attachment presentation', () => {
  it('shows whether a current-turn instruction was received, applied or left unapplied', () => {
    const message = createUserMessage('保留当前轴线');
    const view = (status: 'accepted' | 'applied' | 'notApplied') => (
      <UserMessage message={{ ...message, metadata: { ...message.metadata, steer: true, steerStatus: status } }} />
    );
    const { rerender } = render(view('accepted'), { wrapper: IntlTestWrapper });
    expect(screen.getByRole('status')).toHaveTextContent('Waiting for a safe point to apply.');
    rerender(view('applied'));
    expect(screen.getByRole('status')).toHaveTextContent('Applied to this turn');
    rerender(view('notApplied'));
    expect(screen.getByRole('status')).toHaveTextContent('Turn ended before this instruction was applied');
  });

  it('shows an actual reference attachment card while preserving the full original message for copying', () => {
    const text = '请检查 "E:/项目 空间/网格.工程引用.json"';
    const message = createUserMessage(text);
    const before = JSON.stringify(message);
    render(<UserMessage message={message} />, { wrapper: IntlTestWrapper });
    expect(screen.getByTestId('message-attachment-cards')).toHaveTextContent('网格');
    expect(screen.getByTestId('message-attachment-cards')).toHaveTextContent('工程引用');
    expect(screen.getByTestId('copied-original')).toHaveTextContent(text);
    expect(JSON.stringify(message)).toBe(before);
  });

  it('presents old reference sentences as cards without rewriting stored message bytes', () => {
    const message = createUserMessage('请检查\n引用结果中的 水体末帧：');
    const before = JSON.stringify(message);
    render(<UserMessage message={message} />, { wrapper: IntlTestWrapper });
    expect(screen.getByTestId('message-attachment-cards')).toHaveTextContent('水体末帧');
    expect(screen.getByTestId('message-attachment-cards')).toHaveTextContent('结果引用');
    expect(JSON.stringify(message)).toBe(before);
  });

  it('edits only the user body while retaining the real attachment source path', () => {
    const update = vi.fn();
    const text = '请检查 "E:/项目 空间/孔.模型引用.json"';
    render(<UserMessage message={createUserMessage(text)} onMessageUpdate={update} />, {
      wrapper: IntlTestWrapper,
    });
    fireEvent.click(screen.getByRole('button', { name: /^Edit message:/ }));
    expect(screen.getByRole('textbox')).toHaveValue('请检查');
    expect(screen.getByTestId('message-attachment-cards')).toHaveTextContent('孔');
    expect(screen.queryByText(/updates this session/i)).toBeNull();
    expect(screen.queryByText(/creates a new session/i)).toBeNull();
    expect(screen.getByRole('button', { name: 'Cancel editing' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Fork session with edited message' })).toBeInTheDocument();
    fireEvent.change(screen.getByRole('textbox'), { target: { value: '请增大孔径' } });
    fireEvent.click(screen.getByRole('button', { name: 'Edit message in place' }));
    expect(update).toHaveBeenCalledWith(
      expect.any(String),
      '请增大孔径 "E:/项目 空间/孔.模型引用.json"',
      'edit',
      []
    );
  });

  it('never logs plaintext message content or keystrokes via window.electron.logInfo while editing', () => {
    const logSpy = vi.spyOn(window.electron, 'logInfo').mockImplementation(() => {});
    try {
      render(<UserMessage message={createUserMessage('机密岩土算例参数')} onMessageUpdate={vi.fn()} />, {
        wrapper: IntlTestWrapper,
      });
      fireEvent.click(screen.getByRole('button', { name: /^Edit message:/ }));
      const box = screen.getByRole('textbox');
      fireEvent.change(box, { target: { value: '机密岩土算例参数 含水率15%' } });
      fireEvent.keyDown(box, { key: 'a' });
      fireEvent.keyDown(box, { key: 'Enter', ctrlKey: true });

      const loggedTexts = logSpy.mock.calls.map((args) => args.map(String).join(' ')).join('\n');
      expect(loggedTexts).not.toContain('机密岩土算例参数');
      expect(loggedTexts).not.toContain('Content changed:');
      expect(loggedTexts).not.toContain('Key pressed:');
    } finally {
      logSpy.mockRestore();
    }
  });
});
