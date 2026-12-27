import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { IntlTestWrapper } from '../i18n/test-utils';
import { ChatState } from '../types/chatState';
import { InterruptedPythonBanner } from './InterruptedPythonBanner';

describe('InterruptedPythonBanner', () => {
  const pythonContinuation = vi.fn();

  beforeEach(() => {
    vi.clearAllMocks();
    Object.assign(window.electron, {
      jobs: {
        pythonContinuation,
      },
    });
  });

  it('shows non-automatic banner when interrupted task exists and submits once only on explicit click', async () => {
    const interruptedEvent = {
      task: 'python-' + 'b'.repeat(32),
      revision: 2,
      seq: 9,
      session: 'session-banner',
      status: 'completed',
      interrupted: true,
    };
    pythonContinuation.mockImplementation(async (cmd: { action: string }) => {
      if (cmd.action === 'scan_interrupted') return interruptedEvent;
      if (cmd.action === 'dismiss') return interruptedEvent;
      return undefined;
    });
    const onSubmitPrompt = vi.fn().mockResolvedValue(true);

    render(
      <IntlTestWrapper>
        <InterruptedPythonBanner
          sessionId="session-banner"
          isActiveSession
          chatState={ChatState.Idle}
          onSubmitPrompt={onSubmitPrompt}
        />
      </IntlTestWrapper>
    );

    const banner = await screen.findByTestId('interrupted-python-banner');
    expect(banner).toHaveTextContent('Background Python task finished');
    expect(banner).toHaveTextContent(`Task ${interruptedEvent.task} (${interruptedEvent.status}).`);
    expect(onSubmitPrompt).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: /Continue & summarize/i }));

    await waitFor(() => expect(onSubmitPrompt).toHaveBeenCalledTimes(1));
    expect(onSubmitPrompt.mock.calls[0][0]).toContain(interruptedEvent.task);
    expect(pythonContinuation).toHaveBeenCalledWith({ action: 'dismiss', event: interruptedEvent });
    await waitFor(() => expect(screen.queryByTestId('interrupted-python-banner')).toBeNull());
  });

  it('dismisses the pending interrupted banner without submitting a prompt', async () => {
    const interruptedEvent = {
      task: 'python-' + 'c'.repeat(32),
      revision: 1,
      seq: 4,
      session: 'session-dismiss',
      status: 'failed',
      interrupted: true,
    };
    pythonContinuation.mockImplementation(async (cmd: { action: string }) => {
      if (cmd.action === 'scan_interrupted') return interruptedEvent;
      if (cmd.action === 'dismiss') return interruptedEvent;
      return undefined;
    });
    const onSubmitPrompt = vi.fn();

    render(
      <IntlTestWrapper>
        <InterruptedPythonBanner
          sessionId="session-dismiss"
          isActiveSession
          chatState={ChatState.Idle}
          onSubmitPrompt={onSubmitPrompt}
        />
      </IntlTestWrapper>
    );

    await screen.findByTestId('interrupted-python-banner');
    fireEvent.click(screen.getByRole('button', { name: /Dismiss/i }));

    await waitFor(() => expect(screen.queryByTestId('interrupted-python-banner')).toBeNull());
    expect(onSubmitPrompt).not.toHaveBeenCalled();
    expect(pythonContinuation).toHaveBeenCalledWith({ action: 'dismiss', event: interruptedEvent });
  });
});
