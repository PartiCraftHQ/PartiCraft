import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { IntlTestWrapper } from '../i18n/test-utils';
import SessionActionsHeader, { formatShortSessionTitle } from './SessionActionsHeader';
import { acpExportSession, acpRenameSession } from '../acp/sessions';
import type { Session } from '../types/session';

vi.mock('../acp/sessions', async (importOriginal) => ({
  ...await importOriginal<typeof import('../acp/sessions')>(),
  acpRenameSession: vi.fn(),
  acpExportSession: vi.fn(),
}));
vi.mock('react-toastify', () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
const session = { id: 'rename-one', name: '原始对话', user_set_name: true } as Session;
const onSessionChange = vi.fn();
beforeEach(() => {
  vi.clearAllMocks();
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} });
  const measure = HTMLElement.prototype.getBoundingClientRect;
  vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
    if (this.hasAttribute('data-test-chat-pane')) return new window.DOMRect(340, 40, 420, 800);
    if (this.classList.contains('left-1/2')) return new window.DOMRect(460, 54, 180, 28);
    return measure.call(this);
  });
});
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });

it('removes a portaled rename when its conversation becomes hidden without reopening it on return', async () => {
  const user = userEvent.setup();
  const view = (active: boolean) => <div data-test-chat-pane><SessionActionsHeader session={session} active={active} onSessionChange={onSessionChange} /></div>;
  const rendered = render(view(true), { wrapper: IntlTestWrapper });
  await user.click(screen.getByRole('button', { name: 'Session actions' }));
  await user.click(screen.getByRole('menuitem', { name: 'Rename session' }));
  expect(await screen.findByRole('dialog')).toBeInTheDocument();
  rendered.rerender(view(false));
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  rendered.rerender(view(true));
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  expect(acpRenameSession).not.toHaveBeenCalled();
});

it('edits within the chat column, preserves the draft on save failure, then retries the real rename', async () => {
  vi.mocked(acpRenameSession).mockRejectedValueOnce(new Error('rename denied')).mockResolvedValueOnce();
  const user = userEvent.setup();
  render(<div data-test-chat-pane><SessionActionsHeader session={session} onSessionChange={onSessionChange} /></div>, { wrapper: IntlTestWrapper });
  await user.click(screen.getByRole('button', { name: 'Session actions' }));
  await user.click(screen.getByRole('menuitem', { name: 'Rename session' }));
  const dialog = await screen.findByRole('dialog');
  expect(dialog).toHaveStyle({ left: '356px', top: '90px', width: '388px', transform: 'none' });
  expect(document.querySelector('[data-slot="dialog-overlay"]')).toBeNull();
  fireEvent.focusIn(document.body);
  expect(dialog).toBeInTheDocument();
  const input = within(dialog).getByRole('textbox');
  fireEvent.change(input, { target: { value: '新的名称' } });
  await user.click(within(dialog).getByRole('button', { name: 'Save' }));
  await waitFor(() => expect(acpRenameSession).toHaveBeenCalledTimes(1));
  expect(input).toHaveValue('新的名称');
  expect(screen.getByRole('dialog')).toBeInTheDocument();
  await user.click(within(dialog).getByRole('button', { name: 'Save' }));
  await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
  expect(vi.mocked(acpRenameSession).mock.calls).toEqual([['rename-one', '新的名称'], ['rename-one', '新的名称']]);
  expect(onSessionChange).toHaveBeenCalledOnce();
});

it('keeps 22 CJK characters or 44 Latin characters before shortening the title', () => {
  const title = '模型'.repeat(11);
  expect(formatShortSessionTitle(title)).toBe(title);
  expect(formatShortSessionTitle(title + '，检查边界')).toBe(title);
  expect(formatShortSessionTitle(title + '图')).toBe(title.slice(0, 21) + '…');
  expect(formatShortSessionTitle('A'.repeat(44))).toBe('A'.repeat(44));
  expect(formatShortSessionTitle('A'.repeat(45))).toBe('A'.repeat(43) + '…');
});

it('shows concise short title, keeps only rename/duplicate/export items, and exports real markdown', async () => {
  const longSession = {
    id: 'export-one',
    name: '建模一个塑料水瓶，要有很多复杂的瓶身细节和logo，内部还要有水',
    user_set_name: false,
  } as Session;
  const showSaveDialog = vi.fn().mockResolvedValue({ canceled: false, filePath: 'C:/tmp/bottle.md' });
  const writeBinaryFile = vi.fn().mockResolvedValue(true);
  vi.mocked(acpExportSession).mockResolvedValue(
    JSON.stringify({
      conversation: [
        { role: 'user', content: [{ type: 'text', text: '帮我建一个塑料水瓶' }] },
        { role: 'assistant', content: [{ type: 'text', text: '已完成瓶身与水体建模。' }] },
      ],
    })
  );
  (window as unknown as Record<string, unknown>).electron = { showSaveDialog, writeBinaryFile };

  const user = userEvent.setup();
  render(
    <div data-test-chat-pane>
      <SessionActionsHeader session={longSession} onSessionChange={onSessionChange} />
    </div>,
    { wrapper: IntlTestWrapper }
  );

  const trigger = screen.getByRole('button', { name: 'Session actions' });
  expect(trigger).toHaveClass('min-h-8', 'py-1', 'px-3');
  expect(screen.getByTestId('session-short-title')).toHaveClass('text-sm', 'leading-5', 'font-medium', 'tracking-tight');
  expect(trigger.textContent).toBe('建模一个塑料水瓶');
  expect(trigger.getAttribute('title')).toBeNull();
  expect(trigger.getAttribute('data-tooltip')).toBe(longSession.name);
  expect(screen.queryByTestId('session-export-markdown-btn')).toBeNull();

  await user.click(trigger);
  const items = screen.getAllByRole('menuitem');
  expect(items).toHaveLength(3);
  expect(items.map((el) => el.textContent?.trim())).toEqual([
    'Rename session',
    'Duplicate session',
    'Export conversation',
  ]);
  expect(screen.queryByText(/Session JSON/i)).toBeNull();
  expect(screen.queryByText(/Model interactions/i)).toBeNull();

  await user.click(screen.getByRole('menuitem', { name: 'Export conversation' }));
  await waitFor(() => expect(writeBinaryFile).toHaveBeenCalledTimes(1));
  expect(showSaveDialog).toHaveBeenCalledTimes(1);
  const [savedPath, savedBytes] = writeBinaryFile.mock.calls[0];
  expect(savedPath).toBe('C:/tmp/bottle.md');
  const decoded = new TextDecoder().decode(savedBytes as Uint8Array);
  expect(decoded).toContain('帮我建一个塑料水瓶');
  expect(decoded).toContain('已完成瓶身与水体建模。');
});
