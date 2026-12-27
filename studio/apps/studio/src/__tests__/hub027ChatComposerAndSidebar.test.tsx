import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { MemoryRouter } from 'react-router';
import { IntlTestWrapper } from '../i18n/test-utils';
import { AppEvents } from '../constants/events';
import { ChatState } from '../types/chatState';
import type { Message } from '../types/message';
import ChatInput from '../components/ChatInput';
import MarkdownContent from '../components/MarkdownContent';
import { ToolActivityGroup } from '../components/ToolActivityGroup';
import { AssistantTurn } from '../components/AssistantTurn';
import { AssistantMessageActions } from '../components/AssistantMessageActions';
import UserMessage from '../components/UserMessage';
import ChatSettingsSection from '../components/settings/chat/ChatSettingsSection';
import { Navigation } from '../components/Layout/NavigationPanel';
import {
  resetUiAppearancePreferencesForTests,
  setUiAppearancePreferencesMemory,
} from '../utils/uiPreferences';
import {
  composeMessageWithPastedTexts,
  createPastedTextChip,
  shouldCollapsePastedText,
} from '../utils/pastedTextChips';
import {
  formatGlobalCustomInstructionsBlock,
  injectGlobalInstructionsIntoPrompt,
  stripGlobalInstructionsBlock,
  stripMarkdownToPlainText,
} from '../utils/stripMarkdown';
import {
  clearSessionUnread,
  filterAndSortSessions,
  getSessionOrganizationState,
  markSessionUnread,
  resetSessionOrganizationForTests,
  toggleArchiveSession,
  togglePinSession,
} from '../utils/sessionOrganization';
import { defaultSettings } from '../utils/settings';

const navMock = vi.hoisted(() => {
  const project = {
    id: 'proj-hub027',
    name: 'MPM Bench',
    rootPath: 'F:/qa/mpm-bench',
    createdAt: '2026-12-01T00:00:00Z',
    updatedAt: '2026-12-01T00:00:00Z',
  };
  const sessions = [
    {
      id: 'sess-alpha',
      name: 'Slope collapse run',
      workingDir: project.rootPath,
      createdAt: '2026-12-01T01:00:00Z',
      updatedAt: '2026-12-01T01:00:00Z',
      messageCount: 4,
    },
    {
      id: 'sess-beta',
      name: 'Dam break octree',
      workingDir: project.rootPath,
      createdAt: '2026-12-01T02:00:00Z',
      updatedAt: '2026-12-01T02:00:00Z',
      messageCount: 6,
    },
    {
      id: 'sess-gamma',
      name: 'Biaxial shear test',
      workingDir: project.rootPath,
      createdAt: '2026-12-01T03:00:00Z',
      updatedAt: '2026-12-01T03:00:00Z',
      messageCount: 2,
    },
  ];
  return {
    project,
    sessions,
    activeSessionId: 'sess-alpha',
    openSession: vi.fn(),
    navigate: vi.fn(),
    fetchSessions: vi.fn(),
    selectProject: vi.fn(),
    refreshProjects: vi.fn(),
  };
});

