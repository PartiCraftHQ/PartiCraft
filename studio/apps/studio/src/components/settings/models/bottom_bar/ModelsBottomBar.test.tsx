import { describe, it, expect, vi, beforeEach } from 'vitest';
import { act, fireEvent, render, type RenderOptions, screen } from '@testing-library/react';
import ModelsBottomBar from './ModelsBottomBar';
import openAiLogo from '../../providers/modal/subcomponents/icons/openai.svg';
import deepSeekLogo from '../../providers/modal/subcomponents/icons/deepseek-color.svg';
import { IntlTestWrapper } from '../../../../i18n/test-utils';
import { setWindowRoutingPolicy } from '../../../../acp/windowRoutingPolicy';
import { acpChatSessionActions } from '../../../../acp/chatSessionStore';
import { acpReadModelThinkingEffort } from '../../../../acp/providers';
import { ChatState } from '../../../../types/chatState';
import type { Session } from '../../../../types/session';
vi.mock('../../../../acp/providers', () => ({
  acpReadModelThinkingEffort: vi.fn(async () => ({
    currentValue: 'high', options: [{ value: 'low', label: 'Low' }, { value: 'high', label: 'High' }],
  })),
}));
vi.mock('../../../../types/prismVisibility', () => ({ prismVisible: true }));

const renderWithIntl = (ui: React.ReactElement, options?: RenderOptions) =>
  render(ui, { wrapper: IntlTestWrapper, ...options });

const createDropdownRef = (): React.RefObject<HTMLDivElement> =>
  ({ current: document.createElement('div') }) as React.RefObject<HTMLDivElement>;

let mockCurrentModel: string | null = 'config-model';
let mockCurrentProvider: string | null = 'config-provider';
const mockGetProviders = vi.fn();
const mockOnModelChanged = vi.fn();

vi.mock('../../../ModelAndProviderContext', () => ({
  useModelAndProvider: () => ({
    currentModel: mockCurrentModel,
    currentProvider: mockCurrentProvider,
  }),
}));

vi.mock('../../../ConfigContext', () => ({
  useConfig: () => ({
    getProviders: mockGetProviders,
  }),
}));

vi.mock('../modelInterface', () => ({
  getProviderMetadata: vi.fn().mockResolvedValue({ display_name: 'Config Provider' }),
  fetchModelReasoning: vi.fn().mockResolvedValue(null),
}));

vi.mock('../predefinedModelsUtils', () => ({
  getModelDisplayName: (model: string) => `Display ${model}`,
}));

vi.mock('../subcomponents/SwitchModelModal', () => ({
  SwitchModelModal: () => <div data-testid="switch-model-modal" />,
}));

vi.mock('../../localInference/ModelSettingsPanel', () => ({
  ModelSettingsPanel: () => null,
}));

vi.mock('../../../ui/scroll-area', () => ({
  ScrollArea: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
}));

