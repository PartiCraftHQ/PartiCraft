import type { ComponentProps } from 'react';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi, type Mock } from 'vitest';
import type {
  NativeEngineeringReference,
  NativeGeometryReference,
  NativeResultReference,
} from '../geometry/types';
import { IntlTestWrapper } from '../i18n/test-utils';
import { ChatState } from '../types/chatState';
import ChatInput from './ChatInput';
import MarkdownContent from './MarkdownContent';
import { malformedMagnitudeTable } from './__fixtures__/markdownMagnitudeTable';
import { confirmSessionLifecycleCreated } from '../acp/sessionLifecycle';
import { chatDraftKey, clearSessionDrafts } from '../utils/chatDraftStorage';
import {
  resetUiAppearancePreferencesForTests,
  setUiAppearancePreferencesMemory,
} from '../utils/uiPreferences';

// Keep the actual composer, textarea, draft state and send handler. Unrelated
// model/solver/voice controls do not participate in native reference insertion.
const alerts = vi.hoisted(() => ({ addAlert: vi.fn(), clearAlerts: vi.fn() }));
const attachments = vi.hoisted(() => ({ path: vi.fn(), compress: vi.fn() }));
const submissionErrors = vi.hoisted(() => vi.fn());
vi.mock('../toasts', () => ({ toastError: submissionErrors }));
const workflowState = vi.hoisted(() => ({
  current: null as null | { references: import('../workflow/types').GeometryReference[] },
}));
vi.mock('../utils/fileAttachment', () => ({ getAttachmentPath: attachments.path }));
vi.mock('../utils/conversionUtils', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../utils/conversionUtils')>()),
  compressImageDataUrl: attachments.compress,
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
  useWorkflow: () => ({ state: workflowState.current }),
}));
vi.mock('../workflow/WorkflowControls', () => ({
  AutomationSelector: () => null,
  WorkflowDecisionCard: () => null,
  ReferenceChips: () => null,
}));
vi.mock('../compute/SolverSelector', () => ({ SolverSelector: () => null }));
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

const directory = '/project/current';
const originalWorkflow = window.electron.workflow;
const engineeringReference = (node: string, label: string): NativeEngineeringReference => ({
  id: `ref-${node}`,
  provider: 'native',
  kind: 'engineering',
  node_id: node,
  label,
  revision: 7,
  engineering_revision: 12,
  created_at: 123,
  job_id: 'real-job',
  source: { job_id: 'real-job', snapshot: 'immutable-source' },
  detail: { freshness: 'current' },
});

