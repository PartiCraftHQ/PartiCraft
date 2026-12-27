import type { ComponentProps } from 'react';
import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { IntlTestWrapper } from '../i18n/test-utils';
import { ChatState } from '../types/chatState';
import ChatInput from './ChatInput';

const voice = vi.hoisted(() => ({
  options: null as null | {
    onTranscription: (text: string) => void;
    onError: (text: string) => void;
  },
  enabled: true,
  recording: false,
  transcribing: false,
  starting: false,
  start: vi.fn(),
  stop: vi.fn(),
}));
vi.mock('../hooks/useAudioRecorder', () => ({
  useAudioRecorder: (options: typeof voice.options) => {
    voice.options = options;
    return {
      isEnabled: voice.enabled,
      canConfigureDictation: true,
      dictationProvider: voice.enabled ? 'openai' : null,
      isRecording: voice.recording,
      isTranscribing: voice.transcribing,
      isStarting: voice.starting,
      startRecording: voice.start,
      stopRecording: voice.stop,
    };
  },
}));
vi.mock('./settings/dictation/DictationSettings', () => ({
  DictationSettings: () => <p>Online voice provider setup</p>,
}));
vi.mock('./alerts', () => ({
  AlertType: {},
  useAlerts: () => ({ addAlert: vi.fn(), clearAlerts: vi.fn() }),
}));
vi.mock('./ModelAndProviderContext', () => ({
  useModelAndProvider: () => ({
    currentModel: 'model',
    currentProvider: 'provider',
    getCurrentModelAndProvider: async () => ({}),
  }),
}));
vi.mock('../workflow/useWorkflow', () => ({ useWorkflow: () => ({ state: null }) }));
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
vi.mock('../acp/providers', () => ({ acpGetProviderDetails: vi.fn() }));
vi.mock('../utils/canonical', () => ({ fetchCanonicalModelInfo: vi.fn() }));

beforeEach(() => {
  voice.enabled = true;
  voice.recording = false;
  voice.transcribing = false;
  voice.starting = false;
  voice.start.mockReset();
  voice.stop.mockReset();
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
afterEach(() => vi.unstubAllGlobals());

function composer() {
  const handleSubmit = vi.fn();
  const props: ComponentProps<typeof ChatInput> = {
    sessionId: 'dictation-test',
    workingDir: '/project/qa-tests',
    chatState: ChatState.Idle,
    hasActiveRun: false,
    setView: vi.fn(),
    handleSubmit,
  };
  const result = render(<ChatInput {...props} />, { wrapper: IntlTestWrapper });
  return { ...result, handleSubmit };
}

describe('dictation in the real composer', () => {
  it('preserves line breaks in the existing draft', () => {
    composer();
    fireEvent.change(screen.getByRole('textbox'), { target: { value: '已有内容\n\n' } });
    act(() => voice.options!.onTranscription('补充中文'));
    expect(screen.getByRole('textbox')).toHaveValue('已有内容\n\n补充中文');
  });
  it('inserts Chinese and spoken submit literally without sending', async () => {
    const { handleSubmit } = composer();
    fireEvent.change(screen.getByRole('textbox'), { target: { value: '保留原草稿' } });
    act(() => voice.options!.onTranscription('检查模型（暂不求解） submit'));
    expect(screen.getByRole('textbox')).toHaveValue('保留原草稿 检查模型（暂不求解） submit');
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 150));
    });
    expect(handleSubmit).not.toHaveBeenCalled();
  });

  it('opens online voice provider setup from an unconfigured microphone button', () => {
    voice.enabled = false;
    composer();
    fireEvent.click(screen.getByRole('button', { name: 'Voice dictation' }));
    expect(screen.getByText('Online voice provider setup')).toBeInTheDocument();
  });

  it('allows stopping capture while recognition is in flight', () => {
    voice.recording = true;
    voice.transcribing = true;
    composer();
    fireEvent.click(screen.getByRole('button', { name: 'Stop' }));
    expect(voice.stop).toHaveBeenCalledOnce();
    expect(screen.getByRole('button', { name: 'Send' })).toBeDisabled();
  });
});
