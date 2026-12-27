import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { methods } from '@agentclientprotocol/sdk';
import ChatInput from './ChatInput';
import { useChatSession } from '../hooks/useChatSession';
import { IntlTestWrapper } from '../i18n/test-utils';
import { ChatState } from '../types/chatState';
import type { Session } from '../types/session';
import type { WorkflowState } from '../workflow/types';
import { acpChatSessionActions, acpChatSessionStore } from '../acp/chatSessionStore';

const mock = vi.hoisted(() => ({
  request: vi.fn(),
  answer: vi.fn(),
  workflow: null as WorkflowState | null,
}));
vi.mock('../acp/acpConnection', () => ({
  isAcpRecovering: () => false,
  getAcpClient: async () => ({
    connection: { agent: { request: mock.request } },
    particraft: {
      sessionInfo_unstable: async () => ({
        session: { _meta: { providerId: 'configured', modelId: 'deepseek-flash' } },
      }),
    },
  }),
}));
vi.mock('../acp/studioContext', () => ({ applyStudioContext: vi.fn() }));
vi.mock('../acp/sessions', async (original) => ({
  ...(await original<typeof import('../acp/sessions')>()),
  ensureAcpSessionActivated: vi.fn(async () => {}),
}));
vi.mock('../acp/chatSessionController', async (original) => {
  const actual = await original<typeof import('../acp/chatSessionController')>();
  return {
    ...actual,
    acpChatSessionController: { ...actual.acpChatSessionController, loadSession: vi.fn() },
  };
});
vi.mock('../toasts', () => ({ toastError: vi.fn(), toastSuccess: vi.fn() }));
vi.mock('./alerts', () => ({
  AlertType: { Error: 'error', Warning: 'warning', Info: 'info' },
  useAlerts: () => ({ addAlert: vi.fn(), clearAlerts: vi.fn() }),
}));
vi.mock('./ModelAndProviderContext', () => ({
  useModelAndProvider: () => ({
    currentModel: 'deepseek-flash',
    currentProvider: 'configured',
    getCurrentModelAndProvider: async () => ({}),
  }),
}));
vi.mock('../workflow/useWorkflow', () => ({ useWorkflow: () => ({ state: mock.workflow }) }));
vi.mock('../workflow/WorkflowControls', async (original) => ({
  ...(await original<typeof import('../workflow/WorkflowControls')>()),
  AutomationSelector: () => null,
}));
vi.mock('./Geometry/NativeGeometryPanel', () => ({ useNativeGeometryState: () => null }));
vi.mock('./settings/models/bottom_bar/ModelsBottomBar', () => ({ default: () => null }));
vi.mock('./bottom_menu/DirSwitcher', () => ({ DirSwitcher: () => null }));
vi.mock('./bottom_menu/BottomMenuExtensionSelection', () => ({
  BottomMenuExtensionSelection: () => null,
}));
vi.mock('./MentionPopover', () => ({ default: () => null }));
vi.mock('../hooks/useAudioRecorder', () => ({
  useAudioRecorder: () => ({ isEnabled: false, isRecording: false, isTranscribing: false }),
}));
vi.mock('../acp/providers', () => ({
  acpGetProviderDetails: vi.fn(),
  assertProviderUsable: vi.fn(async () => {}),
}));
vi.mock('../utils/canonical', () => ({ fetchCanonicalModelInfo: vi.fn() }));

const id = 'real-card-continuation';
const originalWorkflow = window.electron.workflow;
function Harness() {
  const chat = useChatSession({ sessionId: id, onStreamFinish: vi.fn() });
  return (
    <ChatInput
      sessionId={id}
      workingDir="/qa/card-continuation"
      chatState={chat.chatState}
      hasActiveRun={chat.hasActiveRun}
      handleSubmit={chat.handleSubmit}
      setView={vi.fn()}
      draftRef={{ current: '' }}
      messages={chat.messages}
    />
  );
}
beforeEach(() => {
  vi.clearAllMocks();
  vi.stubGlobal(
    'ResizeObserver',
    class {
      observe() {}
      unobserve() {}
      disconnect() {}
    }
  );
  mock.workflow = {
    references: [],
    activeReferences: [],
    history: [],
    mode: 'guided',
    pending: null,
  } as unknown as WorkflowState;
  window.electron.workflow = {
    ...originalWorkflow,
    answer: mock.answer,
    stageAttachments: vi.fn(async () => {}),
  };
  mock.answer.mockResolvedValue('已确认按当前参数继续。');
  mock.request.mockImplementation(async (method) => {
    if (method === methods.agent.session.prompt) {
      acpChatSessionActions.applyAcpSessionNotification({
        sessionId: id,
        update: {
          sessionUpdate: 'agent_message_chunk',
          content: { type: 'text', text: '已继续。' },
        },
      });
      return { stopReason: 'end_turn' };
    }
    return {};
  });
  acpChatSessionActions.finishSessionLoad(id, {
    id,
    name: 'QA',
    working_dir: '/qa/card-continuation',
    provider_name: 'configured',
    model_config: { model_name: 'deepseek-flash', toolshim: false },
    conversation: [],
  } as unknown as Session);
});
afterEach(() => {
  window.electron.workflow = originalWorkflow;
  acpChatSessionActions.deleteSnapshot(id);
});

it('preserves a real decision-card continuation through composer, hook, controller and ACP prompt metadata', async () => {
  mock.workflow!.pending = {
    id: 'current-decision',
    stage: 'discretization',
    subject: 'mesh',
    title: '核对网格尺寸',
    description: '采用5毫米网格。',
    createdAt: '',
    options: [{ label: '采用5毫米', description: '', action: 'continue' }],
  };
  render(<Harness />, { wrapper: IntlTestWrapper });
  fireEvent.click(screen.getByRole('radio', { name: /采用5毫米/ }));
  await act(async () => {
    fireEvent.click(screen.getByRole('button', { name: 'Confirm & continue' }));
  });
  await waitFor(() =>
    expect(mock.request).toHaveBeenCalledWith(
      methods.agent.session.prompt,
      expect.objectContaining({
        sessionId: id,
        prompt: [{ type: 'text', text: '已确认按当前参数继续。' }],
        _meta: {
          particraft: expect.objectContaining({
            unrolledAgentLoop: true,
            smartRoutingContinuation: true,
          }),
        },
      })
    )
  );
  expect(mock.answer).toHaveBeenCalledExactlyOnceWith(
    '/qa/card-continuation',
    'current-decision',
    0,
    '',
    false
  );
});

it('does not infer a continuation from ordinary confirmation words without a host decision', async () => {
  render(<Harness />, { wrapper: IntlTestWrapper });
  fireEvent.change(screen.getByTestId('chat-input'), { target: { value: '确认按5mm生成网格' } });
  await act(async () => {
    fireEvent.click(screen.getByRole('button', { name: 'Send' }));
  });
  await waitFor(() =>
    expect(mock.request).toHaveBeenCalledWith(
      methods.agent.session.prompt,
      expect.objectContaining({
        _meta: {
          particraft: expect.objectContaining({
            unrolledAgentLoop: true,
            smartRoutingContinuation: false,
          }),
        },
      })
    )
  );
  expect(mock.answer).not.toHaveBeenCalled();
  expect(acpChatSessionStore.getSnapshot(id)?.chatState).toBe(ChatState.Idle);
});