beforeEach(() => {
  window.electron.workflow = { ...originalWorkflow, stageAttachments: vi.fn().mockResolvedValue(undefined) } as typeof originalWorkflow;
  submissionErrors.mockReset();
  workflowState.current = null;
  attachments.compress.mockReset().mockImplementation(async (value: string) => value);
  attachments.path
    .mockReset()
    .mockImplementation(async (file: File) => `/attachments/${file.name}`);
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

describe('file picker attachments in the real chat composer', () => {
  it('retains the other selected files when one file cannot be read', async () => {
    attachments.path.mockRejectedValueOnce(new Error('Selected file cannot be read'));
    const { container, handleSubmit } = composer('按有效附件继续');
    fireEvent.change(container.querySelector('input[type="file"]')!, {
      target: { files: [new File(['bad'], '不可读.step'), new File(['card'], '条件.txt')] },
    });
    await screen.findByText('条件.txt');
    await waitFor(() => expect(screen.getByRole('button', { name: 'Send' })).toBeEnabled());
    fireEvent.click(screen.getByRole('button', { name: 'Send' }));
    await waitFor(() => expect(handleSubmit).toHaveBeenCalledOnce());
    expect(handleSubmit.mock.calls[0][0].msg).toContain('/attachments/条件.txt');
    expect(handleSubmit.mock.calls[0][0].msg).not.toContain('/attachments/不可读.step');
  });

  it('clears image loading after compression fails instead of blocking the composer forever', async () => {
    attachments.compress.mockRejectedValueOnce(new Error('Image cannot be decoded'));
    const { container } = composer('保留说明');
    fireEvent.change(container.querySelector('input[type="file"]')!, {
      target: { files: [new File(['bad image'], '坏图.png', { type: 'image/png' })] },
    });
    await waitFor(() => expect(attachments.compress).toHaveBeenCalledOnce());
    await waitFor(() => expect(screen.getByRole('button', { name: 'Send' })).toBeEnabled());
    expect(screen.getByText('Failed to read image file')).toBeInTheDocument();
  });

  it('retains and sends both the model and its conditions from one file selection', async () => {
    const { container, handleSubmit } = composer('按附件准备');
    const picker = container.querySelector('input[type="file"]') as HTMLInputElement;
    expect(picker.multiple).toBe(true);
    fireEvent.change(picker, {
      target: { files: [new File(['cad'], '模型.step'), new File(['card'], '条件.txt')] },
    });
    await screen.findByText('模型.step');
    await screen.findByText('条件.txt');
    await waitFor(() => expect(screen.getByRole('button', { name: 'Send' })).toBeEnabled());
    fireEvent.click(screen.getByRole('button', { name: 'Send' }));
    await waitFor(() => expect(handleSubmit).toHaveBeenCalledOnce());
    const sent = handleSubmit.mock.calls[0][0];
    expect(sent.msg).toContain('/attachments/模型.step');
    expect(sent.msg).toContain('/attachments/条件.txt');
    expect(sent.images).toEqual([]);
  });

  it('keeps keyboard submission pending until every selected file is ready', async () => {
    let finish!: (path: string) => void;
    attachments.path.mockImplementationOnce(
      () => new Promise<string>((resolve) => (finish = resolve))
    );
    const { container, input, handleSubmit } = composer('全部附件一起发送');
    const picker = container.querySelector('input[type="file"]') as HTMLInputElement;
    fireEvent.change(picker, {
      target: { files: [new File(['cad'], '模型.step'), new File(['card'], '条件.txt')] },
    });
    expect(screen.getByRole('button', { name: /Processing dropped files|Send/ })).toBeDisabled();
    fireEvent.keyDown(input, { key: 'Enter' });
    expect(handleSubmit).not.toHaveBeenCalled();
    await act(async () => finish('/attachments/模型.step'));
    await screen.findByText('条件.txt');
    await waitFor(() => expect(screen.getByRole('button', { name: 'Send' })).toBeEnabled());
    fireEvent.keyDown(input, { key: 'Enter' });
    await waitFor(() => expect(handleSubmit).toHaveBeenCalledOnce());
    expect(handleSubmit.mock.calls[0][0].msg).toContain('/attachments/条件.txt');
  });
});

afterEach(() => {
  window.electron.workflow = originalWorkflow;
  resetUiAppearancePreferencesForTests();
  vi.unstubAllGlobals();
});

describe('Tab navigation after a native model receipt', () => {
  const metadata = { userVisible: true, agentVisible: true };
  const messages: import('../types/message').Message[] = [
    { id: 'q', role: 'user', created: 1, metadata, content: [{ type: 'text', text: '准备模型' }] },
    {
      id: 'request',
      role: 'assistant',
      created: 2,
      metadata,
      content: [
        {
          type: 'toolRequest',
          id: 'cad',
          toolCall: {
            status: 'success',
            value: { name: 'mpm-solver-api__run_native_geometry', arguments: {} },
          },
        },
      ],
    },
    {
      id: 'receipt',
      role: 'user',
      created: 2,
      metadata,
      content: [
        {
          type: 'toolResponse',
          id: 'cad',
          toolResult: {
            status: 'success',
            value: { content: [], structuredContent: { status: 'completed' } },
          },
        },
      ],
    },
    {
      id: 'done',
      role: 'assistant',
      created: 3,
      metadata: { ...metadata, messageChannel: 'final' },
      content: [{ type: 'text', text: '完成' }],
    },
  ];
  it('leaves Tab and Shift+Tab available for normal focus navigation', () => {
    const { input, handleSubmit } = composer('', { messages });
    fireEvent.focus(input);
    expect(screen.queryByTestId('composer-suggestion')).not.toBeInTheDocument();
    expect(fireEvent.keyDown(input, { key: 'Tab' })).toBe(true);
    expect(fireEvent.keyDown(input, { key: 'Tab', shiftKey: true })).toBe(true);
    expect(input).toHaveValue('');
    expect(handleSubmit).not.toHaveBeenCalled();
  });
});

function composer(initialValue = '', options: Partial<ComponentProps<typeof ChatInput>> = {}) {
  const handleSubmit = vi.fn();
  const draftRef = { current: initialValue };
  const props: ComponentProps<typeof ChatInput> = {
    sessionId: 'active-session',
    workingDir: directory,
    chatState: ChatState.Idle,
    hasActiveRun: false,
    setView: vi.fn(),
    ...options,
    handleSubmit,
    draftRef,
  };
  const result = render(<ChatInput {...props} />, { wrapper: IntlTestWrapper });
  return { ...result, props, handleSubmit, draftRef, input: screen.getByTestId('chat-input') };
}

describe('stopping a response while preserving the real composer draft', () => {
  it('queues follow-ups quietly by default (busySendMode=queue) without interrupting, and auto-sends once idle', async () => {
    const steer = vi.fn().mockResolvedValue(true);
    const onStop = vi.fn();
    const { input, props, rerender, handleSubmit } = composer('等这轮结束后再画网格', {
      chatState: ChatState.Streaming,
      hasActiveRun: true,
      onSteerQueuedMessage: steer,
      onStop,
    });

    fireEvent.keyDown(input, { key: 'Enter' });
    expect(input).toHaveValue('');
    expect(screen.getByText('等这轮结束后再画网格')).toBeInTheDocument();
    expect(steer).not.toHaveBeenCalled();
    expect(onStop).not.toHaveBeenCalled();
    expect(handleSubmit).not.toHaveBeenCalled();

    rerender(<ChatInput {...props} chatState={ChatState.Idle} hasActiveRun={false} />);
    await waitFor(() =>
      expect(handleSubmit).toHaveBeenCalledWith({ msg: '等这轮结束后再画网格', images: [] })
    );
    expect(steer).not.toHaveBeenCalled();
    expect(onStop).not.toHaveBeenCalled();
  });

  it('never triggers detectInterruption substring or keyword stop in default queue mode ("render mesh", "send csv", "stop")', async () => {
    const steer = vi.fn().mockResolvedValue(true);
    const onStop = vi.fn();
    const { input, props, rerender, handleSubmit } = composer('', {
      chatState: ChatState.Streaming,
      hasActiveRun: true,
      onSteerQueuedMessage: steer,
      onStop,
    });

    for (const phrase of ['render mesh', 'send csv', 'stop']) {
      fireEvent.change(input, { target: { value: phrase } });
      fireEvent.keyDown(input, { key: 'Enter' });
      expect(input).toHaveValue('');
      expect(screen.getByText(phrase)).toBeInTheDocument();
    }

    expect(onStop).toHaveBeenCalledTimes(0);
    expect(steer).toHaveBeenCalledTimes(0);
    expect(handleSubmit).toHaveBeenCalledTimes(0);
    expect(screen.queryByTestId('message-queue-paused')).not.toBeInTheDocument();

    rerender(<ChatInput {...props} chatState={ChatState.Idle} hasActiveRun={false} />);
    await waitFor(() =>
      expect(handleSubmit).toHaveBeenCalledWith({ msg: 'render mesh', images: [] })
    );
    expect(onStop).toHaveBeenCalledTimes(0);
  });

  it('steers a running task immediately on Enter in interrupt mode and keeps one receipt across an idle transition', async () => {
    setUiAppearancePreferencesMemory({ busySendMode: 'interrupt' });
    let acknowledge!: (accepted: boolean) => void;
    const steer = vi.fn(() => new Promise<boolean>((resolve) => { acknowledge = resolve; }));
    const onStop = vi.fn();
    const { input, props, rerender, handleSubmit } = composer('改成直径四毫米', {
      chatState: ChatState.Streaming, hasActiveRun: true, onSteerQueuedMessage: steer, onStop,
    });
    fireEvent.keyDown(input, { key: 'Enter' });
    await waitFor(() => expect(steer).toHaveBeenCalledExactlyOnceWith({ msg: '改成直径四毫米', images: [] }));
    expect(input).toHaveValue('');
    fireEvent.change(input, { target: { value: '下一个未发送草稿' } });
    rerender(<ChatInput {...props} chatState={ChatState.Idle} hasActiveRun={false} />);
    await act(async () => {});
    expect(handleSubmit).not.toHaveBeenCalled();
    await act(async () => acknowledge(true));
    expect(screen.queryByText('改成直径四毫米')).not.toBeInTheDocument();
    expect(steer).toHaveBeenCalledOnce();
    expect(handleSubmit).not.toHaveBeenCalled();
    expect(onStop).not.toHaveBeenCalled();
    expect(input).toHaveValue('下一个未发送草稿');
  });

  it('preserves an uncertain automatic steer without a duplicate after the run completes', async () => {
    setUiAppearancePreferencesMemory({ busySendMode: 'interrupt' });
    const steer = vi.fn().mockRejectedValue(new Error('steer receipt unavailable'));
    const { input, props, rerender, handleSubmit } = composer('调整当前模型', {
      chatState: ChatState.Streaming, hasActiveRun: true, onSteerQueuedMessage: steer,
    });
    fireEvent.keyDown(input, { key: 'Enter' });
    await waitFor(() => expect(submissionErrors).toHaveBeenCalled());
    expect(screen.getByText('调整当前模型')).toBeInTheDocument();
    rerender(<ChatInput {...props} chatState={ChatState.Idle} hasActiveRun={false} />);
    await act(async () => {});
    expect(steer).toHaveBeenCalledOnce();
    expect(handleSubmit).not.toHaveBeenCalled();
    expect(screen.getByTestId('message-queue-paused')).toHaveTextContent('Paused');
  });
  it.each([ChatState.Streaming, ChatState.Idle])(
    'keeps Stop and Send available with a text draft while chatState=%s has an active run',
    (chatState) => {
      const onStop = vi.fn();
      const { input, draftRef, handleSubmit } = composer('保留这段未发送草稿', {
        chatState,
        hasActiveRun: true,
        onStop,
      });
      expect(screen.getByRole('button', { name: 'Send' })).toBeEnabled();
      const stop = screen.getByRole('button', { name: 'Stop' });
      expect(stop).toBeEnabled();
      fireEvent.click(stop);
      expect(onStop).toHaveBeenCalledOnce();
      expect(handleSubmit).not.toHaveBeenCalled();
      expect(input).toHaveValue('保留这段未发送草稿');
      expect(draftRef.current).toBe('保留这段未发送草稿');
    }
  );

  it('retains an attachment-only draft when Stop is clicked', async () => {
    const onStop = vi.fn();
    const { container, input, draftRef, handleSubmit } = composer('', {
      chatState: ChatState.Streaming,
      hasActiveRun: true,
      onStop,
    });
    fireEvent.change(container.querySelector('input[type="file"]')!, {
      target: { files: [new File(['material card'], '材料卡.txt')] },
    });
    await screen.findByText('材料卡.txt');
    await waitFor(() => expect(screen.getByRole('button', { name: 'Send' })).toBeEnabled());
    fireEvent.click(screen.getByRole('button', { name: 'Stop' }));
    expect(onStop).toHaveBeenCalledOnce();
    expect(handleSubmit).not.toHaveBeenCalled();
    expect(input).toHaveValue('');
    expect(draftRef.current).toBe('');
    expect(screen.getByText('材料卡.txt')).toBeInTheDocument();
  });

  it('keeps Stop available while an attachment is still being prepared', async () => {
    let finish!: (path: string) => void;
    attachments.path.mockImplementationOnce(
      () => new Promise<string>((resolve) => (finish = resolve))
    );
    const onStop = vi.fn();
    const { container, input, draftRef, handleSubmit } = composer('保留附件说明', {
      chatState: ChatState.Streaming,
      hasActiveRun: true,
      onStop,
    });
    fireEvent.change(container.querySelector('input[type="file"]')!, {
      target: { files: [new File(['card'], '条件卡.txt')] },
    });
    expect(screen.getByRole('button', { name: 'Send' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Stop' })).toBeEnabled();
    fireEvent.click(screen.getByRole('button', { name: 'Stop' }));
    expect(onStop).toHaveBeenCalledOnce();
    expect(handleSubmit).not.toHaveBeenCalled();
    expect(input).toHaveValue('保留附件说明');
    expect(draftRef.current).toBe('保留附件说明');
    await act(async () => finish('/attachments/条件卡.txt'));
    await screen.findByText('条件卡.txt');
    expect(input).toHaveValue('保留附件说明');
    expect(handleSubmit).not.toHaveBeenCalled();
  });

  it('does not let a blocked send action hide Stop or discard the draft', () => {
    const onStop = vi.fn();
    const { input, draftRef, handleSubmit } = composer('仍需保留的草稿', {
      chatState: ChatState.Streaming,
      hasActiveRun: true,
      queueProcessingBlocked: true,
      onStop,
    });
    expect(screen.getByRole('button', { name: 'Send' })).toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: 'Stop' }));
    expect(onStop).toHaveBeenCalledOnce();
    expect(handleSubmit).not.toHaveBeenCalled();
    expect(input).toHaveValue('仍需保留的草稿');
    expect(draftRef.current).toBe('仍需保留的草稿');
  });

  it('keeps the empty busy composer stoppable and restores its idle disabled Send', () => {
    const onStop = vi.fn();
    const { input, draftRef, handleSubmit, rerender, props } = composer('', {
      chatState: ChatState.Thinking,
      hasActiveRun: true,
      onStop,
    });
    expect(screen.queryByRole('button', { name: 'Send' })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Stop' }));
    expect(onStop).toHaveBeenCalledOnce();
    expect(handleSubmit).not.toHaveBeenCalled();
    expect(input).toHaveValue('');
    expect(draftRef.current).toBe('');
    rerender(<ChatInput {...props} chatState={ChatState.Idle} hasActiveRun={false} />);
    expect(screen.queryByRole('button', { name: 'Stop' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Send' })).toBeDisabled();
  });

  it.each([true, false])(
    'immediately interrupts a legacy run for a follow-up and honors manual pauseQueueOnStop=%s',
    async (pauseQueueOnStop) => {
      const existingWorkflow = window.electron.workflow;
      const stageAttachments = vi.fn().mockResolvedValue(undefined);
      window.electron.workflow = {
        ...existingWorkflow,
        stageAttachments,
      } as typeof existingWorkflow;
      try {
        const onStop = vi.fn();
        setUiAppearancePreferencesMemory({ busySendMode: 'interrupt' });
        const { input, draftRef, handleSubmit, rerender, props } = composer('排队中的消息', {
          chatState: ChatState.Streaming,
          hasActiveRun: true,
          pauseQueueOnStop,
          onStop,
        });
        fireEvent.click(screen.getByRole('button', { name: 'Send' }));
        expect(input).toHaveValue('');
        expect(screen.getByText('排队中的消息')).toBeInTheDocument();
        expect(handleSubmit).not.toHaveBeenCalled();
        expect(stageAttachments).not.toHaveBeenCalled();
        expect(onStop).toHaveBeenCalledOnce();
        fireEvent.change(input, { target: { value: '另一个未发送草稿' } });
        fireEvent.click(screen.getByRole('button', { name: 'Stop' }));
        expect(onStop).toHaveBeenCalledTimes(2);
        expect(handleSubmit).not.toHaveBeenCalled();
        expect(stageAttachments).not.toHaveBeenCalled();
        expect(input).toHaveValue('另一个未发送草稿');
        expect(draftRef.current).toBe('另一个未发送草稿');
        rerender(<ChatInput {...props} chatState={ChatState.Idle} hasActiveRun={false} />);
        await act(async () => {});
        if (pauseQueueOnStop) {
          expect(handleSubmit).not.toHaveBeenCalled();
          expect(stageAttachments).not.toHaveBeenCalled();
          expect(screen.getByText('排队中的消息')).toBeInTheDocument();
          expect(screen.getByTestId('message-queue-paused')).toHaveTextContent('Paused');
        } else {
          await waitFor(() =>
            expect(handleSubmit).toHaveBeenCalledWith({ msg: '排队中的消息', images: [] })
          );
          expect(handleSubmit).toHaveBeenCalledOnce();
          expect(stageAttachments).toHaveBeenCalledWith([]);
          expect(screen.queryByText('排队中的消息')).not.toBeInTheDocument();
        }
        expect(input).toHaveValue('另一个未发送草稿');
        expect(draftRef.current).toBe('另一个未发送草稿');
      } finally {
        window.electron.workflow = existingWorkflow;
      }
    }
  );
});

function reference(
  items: NativeGeometryReference[],
  target = directory,
  sessionId = 'active-session'
) {
  act(() => {
    window.dispatchEvent(
      new CustomEvent('particraft:native-geometry-reference', {
        detail: { directory: target, sessionId, references: items },
      })
    );
  });
}

describe('native menu reference insertion in the real chat composer', () => {
  it('submits from a face instruction on Enter while preserving Shift and IME composition', async () => {
    const { handleSubmit } = composer('按引用调整');
    reference([
      {
        id: 'ref-keyboard',
        provider: 'native',
        label: '底板',
        revision: 2,
        created_at: 1,
        document: 'Plate',
        object: 'Pocket',
        source_path: 'models/plate.step',
        subelements: ['Face1'],
      },
    ]);
    await waitFor(() => expect(screen.getByRole('button', { name: 'Send' })).toBeEnabled());
    const instruction = screen.getByRole('textbox', { name: 'Instruction for 底板 · Face1' });
    fireEvent.change(instruction, { target: { value: '这个面沿法向移动2毫米' } });
    fireEvent.keyDown(instruction, { key: 'Enter', shiftKey: true });
    expect(handleSubmit).not.toHaveBeenCalled();
    fireEvent.compositionStart(instruction);
    fireEvent.keyDown(instruction, { key: 'Enter', isComposing: true });
    expect(handleSubmit).not.toHaveBeenCalled();
    fireEvent.compositionEnd(instruction);
    fireEvent.keyDown(instruction, { key: 'Enter' });
    await waitFor(() => expect(handleSubmit).toHaveBeenCalledOnce());
    expect(handleSubmit.mock.calls[0][0].msg).toContain('这个面沿法向移动2毫米');
    expect(handleSubmit.mock.calls[0][0].msg).toContain('Face1');
  });

  it('sends two face-specific instructions together with their exact face attachments', async () => {
    const { input, handleSubmit } = composer('一起修改，先不要计算');
    reference(
      [1, 4].map((face) => ({
        id: `ref-face-${face}`,
        provider: 'native',
        label: '底板',
        revision: 2,
        created_at: 1,
        document: 'Plate',
        object: 'Pocket',
        source_path: 'models/plate.step',
        subelements: [`Face${face}`],
      }))
    );
    await waitFor(() => expect(screen.getByRole('button', { name: 'Send' })).toBeEnabled());
    fireEvent.change(screen.getByRole('textbox', { name: 'Instruction for 底板 · Face1' }), {
      target: { value: '固定这个面' },
    });
    fireEvent.change(screen.getByRole('textbox', { name: 'Instruction for 底板 · Face4' }), {
      target: { value: '沿法向移动 2 mm' },
    });
    expect(input).toHaveValue('一起修改，先不要计算');
    fireEvent.click(screen.getByRole('button', { name: 'Send' }));
    await waitFor(() => expect(handleSubmit).toHaveBeenCalledOnce());
    const sent = handleSubmit.mock.calls[0][0].msg;
    expect(sent).toContain('固定这个面\n"/attachments/底板 · Face1.模型引用.json"');
    expect(sent).toContain('沿法向移动 2 mm\n"/attachments/底板 · Face4.模型引用.json"');
    expect(sent.match(/\/attachments\/底板 · Face1\.模型引用\.json/g)).toHaveLength(1);
    expect(sent.match(/\/attachments\/底板 · Face4\.模型引用\.json/g)).toHaveLength(1);
    expect(screen.queryByRole('textbox', { name: /Instruction for/ })).not.toBeInTheDocument();
  });
  it.each(['rigid', 'visual'] as const)(
    'inserts and sends a real %s result face while retaining its full immutable identity',
    async (scene) => {
      const { input, draftRef, handleSubmit } = composer('请检查这里');
      const identity: NativeResultReference = {
        id: 'ref-result-face',
        provider: 'native',
        kind: 'result',
        label: '左夹爪的所选面',
        revision: 23,
        created_at: 123,
        source_path: 'results/actual-job/catalog.json',
        result_selection: {
          kind: 'result-display-face',
          scene,
          body_id: 'left-jaw',
          label: '左夹爪',
          display_face: 4,
          face_origin: 'coplanar',
          mesh_sha256: 'verified-mesh-sha256',
          job_id: 'actual-job',
          manifest_revision: 'immutable-manifest-revision',
          dataset_id: 'actual-dataset',
          catalog_path: 'results/actual-job/catalog.json',
          sample_id: 'sample-0199',
        },
      };
      // Native publication and panel delivery both cross a JSON boundary. The
      // readable draft must never replace that retained result identity.
      const published = JSON.parse(JSON.stringify(identity)) as NativeResultReference;
      reference([published]);
      expect(input).toHaveValue('请检查这里');
      expect(draftRef.current).toBe('请检查这里');
      expect(screen.getByText('左夹爪 · 显示面5')).toBeInTheDocument();
      expect(screen.getByText('结果引用')).toBeInTheDocument();
      expect(published).toEqual(identity);
      expect(published.result_selection).toEqual(identity.result_selection);
      expect(published).not.toHaveProperty('document');
      expect(published).not.toHaveProperty('object');
      expect(published).not.toHaveProperty('subelements');
      expect((input as HTMLTextAreaElement).value).not.toContain('actual-job');
      await waitFor(() => expect(screen.getByRole('button', { name: 'Send' })).not.toBeDisabled());
      const attached = attachments.path.mock.calls[0][0] as File;
      expect(JSON.parse(await fileText(attached))).toEqual({
        schema: 'particraft.conversation-reference/1',
        directory,
        kind: 'native',
        reference: identity,
      });
      fireEvent.click(screen.getByRole('button', { name: 'Send' }));
      const expected = '请检查这里 "/attachments/左夹爪 · 显示面5.结果引用.json"';
      await waitFor(() => expect(handleSubmit).toHaveBeenCalledWith({ msg: expected, images: [] }));
      expect(published).toEqual(identity);
    }
  );

  it.each([
    ['result-real-job', '水体计算结果'],
    ['discretization-water', '水体内部粒子'],
    ['artifact-pressure', '压力极值曲线'],
  ])(
    'inserts and sends engineering node %s without inventing CAD identities',
    async (node, label) => {
      const { input, draftRef, handleSubmit } = composer('请继续检查');
      const item = engineeringReference(node, label);
      const persisted = JSON.stringify(item);
      const unrelatedControl = document.createElement('button');
      document.body.appendChild(unrelatedControl);
      unrelatedControl.focus();
      reference([item]);
      expect(input).toHaveValue('请继续检查');
      expect(input).toHaveFocus();
      expect(draftRef.current).toBe('请继续检查');
      expect(screen.getByText(label)).toBeInTheDocument();
      expect(JSON.stringify(item)).toBe(persisted);
      expect(item).not.toHaveProperty('document');
      expect(item).not.toHaveProperty('object');
      expect(item).not.toHaveProperty('subelements');
      await waitFor(() => expect(screen.getByRole('button', { name: 'Send' })).not.toBeDisabled());
      fireEvent.click(screen.getByRole('button', { name: 'Send' }));
      const expected = `请继续检查 "/attachments/${label}.工程引用.json"`;
      await waitFor(() => expect(handleSubmit).toHaveBeenCalledWith({ msg: expected, images: [] }));
      expect(input).toHaveValue('');
      expect(draftRef.current).toBe('');
      unrelatedControl.remove();
    }
  );

  it.each([undefined, null, []])(
    'accepts a persisted CAD reference with subelements=%s',
    (subelements) => {
      const { input, draftRef } = composer();
      // JSON is the actual persistence boundary; older records may omit the list.
      const old = JSON.parse(
        JSON.stringify({
          id: 'saved-body',
          provider: 'native',
          document: 'Water',
          object: 'Body',
          label: '水体',
          revision: 2,
          source_path: 'models/water.step',
          created_at: 1,
          subelements,
        })
      ) as NativeGeometryReference;
      reference([old]);
      expect(input).toHaveValue('');
      expect(draftRef.current).toBe('');
      expect(screen.getByText('水体')).toBeInTheDocument();
      expect(screen.getByText('模型引用')).toBeInTheDocument();
    }
  );

  it('keeps selected-face semantics and allows typing after insertion', () => {
    const { input, draftRef } = composer();
    reference([
      {
        id: 'face',
        provider: 'native',
        document: 'Plate',
        object: 'Pocket',
        label: '底板通孔',
        subelements: ['Face4'],
        revision: 2,
        source_path: 'models/plate.step',
        created_at: 1,
      },
    ]);
    expect(input).toHaveValue('');
    expect(screen.getByText('底板通孔 · Face4')).toBeInTheDocument();
    fireEvent.change(input, { target: { value: '增大孔径' } });
    expect(draftRef.current).toBe('增大孔径');
  });

  it('keeps another conversation reference out of the current draft and removes its listener on unmount', () => {
    const { input, draftRef, unmount } = composer('保留草稿');
    const item = engineeringReference('result-real-job', '水体计算结果');
    reference([item], '/project/other');
    expect(input).toHaveValue('保留草稿');
    expect(draftRef.current).toBe('保留草稿');
    unmount();
    reference([item]);
    expect(draftRef.current).toBe('保留草稿');
  });
});

function fileText(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result));
    reader.onerror = () => reject(reader.error);
    reader.readAsText(file);
  });
}

describe('reference attachment draft lifecycle', () => {
  it('deduplicates unchanged snapshots but keeps changed metadata sharing one native ID', async () => {
    const select = vi.fn(async () => ({ ok: true }));
    const originalGeometry = window.electron.geometry;
    window.electron.geometry = { selectReferences: select } as unknown as typeof originalGeometry;
    try {
      let count = 0;
      attachments.path.mockImplementation(
        async (file: File) => `/attachments/${++count}/${file.name}`
      );
      composer('比较这两个时刻');
      const first = engineeringReference('same-native-id', '真实结果');
      const second = {
        ...first,
        revision: 8,
        source: { job_id: 'real-job', snapshot: 'new-immutable-source' },
      };
      reference([first]);
      reference([first]);
      reference([second]);
      await waitFor(() => expect(attachments.path).toHaveBeenCalledTimes(2));
      await waitFor(() => expect(screen.getByRole('button', { name: 'Send' })).not.toBeDisabled());
      expect(JSON.parse(await fileText(attachments.path.mock.calls[0][0])).reference).toEqual(
        first
      );
      expect(JSON.parse(await fileText(attachments.path.mock.calls[1][0])).reference).toEqual(
        second
      );
      fireEvent.click(screen.getAllByRole('button', { name: 'Remove file' })[0]);
      expect(select).toHaveBeenLastCalledWith(directory, [first.id]);
      expect(screen.getAllByText('真实结果')).toHaveLength(1);
    } finally {
      window.electron.geometry = originalGeometry;
    }
  });

  it('shows a failed reference attachment and keeps the user draft without an empty path', async () => {
    attachments.path.mockResolvedValueOnce('');
    const { input, draftRef, handleSubmit } = composer('保留错误发生前的草稿');
    reference([engineeringReference('grid', '共享网格')]);
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('引用附件未保存'));
    expect(input).toHaveValue('保留错误发生前的草稿');
    expect(draftRef.current).toBe('保留错误发生前的草稿');
    expect(handleSubmit).not.toHaveBeenCalled();
  });

  it('lets a pending reference be removed and never reinserts it after storage completes', async () => {
    let finish!: (path: string) => void;
    attachments.path.mockImplementationOnce(
      () =>
        new Promise<string>((resolve) => {
          finish = resolve;
        })
    );
    const { input } = composer('原草稿');
    reference([engineeringReference('grid', '共享网格')]);
    expect(screen.getByRole('button', { name: 'Send' })).toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: 'Remove file' }));
    await act(async () => finish('/attachments/真实存在的引用.json'));
    expect(screen.queryByText('共享网格')).not.toBeInTheDocument();
    expect(input).toHaveValue('原草稿');
    expect(screen.getByRole('button', { name: 'Send' })).not.toBeDisabled();
  });

  it('uses the same attachment flow for workflow surface references', async () => {
    const reference = {
      id: 'legacy-surface',
      geometryId: 'real-geometry',
      regionId: 'real-region',
      label: '选定表面',
    };
    workflowState.current = { references: [reference] };
    const { input, handleSubmit } = composer('添加边界条件');
    await waitFor(() => expect(screen.getByRole('button', { name: 'Send' })).not.toBeDisabled());
    expect(input).toHaveValue('添加边界条件');
    expect(screen.getByText('表面引用')).toBeInTheDocument();
    expect(JSON.parse(await fileText(attachments.path.mock.calls[0][0])).reference).toEqual(
      reference
    );
    fireEvent.click(screen.getByRole('button', { name: 'Send' }));
    await waitFor(() =>
      expect(handleSubmit).toHaveBeenCalledWith({
        msg: '添加边界条件 "/attachments/选定表面.表面引用.json"',
        images: [],
      })
    );
  });

  it('removes only the selected attachment, keeping the user draft and the other reference', async () => {
    const { input, draftRef, handleSubmit } = composer('仍然保留的文字');
    reference([
      engineeringReference('grid', '共享网格'),
      engineeringReference('result', '真实结果'),
    ]);
    await waitFor(() => expect(screen.getByRole('button', { name: 'Send' })).not.toBeDisabled());
    fireEvent.click(screen.getAllByRole('button', { name: 'Remove file' })[0]);
    expect(screen.queryByText('共享网格')).not.toBeInTheDocument();
    expect(screen.getByText('真实结果')).toBeInTheDocument();
    expect(input).toHaveValue('仍然保留的文字');
    expect(draftRef.current).toBe('仍然保留的文字');
    fireEvent.click(screen.getByRole('button', { name: 'Send' }));
    await waitFor(() =>
      expect(handleSubmit).toHaveBeenCalledWith({
        msg: '仍然保留的文字 "/attachments/真实结果.工程引用.json"',
        images: [],
      })
    );
  });

  it('preserves attachment drafts after remount, without importing another directory', async () => {
    const first = composer('草稿');
    reference([engineeringReference('grid', '共享网格')]);
    await waitFor(() => expect(screen.getByRole('button', { name: 'Send' })).not.toBeDisabled());
    first.unmount();
    const second = composer('草稿');
    expect(screen.getByText('共享网格')).toBeInTheDocument();
    expect(attachments.path).toHaveBeenCalledOnce();
    second.rerender(
      <IntlTestWrapper>
        <ChatInput {...second.props} workingDir="/project/other" />
      </IntlTestWrapper>
    );
    expect(screen.queryByText('共享网格')).not.toBeInTheDocument();
    expect(second.input).toHaveValue('草稿');
  });

  it('turns conversation selections into a real text-reference attachment without editing the draft', async () => {
    const consumed = vi.fn();
    const { input, draftRef } = composer('请解释', {
      appendQuote: '原消息中的精确文字\n第二行',
      onAppendQuoteConsumed: consumed,
    });
    await waitFor(() => expect(screen.getByRole('button', { name: 'Send' })).not.toBeDisabled());
    expect(input).toHaveValue('请解释');
    expect(draftRef.current).toBe('请解释');
    expect(screen.getByText('文本引用')).toBeInTheDocument();
    expect(JSON.parse(await fileText(attachments.path.mock.calls[0][0]))).toMatchObject({
      directory,
      kind: 'conversation-selection',
      text: '原消息中的精确文字\n第二行',
    });
    expect(consumed).toHaveBeenCalled();
  });

  it('preserves a rendered table selection through pending attachment transport and sends its file with the edited draft', async () => {
    const markdown = render(<MarkdownContent content={malformedMagnitudeTable} />, {
      wrapper: IntlTestWrapper,
    });
    const range = document.createRange();
    range.selectNodeContents(markdown.container.querySelector('table')!);
    const selection = window.getSelection()!;
    selection.removeAllRanges();
    selection.addRange(range);
    const selectedText = selection.toString();
    expect(selectedText).toContain('|u| (μm)');
    expect(selectedText).toContain('20.11 – 21.80');
    let finish!: (path: string) => void;
    attachments.path.mockImplementationOnce(
      () => new Promise<string>((resolve) => (finish = resolve))
    );
    const consumed = vi.fn();
    const { input, handleSubmit } = composer('原草稿', {
      appendQuote: selectedText,
      onAppendQuoteConsumed: consumed,
    });
    expect(attachments.path).toHaveBeenCalledOnce();
    const referenceFile = attachments.path.mock.calls[0][0] as File;
    fireEvent.change(input, { target: { value: '检查这些档位' } });
    expect(handleSubmit).not.toHaveBeenCalled();
    await act(async () => finish('/attachments/档位.文本引用.json'));
    expect(JSON.parse(await fileText(referenceFile))).toEqual({
      schema: 'particraft.conversation-reference/1',
      directory,
      kind: 'conversation-selection',
      text: selectedText,
    });
    expect(input).toHaveValue('检查这些档位');
    expect(screen.getByText('文本引用')).toBeVisible();
    expect(consumed).toHaveBeenCalledOnce();
    fireEvent.click(screen.getByRole('button', { name: 'Send' }));
    await waitFor(() => expect(handleSubmit).toHaveBeenCalledOnce());
    expect(handleSubmit.mock.calls[0][0]).toMatchObject({
      msg: '检查这些档位 "/attachments/档位.文本引用.json"',
      images: [],
    });
    selection.removeAllRanges();
  });
});
describe('delayed attachment staging send lifecycle', () => {
  it.each([false, true])(
    'does not submit an old staged message after deletion even when its ID is reused=%s',
    async (reuseId) => {
      const sessionId = `stage-deleted-direct-${reuseId}-20261019`;
      const previous = window.electron.workflow;
      let finish!: () => void;
      const stage = vi.fn(() => new Promise<void>((resolve) => (finish = resolve)));
      window.electron.workflow = { ...previous, stageAttachments: stage } as typeof previous;
      try {
        const first = composer('被删除会话的旧命令', { sessionId });
        fireEvent.click(screen.getByRole('button', { name: 'Send' }));
        expect(stage).toHaveBeenCalledOnce();
        act(() => {
          clearSessionDrafts(sessionId);
        });
        first.unmount();
        if (reuseId) {
          confirmSessionLifecycleCreated(sessionId);
          composer('同ID新会话的独立草稿', { sessionId });
        }
        await act(async () => finish());
        expect(first.handleSubmit).not.toHaveBeenCalled();
        expect(window.localStorage.getItem('particraft-chat-history')).toBeNull();
        if (reuseId) expect(screen.getByTestId('chat-input')).toHaveValue('同ID新会话的独立草稿');
      } finally {
        await act(async () => finish?.());
        window.electron.workflow = previous;
      }
    }
  );

  it('does not automatically submit an old staged queue after deletion and ID reuse', async () => {
    const sessionId = 'stage-deleted-queue-20261019';
    const previous = window.electron.workflow;
    let finish!: () => void;
    const stage = vi.fn(() => new Promise<void>((resolve) => (finish = resolve)));
    window.electron.workflow = { ...previous, stageAttachments: stage } as typeof previous;
    try {
      const first = composer('被删除会话的排队命令', {
        sessionId,
        chatState: ChatState.Streaming,
        hasActiveRun: true,
      });
      fireEvent.click(screen.getByRole('button', { name: 'Send' }));
      first.rerender(
        <ChatInput {...first.props} chatState={ChatState.Idle} hasActiveRun={false} />
      );
      expect(stage).toHaveBeenCalledOnce();
      act(() => {
        clearSessionDrafts(sessionId);
      });
      first.unmount();
      confirmSessionLifecycleCreated(sessionId);
      composer('新会话不应接受旧队列', { sessionId });
      await act(async () => finish());
      expect(first.handleSubmit).not.toHaveBeenCalled();
      expect(screen.getByTestId('chat-input')).toHaveValue('新会话不应接受旧队列');
    } finally {
      await act(async () => finish?.());
      window.electron.workflow = previous;
    }
  });

  it('does not steer an old staged queue into a reused session', async () => {
    const sessionId = 'stage-deleted-steer-20261019';
    const previous = window.electron.workflow;
    let finish!: () => void;
    const stage = vi.fn(() => new Promise<void>((resolve) => (finish = resolve)));
    const steer = vi.fn().mockResolvedValue(true);
    window.electron.workflow = { ...previous, stageAttachments: stage } as typeof previous;
    try {
      const first = composer('旧会话立即引导命令', {
        sessionId,
        chatState: ChatState.Streaming,
        hasActiveRun: true,
        onSteerQueuedMessage: steer,
      });
      fireEvent.click(screen.getByRole('button', { name: 'Send' }));
      fireEvent.click(screen.getByRole('button', { name: 'Apply this instruction to the current turn' }));
      expect(stage).toHaveBeenCalledOnce();
      act(() => {
        clearSessionDrafts(sessionId);
      });
      first.unmount();
      confirmSessionLifecycleCreated(sessionId);
      composer('新会话独立输入', { sessionId });
      await act(async () => finish());
      expect(steer).not.toHaveBeenCalled();
      expect(first.handleSubmit).not.toHaveBeenCalled();
      expect(screen.getByTestId('chat-input')).toHaveValue('新会话独立输入');
    } finally {
      await act(async () => finish?.());
      window.electron.workflow = previous;
    }
  });

  it.each([false, true])(
    'finishes a staged background or LRU-unmounted message without a deletion queued=%s',
    async (queued) => {
      const sessionId = `stage-valid-background-${queued}-20261019`;
      const previous = window.electron.workflow;
      let finish!: () => void;
      const stage = vi.fn(() => new Promise<void>((resolve) => (finish = resolve)));
      window.electron.workflow = { ...previous, stageAttachments: stage } as typeof previous;
      try {
        const first = composer('未删除会话应正常完成', {
          sessionId,
          chatState: queued ? ChatState.Streaming : ChatState.Idle,
          hasActiveRun: queued,
        });
        fireEvent.click(screen.getByRole('button', { name: 'Send' }));
        if (queued)
          first.rerender(
            <ChatInput {...first.props} chatState={ChatState.Idle} hasActiveRun={false} />
          );
        expect(stage).toHaveBeenCalledOnce();
        first.unmount();
        const returned = composer('', { sessionId });
        fireEvent.change(returned.input, { target: { value: '普通返回后的新草稿' } });
        await act(async () => finish());
        expect(first.handleSubmit).toHaveBeenCalledOnce();
        expect(first.handleSubmit).toHaveBeenCalledWith({
          msg: '未删除会话应正常完成',
          images: [],
        });
        expect(screen.getByTestId('chat-input')).toHaveValue('普通返回后的新草稿');
      } finally {
        await act(async () => finish?.());
        window.electron.workflow = previous;
      }
    }
  );

  it('keeps a queued message if cancellation starts during staging and waits for manual retry', async () => {
    const previous = window.electron.workflow;
    let finish!: () => void;
    const stageAttachments = vi
      .fn()
      .mockImplementationOnce(() => new Promise<void>((resolve) => (finish = resolve)))
      .mockResolvedValue(undefined);
    window.electron.workflow = { ...previous, stageAttachments } as typeof previous;
    const { input, props, rerender, handleSubmit } = composer('等待取消完成的队列消息', {
      chatState: ChatState.Streaming,
      hasActiveRun: true,
    });
    try {
      fireEvent.click(screen.getByRole('button', { name: 'Send' }));
      fireEvent.change(input, { target: { value: '另一个草稿' } });
      rerender(<ChatInput {...props} chatState={ChatState.Idle} hasActiveRun={false} />);
      rerender(
        <ChatInput
          {...props}
          chatState={ChatState.Idle}
          hasActiveRun={false}
          queueProcessingBlocked
        />
      );
      await act(async () => finish());
      expect(handleSubmit).not.toHaveBeenCalled();
      expect(screen.getByText('等待取消完成的队列消息')).toBeInTheDocument();
      expect(screen.getByTestId('message-queue-paused')).toHaveTextContent('Paused');
      rerender(<ChatInput {...props} chatState={ChatState.Idle} hasActiveRun={false} />);
      expect(stageAttachments).toHaveBeenCalledOnce();
      expect(input).toHaveValue('另一个草稿');
      fireEvent.click(screen.getByRole('button', { name: 'Stop current processing and send this message now' }));
      await waitFor(() => expect(handleSubmit).toHaveBeenCalledOnce());
      expect(handleSubmit).toHaveBeenCalledWith({ msg: '等待取消完成的队列消息', images: [] });
      expect(input).toHaveValue('另一个草稿');
    } finally {
      await act(async () => finish?.());
      window.electron.workflow = previous;
    }
  });

  it('removes only the chosen parent attachment from a multiple-file draft', () => {
    const files = ['first', 'second'].map((id) => ({
      id,
      name: `${id}.txt`,
      path: `/attachments/${id}.txt`,
      type: 'text/plain',
      isImage: false,
    }));
    let result!: ReturnType<typeof composer>;
    const processed = vi.fn((ids?: readonly string[]) => {
      result.rerender(
        <ChatInput
          {...result.props}
          droppedFiles={ids ? files.filter((file) => !ids.includes(file.id)) : []}
        />
      );
    });
    result = composer('保留其他文件', { droppedFiles: files, onFilesProcessed: processed });
    fireEvent.click(screen.getAllByRole('button', { name: 'Remove file' })[0]);
    expect(processed).toHaveBeenCalledWith(['first']);
    expect(screen.queryByText('first.txt')).not.toBeInTheDocument();
    expect(screen.getByText('second.txt')).toBeInTheDocument();
    expect(result.input).toHaveValue('保留其他文件');
  });

  it('retains a failed direct send and lets the user retry after the real error', async () => {
    const previous = window.electron.workflow;
    const stageAttachments = vi
      .fn()
      .mockRejectedValueOnce(new Error('附件登记失败'))
      .mockResolvedValue(undefined);
    window.electron.workflow = { ...previous, stageAttachments } as typeof previous;
    const { input, draftRef, handleSubmit } = composer('需要保留并重试');
    try {
      fireEvent.click(screen.getByRole('button', { name: 'Send' }));
      await waitFor(() =>
        expect(submissionErrors).toHaveBeenCalledWith({
          title: 'Send',
          msg: 'Error: 附件登记失败',
        })
      );
      expect(handleSubmit).not.toHaveBeenCalled();
      expect(input).toHaveValue('需要保留并重试');
      expect(draftRef.current).toBe('需要保留并重试');
      expect(window.localStorage.getItem('particraft-chat-history')).toBeNull();
      expect(screen.getByRole('button', { name: 'Send' })).toBeEnabled();
      fireEvent.click(screen.getByRole('button', { name: 'Send' }));
      await waitFor(() => expect(handleSubmit).toHaveBeenCalledOnce());
      expect(input).toHaveValue('');
      expect(stageAttachments).toHaveBeenCalledTimes(2);
    } finally {
      window.electron.workflow = previous;
    }
  });

  it('retains a failed queued send, pauses it, and sends it once after a manual retry', async () => {
    const previous = window.electron.workflow;
    const stageAttachments = vi
      .fn()
      .mockRejectedValueOnce(new Error('排队附件登记失败'))
      .mockResolvedValue(undefined);
    window.electron.workflow = { ...previous, stageAttachments } as typeof previous;
    const { props, rerender, handleSubmit } = composer('队列原消息', {
      chatState: ChatState.Streaming,
      hasActiveRun: true,
    });
    try {
      fireEvent.click(screen.getByRole('button', { name: 'Send' }));
      rerender(<ChatInput {...props} chatState={ChatState.Idle} hasActiveRun={false} />);
      await waitFor(() => expect(submissionErrors).toHaveBeenCalledOnce());
      expect(screen.getByText('队列原消息')).toBeInTheDocument();
      expect(screen.getByTestId('message-queue-paused')).toHaveTextContent('Paused');
      expect(handleSubmit).not.toHaveBeenCalled();
      fireEvent.click(screen.getByRole('button', { name: 'Stop current processing and send this message now' }));
      await waitFor(() => expect(handleSubmit).toHaveBeenCalledOnce());
      expect(handleSubmit).toHaveBeenCalledWith({ msg: '队列原消息', images: [] });
      expect(screen.queryByText('队列原消息')).not.toBeInTheDocument();
      expect(stageAttachments).toHaveBeenCalledTimes(2);
    } finally {
      window.electron.workflow = previous;
    }
  });

  it('consumes only the submitted attachments and keeps later references and files', async () => {
    const previous = window.electron.workflow;
    let finish!: () => void;
    window.electron.workflow = {
      ...previous,
      stageAttachments: vi.fn(() => new Promise<void>((resolve) => (finish = resolve))),
    } as typeof previous;
    const { input, container, handleSubmit } = composer('发送第一个引用');
    try {
      reference([engineeringReference('first', '先前引用')]);
      await waitFor(() => expect(screen.getByRole('button', { name: 'Send' })).toBeEnabled());
      fireEvent.click(screen.getByRole('button', { name: 'Send' }));
      expect(screen.getByRole('button', { name: 'Send' })).toBeDisabled();
      reference([engineeringReference('second', '后来引用')]);
      fireEvent.change(container.querySelector('input[type="file"]')!, {
        target: { files: [new File(['card'], '后来附件.txt')] },
      });
      await screen.findByText('后来附件.txt');
      fireEvent.change(input, { target: { value: '之后的草稿' } });
      await act(async () => finish());
      expect(handleSubmit).toHaveBeenCalledWith({
        msg: '发送第一个引用 "/attachments/先前引用.工程引用.json"',
        images: [],
      });
      expect(screen.queryByText('先前引用')).not.toBeInTheDocument();
      expect(screen.getByText('后来引用')).toBeInTheDocument();
      expect(screen.getByText('后来附件.txt')).toBeInTheDocument();
      expect(input).toHaveValue('之后的草稿');
      expect(screen.getByRole('button', { name: 'Send' })).toBeEnabled();
    } finally {
      await act(async () => finish?.());
      window.electron.workflow = previous;
    }
  });

  it('keeps the pending draft if another response starts before staging finishes', async () => {
    const previous = window.electron.workflow;
    let finish!: () => void;
    window.electron.workflow = {
      ...previous,
      stageAttachments: vi.fn(() => new Promise<void>((resolve) => (finish = resolve))),
    } as typeof previous;
    const { input, props, rerender, handleSubmit } = composer('不应被忽略的消息');
    try {
      fireEvent.keyDown(input, { key: 'Enter' });
      rerender(<ChatInput {...props} chatState={ChatState.Streaming} hasActiveRun />);
      await act(async () => finish());
      expect(handleSubmit).not.toHaveBeenCalled();
      expect(input).toHaveValue('不应被忽略的消息');
    } finally {
      await act(async () => finish());
      window.electron.workflow = previous;
    }
  });

  it('starts one send when Enter is repeated before staging finishes', async () => {
    const previous = window.electron.workflow;
    const finishers: Array<() => void> = [];
    const stageAttachments = vi.fn(() => new Promise<void>((resolve) => finishers.push(resolve)));
    window.electron.workflow = { ...previous, stageAttachments } as typeof previous;
    const { input, handleSubmit } = composer('只发送一次');
    try {
      fireEvent.keyDown(input, { key: 'Enter' });
      fireEvent.keyDown(input, { key: 'Enter' });
      await act(async () => finishers.forEach((resolve) => resolve()));
      expect(stageAttachments).toHaveBeenCalledOnce();
      expect(handleSubmit).toHaveBeenCalledOnce();
    } finally {
      await act(async () => finishers.forEach((resolve) => resolve()));
      window.electron.workflow = previous;
    }
  });

  it('keeps a new draft typed while the previous message is being staged', async () => {
    const previous = window.electron.workflow;
    let finish!: () => void;
    window.electron.workflow = {
      ...previous,
      stageAttachments: vi.fn(() => new Promise<void>((resolve) => (finish = resolve))),
    } as typeof previous;
    const { input, draftRef, handleSubmit } = composer('正在发送的内容');
    try {
      fireEvent.keyDown(input, { key: 'Enter' });
      fireEvent.change(input, { target: { value: '后来输入的新草稿' } });
      await act(async () => finish());
      expect(handleSubmit).toHaveBeenCalledWith({ msg: '正在发送的内容', images: [] });
      expect(input).toHaveValue('后来输入的新草稿');
      expect(draftRef.current).toBe('后来输入的新草稿');
    } finally {
      await act(async () => finish());
      window.electron.workflow = previous;
    }
  });

  it('retains an automatically sent queue item until staging actually succeeds', async () => {
    const previous = window.electron.workflow;
    let finish!: () => void;
    window.electron.workflow = {
      ...previous,
      stageAttachments: vi.fn(() => new Promise<void>((resolve) => (finish = resolve))),
    } as typeof previous;
    const { input, props, rerender, handleSubmit } = composer('下一条排队消息', {
      chatState: ChatState.Streaming,
      hasActiveRun: true,
    });
    try {
      fireEvent.click(screen.getByRole('button', { name: 'Send' }));
      expect(input).toHaveValue('');
      rerender(<ChatInput {...props} chatState={ChatState.Idle} hasActiveRun={false} />);
      expect(handleSubmit).not.toHaveBeenCalled();
      expect(screen.getByText('下一条排队消息')).toBeInTheDocument();
      await act(async () => finish());
      expect(handleSubmit).toHaveBeenCalledOnce();
      expect(screen.queryByText('下一条排队消息')).not.toBeInTheDocument();
    } finally {
      await act(async () => finish());
      window.electron.workflow = previous;
    }
  });
});

