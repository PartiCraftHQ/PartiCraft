import type { ContentBlock as AcpContentBlock } from '@agentclientprotocol/sdk';
import { Buffer } from 'node:buffer';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { acpChatSessionActions } from '../acp/chatSessionStore';
import { IntlTestWrapper } from '../i18n/test-utils';
import { ProjectFileSessionVisibleContext } from '../projects/ProjectFileContext';
import ToolCallWithResponse from './ToolCallWithResponse';

const sessions = new Set<string>();
let sequence = 0;

function wav(sample = 0) {
  const bytes = Buffer.alloc(46);
  bytes.write('RIFF');
  bytes.writeUInt32LE(38, 4);
  bytes.write('WAVEfmt ', 8);
  bytes.writeUInt32LE(16, 16);
  bytes.writeUInt16LE(1, 20);
  bytes.writeUInt16LE(1, 22);
  bytes.writeUInt32LE(8000, 24);
  bytes.writeUInt32LE(16000, 28);
  bytes.writeUInt16LE(2, 32);
  bytes.writeUInt16LE(16, 34);
  bytes.write('data', 36);
  bytes.writeUInt32LE(2, 40);
  bytes.writeInt16LE(sample, 44);
  return bytes.toString('base64');
}

function audio(sample = 0): AcpContentBlock {
  return {
    type: 'audio',
    data: wav(sample),
    mimeType: 'audio/wav',
    _meta: { qa_fixture: true, source: 'self-generated one-sample PCM' },
  };
}

function protocolResult(content: AcpContentBlock[], failed = false) {
  const sessionId = `audio-content-${++sequence}`;
  const toolCallId = `audio-tool-${sequence}`;
  sessions.add(sessionId);
  acpChatSessionActions.applyAcpSessionNotification({
    sessionId,
    update: {
      sessionUpdate: 'tool_call',
      toolCallId,
      title: 'Generic tool',
      status: 'in_progress',
    },
  });
  const notification = {
    sessionId,
    update: {
      sessionUpdate: 'tool_call_update' as const,
      toolCallId,
      status: failed ? ('failed' as const) : ('completed' as const),
      content: content.map((block) => ({ type: 'content' as const, content: block })),
    },
  };
  const original = JSON.stringify(notification);
  const snapshot = acpChatSessionActions.applyAcpSessionNotification(notification);
  const blocks = snapshot.messages.flatMap((message) => message.content);
  const request = blocks.find((block) => block.type === 'toolRequest');
  const response = blocks.find((block) => block.type === 'toolResponse');
  if (!request || !response || response.toolResult.status !== 'success')
    throw new Error('Actual ACP conversion did not produce its request and result');
  const value = response.toolResult.value;
  if (!value || typeof value !== 'object' || !('content' in value))
    throw new Error('Actual converted result is missing content');
  expect(value.content).toEqual(content);
  expect(JSON.stringify(notification)).toBe(original);
  return { request, response };
}

function resultUi(result: ReturnType<typeof protocolResult>, visible = true) {
  return (
    <ProjectFileSessionVisibleContext.Provider value={visible}>
      <ToolCallWithResponse
        toolRequest={result.request}
        toolResponse={result.response}
        isCancelledMessage={false}
        isPendingApproval={false}
      />
    </ProjectFileSessionVisibleContext.Provider>
  );
}

function openActivity() {
  const activity = screen.getByRole('button', { name: /Run tool/ });
  expect(activity).toHaveAttribute('aria-expanded', 'false');
  fireEvent.click(activity);
  expect(activity).toHaveAttribute('aria-expanded', 'true');
  return activity;
}

beforeEach(() => {
  vi.mocked(window.electron.getSetting).mockResolvedValue('detailed');
  vi.spyOn(window.HTMLMediaElement.prototype, 'pause').mockImplementation(() => undefined);
  vi.spyOn(window.HTMLMediaElement.prototype, 'load').mockImplementation(() => undefined);
  vi.spyOn(window.HTMLMediaElement.prototype, 'play').mockResolvedValue(undefined);
});

afterEach(() => {
  cleanup();
  for (const sessionId of sessions) acpChatSessionActions.deleteSnapshot(sessionId);
  sessions.clear();
  vi.restoreAllMocks();
});