describe('ModelsBottomBar', () => {
  beforeEach(() => {
    vi.stubGlobal(
      'ResizeObserver',
      class {
        observe() {}
        unobserve() {}
        disconnect() {}
      }
    );
    vi.clearAllMocks();
    setWindowRoutingPolicy({ policy: 'manual' });
    mockCurrentModel = 'config-model';
    mockCurrentProvider = 'config-provider';
    mockGetProviders.mockResolvedValue([]);
  });

  it('shows a loading placeholder while the active session model is still loading', async () => {
    renderWithIntl(
      <ModelsBottomBar
        sessionId="session-123"
        dropdownRef={createDropdownRef()}
        setView={vi.fn()}
        onModelChanged={mockOnModelChanged}
        sessionLoaded={false}
      />
    );

    expect(screen.getByTestId('model-loading-state')).toHaveTextContent('Loading model...');
  });

  it('shows the active session model once the session has loaded', async () => {
    renderWithIntl(
      <ModelsBottomBar
        sessionId="session-123"
        dropdownRef={createDropdownRef()}
        setView={vi.fn()}
        sessionModel="session-model"
        sessionProvider="session-provider"
        onModelChanged={mockOnModelChanged}
        sessionLoaded={true}
      />
    );

    expect(screen.getByText('Display session-model')).toBeInTheDocument();
    expect(screen.queryByTestId('model-loading-state')).not.toBeInTheDocument();
  });

  it('updates the composer logo with the active session provider', () => {
    const props = {
      sessionId: 'session-logo',
      dropdownRef: createDropdownRef(),
      setView: vi.fn(),
      onModelChanged: mockOnModelChanged,
      sessionLoaded: true,
    };
    const { rerender } = renderWithIntl(
      <ModelsBottomBar {...props} sessionModel="gpt-codex" sessionProvider="chatgpt_codex" />
    );
    const trigger = screen.getByTestId('composer-model-selector');
    expect(trigger.querySelector('img')).toHaveAttribute('src', openAiLogo);

    rerender(
      <ModelsBottomBar
        {...props}
        sessionModel="deepseek-v4-pro"
        sessionProvider="custom_deepseek"
      />
    );
    expect(trigger.querySelector('img')).toHaveAttribute('src', deepSeekLogo);
  });

  it('labels priority service as Fast beside the configured model', async () => {
    vi.mocked(acpReadModelThinkingEffort).mockResolvedValueOnce({
      options: [], currentValue: '',
      serviceTier: { currentValue: 'priority', options: [
        { value: 'default', label: 'Standard' }, { value: 'priority', label: 'Fast' },
      ] },
    });
    renderWithIntl(
      <ModelsBottomBar sessionId={null} sessionModel="gpt" sessionProvider="chatgpt_codex"
        dropdownRef={createDropdownRef()} setView={vi.fn()} onModelChanged={mockOnModelChanged} />
    );
    expect(await screen.findByText('Fast')).toBeVisible();
  });

  it('shows the configured model when there is no active session', async () => {
    renderWithIntl(
      <ModelsBottomBar
        sessionId={null}
        dropdownRef={createDropdownRef()}
        setView={vi.fn()}
        onModelChanged={mockOnModelChanged}
      />
    );

    expect(screen.getByText('Display config-model')).toBeInTheDocument();
    expect(await screen.findByText('High')).toHaveClass('text-text-secondary', 'font-normal', 'ml-1.5');
    expect(screen.queryByTestId('model-loading-state')).not.toBeInTheDocument();
  });

  it('opens the flat model picker directly from the composer', () => {
    renderWithIntl(
      <ModelsBottomBar
        sessionId={null}
        dropdownRef={createDropdownRef()}
        setView={vi.fn()}
        onModelChanged={mockOnModelChanged}
      />
    );
    fireEvent.click(screen.getByRole('button', { name: 'Change Model' }));
    expect(screen.getByTestId('switch-model-modal')).toBeInTheDocument();
  });

  it('shows Prism with a small blue pyramid and a keyboard-accessible explanation before a task', async () => {
    setWindowRoutingPolicy({ policy: 'smart', providerId: 'configured-deepseek' });
    renderWithIntl(
      <ModelsBottomBar
        sessionId={null}
        dropdownRef={createDropdownRef()}
        setView={vi.fn()}
        onModelChanged={mockOnModelChanged}
      />
    );
    const trigger = screen.getByTestId('composer-model-selector');
    expect(screen.getByTestId('smart-routing-profile')).toHaveTextContent(/^Prism$/);
    expect(trigger).toHaveClass('text-blue-600', 'dark:text-blue-200');
    expect(trigger.querySelector('svg')).toHaveClass('lucide-pyramid', 'h-3.5');
    expect(trigger).toHaveAttribute('aria-description', expect.stringContaining('Smart mode'));
    fireEvent.focus(trigger);
    expect(await screen.findByRole('tooltip')).toHaveTextContent(
      'Automatically adjusts the model and thinking depth'
    );
  });

  it('keeps local model settings directly accessible', () => {
    renderWithIntl(
      <ModelsBottomBar
        sessionId="session-123"
        dropdownRef={createDropdownRef()}
        setView={vi.fn()}
        sessionModel="local-model"
        sessionProvider="local"
        sessionLoaded
        onModelChanged={mockOnModelChanged}
      />
    );
    fireEvent.click(screen.getByRole('button', { name: 'Local Model Settings' }));
    expect(
      screen.getByRole('heading', { name: 'Local Model Settings — Display local-model' })
    ).toBeInTheDocument();
  });

  it('shows High with only the mode description and actual Pro model in the tooltip', async () => {
    const id = 'smart-image-delegation-ui';
    acpChatSessionActions.finishSessionLoad(id, {
      id,
      provider_name: 'configured-deepseek',
      model_config: { model_name: 'deepseek-v4-pro', toolshim: false },
      smart_routing: {
        policy: 'smart',
        available: true,
        profile: 'deep',
        modelId: 'deepseek-v4-pro',
        thinkingEffort: 'high',
        reason: 'complex_constraints',
        logicalTaskId: 'task',
        routeRevision: 3,
        promotionCount: 1,
      },
    } as unknown as Session);
    try {
      renderWithIntl(
        <ModelsBottomBar
          sessionId={id}
          sessionModel="deepseek-v4-pro"
          sessionProvider="configured-deepseek"
          sessionLoaded
          dropdownRef={createDropdownRef()}
          setView={vi.fn()}
          onModelChanged={mockOnModelChanged}
        />
      );
      const trigger = screen.getByTestId('composer-model-selector');
      expect(screen.getByTestId('smart-routing-profile')).toHaveTextContent('Prism · High');
      expect(trigger).toHaveAccessibleName('Change Model: Prism · High');
      expect(trigger).toHaveAttribute(
        'aria-description',
        expect.stringContaining('Currently using Display deepseek-v4-pro')
      );
      fireEvent.focus(trigger);
      expect((await screen.findByRole('tooltip')).textContent?.split('\n')).toEqual([
        'Smart mode · Automatically adjusts the model and thinking depth for the task.',
        'Currently using Display deepseek-v4-pro',
      ]);
    } finally {
      acpChatSessionActions.deleteSnapshot(id);
    }
  });

  it('shows Medium with the actual Flash model and Prism styling', async () => {
    const id = 'smart-refine-ui';
    acpChatSessionActions.finishSessionLoad(id, {
      id,
      provider_name: 'configured-deepseek',
      model_config: { model_name: 'deepseek-flash', toolshim: false },
      smart_routing: {
        policy: 'smart',
        available: true,
        profile: 'refine',
        modelId: 'deepseek-flash',
        thinkingEffort: 'high',
        reason: 'complex_constraints',
        logicalTaskId: 'task-refine',
        routeRevision: 4,
        promotionCount: 1,
      },
    } as unknown as Session);
    try {
      renderWithIntl(
        <ModelsBottomBar
          sessionId={id}
          sessionModel="deepseek-flash"
          sessionProvider="configured-deepseek"
          sessionLoaded
          dropdownRef={createDropdownRef()}
          setView={vi.fn()}
          onModelChanged={mockOnModelChanged}
        />
      );
      const trigger = screen.getByTestId('composer-model-selector');
      expect(screen.getByTestId('smart-routing-profile')).toHaveTextContent('Prism · Medium');
      expect(trigger).toHaveClass('text-blue-600', 'dark:text-blue-200');
      expect(trigger.querySelector('svg')).toHaveClass('lucide-pyramid', 'h-3.5');
      expect(trigger).toHaveAttribute(
        'aria-description',
        expect.stringContaining('Currently using Display deepseek-flash')
      );
      expect(trigger.getAttribute('aria-description')).not.toContain('deepseek-v4-pro');
    } finally {
      acpChatSessionActions.deleteSnapshot(id);
    }
  });

  it('keeps model selection available for the next prompt while the current prompt runs', () => {
    const id = 'session-active-turn-lock';
    acpChatSessionActions.finishSessionLoad(id, {
      id,
      provider_name: 'chatgpt_codex',
      model_config: { model_name: 'gpt-codex', toolshim: false },
    } as unknown as Session);
    try {
      renderWithIntl(
        <ModelsBottomBar
          sessionId={id}
          sessionModel="gpt-codex"
          sessionProvider="chatgpt_codex"
          sessionLoaded
          dropdownRef={createDropdownRef()}
          setView={vi.fn()}
          onModelChanged={mockOnModelChanged}
        />
      );
      const trigger = screen.getByTestId('composer-model-selector');
      expect(trigger).toBeEnabled();

      fireEvent.click(trigger);
      expect(screen.getByTestId('switch-model-modal')).toBeInTheDocument();

      act(() => {
        acpChatSessionActions.startPromptAttempt(id, 'attempt-live');
      });
      for (const state of [ChatState.Streaming, ChatState.Thinking, ChatState.Compacting]) {
        act(() => { acpChatSessionActions.setChatState(id, state); });
        expect(trigger).toBeEnabled();
        expect(screen.getByTestId('switch-model-modal')).toBeInTheDocument();
      }
      for (const state of [ChatState.LoadingConversation, ChatState.RestartingAgent]) {
        act(() => { acpChatSessionActions.setChatState(id, state); });
        expect(trigger).toBeDisabled();
        expect(screen.queryByTestId('switch-model-modal')).toBeNull();
      }

      act(() => {
        acpChatSessionActions.finishPromptAttemptIfCurrent(id, 'attempt-live');
      });
      expect(trigger).toBeEnabled();
    } finally {
      acpChatSessionActions.deleteSnapshot(id);
    }
  });
});