describe('persisted complete composer drafts', () => {
  it('consumes only the new-chat snapshot after asynchronous creation succeeds', async () => {
    let finish!: (accepted: boolean) => void;
    const first = composer('创建时发送的旧文字', { sessionId: null });
    first.handleSubmit.mockImplementation(
      () => new Promise<boolean>((resolve) => (finish = resolve))
    );
    fireEvent.change(first.container.querySelector('input[type="file"]')!, {
      target: { files: [new File(['old'], '创建前附件.txt')] },
    });
    await waitFor(() => expect(screen.getByRole('button', { name: 'Send' })).toBeEnabled());
    fireEvent.click(screen.getByRole('button', { name: 'Send' }));
    await waitFor(() => expect(first.handleSubmit).toHaveBeenCalledOnce());
    fireEvent.change(first.input, { target: { value: '创建期间新输入' } });
    fireEvent.change(first.container.querySelector('input[type="file"]')!, {
      target: { files: [new File(['new'], '创建期间新附件.txt')] },
    });
    await screen.findByText('创建期间新附件.txt');
    await act(async () => finish(true));
    expect(first.input).toHaveValue('创建期间新输入');
    expect(screen.queryByText('创建前附件.txt')).not.toBeInTheDocument();
    first.unmount();
    const second = composer('', { sessionId: null });
    expect(second.input).toHaveValue('创建期间新输入');
    expect(screen.getByText('创建期间新附件.txt')).toBeInTheDocument();
    expect(screen.queryByText('创建前附件.txt')).not.toBeInTheDocument();
  });

  it('retains a rejected new-chat draft and consumes it only after successful retry', async () => {
    const first = composer('创建失败不能丢失', { sessionId: null });
    first.handleSubmit.mockResolvedValueOnce(false).mockResolvedValueOnce(true);
    fireEvent.change(first.container.querySelector('input[type="file"]')!, {
      target: { files: [new File(['condition'], '失败时保留.txt')] },
    });
    await waitFor(() => expect(screen.getByRole('button', { name: 'Send' })).toBeEnabled());
    fireEvent.click(screen.getByRole('button', { name: 'Send' }));
    await waitFor(() => expect(first.handleSubmit).toHaveBeenCalledOnce());
    await waitFor(() => expect(screen.getByRole('button', { name: 'Send' })).toBeEnabled());
    expect(first.input).toHaveValue('创建失败不能丢失');
    expect(screen.getByText('失败时保留.txt')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Send' }));
    await waitFor(() => expect(first.input).toHaveValue(''));
    first.unmount();
    const second = composer('', { sessionId: null });
    expect(second.input).toHaveValue('');
    expect(screen.queryByText('失败时保留.txt')).not.toBeInTheDocument();
  });

  const pixels =
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/lXkAAAAASUVORK5CYII=';
  const dataUrl = `data:image/png;base64,${pixels}`;
  const imageStore = new Map<string, Uint8Array>();
  let originalStore: typeof window.electron.storeFileAttachment;
  let originalRead: typeof window.electron.readStoredAttachmentImage;
  let stored: Mock<typeof window.electron.storeFileAttachment>;
  let read: Mock<typeof window.electron.readStoredAttachmentImage>;
  beforeEach(() => {
    imageStore.clear();
    originalStore = window.electron.storeFileAttachment;
    originalRead = window.electron.readStoredAttachmentImage;
    stored = vi.fn(async (name: string, bytes: Uint8Array) => {
      const path = `/owned-attachments/file-${imageStore.size}/${name}`;
      imageStore.set(path, bytes);
      return path;
    });
    read = vi.fn(async (filePath: string) => {
      if (!imageStore.has(filePath)) throw new Error('图片已不存在');
      return { filePath, dataUrl };
    });
    window.electron.storeFileAttachment = stored;
    window.electron.readStoredAttachmentImage = read;
    attachments.compress.mockResolvedValue(dataUrl);
  });
  afterEach(() => {
    window.electron.storeFileAttachment = originalStore;
    window.electron.readStoredAttachmentImage = originalRead;
  });
  const imageFile = () =>
    new File([Uint8Array.from(window.atob(pixels), (c) => c.charCodeAt(0))], '原图片.png', {
      type: 'image/png',
    });
  const enterImage = (mode: string, result: ReturnType<typeof composer>) => {
    if (mode === 'picker')
      fireEvent.change(result.container.querySelector('input[type="file"]')!, {
        target: { files: [imageFile()] },
      });
    else if (mode === 'clipboard')
      fireEvent.paste(result.input, { clipboardData: { files: [imageFile()], getData: () => '' } });
    else
      fireEvent.drop(result.container.querySelector('[data-drop-zone]')!, {
        dataTransfer: { files: [imageFile()] },
      });
  };

  it('finishes saving a pasted image after its new chat moves to another project', async () => {
    let finish!: (path: string) => void;
    stored.mockImplementationOnce(() => new Promise<string>((resolve) => (finish = resolve)));
    const first = composer('view', { sessionId: null });
    enterImage('clipboard', first);
    await waitFor(() => expect(stored).toHaveBeenCalledOnce());
    first.rerender(<ChatInput {...first.props} workingDir="/project/other" />);
    await act(async () => finish('/owned-attachments/migrated.png'));
    expect(first.input).toHaveValue('view');
    expect(screen.queryByText(/图片草稿尚未保存完成/)).toBeNull();
    expect(screen.getByAltText(/Pasted image/)).toHaveAttribute('src', dataUrl);
    expect(screen.getByRole('button', { name: 'Send' })).toBeEnabled();
  });

  it('settles an interrupted image card when its original store really finishes after remount', async () => {
    let finish!: (path: string) => void;
    stored.mockImplementationOnce(() => new Promise<string>((resolve) => (finish = resolve)));
    const first = composer();
    enterImage('clipboard', first);
    await waitFor(() => expect(stored).toHaveBeenCalledOnce());
    first.unmount();
    const second = composer();
    expect(screen.getByText(/图片草稿尚未保存完成/)).toBeInTheDocument();
    await act(async () => finish('/owned-attachments/late-image.png'));
    expect(screen.queryByText(/图片草稿尚未保存完成/)).not.toBeInTheDocument();
    expect(second.container.querySelector('img')).toHaveAttribute('src', dataUrl);
    expect(screen.getByRole('button', { name: 'Send' })).toBeEnabled();
  });

  it.each(['picker', 'clipboard', 'drop'])(
    'restores real %s image bytes without base64 storage and consumes them after send',
    async (mode) => {
      const first = composer('图片说明');
      enterImage(mode, first);
      await waitFor(() => expect(stored).toHaveBeenCalledOnce());
      await waitFor(() => expect(screen.getByRole('button', { name: 'Send' })).toBeEnabled());
      expect(first.container.querySelector('img')).toHaveAttribute('src', dataUrl);
      expect(JSON.stringify({ ...localStorage })).not.toContain(pixels);
      first.unmount();
      const second = composer();
      await waitFor(() =>
        expect(second.container.querySelector('img')).toHaveAttribute('src', dataUrl)
      );
      expect(read).toHaveBeenCalledOnce();
      expect(second.input).toHaveValue('图片说明');
      fireEvent.click(screen.getByRole('button', { name: 'Send' }));
      await waitFor(() =>
        expect(second.handleSubmit).toHaveBeenCalledWith({
          msg: '图片说明',
          images: [{ data: pixels, mimeType: 'image/png' }],
        })
      );
      second.unmount();
      const third = composer();
      expect(third.container.querySelector('img')).not.toBeInTheDocument();
      expect(third.input).toHaveValue('');
    }
  );

  it('keeps a usable current image and an honest warning when saving its bytes fails', async () => {
    stored.mockRejectedValueOnce(new Error('磁盘不可写'));
    const first = composer('保留当前图片');
    enterImage('clipboard', first);
    expect(await screen.findByText(/图片草稿未能保存.*磁盘不可写/)).toBeInTheDocument();
    expect(first.container.querySelector('img')).toHaveAttribute('src', dataUrl);
    expect(screen.getByRole('button', { name: 'Send' })).toBeEnabled();
    expect(JSON.stringify({ ...localStorage })).not.toContain(pixels);
    first.unmount();
    const second = composer();
    expect(screen.getByText(/图片草稿尚未保存完成/)).toBeInTheDocument();
    expect(second.input).toHaveValue('保留当前图片');
    expect(second.container.querySelector('img')).not.toBeInTheDocument();
  });

  it('retains an image error card rather than endless loading when a saved image cannot be read', async () => {
    const first = composer();
    enterImage('picker', first);
    await waitFor(() => expect(screen.getByRole('button', { name: 'Send' })).toBeEnabled());
    first.unmount();
    imageStore.clear();
    const second = composer();
    expect(await screen.findByText(/图片草稿无法恢复.*图片已不存在/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Send' })).toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: 'Remove image' }));
    expect(second.container.querySelector('img')).not.toBeInTheDocument();
  });

  it('settles clipboard image loading after compression rejects', async () => {
    attachments.compress.mockRejectedValueOnce(new Error('解码失败'));
    const result = composer('压缩失败仍保留文字');
    enterImage('clipboard', result);
    expect(await screen.findByText('Failed to read image file')).toBeInTheDocument();
    expect(stored).not.toHaveBeenCalled();
    expect(screen.getByRole('button', { name: 'Send' })).toBeEnabled();
    expect(result.input).toHaveValue('压缩失败仍保留文字');
  });

  it('isolates saved drafts by both session and directory, including same-directory sessions', async () => {
    const first = composer('只属于第一会话', { sessionId: 'first' });
    fireEvent.change(first.container.querySelector('input[type="file"]')!, {
      target: { files: [new File(['a'], 'only-first.txt')] },
    });
    await waitFor(() => expect(screen.getByRole('button', { name: 'Send' })).toBeEnabled());
    first.unmount();
    const otherSession = composer('', { sessionId: 'second' });
    expect(otherSession.input).toHaveValue('');
    expect(screen.queryByText('only-first.txt')).not.toBeInTheDocument();
    otherSession.unmount();
    const otherDirectory = composer('', { sessionId: 'first', workingDir: '/project/other' });
    expect(otherDirectory.input).toHaveValue('');
    expect(screen.queryByText('only-first.txt')).not.toBeInTheDocument();
    otherDirectory.unmount();
    const restored = composer('', { sessionId: 'first' });
    expect(restored.input).toHaveValue('只属于第一会话');
    expect(screen.getByText('only-first.txt')).toBeInTheDocument();
  });

  it('does not revive removed files after remount and retains later files during a delayed send', async () => {
    const originalWorkflow = window.electron.workflow;
    let finish!: () => void;
    window.electron.workflow = {
      ...originalWorkflow,
      stageAttachments: vi.fn(() => new Promise<void>((resolve) => (finish = resolve))),
    } as typeof originalWorkflow;
    try {
      const first = composer('发送旧附件');
      fireEvent.change(first.container.querySelector('input[type="file"]')!, {
        target: { files: [new File(['old'], 'old.txt')] },
      });
      await waitFor(() => expect(screen.getByRole('button', { name: 'Send' })).toBeEnabled());
      fireEvent.click(screen.getByRole('button', { name: 'Send' }));
      fireEvent.change(first.input, { target: { value: '保留新附件' } });
      fireEvent.change(first.container.querySelector('input[type="file"]')!, {
        target: { files: [new File(['new'], 'new.txt')] },
      });
      await screen.findByText('new.txt');
      await act(async () => finish());
      first.unmount();
      const second = composer();
      expect(second.input).toHaveValue('保留新附件');
      expect(screen.queryByText('old.txt')).not.toBeInTheDocument();
      expect(screen.getByText('new.txt')).toBeInTheDocument();
      fireEvent.click(screen.getByRole('button', { name: 'Remove file' }));
      second.unmount();
      composer();
      expect(screen.queryByText('new.txt')).not.toBeInTheDocument();
    } finally {
      await act(async () => finish?.());
      window.electron.workflow = originalWorkflow;
    }
  });

  it('clears session metadata without deleting shared image bytes or resurrecting a pending save', async () => {
    const { clearSessionDrafts } = await import('../utils/chatDraftStorage');
    let finish!: (path: string) => void;
    stored.mockImplementationOnce(() => new Promise<string>((resolve) => (finish = resolve)));
    const first = composer('删除会话前', { sessionId: 'deleted-only-session' });
    enterImage('clipboard', first);
    await waitFor(() => expect(stored).toHaveBeenCalledOnce());
    first.unmount();
    imageStore.set('/owned-attachments/shared.png', new Uint8Array([1, 2, 3]));
    expect(clearSessionDrafts('deleted-only-session')).toBeNull();
    await act(async () => finish('/owned-attachments/shared.png'));
    const second = composer('', { sessionId: 'deleted-only-session' });
    expect(second.input).toHaveValue('');
    expect(second.container.querySelector('img')).not.toBeInTheDocument();
    expect(imageStore.has('/owned-attachments/shared.png')).toBe(true);
    expect([...Array(localStorage.length)].map((_, index) => localStorage.key(index))).not.toEqual(
      expect.arrayContaining([expect.stringContaining('deleted-only-session')])
    );
  });

  it('migrates a saved legacy reference into its own lane without duplicating ordinary files', async () => {
    const referenceFile = {
      id: 'old-reference-file',
      path: '/attachments/引用.工程引用.json',
      name: '引用.工程引用.json',
      type: 'application/json',
      isImage: false,
      origin: 'native',
      referenceId: 'original-reference-id',
      snapshot: JSON.stringify({
        reference: engineeringReference('original-reference-id', '引用'),
      }),
    };
    window.sessionStorage.setItem(
      `particraft.reference-attachments:${directory}`,
      JSON.stringify([referenceFile])
    );
    const first = composer('保留引用身份');
    expect(screen.getByText('引用')).toBeInTheDocument();
    expect(attachments.path).not.toHaveBeenCalled();
    expect(window.sessionStorage.getItem(`particraft.reference-attachments:${directory}`)).toBeNull();
    first.unmount();
    const second = composer();
    expect(screen.getAllByText('引用')).toHaveLength(1);
    fireEvent.click(screen.getByRole('button', { name: 'Send' }));
    await waitFor(() =>
      expect(second.handleSubmit).toHaveBeenCalledWith({
        msg: '保留引用身份 "/attachments/引用.工程引用.json"',
        images: [],
      })
    );
    const entries = [...Array(localStorage.length)]
      .map((_, index) => localStorage.key(index)!)
      .filter((key) => key.includes('local-files'));
    expect(entries.map((key) => localStorage.getItem(key)).join('')).not.toContain(
      referenceFile.path
    );
  });

  it('shows a metadata write failure while retaining the editable current draft', async () => {
    const result = composer('', { sessionId: 'quota-only-session' });
    const write = vi.spyOn(window.Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('quota');
    });
    try {
      fireEvent.change(result.input, { target: { value: '缓存失败也不丢文字' } });
      expect(screen.getByRole('status')).toHaveTextContent('草稿未能保存');
      expect(result.input).toHaveValue('缓存失败也不丢文字');
    } finally {
      write.mockRestore();
    }
  });
});

describe('independent draft review lifecycle gaps', () => {
  it.each(['file', 'reference'])(
    'settles an interrupted %s card when its original storage finishes',
    async (kind) => {
      let finish!: (path: string) => void;
      attachments.path.mockImplementationOnce(
        () => new Promise<string>((resolve) => (finish = resolve))
      );
      const first = composer();
      if (kind === 'reference') reference([engineeringReference('late-reference', '晚到引用')]);
      else
        fireEvent.change(first.container.querySelector('input[type="file"]')!, {
          target: { files: [new File(['pending'], '晚到文件.txt')] },
        });
      await waitFor(() => expect(attachments.path).toHaveBeenCalledOnce());
      first.unmount();
      const second = composer();
      expect(screen.getByRole('button', { name: 'Send' })).toBeDisabled();
      await act(async () => finish('/attachments/actual-stored-attachment.json'));
      expect(screen.getByRole('button', { name: 'Send' })).toBeEnabled();
      second.unmount();
    }
  );

  it('keeps text and files entered before the conversation directory finishes loading', async () => {
    const first = composer('', { sessionId: 'loading-conversation', workingDir: undefined });
    fireEvent.change(first.input, { target: { value: '目录加载期间输入的文字' } });
    fireEvent.change(first.container.querySelector('input[type="file"]')!, {
      target: { files: [new File(['pending'], '加载期间的附件.txt')] },
    });
    await waitFor(() => expect(screen.getByRole('button', { name: 'Send' })).toBeEnabled());
    first.rerender(<ChatInput {...first.props} workingDir={directory} />);
    expect(first.input).toHaveValue('目录加载期间输入的文字');
    expect(screen.getByText('加载期间的附件.txt')).toBeInTheDocument();
    first.unmount();
    const second = composer('', { sessionId: 'loading-conversation' });
    expect(second.input).toHaveValue('目录加载期间输入的文字');
    expect(screen.getByText('加载期间的附件.txt')).toBeInTheDocument();
  });

  it('keeps both saved and pending text when the loaded directory already has a draft', () => {
    const key =
      'particraft.chat-draft.v1:' + JSON.stringify(['loading-conversation', directory, 'text']);
    localStorage.setItem(key, JSON.stringify({ version: 1, value: '已有的持久草稿' }));
    const first = composer('', { sessionId: 'loading-conversation', workingDir: undefined });
    fireEvent.change(first.input, { target: { value: '加载期间的新输入' } });
    first.rerender(<ChatInput {...first.props} workingDir={directory} />);
    expect(first.input).toHaveValue('已有的持久草稿\n加载期间的新输入');
  });

  it('finishes a pending file registration in its adopted directory without reviving a removed item', async () => {
    let finish!: (path: string) => void;
    attachments.path.mockImplementationOnce(
      () => new Promise<string>((resolve) => (finish = resolve))
    );
    const first = composer('', { sessionId: 'loading-conversation', workingDir: undefined });
    fireEvent.change(first.container.querySelector('input[type="file"]')!, {
      target: { files: [new File(['pending'], '仍在登记.txt')] },
    });
    first.rerender(<ChatInput {...first.props} workingDir={directory} />);
    expect(screen.getByText('仍在登记.txt')).toBeInTheDocument();
    await act(async () => finish('/attachments/仍在登记.txt'));
    expect(screen.getByRole('button', { name: 'Send' })).toBeEnabled();
    first.unmount();
    const second = composer('', { sessionId: 'loading-conversation' });
    expect(screen.getByText('仍在登记.txt')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Send' })).toBeEnabled();
    fireEvent.click(screen.getByRole('button', { name: 'Remove file' }));
    expect(screen.queryByText('仍在登记.txt')).not.toBeInTheDocument();
    second.unmount();
  });

  it('does not transfer a pending draft into a different conversation', async () => {
    const first = composer('', { sessionId: 'loading-A', workingDir: undefined });
    fireEvent.change(first.input, { target: { value: '仅属于尚未加载的A' } });
    fireEvent.change(first.container.querySelector('input[type="file"]')!, {
      target: { files: [new File(['A'], '只属于A.txt')] },
    });
    await screen.findByText('只属于A.txt');
    first.rerender(<ChatInput {...first.props} sessionId="loading-B" workingDir={directory} />);
    expect(first.input).toHaveValue('');
    expect(screen.queryByText('只属于A.txt')).not.toBeInTheDocument();
  });

  it('does not replay an old example suggestion over another directory draft', () => {
    const key = chatDraftKey({ sessionId: null, directory: '/project/other' }, 'text');
    localStorage.setItem(key, JSON.stringify({ version: 1, value: '目录B已保存的草稿' }));
    const suggestion = { text: '只选择过一次的示例', revision: 1 };
    const first = composer('', { sessionId: null, draftSuggestion: suggestion });
    expect(first.input).toHaveValue(suggestion.text);
    first.rerender(<ChatInput {...first.props} workingDir="/project/other" />);
    expect(first.input).toHaveValue('目录B已保存的草稿');
    first.rerender(
      <ChatInput
        {...first.props}
        workingDir="/project/other"
        draftSuggestion={{ text: '新选择的示例', revision: 2 }}
      />
    );
    expect(first.input).toHaveValue('新选择的示例');
  });

  it('consumes an unchanged old text after remount when its original send succeeds', async () => {
    const previous = window.electron.workflow;
    let finish!: () => void;
    window.electron.workflow = {
      ...previous,
      stageAttachments: vi.fn(() => new Promise<void>((resolve) => (finish = resolve))),
    } as typeof previous;
    try {
      const first = composer('确实已经发送的文字');
      fireEvent.click(screen.getByRole('button', { name: 'Send' }));
      first.unmount();
      const second = composer();
      await act(async () => finish());
      expect(first.handleSubmit).toHaveBeenCalledOnce();
      expect(second.input).toHaveValue('');
    } finally {
      await act(async () => finish?.());
      window.electron.workflow = previous;
    }
  });

  it('preserves an edited draft even when its text returns to the submitted value after remount', async () => {
    const previous = window.electron.workflow;
    let finish!: () => void;
    window.electron.workflow = {
      ...previous,
      stageAttachments: vi.fn(() => new Promise<void>((resolve) => (finish = resolve))),
    } as typeof previous;
    try {
      const first = composer('相同文字但属于新的编辑');
      fireEvent.click(screen.getByRole('button', { name: 'Send' }));
      first.unmount();
      const second = composer();
      fireEvent.change(second.input, { target: { value: '中间改过一次' } });
      fireEvent.change(second.input, { target: { value: '相同文字但属于新的编辑' } });
      await act(async () => finish());
      expect(first.handleSubmit).toHaveBeenCalledOnce();
      expect(second.input).toHaveValue('相同文字但属于新的编辑');
    } finally {
      await act(async () => finish?.());
      window.electron.workflow = previous;
    }
  });

  it('types into the new directory after a same-instance scope switch without modifying old text', async () => {
    const first = composer('', { sessionId: null });
    fireEvent.change(first.input, { target: { value: '目录A的文字' } });
    first.rerender(<ChatInput {...first.props} workingDir="/project/other" />);
    expect(first.input).toHaveValue('目录A的文字');
    expect(first.draftRef.current).toBe('目录A的文字');
    fireEvent.change(first.input, { target: { value: '目录B的新文字' } });
    expect(first.input).toHaveValue('目录B的新文字');
    const key = chatDraftKey({ sessionId: null, directory }, 'text');
    expect(JSON.parse(localStorage.getItem(key)!).value).toBe('目录A的文字');
  });

  it('does not restore a removed ordinary file when its old unmounted registration finishes', async () => {
    let finish!: (path: string) => void;
    attachments.path.mockImplementationOnce(
      () => new Promise<string>((resolve) => (finish = resolve))
    );
    const first = composer('保留文字');
    fireEvent.change(first.container.querySelector('input[type="file"]')!, {
      target: { files: [new File(['a'], '跨重建已移除文件.txt')] },
    });
    await waitFor(() => expect(attachments.path).toHaveBeenCalledOnce());
    first.unmount();
    const second = composer();
    fireEvent.click(screen.getByRole('button', { name: 'Remove file' }));
    expect(screen.queryByText('跨重建已移除文件.txt')).not.toBeInTheDocument();
    await act(async () => finish('/attachments/跨重建已移除文件.txt'));
    expect(screen.queryByText('跨重建已移除文件.txt')).not.toBeInTheDocument();
    second.unmount();
  });

  it('does not restore a removed reference when its old unmounted storage finishes', async () => {
    let finish!: (path: string) => void;
    attachments.path.mockImplementationOnce(
      () => new Promise<string>((resolve) => (finish = resolve))
    );
    const first = composer('保留引用说明');
    reference([engineeringReference('old-pending-reference', '已移除跨重建引用')]);
    await waitFor(() => expect(attachments.path).toHaveBeenCalledOnce());
    first.unmount();
    const second = composer();
    fireEvent.click(screen.getByRole('button', { name: 'Remove file' }));
    expect(screen.queryByText('已移除跨重建引用')).not.toBeInTheDocument();
    await act(async () => finish('/attachments/已移除跨重建引用.json'));
    expect(screen.queryByText('已移除跨重建引用')).not.toBeInTheDocument();
    second.unmount();
  });

  it('keeps new text entered after remount when an old staged send is accepted', async () => {
    const oldWorkflow = window.electron.workflow;
    let finish!: () => void;
    const stage = vi.fn(() => new Promise<void>((resolve) => (finish = resolve)));
    window.electron.workflow = { ...oldWorkflow, stageAttachments: stage } as typeof oldWorkflow;
    try {
      const first = composer('旧页面待发送文字');
      fireEvent.click(screen.getByRole('button', { name: 'Send' }));
      await waitFor(() => expect(stage).toHaveBeenCalledOnce());
      first.unmount();
      const second = composer();
      fireEvent.change(second.input, { target: { value: '重建后输入的新草稿' } });
      await act(async () => finish());
      await waitFor(() => expect(first.handleSubmit).toHaveBeenCalledOnce());
      expect(second.input).toHaveValue('重建后输入的新草稿');
      second.unmount();
    } finally {
      window.electron.workflow = oldWorkflow;
    }
  });

  it('does not restore a removed image when its old unmounted preview finishes', async () => {
    const oldRead = window.electron.readStoredAttachmentImage;
    let finish!: (value: { filePath: string; dataUrl: string }) => void;
    const imagePath = '/owned-attachments/source.png';
    const dataUrl = 'data:image/png;base64,iVBORw0KGgo=';
    const key =
      'particraft.chat-draft.v1:' + JSON.stringify(['active-session', directory, 'pasted-images']);
    localStorage.setItem(
      key,
      JSON.stringify({
        version: 1,
        value: [{ id: 'review-restored-image', imagePath, isLoading: false }],
      })
    );
    const read = vi
      .fn()
      .mockImplementationOnce(() => new Promise((resolve) => (finish = resolve)))
      .mockResolvedValue({ filePath: imagePath, dataUrl });
    window.electron.readStoredAttachmentImage = read;
    try {
      const first = composer('图片说明');
      await waitFor(() => expect(read).toHaveBeenCalledOnce());
      first.unmount();
      const second = composer();
      await waitFor(() =>
        expect(second.container.querySelector('img')).toHaveAttribute('src', dataUrl)
      );
      fireEvent.click(screen.getByRole('button', { name: 'Remove image' }));
      expect(screen.queryByRole('button', { name: 'Remove image' })).not.toBeInTheDocument();
      await act(async () => finish({ filePath: imagePath, dataUrl }));
      expect(screen.queryByRole('button', { name: 'Remove image' })).not.toBeInTheDocument();
      second.unmount();
    } finally {
      window.electron.readStoredAttachmentImage = oldRead;
    }
  });
});

describe('new pending scope and legacy migration boundaries', () => {
  it('adopts saved pending text and files after remount and does not revive a sent draft through the provisional lane', async () => {
    const sessionId = 'pending-adopt-remount-new-20261019';
    const first = composer('', { sessionId, workingDir: undefined });
    fireEvent.change(first.input, { target: { value: '尚未知道目录的完整草稿' } });
    fireEvent.change(first.container.querySelector('input[type="file"]')!, {
      target: { files: [new File(['actual pending bytes'], '已保存的临时附件.txt')] },
    });
    await waitFor(() => expect(screen.getByRole('button', { name: 'Send' })).toBeEnabled());
    first.unmount();
    const second = composer('', { sessionId });
    expect(second.input).toHaveValue('尚未知道目录的完整草稿');
    expect(screen.getByText('已保存的临时附件.txt')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Send' }));
    await waitFor(() => expect(second.input).toHaveValue(''));
    second.unmount();
    const third = composer('', { sessionId, workingDir: undefined });
    expect(third.input).toHaveValue('');
    expect(screen.queryByText('已保存的临时附件.txt')).not.toBeInTheDocument();
  });

  it('does not revive a removed item when its old pending-directory callback finishes after another composer adopts the lane', async () => {
    const sessionId = 'pending-old-callback-new-20261019';
    let finish!: (path: string) => void;
    attachments.path.mockImplementationOnce(
      () => new Promise<string>((resolve) => (finish = resolve))
    );
    const first = composer('', { sessionId, workingDir: undefined });
    fireEvent.change(first.container.querySelector('input[type="file"]')!, {
      target: { files: [new File(['pending'], '迁移后已删除的附件.txt')] },
    });
    await waitFor(() => expect(attachments.path).toHaveBeenCalledOnce());
    first.unmount();
    const second = composer('', { sessionId });
    fireEvent.click(screen.getByRole('button', { name: 'Remove file' }));
    await act(async () => finish('/attachments/迁移后已删除的附件.txt'));
    expect(screen.queryByText('迁移后已删除的附件.txt')).not.toBeInTheDocument();
    second.unmount();
    composer('', { sessionId, workingDir: undefined });
    expect(screen.queryByText('迁移后已删除的附件.txt')).not.toBeInTheDocument();
  });

  it('retains provisional text when adoption cannot save, then consumes its source after a genuine successful edit', () => {
    const sessionId = 'pending-save-failure-new-20261019';
    const first = composer('', { sessionId, workingDir: undefined });
    fireEvent.change(first.input, { target: { value: '迁移前保留的草稿' } });
    const key = 'particraft.chat-draft.v1:' + JSON.stringify([sessionId, directory, 'text']);
    const original = window.Storage.prototype.setItem;
    const write = vi.spyOn(window.Storage.prototype, 'setItem').mockImplementation(function (
      this: typeof window.localStorage,
      name,
      value
    ) {
      if (name === key) throw new Error('迁移目标暂时不可写');
      return original.call(this, name, value);
    });
    try {
      first.rerender(<ChatInput {...first.props} workingDir={directory} />);
      expect(first.input).toHaveValue('迁移前保留的草稿');
      expect(screen.getByRole('status')).toHaveTextContent('草稿未能保存');
    } finally {
      write.mockRestore();
    }
    fireEvent.change(first.input, { target: { value: '恢复存储后继续编辑' } });
    first.unmount();
    const second = composer('', { sessionId });
    expect(second.input).toHaveValue('恢复存储后继续编辑');
  });

  it('deduplicates equivalent legacy snapshots while retaining a changed snapshot and a current saved path', () => {
    const sessionId = 'legacy-dedup-new-20261019';
    const legacy = {
      id: 'legacy-dedup',
      path: '/attachments/旧副本.工程引用.json',
      name: '引用.工程引用.json',
      type: 'application/json',
      isImage: false,
      origin: 'native',
      referenceId: 'same-reference-id',
      snapshot: '{"revision":1}',
    };
    const current = { ...legacy, id: 'current-dedup', path: '/attachments/当前副本.工程引用.json' };
    const changed = { ...current, id: 'changed-snapshot', snapshot: '{"revision":2}' };
    window.sessionStorage.setItem(
      `particraft.reference-attachments:${directory}`,
      JSON.stringify([legacy])
    );
    const key = 'particraft.chat-draft.v1:' + JSON.stringify([sessionId, directory, 'references']);
    localStorage.setItem(key, JSON.stringify({ version: 1, value: [current, changed] }));
    composer('', { sessionId });
    expect(JSON.parse(localStorage.getItem(key)!).value).toEqual([current, changed]);
    expect(screen.getAllByText('引用')).toHaveLength(2);
  });

  it('keeps a pending-directory draft when its composer remounts before metadata arrives', async () => {
    const first = composer('', { sessionId: 'pending-reload-new-20261019', workingDir: undefined });
    fireEvent.change(first.input, { target: { value: '目录仍在加载时尚未发送的文字' } });
    fireEvent.change(first.container.querySelector('input[type="file"]')!, {
      target: { files: [new File(['pending saved bytes'], '目录加载期间已保存的附件.txt')] },
    });
    await waitFor(() => expect(screen.getByRole('button', { name: 'Send' })).toBeEnabled());
    first.unmount();
    const second = composer('', {
      sessionId: 'pending-reload-new-20261019',
      workingDir: undefined,
    });
    expect.soft(second.input).toHaveValue('目录仍在加载时尚未发送的文字');
    expect.soft(screen.queryByText('目录加载期间已保存的附件.txt')).toBeInTheDocument();
  });

  it('merges retained legacy references with an already persisted current reference lane', () => {
    const sessionId = 'legacy-coexist-new-20261019';
    const legacy = {
      id: 'legacy-source-item',
      path: '/attachments/旧版本引用.工程引用.json',
      name: '旧版本引用.工程引用.json',
      type: 'application/json',
      isImage: false,
      origin: 'native',
      referenceId: 'legacy-reference-id',
      snapshot: '{"source":"legacy-retained"}',
    };
    const current = {
      ...legacy,
      id: 'current-source-item',
      path: '/attachments/新版本引用.工程引用.json',
      name: '新版本引用.工程引用.json',
      referenceId: 'current-reference-id',
      snapshot: '{"source":"current-persisted"}',
    };
    window.sessionStorage.setItem(
      `particraft.reference-attachments:${directory}`,
      JSON.stringify([legacy])
    );
    const key = 'particraft.chat-draft.v1:' + JSON.stringify([sessionId, directory, 'references']);
    localStorage.setItem(key, JSON.stringify({ version: 1, value: [current] }));
    composer('', { sessionId });
    expect.soft(screen.queryByText('旧版本引用')).toBeInTheDocument();
    expect.soft(screen.queryByText('新版本引用')).toBeInTheDocument();
    expect.soft(JSON.parse(localStorage.getItem(key)!).value).toEqual(
      expect.arrayContaining([
        expect.objectContaining({
          id: legacy.id,
          referenceId: legacy.referenceId,
          path: legacy.path,
        }),
        expect.objectContaining({
          id: current.id,
          referenceId: current.referenceId,
          path: current.path,
        }),
      ])
    );
    expect(window.sessionStorage.getItem(`particraft.reference-attachments:${directory}`)).toBeNull();
  });

  it('keeps an old pending reference in its original scope when a different conversation loads', async () => {
    let finish!: (path: string) => void;
    attachments.path.mockImplementationOnce(
      () => new Promise<string>((resolve) => (finish = resolve))
    );
    const first = composer('', { sessionId: 'old-reference-scope-A', workingDir: directory });
    reference(
      [engineeringReference('old-ref', '只属于旧会话的引用')],
      directory,
      'old-reference-scope-A'
    );
    await waitFor(() => expect(attachments.path).toHaveBeenCalledOnce());
    const nextDirectory = '/project/new-reference-scope-B';
    first.rerender(
      <ChatInput {...first.props} sessionId="new-reference-scope-B" workingDir={nextDirectory} />
    );
    reference(
      [engineeringReference('new-ref', '只属于新会话的引用')],
      nextDirectory,
      'new-reference-scope-B'
    );
    await waitFor(() => expect(screen.getByRole('button', { name: 'Send' })).toBeEnabled());
    await act(async () => finish('/attachments/旧会话的真实引用.json'));
    expect(screen.queryByText('只属于旧会话的引用')).not.toBeInTheDocument();
    expect(screen.getByText('只属于新会话的引用')).toBeInTheDocument();
    const oldKey =
      'particraft.chat-draft.v1:' +
      JSON.stringify(['old-reference-scope-A', directory, 'references']);
    expect(JSON.parse(localStorage.getItem(oldKey)!).value).toEqual(
      expect.arrayContaining([
        expect.objectContaining({
          path: '/attachments/旧会话的真实引用.json',
          referenceId: 'ref-old-ref',
        }),
      ])
    );
  });
});