describe('standard ACP audio content in production tool output', () => {
  it.each([false, true])(
    'renders native playback controls for failed=%s without autoplay',
    async (failed) => {
      const { container } = render(resultUi(protocolResult([audio()], failed)), {
        wrapper: IntlTestWrapper,
      });
      expect(container.querySelector('audio')).toBeNull();
      openActivity();
      await waitFor(() => expect(container.querySelectorAll('audio')).toHaveLength(1));
      const element = container.querySelector('audio')!;
      expect(element.controls).toBe(true);
      expect(element.preload).toBe('none');
      expect(element.autoplay).toBe(false);
      expect(element.getAttribute('src')).toBe(`data:audio/wav;base64,${wav()}`);
      expect(screen.queryByTestId('work-tool-status')).not.toBeInTheDocument();
      expect(container.querySelector(`[data-outcome="${failed ? 'error' : 'success'}"]`)).toBeInTheDocument();
      // Playback is a readable result, available before the optional raw fields.
      expect(screen.queryByTestId('tool-technical-details')).not.toBeInTheDocument();
      fireEvent.click(screen.getByRole('button', { name: 'Technical details' }));
      expect(container.querySelectorAll('audio')).toHaveLength(1);
      fireEvent.click(screen.getByRole('button', { name: 'Technical details' }));
      expect(container.querySelector('audio')).toBe(element);
      expect(window.HTMLMediaElement.prototype.play).not.toHaveBeenCalled();
    }
  );

  it('retains user/default audio and omits assistant-only and empty-audience audio before DOM creation', async () => {
    const { container } = render(
      resultUi(
        protocolResult([
          { ...audio(1), annotations: { audience: ['assistant'] } },
          { ...audio(2), annotations: { audience: [] } },
          { ...audio(3), annotations: { audience: ['user'] } },
          audio(4),
        ])
      ),
      { wrapper: IntlTestWrapper }
    );
    openActivity();
    await waitFor(() => expect(container.querySelectorAll('audio')).toHaveLength(2));
    const sources = [...container.querySelectorAll('audio')].map((element) =>
      element.getAttribute('src')
    );
    expect(sources).toEqual([`data:audio/wav;base64,${wav(3)}`, `data:audio/wav;base64,${wav(4)}`]);
    expect(container.innerHTML).not.toContain(wav(1));
    expect(container.innerHTML).not.toContain(wav(2));
  });

  it('shows a real playback failure without logging or printing the encoded payload', async () => {
    const { container } = render(resultUi(protocolResult([audio()])), { wrapper: IntlTestWrapper });
    openActivity();
    await waitFor(() => expect(container.querySelector('audio')).not.toBeNull());
    fireEvent.error(container.querySelector('audio')!);
    expect(await screen.findByRole('alert')).toHaveTextContent('This audio could not be played.');
    expect(container.textContent).not.toContain(wav());
  });

  it('pauses and releases its source on unmount', async () => {
    const { container, unmount } = render(resultUi(protocolResult([audio()])), {
      wrapper: IntlTestWrapper,
    });
    openActivity();
    await waitFor(() => expect(container.querySelector('audio')).not.toBeNull());
    const element = container.querySelector('audio')!;
    unmount();
    expect(element.getAttribute('src')).toBeNull();
    expect(window.HTMLMediaElement.prototype.pause).toHaveBeenCalledTimes(1);
    expect(window.HTMLMediaElement.prototype.load).toHaveBeenCalledTimes(1);
  });

  it('pauses a still-mounted hidden conversation and never resumes without user playback', async () => {
    const result = protocolResult([audio()]);
    const { container, rerender } = render(resultUi(result), { wrapper: IntlTestWrapper });
    openActivity();
    await waitFor(() => expect(container.querySelector('audio')).not.toBeNull());
    const element = container.querySelector('audio')!;
    rerender(resultUi(result, false));
    expect(container.querySelector('audio')).toBe(element);
    expect(window.HTMLMediaElement.prototype.pause).toHaveBeenCalledTimes(1);
    rerender(resultUi(result, true));
    expect(element.getAttribute('src')).toBe(`data:audio/wav;base64,${wav()}`);
    expect(window.HTMLMediaElement.prototype.play).not.toHaveBeenCalled();
  });

  it('releases collapsed activity output and reopens it without autoplay', async () => {
    const { container } = render(resultUi(protocolResult([audio()])), { wrapper: IntlTestWrapper });
    const activity = openActivity();
    await waitFor(() => expect(container.querySelector('audio')).not.toBeNull());
    const old = container.querySelector('audio')!;
    fireEvent.click(activity);
    expect(activity).toHaveAttribute('aria-expanded', 'false');
    expect(container.querySelector('audio')).toBeNull();
    expect(old.getAttribute('src')).toBeNull();
    expect(window.HTMLMediaElement.prototype.pause).toHaveBeenCalledTimes(1);
    fireEvent.click(activity);
    expect(activity).toHaveAttribute('aria-expanded', 'true');
    const current = container.querySelector('audio')!;
    expect(current).not.toBe(old);
    expect(current.getAttribute('src')).toBe(`data:audio/wav;base64,${wav()}`);
    expect(window.HTMLMediaElement.prototype.play).not.toHaveBeenCalled();
  });

  it('replaces the media source safely after an existing result and clears the old playback error', async () => {
    const first = protocolResult([audio(1)]);
    const last = protocolResult([audio(2)]);
    const { container, rerender } = render(resultUi(first), { wrapper: IntlTestWrapper });
    openActivity();
    await waitFor(() => expect(container.querySelector('audio')).not.toBeNull());
    fireEvent.error(container.querySelector('audio')!);
    expect(await screen.findByRole('alert')).toBeVisible();
    rerender(resultUi(last));
    await waitFor(() =>
      expect(container.querySelector('audio')?.getAttribute('src')).toBe(
        `data:audio/wav;base64,${wav(2)}`
      )
    );
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(window.HTMLMediaElement.prototype.pause).toHaveBeenCalledTimes(1);
    expect(window.HTMLMediaElement.prototype.play).not.toHaveBeenCalled();
  });
});
