import { describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { createMemoryRouter, RouterProvider } from 'react-router';
import { IntlTestWrapper } from '../i18n/test-utils';
import ChatSessionsContainer from './ChatSessionsContainer';
import ImagePreview from './ImagePreview';

vi.mock('../acp/acpConnection', () => ({ subscribeToAcpRecovery: () => () => {} }));
vi.mock('../acp/chatSessionController', () => ({
  acpChatSessionController: { restoreSession: vi.fn() },
}));
vi.mock('./BaseChat', async () => {
  const { default: Preview } = await import('./ImagePreview');
  return {
    default: ({ sessionId }: { sessionId: string }) => (
      <Preview src={`https://example.test/${sessionId}.png`} alt={`Image ${sessionId}`} />
    ),
  };
});

describe('image preview conversation lifecycle', () => {
  it('closes only the old portal while keeping both conversations mounted and allowing the new one to open', async () => {
    const router = createMemoryRouter(
      [
        {
          path: '/',
          element: (
            <ChatSessionsContainer
              setChat={vi.fn()}
              activeSessions={[{ sessionId: 'a' }, { sessionId: 'b' }]}
            />
          ),
        },
      ],
      { initialEntries: ['/?resumeSessionId=a'] }
    );
    const { container } = render(<RouterProvider router={router} />, { wrapper: IntlTestWrapper });
    fireEvent.click(container.querySelector('[data-session-id="a"] button')!);
    expect(screen.getByRole('dialog')).toHaveAccessibleName('Image a');
    await act(async () => {
      await router.navigate('/?resumeSessionId=b');
    });
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(container.querySelector('[data-session-id="a"]')).toHaveClass('hidden');
    expect(container.querySelectorAll('[data-session-id]')).toHaveLength(2);
    fireEvent.click(container.querySelector('[data-session-id="b"] button')!);
    expect(screen.getByRole('dialog')).toHaveAccessibleName('Image b');
    await act(async () => {
      await router.navigate('/?resumeSessionId=a');
    });
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(container.querySelectorAll('[data-session-id]')).toHaveLength(2);
  });

  it('closes when preview identity changes and does not reopen an old image on return', () => {
    const { rerender } = render(<ImagePreview src="https://example.test/one.png" alt="One" />, {
      wrapper: IntlTestWrapper,
    });
    fireEvent.click(screen.getByRole('button', { name: 'View full-size image' }));
    expect(screen.getByRole('dialog')).toHaveAccessibleName('One');
    rerender(<ImagePreview src="https://example.test/two.png" alt="Two" />);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    rerender(<ImagePreview src="https://example.test/one.png" alt="One" />);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });
});
