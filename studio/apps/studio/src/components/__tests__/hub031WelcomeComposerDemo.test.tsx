/**
 * @vitest-environment jsdom
 */
import fs from 'node:fs';
import path from 'node:path';
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import Hub from '../Hub';
import ChatInput from '../ChatInput';
import { ChatInputCard } from '../ChatInputCard';
import { IntlTestWrapper } from '../../i18n/test-utils';
import { ChatState } from '../../types/chatState';
import {
  resetUiAppearancePreferencesForTests,
  setUiAppearancePreferencesMemory,
} from '../../utils/uiPreferences';

vi.mock('../LoadingIndicator', () => ({ default: () => <div /> }));

vi.mock('../ConfigContext', () => ({
  useConfig: () => ({ extensionsList: [] }),
}));

vi.mock('../../projects/ProjectContext', () => ({
  useProject: () => ({
    activeProject: null,
    projects: [],
    refreshProjects: vi.fn(),
    selectProject: vi.fn(),
  }),
}));

vi.mock('../../projects/projectStore', () => ({
  ensureProject: vi.fn(),
}));

vi.mock('../../sessions', () => ({ createSession: vi.fn() }));
vi.mock('../../acp/errors', () => ({ formatAcpError: (err: unknown) => String(err) }));
vi.mock('../../toasts', () => ({ toastError: vi.fn(), toastSuccess: vi.fn() }));
vi.mock('../alerts', () => ({
  AlertType: { Error: 'error', Warning: 'warning', Info: 'info' },
  useAlerts: () => ({ addAlert: vi.fn(), clearAlerts: vi.fn() }),
}));
vi.mock('../ModelAndProviderContext', () => ({
  useModelAndProvider: () => ({
    currentModel: 'deepseek-flash',
    currentProvider: 'configured',
    getCurrentModelAndProvider: async () => ({}),
  }),
}));
vi.mock('../../workflow/useWorkflow', () => ({ useWorkflow: () => ({ state: null }) }));
vi.mock('../../workflow/WorkflowControls', () => ({
  AutomationSelector: () => null,
  WorkflowDecisionCard: () => null,
}));
vi.mock('../settings/models/bottom_bar/ModelsBottomBar', () => ({ default: () => null }));
vi.mock('../bottom_menu/DirSwitcher', () => ({ DirSwitcher: () => null }));
vi.mock('../bottom_menu/BottomMenuExtensionSelection', () => ({
  BottomMenuExtensionSelection: () => null,
}));
vi.mock('../MentionPopover', () => ({ default: () => null }));
vi.mock('../../hooks/useAudioRecorder', () => ({
  useAudioRecorder: () => ({
    isEnabled: false,
    canConfigureDictation: false,
    dictationProvider: null,
    isRecording: false,
    isStarting: false,
    isTranscribing: false,
    startRecording: vi.fn(),
    stopRecording: vi.fn(),
  }),
}));
vi.mock('../../acp/providers', () => ({
  acpGetProviderDetails: vi.fn(),
}));
vi.mock('../../utils/canonical', () => ({ fetchCanonicalModelInfo: vi.fn() }));
vi.mock('../../utils/workingDir', () => ({
  getInitialWorkingDir: () => '/tmp/particraft',
  getEffectiveWorkingDir: () => Promise.resolve('/tmp/particraft'),
}));
vi.mock('../../utils/nextChatExtensions', () => ({
  createNextChatExtensionDraft: () => ({}),
  selectNextChatExtensions: () => [],
}));

const DEMO_PROMPTS = [
  'Simulate an offshore wind helical pile above sea level penetrating water and screwing into a submerged saturated sand seabed after geostatic equilibrium',
  'Simulate a high-speed spillway jet impacting a trapezoidal stilling basin and baffle piers',
  'Simulate wave impact bending a bottom-clamped flexible wave baffle',
  'Simulate a grousered rover wheel climbing a loose sand slope with sinkage and traction',
  'Simulate seepage-driven slope sliding of an impounded earth-rockfill dam',
  'Simulate free-fall water-entry slamming and buoyant rebound of a conical return capsule',
  'Simulate dual-finger gripper compression and large-deformation drainage of a water-saturated sponge',
] as const;