vi.mock('../components/Layout/NavigationContext', () => ({
  useNavigationContext: () => ({ isNavExpanded: true }),
}));
vi.mock('../components/ConfigContext', () => ({
  useConfig: () => ({
    extensionsList: [],
    read: vi.fn(async () => undefined),
    upsert: vi.fn(async () => undefined),
  }),
}));
vi.mock('../projects/ProjectContext', () => ({
  useProject: () => ({
    projects: [navMock.project],
    activeProject: navMock.project,
    selectProject: navMock.selectProject,
    refreshProjects: navMock.refreshProjects,
  }),
}));
vi.mock('../projects/projectStore', () => ({
  listTemporaryProjects: () => [],
  ensureProject: vi.fn(async () => navMock.project),
  saveProjectArchive: vi.fn(),
}));
vi.mock('../hooks/useNavigationSessions', () => ({
  useNavigationSessions: () => ({
    recentSessionsByProject: [
      {
        path: navMock.project.rootPath,
        label: navMock.project.name,
        sessions: navMock.sessions,
        lastActivityAt: navMock.project.updatedAt,
      },
    ],
    isLoadingSessions: false,
    activeSessionId: navMock.activeSessionId,
    fetchSessions: navMock.fetchSessions,
    handleNavClick: navMock.navigate,
    handleSessionClick: navMock.openSession,
  }),
}));
vi.mock('../hooks/useNavigationItems', () => ({
  NAV_ITEMS: [],
  SETTINGS_NAV_ITEM: { id: 'settings', path: '/settings', icon: () => null },
  getNavItemLabel: () => 'Settings',
}));
vi.mock('../jobs/useJobUpdates', () => ({
  useJobUpdates: () => ({ active_count: 0 }),
}));
vi.mock('../acp/sessions', () => ({
  acpForkSession: vi.fn(async () => 'forked-id'),
  acpRenameSession: vi.fn(async () => undefined),
  acpDeleteSession: vi.fn(async () => undefined),
  acpListRecentSessions: vi.fn(async () => []),
  acpGetSessionListItem: vi.fn(),
}));
vi.mock('../components/alerts', () => ({
  AlertType: { Error: 'error', Warning: 'warning', Info: 'info' },
  useAlerts: () => ({ addAlert: vi.fn(), clearAlerts: vi.fn() }),
}));
vi.mock('../components/ModelAndProviderContext', () => ({
  useModelAndProvider: () => ({
    currentModel: 'deepseek-chat',
    currentProvider: 'deepseek',
    getCurrentModelAndProvider: async () => ({ model: 'deepseek-chat', provider: 'deepseek' }),
  }),
}));
vi.mock('../workflow/useWorkflow', () => ({
  useWorkflow: () => ({ state: null }),
}));
vi.mock('../workflow/WorkflowControls', () => ({
  AutomationSelector: () => null,
  WorkflowDecisionCard: () => null,
}));
vi.mock('../components/settings/models/bottom_bar/ModelsBottomBar', () => ({
  default: () => null,
}));
vi.mock('../components/bottom_menu/DirSwitcher', () => ({
  DirSwitcher: () => null,
}));
vi.mock('../components/bottom_menu/BottomMenuExtensionSelection', () => ({
  BottomMenuExtensionSelection: () => null,
}));
vi.mock('../components/MentionPopover', () => ({
  default: () => null,
}));
vi.mock('../hooks/useAudioRecorder', () => ({
  useAudioRecorder: () => ({ isEnabled: false, isRecording: false, isTranscribing: false }),
}));
vi.mock('../acp/providers', () => ({
  acpGetProviderDetails: vi.fn(),
}));
vi.mock('../utils/canonical', () => ({
  fetchCanonicalModelInfo: vi.fn(),
}));
vi.mock('../components/settings/mode/ModeSection', () => ({ ModeSection: () => null }));
vi.mock('../components/settings/dictation/DictationSettings', () => ({ DictationSettings: () => null }));
vi.mock('../components/settings/security/SecurityToggle', () => ({ SecurityToggle: () => null }));
vi.mock('../components/settings/response_styles/ResponseStylesSection', () => ({
  ResponseStylesSection: () => null,
}));
vi.mock('../components/settings/chat/SpellcheckToggle', () => ({
  SpellcheckToggle: () => null,
}));

