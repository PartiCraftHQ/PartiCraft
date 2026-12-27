import type { DragEventHandler, ReactNode } from 'react';
import BaseChat from './BaseChat';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { AppEvents } from '../constants/events';
import { IntlTestWrapper } from '../i18n/test-utils';
import { ChatState } from '../types/chatState';
import { createUserMessage, type Message } from '../types/message';
import ChatInput from './ChatInput';

const alerts = vi.hoisted(() => ({ addAlert: vi.fn(), clearAlerts: vi.fn() }));
const attachments = vi.hoisted(() => ({
  path: vi.fn(),
  compress: vi.fn(),
  storeDraft: vi.fn(),
}));
const toastErrorMock = vi.hoisted(() => vi.fn());

vi.mock('../toasts', () => ({ toastError: toastErrorMock }));
vi.mock('../utils/fileAttachment', () => ({ getAttachmentPath: attachments.path }));
vi.mock('../utils/conversionUtils', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../utils/conversionUtils')>()),
  compressImageDataUrl: attachments.compress,
}));
vi.mock('../utils/draftImages', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../utils/draftImages')>()),
  encodeDraftImages: (items: unknown) => items,
  storeDraftImage: attachments.storeDraft,
}));
vi.mock('./alerts', () => ({
  AlertType: { Error: 'error', Warning: 'warning', Info: 'info' },
  useAlerts: () => alerts,
}));
vi.mock('./ModelAndProviderContext', () => ({
  useModelAndProvider: () => ({
    currentModel: 'configured-model',
    currentProvider: 'configured-provider',
    getCurrentModelAndProvider: async () => ({}),
  }),
}));
vi.mock('../workflow/useWorkflow', () => ({
  useWorkflow: () => ({ state: null }),
}));
vi.mock('../workflow/WorkflowControls', () => ({
  AutomationSelector: () => null,
  WorkflowDecisionCard: ({ busy }: { busy: boolean }) => (
    <button data-testid="decision" disabled={busy} />
  ),
  ReferenceChips: () => null,
}));
vi.mock('./settings/models/bottom_bar/ModelsBottomBar', () => ({ default: () => null }));
vi.mock('./bottom_menu/DirSwitcher', () => ({ DirSwitcher: () => null }));
vi.mock('./bottom_menu/BottomMenuExtensionSelection', () => ({
  BottomMenuExtensionSelection: () => null,
}));
vi.mock('./MentionPopover', () => ({ default: () => null }));
vi.mock('../hooks/useAudioRecorder', () => ({
  useAudioRecorder: () => ({ isEnabled: false, isRecording: false, isTranscribing: false }),
}));
vi.mock('../acp/providers', () => ({ acpGetProviderDetails: vi.fn() }));
vi.mock('../utils/canonical', () => ({ fetchCanonicalModelInfo: vi.fn() }));


const chat = vi.hoisted(() => ({
  session: { id: 'draft', name: '测试', working_dir: '/workspace' },
  messages: [] as Message[],
  chatState: 'idle',
  queueProcessingBlocked: false,
  handleSubmit: vi.fn(),
  updateSession: vi.fn(),
}));
vi.mock('../hooks/useChatSession', () => ({ useChatSession: () => chat }));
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
  type Props = { children: ReactNode; onDrop: DragEventHandler<HTMLDivElement> };
  return {
    ScrollArea: forwardRef<HTMLDivElement, Props>(({ children, onDrop }, ref) => (
      <div ref={ref} data-testid="outer" onDrop={onDrop}>{children}</div>
    )),
  };
});

const originalElectron = window.electron;
const stageAttachments = vi.fn();
const view = () => (
  <BaseChat sessionId="draft" isActiveSession setChat={vi.fn()} suppressEmptyState noAutoSubmit />
);
const png = (i = 0) => new File(['x'], `image${i}.png`, { type: 'image/png' });