describe('HUB-031: Welcome composer halo ring & typewriter Tab-to-fill demo', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.useFakeTimers();
    localStorage.clear();
    resetUiAppearancePreferencesForTests();
    vi.stubGlobal(
      'ResizeObserver',
      class {
        observe() {}
        unobserve() {}
        disconnect() {}
      }
    );
  });

  afterEach(() => {
    cleanup();
    resetUiAppearancePreferencesForTests();
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it('removes legacy below-composer capsules, scopes single ambient wave canvas, keeps carousel/video absent, and mounts glowing welcome composer', () => {
    const { container } = render(
      <IntlTestWrapper>
        <Hub setView={vi.fn()} draftRef={{ current: '' }} />
      </IntlTestWrapper>
    );

    // No legacy below-composer capsules, sole canvas scoped strictly inside hub-bg-ambient, no video/carousel/sheen
    expect(container.querySelector('.pc-home-tasks')).toBeNull();
    expect(container.querySelector('.pc-home-entries')).toBeNull();
    const allCanvases = container.querySelectorAll('canvas');
    expect(allCanvases).toHaveLength(1);
    const ambientCanvas = screen.getByTestId('hub-bg-ambient').querySelector('canvas');
    expect(ambientCanvas).not.toBeNull();
    expect(allCanvases[0]).toBe(ambientCanvas);
    expect(container.querySelector('video')).toBeNull();
    expect(container.querySelector('.pc-home-kelvin')).toBeNull();
    expect(container.querySelector('.sheen')).toBeNull();

    // Welcome composer dual-layer optical glass tray + core surface + orbiting ring + typewriter ghost mounted
    expect(container.querySelector('.pc-composer-welcome')).not.toBeNull();
    expect(container.querySelector('.pc-composer-glass-tray')).not.toBeNull();
    expect(container.querySelector('.pc-composer-core-surface')).not.toBeNull();
    expect(container.querySelector('.pc-composer-ring')).not.toBeNull();
    const ghost = screen.getByTestId('welcome-composer-ghost');
    expect(ghost).not.toHaveClass('is-hidden');
    expect(ghost.querySelector('.pc-welcome-caret')).not.toBeNull();
    expect(screen.getByTestId('welcome-composer-tab-hint')).toHaveTextContent('Tab');

    // Empty input hides native placeholder & caret while preserving aria-label
    const textarea = screen.getByTestId('chat-input') as HTMLTextAreaElement;
    expect(textarea).toHaveClass('text-base', 'leading-[1.58]');
    expect(textarea.placeholder).toBe('');
    expect(textarea.getAttribute('aria-label')).toBe('Type a message to send');
    expect(textarea.style.caretColor).toBe('transparent');
  });

  it('types character-by-character, reveals Tab hint at completion, deletes, and cycles to the next prompt', () => {
    const shortPrompts = ['Build CAD base', 'Run Biot case'];
    render(
      <IntlTestWrapper>
        <ChatInputCard welcomeDemo>
          <ChatInput
            sessionId={null}
            draftRef={{ current: '' }}
            handleSubmit={vi.fn()}
            chatState={ChatState.Idle}
            hasActiveRun={false}
            welcomePrompts={shortPrompts}
            setView={vi.fn()}
            messages={[]}
          />
        </ChatInputCard>
      </IntlTestWrapper>
    );

    const ghostText = screen.getByTestId('welcome-composer-ghost-text');
    const tabHint = screen.getByTestId('welcome-composer-tab-hint');
    expect(ghostText.textContent).toBe('');
    expect(tabHint).not.toHaveClass('is-visible');

    // Type 4 characters (4 * 55ms)
    for (let i = 0; i < 4; i++) {
      act(() => {
        vi.advanceTimersByTime(55);
      });
    }
    expect(ghostText.textContent).toBe('Buil');
    expect(tabHint).not.toHaveClass('is-visible');

    // Finish remaining characters of first prompt (10 * 55ms)
    for (let i = 0; i < shortPrompts[0].length - 4; i++) {
      act(() => {
        vi.advanceTimersByTime(55);
      });
    }
    expect(ghostText.textContent).toBe('Build CAD base');
    expect(tabHint).toHaveClass('is-visible');

    // After 2600ms dwell, deletion starts and Tab hint hides
    act(() => {
      vi.advanceTimersByTime(2600);
    });
    expect(tabHint).not.toHaveClass('is-visible');

    // Delete all characters (14 * 24ms) + 400ms pause + 1 char of prompt #2
    for (let i = 0; i < shortPrompts[0].length; i++) {
      act(() => {
        vi.advanceTimersByTime(24);
      });
    }
    expect(ghostText.textContent).toBe('');

    act(() => {
      vi.advanceTimersByTime(400);
    });
    act(() => {
      vi.advanceTimersByTime(55);
    });
    expect(ghostText.textContent).toBe('R');
  });

  it('fills the complete current prompt on Tab mid-typing, hides ghost, and restores Tab after user input', () => {
    const draftRef = { current: '' };
    render(
      <IntlTestWrapper>
        <ChatInputCard welcomeDemo>
          <ChatInput
            sessionId={null}
            draftRef={draftRef}
            handleSubmit={vi.fn()}
            chatState={ChatState.Idle}
            hasActiveRun={false}
            welcomePrompts={DEMO_PROMPTS}
            setView={vi.fn()}
            messages={[]}
          />
        </ChatInputCard>
      </IntlTestWrapper>
    );

    const textarea = screen.getByTestId('chat-input') as HTMLTextAreaElement;
    const ghost = screen.getByTestId('welcome-composer-ghost');

    // Only 3 characters typed so far
    for (let i = 0; i < 3; i++) {
      act(() => {
        vi.advanceTimersByTime(55);
      });
    }
    expect(screen.getByTestId('welcome-composer-ghost-text').textContent).toBe('Sim');

    // Shift+Tab must NOT accept the welcome prompt
    const shiftTabAllowed = fireEvent.keyDown(textarea, { key: 'Tab', shiftKey: true });
    expect(shiftTabAllowed).toBe(true);
    expect(textarea.value).toBe('');

    // Bare Tab immediately fills the entire first prompt regardless of typing progress
    const tabAllowed = fireEvent.keyDown(textarea, { key: 'Tab' });
    expect(tabAllowed).toBe(false);
    expect(textarea.value).toBe(DEMO_PROMPTS[0]);
    expect(draftRef.current).toBe(DEMO_PROMPTS[0]);
    expect(ghost).toHaveClass('is-hidden');
    expect(textarea.style.caretColor).toBe('');
    expect(textarea.selectionStart).toBe(DEMO_PROMPTS[0].length);

    // Once input is non-empty, pressing Tab restores normal browser focus traversal
    const subsequentTabAllowed = fireEvent.keyDown(textarea, { key: 'Tab' });
    expect(subsequentTabAllowed).toBe(true);
  });

  it('supports clicking the Tab badge to fill and hides ghost when user types manually', () => {
    const draftRef = { current: '' };
    render(
      <IntlTestWrapper>
        <ChatInputCard welcomeDemo>
          <ChatInput
            sessionId={null}
            draftRef={draftRef}
            handleSubmit={vi.fn()}
            chatState={ChatState.Idle}
            hasActiveRun={false}
            welcomePrompts={DEMO_PROMPTS}
            setView={vi.fn()}
            messages={[]}
          />
        </ChatInputCard>
      </IntlTestWrapper>
    );

    const textarea = screen.getByTestId('chat-input') as HTMLTextAreaElement;
    const ghost = screen.getByTestId('welcome-composer-ghost');
    const tabHint = screen.getByTestId('welcome-composer-tab-hint');

    fireEvent.click(tabHint);
    expect(textarea.value).toBe(DEMO_PROMPTS[0]);
    expect(draftRef.current).toBe(DEMO_PROMPTS[0]);
    expect(ghost).toHaveClass('is-hidden');

    // Clearing restores ghost; typing manually immediately hides ghost again
    fireEvent.change(textarea, { target: { value: '' } });
    expect(ghost).not.toHaveClass('is-hidden');

    fireEvent.change(textarea, { target: { value: 'hello' } });
    expect(ghost).toHaveClass('is-hidden');
    expect(textarea.style.caretColor).toBe('');
    const tabAllowedAfterTyping = fireEvent.keyDown(textarea, { key: 'Tab' });
    expect(tabAllowedAfterTyping).toBe(true);
  });

  it('shows complete static prompt under reduceMotion and hides ghost completely in active sessions (sessionId !== null)', () => {
    setUiAppearancePreferencesMemory({ reduceMotion: true });

    const { rerender, container } = render(
      <IntlTestWrapper>
        <ChatInputCard welcomeDemo>
          <ChatInput
            sessionId={null}
            draftRef={{ current: '' }}
            handleSubmit={vi.fn()}
            chatState={ChatState.Idle}
            hasActiveRun={false}
            welcomePrompts={DEMO_PROMPTS}
            setView={vi.fn()}
            messages={[]}
          />
        </ChatInputCard>
      </IntlTestWrapper>
    );

    expect(screen.getByTestId('welcome-composer-ghost-text').textContent).toBe(DEMO_PROMPTS[0]);
    expect(screen.getByTestId('welcome-composer-tab-hint')).toHaveClass('is-visible');

    // Switching to an active BaseChat session disables both welcome composer ring and ghost layer
    rerender(
      <IntlTestWrapper>
        <ChatInputCard>
          <ChatInput
            sessionId="session-active-1"
            handleSubmit={vi.fn()}
            chatState={ChatState.Idle}
            hasActiveRun={false}
            welcomePrompts={DEMO_PROMPTS}
            setView={vi.fn()}
            messages={[]}
          />
        </ChatInputCard>
      </IntlTestWrapper>
    );

    expect(container.querySelector('.pc-composer-welcome')).toBeNull();
    expect(container.querySelector('.pc-composer-glass-tray')).toBeNull();
    expect(container.querySelector('.pc-composer-core-surface')).toBeNull();
    expect(container.querySelector('.pc-composer-ring')).toBeNull();
    expect(screen.queryByTestId('welcome-composer-ghost')).toBeNull();
  });

  it('ships 7 concise attachment-free engineering prompts in en & zh-CN and calibrates all 4 themes in main.css', () => {
    const enMessages = JSON.parse(
      fs.readFileSync(path.resolve(__dirname, '../../i18n/messages/en.json'), 'utf8')
    ) as Record<string, { defaultMessage: string }>;
    const zhMessages = JSON.parse(
      fs.readFileSync(path.resolve(__dirname, '../../i18n/messages/zh-CN.json'), 'utf8')
    ) as Record<string, { defaultMessage: string }>;

    const promptKeys = [
      'hub.welcomePrompt.helicalPile',
      'hub.welcomePrompt.spillwayBasin',
      'hub.welcomePrompt.flexWaveBaffle',
      'hub.welcomePrompt.roverWheelSlope',
      'hub.welcomePrompt.earthDamSeepage',
      'hub.welcomePrompt.capsuleWaterEntry',
      'hub.welcomePrompt.gripperSpongeDrainage',
    ];
    const retiredKeys = [
      'hub.welcomePrompt.cadBase',
      'hub.welcomePrompt.damBreak',
      'hub.welcomePrompt.sandColumn',
      'hub.welcomePrompt.biotIndentation',
    ];

    expect(enMessages['chatInput.welcomeTabFill']?.defaultMessage).toBe('to fill');
    expect(zhMessages['chatInput.welcomeTabFill']?.defaultMessage).toBe('填入');

    for (const retiredKey of retiredKeys) {
      expect(enMessages[retiredKey]).toBeUndefined();
      expect(zhMessages[retiredKey]).toBeUndefined();
    }

    const forbidden = /(?:\b(?:attach|upload|wing|airfoil|heatsink)\b|附件|上传|翼型|散热器)/i;
    for (const key of promptKeys) {
      const enText = enMessages[key]?.defaultMessage ?? '';
      const zhText = zhMessages[key]?.defaultMessage ?? '';
      expect(enText.length).toBeGreaterThanOrEqual(45);
      expect(zhText.length).toBeGreaterThanOrEqual(16);
      expect(zhText.length).toBeLessThanOrEqual(32);
      expect(enText).not.toMatch(forbidden);
      expect(zhText).not.toMatch(forbidden);
    }

    const mainCss = fs.readFileSync(path.resolve(__dirname, '../../styles/main.css'), 'utf8');
    expect(mainCss).toContain('@property --pc-composer-angle');
    expect(mainCss).toMatch(/@property --pc-composer-angle\s*\{[\s\S]*?inherits:\s*true;/);
    expect(mainCss).toContain('.pc-composer.pc-composer-welcome');
    expect(mainCss).toContain('.pc-composer-glass-tray');
    expect(mainCss).toContain('.pc-composer-glass-tray::after');
    expect(mainCss).toContain('.pc-composer-core-surface');
    expect(mainCss).toContain('border-radius: 29px;');
    expect(mainCss).toContain('backdrop-filter: blur(26px) saturate(165%);');
    expect(mainCss).toContain('.pc-composer-ring');
    expect(mainCss).toContain('conic-gradient');
    expect(mainCss).toContain('-webkit-mask-composite: xor');
    expect(mainCss).toContain('content-box exclude');
    expect(mainCss).toContain(":root[data-reduce-motion='true'] .pc-composer.pc-composer-welcome");
    expect(mainCss).toContain(":root[data-reduce-motion='true'] .pc-composer-ring");
    expect(mainCss).toContain(":root[data-reduce-motion='true'] .pc-composer-glass-tray::after");
    // Legacy flat box-shadow spread halo is completely removed across all 4 themes
    expect(mainCss).not.toContain('0 0 0 7px');
    expect(mainCss).not.toContain('0 0 0 8px');
    expect(mainCss).not.toContain('.pc-home-tasks');
    expect(mainCss).not.toContain('.pc-home-entries');
  });
});