describe('HUB-027 Part 2: chat reading controls, composer chips/drafts, quick actions, and sidebar organization', () => {
  beforeEach(() => {
    localStorage.clear();
    sessionStorage.clear();
    resetUiAppearancePreferencesForTests();
    resetSessionOrganizationForTests();
    vi.clearAllMocks();
    navMock.activeSessionId = 'sess-alpha';
    vi.stubGlobal(
      'ResizeObserver',
      class {
        observe() {}
        unobserve() {}
        disconnect() {}
      }
    );
    Object.assign(window.electron, {
      platform: 'win32',
      getSetting: vi.fn(async (key: keyof typeof defaultSettings) => defaultSettings[key]),
      setSetting: vi.fn(async () => undefined),
      workflow: {
        stageAttachments: vi.fn(async () => {}),
      },
    });
  });

  afterEach(() => {
    cleanup();
    resetUiAppearancePreferencesForTests();
    resetSessionOrganizationForTests();
    vi.unstubAllGlobals();
  });

  it('respects Enter vs Ctrl+Enter send keybinding and guards IME composition', async () => {
    const handleSubmit = vi.fn(async () => true);

    render(
      <ChatInput
        sessionId="send-key-session"
        workingDir="/qa/send-key"
        chatState={ChatState.Idle}
        hasActiveRun={false}
        handleSubmit={handleSubmit}
        setView={vi.fn()}
      />,
      { wrapper: IntlTestWrapper }
    );

    const textarea = screen.getByTestId('chat-input');
    expect(screen.getByTestId('chat-send-key-hint')).toHaveTextContent('Enter to send');

    // IME composing Enter must NEVER send
    fireEvent.change(textarea, { target: { value: '中文组词' } });
    fireEvent.compositionStart(textarea);
    fireEvent.keyDown(textarea, { key: 'Enter', isComposing: true });
    expect(handleSubmit).not.toHaveBeenCalled();

    fireEvent.compositionEnd(textarea);
    fireEvent.keyDown(textarea, { key: 'Enter' });
    await waitFor(() => expect(handleSubmit).toHaveBeenCalledTimes(1));
    expect(handleSubmit).toHaveBeenLastCalledWith({ msg: '中文组词', images: [] });

    // Switch to ctrl_enter mode: plain Enter must not send, Ctrl+Enter sends
    act(() => {
      setUiAppearancePreferencesMemory({ sendKeyMode: 'ctrl_enter' });
    });
    expect(screen.getByTestId('chat-send-key-hint')).toHaveTextContent('Ctrl+Enter to send');

    fireEvent.change(textarea, { target: { value: 'Line 1\nLine 2' } });
    fireEvent.keyDown(textarea, { key: 'Enter' });
    expect(handleSubmit).toHaveBeenCalledTimes(1);

    fireEvent.keyDown(textarea, { key: 'Enter', ctrlKey: true });
    await waitFor(() => expect(handleSubmit).toHaveBeenCalledTimes(2));
    expect(handleSubmit).toHaveBeenLastCalledWith({ msg: 'Line 1\nLine 2', images: [] });
  });

  it('auto-collapses long pasted text (>=15 lines or >=1200 chars) into a chip, preserves short pastes, and submits full payload', async () => {
    const shortText = 'Short parameter snippet\nrho = 2650';
    const longLines = Array.from({ length: 16 }, (_, idx) => `step_${idx + 1}: residual = 1e-6`).join('\n');
    const longSingleLine = 'x'.repeat(1200);

    expect(shouldCollapsePastedText(shortText)).toBe(false);
    expect(shouldCollapsePastedText(longLines)).toBe(true);
    expect(shouldCollapsePastedText(longSingleLine)).toBe(true);

    const chip = createPastedTextChip(longLines, 'chip-1');
    expect(chip.lineCount).toBe(16);
    expect(composeMessageWithPastedTexts('Analyze this log:', [chip])).toBe(
      `Analyze this log:\n\n${longLines}`
    );

    const handleSubmit = vi.fn(async () => true);
    render(
      <ChatInput
        sessionId="paste-chip-session"
        workingDir="/qa/paste"
        chatState={ChatState.Idle}
        hasActiveRun={false}
        handleSubmit={handleSubmit}
        setView={vi.fn()}
      />,
      { wrapper: IntlTestWrapper }
    );

    const textarea = screen.getByTestId('chat-input');

    // Short paste does NOT produce a chip
    fireEvent.paste(textarea, {
      clipboardData: {
        files: [],
        getData: (type: string) => (type === 'text/plain' ? shortText : ''),
      },
    });
    expect(screen.queryByTestId('pasted-text-chip')).not.toBeInTheDocument();

    // Long paste (>=15 lines) collapses into a chip
    fireEvent.paste(textarea, {
      clipboardData: {
        files: [],
        getData: (type: string) => (type === 'text/plain' ? longLines : ''),
      },
    });

    const chipNode = screen.getByTestId('pasted-text-chip');
    expect(chipNode).toHaveTextContent('Pasted text · 16 lines');

    fireEvent.change(textarea, { target: { value: 'Check convergence' } });
    fireEvent.keyDown(textarea, { key: 'Enter' });

    await waitFor(() => expect(handleSubmit).toHaveBeenCalledTimes(1));
    expect(handleSubmit).toHaveBeenCalledWith({
      msg: `Check convergence\n\n${longLines}`,
      images: [],
    });
    await waitFor(() => expect(screen.queryByTestId('pasted-text-chip')).not.toBeInTheDocument());
  });

  it('isolates unsent drafts per session and recalls the latest user command on bare ArrowUp', () => {
    const { rerender } = render(
      <ChatInput
        sessionId="draft-s1"
        workingDir="/qa/drafts"
        chatState={ChatState.Idle}
        hasActiveRun={false}
        handleSubmit={vi.fn()}
        commandHistory={['Latest prompt in s1', 'Earlier prompt in s1']}
        setView={vi.fn()}
      />,
      { wrapper: IntlTestWrapper }
    );

    const textarea = screen.getByTestId('chat-input') as HTMLTextAreaElement;
    // Empty composer + ArrowUp recalls latest user command
    fireEvent.keyDown(textarea, { key: 'ArrowUp' });
    expect(textarea.value).toBe('Latest prompt in s1');

    // Edit draft for session 1
    fireEvent.change(textarea, { target: { value: 'Draft belonging to session 1' } });

    // Switch to session 2: clean empty composer
    rerender(
      <ChatInput
        sessionId="draft-s2"
        workingDir="/qa/drafts"
        chatState={ChatState.Idle}
        hasActiveRun={false}
        handleSubmit={vi.fn()}
        commandHistory={['Latest prompt in s2']}
        setView={vi.fn()}
      />
    );
    expect((screen.getByTestId('chat-input') as HTMLTextAreaElement).value).toBe('');
    fireEvent.change(screen.getByTestId('chat-input'), {
      target: { value: 'Draft belonging to session 2' },
    });

    // Switch back to session 1: original draft is restored intact
    rerender(
      <ChatInput
        sessionId="draft-s1"
        workingDir="/qa/drafts"
        chatState={ChatState.Idle}
        hasActiveRun={false}
        handleSubmit={vi.fn()}
        commandHistory={['Latest prompt in s1']}
        setView={vi.fn()}
      />
    );
    expect((screen.getByTestId('chat-input') as HTMLTextAreaElement).value).toBe(
      'Draft belonging to session 1'
    );
  });

  it('strips Markdown for plain-text copy and triggers Regenerate in AssistantMessageActions', async () => {
    const md = [
      '## Solver Summary',
      '',
      'Use **SI units** with `dt = 1e-4` and check [report](https://example.com).',
      '',
      '```python',
      'rho = 2650.0',
      '```',
    ].join('\n');

    const stripped = stripMarkdownToPlainText(md);
    expect(stripped).toContain('Solver Summary');
    expect(stripped).toContain('Use SI units with dt = 1e-4 and check report.');
    expect(stripped).toContain('rho = 2650.0');
    expect(stripped).not.toContain('```');
    expect(stripped).not.toContain('**');

    const onRegenerate = vi.fn();
    render(
      <AssistantMessageActions
        sessionId="s-act"
        messageId="m-1"
        text={md}
        contentRef={{ current: null }}
        onRegenerate={onRegenerate}
        iconOnly
      />,
      { wrapper: IntlTestWrapper }
    );

    fireEvent.click(screen.getByTestId('copy-plain-text-btn'));
    await waitFor(() =>
      expect(navigator.clipboard.writeText).toHaveBeenCalledWith(stripped)
    );

    fireEvent.click(screen.getByTestId('regenerate-turn-btn'));
    expect(onRegenerate).toHaveBeenCalledTimes(1);
  });

  it('injects global custom instructions only on first turn without polluting user bubbles', () => {
    const block = formatGlobalCustomInstructionsBlock('Default to SI units.');
    expect(block).toBe('<global_user_instructions>\nDefault to SI units.\n</global_user_instructions>');

    const userBlocks = [{ type: 'text' as const, text: 'Run slope stability' }];
    const firstTurnPayload = injectGlobalInstructionsIntoPrompt(
      userBlocks,
      'Default to SI units.',
      true
    );
    expect(firstTurnPayload).toHaveLength(2);
    expect(firstTurnPayload[0]).toEqual({ type: 'text', text: block });
    expect(firstTurnPayload[1]).toEqual(userBlocks[0]);

    // Second turn or empty instructions -> zero injection
    expect(injectGlobalInstructionsIntoPrompt(userBlocks, 'Default to SI units.', false)).toEqual(
      userBlocks
    );
    expect(injectGlobalInstructionsIntoPrompt(userBlocks, '   ', true)).toEqual(userBlocks);

    // Persisted echo protection in UserMessage
    const echoed = `${block}\n\nRun slope stability`;
    expect(stripGlobalInstructionsBlock(echoed)).toBe('Run slope stability');
    const msg: Message = {
      id: 'u-1',
      role: 'user',
      created: 100,
      content: [{ type: 'text', text: echoed }],
      metadata: { userVisible: true, agentVisible: true },
    };
    render(<UserMessage message={msg} />, { wrapper: IntlTestWrapper });
    expect(screen.getByText('Run slope stability')).toBeVisible();
    expect(screen.queryByText(/global_user_instructions/)).not.toBeInTheDocument();
  });

  it('supports code block wrap toggle, non-polluting line numbers, >28 line folding, and KaTeX Copy LaTeX', async () => {
    const longCode = Array.from({ length: 32 }, (_, i) => `x_${i + 1} = ${i + 1}`).join('\n');
    const markdown = `\`\`\`python\n${longCode}\n\`\`\`\n\n$$\n\\sigma = E \\varepsilon\n$$`;

    setUiAppearancePreferencesMemory({ codeWordWrap: false, codeShowLineNumbers: true });
    render(<MarkdownContent content={markdown} />, { wrapper: IntlTestWrapper });

    const codeBlock = screen.getByTestId('markdown-code-block');
    expect(codeBlock).toHaveAttribute('data-word-wrap', 'false');
    expect(codeBlock).toHaveAttribute('data-line-numbers', 'true');

    // Toggle wrap button in top bar
    fireEvent.click(screen.getByTestId('code-wrap-toggle'));
    expect(codeBlock).toHaveAttribute('data-word-wrap', 'true');

    // Folded by default because 32 > 28 lines
    const foldBtn = screen.getByTestId('code-fold-toggle');
    expect(foldBtn).toHaveTextContent('Expand all 32 lines');
    fireEvent.click(foldBtn);
    expect(foldBtn).toHaveTextContent('Collapse code');

    // Copying code copies pure full source without line numbers
    fireEvent.click(screen.getByRole('button', { name: 'Copy code' }));
    await waitFor(() => expect(navigator.clipboard.writeText).toHaveBeenCalledWith(longCode));

    // KaTeX display formula Copy LaTeX button copies raw TeX
    const latexBtn = screen.getByTestId('katex-copy-latex-btn');
    fireEvent.click(latexBtn);
    await waitFor(() =>
      expect(navigator.clipboard.writeText).toHaveBeenCalledWith('\\sigma = E \\varepsilon')
    );
  });

  it('honors toolCollapseMode and showTurnMetadata preferences', () => {
    // toolCollapseMode: collapsed keeps work record closed even while running
    setUiAppearancePreferencesMemory({ toolCollapseMode: 'collapsed' });
    const { rerender } = render(
      <ToolActivityGroup count={2} running={true} attachments={null}>
        <div>Step log</div>
      </ToolActivityGroup>,
      { wrapper: IntlTestWrapper }
    );
    expect(screen.queryByTestId('work-record')).not.toBeInTheDocument();

    // User manual click overrides collapsed policy
    fireEvent.click(screen.getByRole('button'));
    expect(screen.getByTestId('work-record')).toBeVisible();

    // toolCollapseMode: expanded keeps record open after completion
    act(() => {
      setUiAppearancePreferencesMemory({ toolCollapseMode: 'expanded' });
    });
    rerender(
      <ToolActivityGroup count={2} running={false} completedNormally={true} attachments={null}>
        <div>Step log</div>
      </ToolActivityGroup>
    );
    expect(screen.getByTestId('work-record')).toBeVisible();
    cleanup();

    // showTurnMetadata toggle on AssistantTurn
    setUiAppearancePreferencesMemory({ showTurnMetadata: true });
    const assistantMsg: Message = {
      id: 'a-meta',
      role: 'assistant',
      created: 1000,
      content: [{ type: 'text', text: 'Done.' }],
      metadata: {
        userVisible: true,
        agentVisible: true,
        messageChannel: 'final',
        inference: { provider: 'deepseek', requestedModel: 'deepseek-chat', resolvedModel: 'deepseek-chat' },
        usage: { totalTokens: 1200, inputTokens: 800, outputTokens: 400 },
      },
    };
    render(
      <AssistantTurn
        sessionId="s-meta"
        messages={[assistantMsg]}
        running={false}
        waiting={false}
        startedAt={1_000_000}
        completedAt={1_004_500}
      >
        <div>Done.</div>
      </AssistantTurn>,
      { wrapper: IntlTestWrapper }
    );
    expect(screen.getByTestId('assistant-turn-metadata')).toHaveTextContent(
      'DeepSeek Chat · 4.5 s · 1.2k tokens'
    );

    act(() => {
      setUiAppearancePreferencesMemory({ showTurnMetadata: false });
    });
    expect(screen.queryByTestId('assistant-turn-metadata')).not.toBeInTheDocument();
  });

  it('keeps chat card titles distinct from settings without repeating them in subtitles', () => {
    render(<ChatSettingsSection />, { wrapper: IntlTestWrapper });
    for (const name of [
      'Default Mode',
      'Interaction & Streaming',
      'Response Styles',
      'Global Custom Instructions',
    ]) {
      const title = screen.getByText(name, { selector: '[data-slot="card-title"]' });
      expect(title).toHaveClass('font-semibold', 'leading-snug', 'tracking-tight');
      expect(title.parentElement?.querySelector('[data-slot="card-description"]')).toBeNull();
    }
  });

  it('persists ChatSettingsSection reading preferences and custom instructions', async () => {
    render(<ChatSettingsSection />, { wrapper: IntlTestWrapper });

    fireEvent.click(screen.getByTestId('send-key-mode-ctrl_enter'));
    await waitFor(() =>
      expect(window.electron.setSetting).toHaveBeenCalledWith('sendKeyMode', 'ctrl_enter')
    );

    expect(screen.getByTestId('busy-send-mode-queue')).toHaveAttribute('aria-checked', 'true');
    fireEvent.click(screen.getByTestId('busy-send-mode-interrupt'));
    await waitFor(() =>
      expect(window.electron.setSetting).toHaveBeenCalledWith('busySendMode', 'interrupt')
    );

    fireEvent.click(screen.getByTestId('tool-collapse-mode-expanded'));
    await waitFor(() =>
      expect(window.electron.setSetting).toHaveBeenCalledWith('toolCollapseMode', 'expanded')
    );

    const textarea = screen.getByTestId('global-custom-instructions-input');
    fireEvent.change(textarea, { target: { value: 'Always verify Courant number.' } });
    fireEvent.blur(textarea);
    await waitFor(() =>
      expect(window.electron.setSetting).toHaveBeenCalledWith(
        'globalCustomInstructions',
        'Always verify Courant number.'
      )
    );
  });

  it('organizes sidebar sessions: pin ordering, archive filter, background unread dot, and Ctrl+K search', async () => {
    // Pure state logic verification
    togglePinSession('sess-gamma');
    toggleArchiveSession('sess-beta');
    markSessionUnread('sess-gamma');
    const org = getSessionOrganizationState();
    expect(org.pinnedIds).toEqual(['sess-gamma']);
    expect(org.archivedIds).toEqual(['sess-beta']);
    expect(org.unreadIds).toEqual(['sess-gamma']);

    const activeList = filterAndSortSessions(navMock.sessions, org, { showArchived: false });
    expect(activeList.map((s) => s.id)).toEqual(['sess-gamma', 'sess-alpha']);
    const archivedList = filterAndSortSessions(navMock.sessions, org, { showArchived: true });
    expect(archivedList.map((s) => s.id)).toEqual(['sess-beta']);

    clearSessionUnread('sess-gamma');
    localStorage.clear();
    resetSessionOrganizationForTests();

    // Full NavigationPanel integration
    render(
      <MemoryRouter initialEntries={['/pair?resumeSessionId=sess-alpha']}>
        <Navigation />
      </MemoryRouter>,
      { wrapper: IntlTestWrapper }
    );

    // Pin 'sess-gamma' -> appears first with pin indicator
    act(() => {
      togglePinSession('sess-gamma');
    });
    const rows = Array.from(document.querySelectorAll<HTMLElement>('[data-sidebar-session-id]'));
    expect(rows.map((r) => r.dataset.sidebarSessionId)).toEqual([
      'sess-gamma',
      'sess-alpha',
      'sess-beta',
    ]);
    expect(within(rows[0]).getByTestId('session-pinned-indicator')).toBeInTheDocument();

    // Archive 'sess-beta' -> hidden from main list, visible when Archived toggle is clicked
    act(() => {
      toggleArchiveSession('sess-beta');
    });
    expect(document.querySelector('[data-sidebar-session-id="sess-beta"]')).toBeNull();
    fireEvent.click(screen.getByTestId('sidebar-archive-toggle'));
    expect(document.querySelector('[data-sidebar-session-id="sess-beta"]')).not.toBeNull();
    fireEvent.click(screen.getByTestId('sidebar-archive-toggle'));

    // Background completion on non-active session 'sess-gamma' -> shows 6px unread dot, cleared on click
    act(() => {
      window.dispatchEvent(
        new CustomEvent(AppEvents.SESSION_STATUS_UPDATE, {
          detail: { sessionId: 'sess-gamma', streamState: 'streaming' },
        })
      );
      window.dispatchEvent(
        new CustomEvent(AppEvents.SESSION_STATUS_UPDATE, {
          detail: { sessionId: 'sess-gamma', streamState: 'idle' },
        })
      );
    });
    const gammaRow = document.querySelector<HTMLElement>('[data-sidebar-session-id="sess-gamma"]')!;
    expect(within(gammaRow).getByTestId('session-unread-dot')).toBeInTheDocument();

    fireEvent.click(gammaRow);
    expect(within(gammaRow).queryByTestId('session-unread-dot')).not.toBeInTheDocument();

    // Ctrl+K focuses searchbox and filters titles
    const searchInput = screen.getByTestId('sidebar-session-search');
    fireEvent.keyDown(window, { key: 'k', ctrlKey: true });
    expect(searchInput).toHaveFocus();

    fireEvent.change(searchInput, { target: { value: 'Slope' } });
    const filteredRows = Array.from(
      document.querySelectorAll<HTMLElement>('[data-sidebar-session-id]')
    );
    expect(filteredRows.map((r) => r.dataset.sidebarSessionId)).toEqual(['sess-alpha']);
  });
});