describe('composer submission boundaries', () => {
  beforeEach(() => {
    chat.messages = [];
    chat.chatState = ChatState.Idle;
    chat.queueProcessingBlocked = false;
    chat.handleSubmit.mockReset().mockResolvedValue(false);
    stageAttachments.mockReset().mockResolvedValue(undefined);
    Object.assign(window, { electron: { ...originalElectron, workflow: { stageAttachments } } });
    toastErrorMock.mockReset();
    attachments.compress.mockReset().mockImplementation(async (raw: string) => raw);
    attachments.path.mockReset().mockImplementation(async (file: File) => `/workspace/${file.name}`);
    attachments.storeDraft
      .mockReset()
      .mockImplementation(async (_dataUrl: string, name: string) => `/drafts/${name}`);
    window.localStorage.clear();
    window.sessionStorage.clear();
    vi.stubGlobal(
      'ResizeObserver',
      class {
        observe() {}
        disconnect() {}
      }
    );
  });

  afterEach(() => {
    cleanup();
    Object.assign(window, { electron: originalElectron });
    vi.unstubAllGlobals();
  });


  it('docks a submission above the composer after its turn leaves the visible history', async () => {
    const toolCall = { status: 'success', value: { name: 'submit_job', arguments: {} } };
    const toolResult = { status: 'success', value: { structuredContent: { job_id: 'job-a' } } };
    chat.messages = [
      { ...createUserMessage(''), role: 'assistant', content: [{ type: 'toolRequest', id: '1', toolCall }] },
      { ...createUserMessage(''), content: [{ type: 'toolResponse', id: '1', toolResult }] },
      ...['one', 'two', 'three'].map(text => createUserMessage(text)),
    ];
    const detail = async () => ({ job_id: 'job-a', status: 'running', progress: 0.5 });
    Object.assign(window.electron, { jobs: { detail, subscribe: vi.fn() } });
    render(view(), { wrapper: IntlTestWrapper });
    const bar = await screen.findByTestId('chat-job-progress');
    fireEvent.click(screen.getByRole('button', { name: 'Load earlier messages' }));
    expect(screen.getByTestId('chat-job-progress')).toBe(bar);
    expect(screen.getByTestId('outer')).not.toContainElement(bar);
    expect(screen.getByTestId('chat-input').closest('.pc-composer')?.previousElementSibling).toContainElement(bar);
  });

  it('keeps text and images and revokes the exact grant when the session refuses a send', async () => {
    render(view(), { wrapper: IntlTestWrapper });
    const input = screen.getByTestId('chat-input');
    fireEvent.change(input, { target: { value: 'still here' } });
    await act(async () => {
      fireEvent.drop(screen.getByTestId('outer'), {
        dataTransfer: { files: [new File(['s'], 'file.step'), png()] },
      });
    });
    await waitFor(() => expect(attachments.storeDraft).toHaveBeenCalledTimes(1));
    const send = () => fireEvent.submit(input.closest('form')!);
    send();
    await waitFor(() => expect(stageAttachments).toHaveBeenCalledTimes(2));
    const first = stageAttachments.mock.calls[0][0];
    expect(first).toMatchObject({
      sessionId: 'draft', directory: '/workspace', paths: ['/workspace/file.step'], token: expect.any(String),
    });
    expect(stageAttachments.mock.calls[1][0]).toEqual({ ...first, revoke: true, paths: [] });
    expect(input).toHaveValue('still here');
    send();
    await waitFor(() => expect(chat.handleSubmit).toHaveBeenCalledTimes(2));
    expect(chat.handleSubmit.mock.calls[1][0].images).toHaveLength(1);
  });

  it('carries a welcome draft to empty projects and restores occupied projects intact', async () => {
    const readStoredAttachmentImage = vi.fn().mockResolvedValue({ dataUrl: 'data:image/png;base64,eA==' });
    Object.assign(window.electron, { readStoredAttachmentImage });
    const draftRef = { current: '' };
    const composer = (workingDir: string) => (
      <ChatInput sessionId={null} workingDir={workingDir} draftRef={draftRef}
        handleSubmit={chat.handleSubmit} chatState={ChatState.Idle} hasActiveRun={false}
        setView={vi.fn()} />
    );
    const { rerender } = render(composer('/occupied'), { wrapper: IntlTestWrapper });
    const input = screen.getByTestId('chat-input');
    fireEvent.change(input, { target: { value: 'saved' } });
    rerender(composer('/empty'));
    fireEvent.change(input, { target: { value: '' } });
    rerender(composer('/temporary'));
    fireEvent.change(input, { target: { value: 'model' } });
    fireEvent.paste(input, { clipboardData: { files: [], getData: () => 'part\n'.repeat(600) } });
    fireEvent.paste(input, { clipboardData: { files: [png()], getData: () => '' } });
    await waitFor(() => expect(attachments.storeDraft).toHaveBeenCalledOnce());
    rerender(composer('/empty'));
    expect(input).toHaveValue('model');
    expect(draftRef.current).toBe('model');
    expect(screen.getByTestId('pasted-text-chip')).toBeVisible();
    expect(await screen.findByAltText(/Pasted image/)).toBeVisible();
    rerender(composer('/occupied'));
    expect(input).toHaveValue('saved');
    expect(draftRef.current).toBe('saved');
    expect(screen.queryByTestId('pasted-text-chip')).toBeNull();
    expect(screen.queryByAltText(/Pasted image/)).toBeNull();
    rerender(composer('/empty'));
    expect(input).toHaveValue('model');
    expect(screen.getByTestId('pasted-text-chip')).toBeVisible();
    expect(await screen.findByAltText(/Pasted image/)).toBeVisible();
    expect(readStoredAttachmentImage).toHaveBeenCalledWith(expect.stringContaining('/drafts/'));
  });

  it('binds a welcome-screen file only to its newly created conversation', async () => {
    const submit = vi.fn(async (input: { images: unknown[] }) => {
      for (const [sessionId, images] of [['unrelated', []], ['created', input.images]]) {
        window.dispatchEvent(new CustomEvent(AppEvents.ADD_ACTIVE_SESSION, {
          detail: { sessionId, initialMessage: { images } },
        }));
      }
      return true;
    });
    render(
      <ChatInput sessionId={null} workingDir="/welcome" handleSubmit={submit}
        chatState={ChatState.Idle} hasActiveRun={false} setView={vi.fn()}
        droppedFiles={[{ id: 'yaml', name: 'case.yaml', path: '/external/case.yaml',
          type: 'text/yaml', isImage: false, isLoading: false }]} />,
      { wrapper: IntlTestWrapper }
    );
    const input = screen.getByTestId('chat-input');
    fireEvent.change(input, { target: { value: '导入' } });
    await act(async () => { fireEvent.submit(input.closest('form')!); });
    expect(stageAttachments).toHaveBeenCalledOnce();
    const grant = stageAttachments.mock.calls[0][0];
    expect(grant).toMatchObject({
      directory: undefined, sessionId: 'created', paths: ['/external/case.yaml'],
    });
    window.dispatchEvent(new CustomEvent(AppEvents.SESSION_PROMPT_FINISHED, {
      detail: { sessionId: 'created' },
    }));
    expect(stageAttachments).toHaveBeenLastCalledWith({ ...grant, paths: [], revoke: true });
  });

  it('blocks decisions while cancellation is pending', () => {
    chat.queueProcessingBlocked = true;
    const { rerender } = render(view(), { wrapper: IntlTestWrapper });
    expect(screen.getByTestId('decision')).toBeDisabled();
    chat.queueProcessingBlocked = false;
    rerender(view());
    expect(screen.getByTestId('decision')).toBeEnabled();
  });

  it('counts inner images before accepting a drop in the conversation', async () => {
    const { container } = render(view(), { wrapper: IntlTestWrapper });
    const inner = container.querySelector('[data-drop-zone="true"]')!;
    await act(async () => {
      fireEvent.drop(inner, { dataTransfer: { files: [png()] } });
    });
    await waitFor(() => expect(attachments.storeDraft).toHaveBeenCalledTimes(1));
    await act(async () => {
      fireEvent.drop(screen.getByTestId('outer'), {
        dataTransfer: { files: Array.from({ length: 10 }, (_, i) => png(i + 1)) },
      });
    });
    expect(screen.getByText(/10.*1/)).toBeInTheDocument();
    expect(attachments.compress).toHaveBeenCalledTimes(1);
  });

  it('accepts Tab only after both composition signals clear', () => {
    render(
      <ChatInput sessionId={null} workingDir="/workspace" handleSubmit={chat.handleSubmit}
        chatState={ChatState.Idle} hasActiveRun={false} setView={vi.fn()} welcomePrompts={['示例']} />,
      { wrapper: IntlTestWrapper }
    );
    const input = screen.getByTestId('chat-input');
    fireEvent.keyDown(input, { key: 'Tab', isComposing: true });
    expect(input).toHaveValue('');
    fireEvent.keyDown(input, { key: 'Tab', keyCode: 229 });
    expect(input).toHaveValue('');
    fireEvent.keyDown(input, { key: 'Tab' });
    expect(input).toHaveValue('示例');
  });
});
