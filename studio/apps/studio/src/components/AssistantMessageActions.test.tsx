import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { AssistantMessageActions } from './AssistantMessageActions';
import { IntlTestWrapper } from '../i18n/test-utils';
import { acpForkSession } from '../acp/sessions';
import { AppEvents } from '../constants/events';
vi.mock('../acp/sessions', () => ({ acpForkSession: vi.fn() }));
it('copies visible text and branches through the chosen reply without resubmitting the old request', async () => {
  vi.mocked(acpForkSession).mockResolvedValue('branch-session');
  const listener = vi.fn();
  window.addEventListener(AppEvents.SESSION_FORKED, listener);
  render(
    <AssistantMessageActions
      sessionId="original"
      messageId="reply-3"
      text="Completed reply"
      contentRef={{ current: null }}
    />,
    { wrapper: IntlTestWrapper }
  );
  fireEvent.click(screen.getByRole('button', { name: 'Copy' }));
  await waitFor(() =>
    expect(navigator.clipboard.writeText).toHaveBeenCalledWith('Completed reply')
  );
  fireEvent.click(screen.getByRole('button', { name: 'Branch from here' }));
  await waitFor(() => expect(listener).toHaveBeenCalledOnce());
  expect(acpForkSession).toHaveBeenCalledWith('original', undefined, 'reply-3');
  expect((listener.mock.calls[0][0] as CustomEvent).detail).toMatchObject({
    sourceSessionId: 'original',
    newSessionId: 'branch-session',
    shouldStartAgent: false,
    editedMessage: '',
  });
  window.removeEventListener(AppEvents.SESSION_FORKED, listener);
});
