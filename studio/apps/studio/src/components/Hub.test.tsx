/**
 * @vitest-environment jsdom
 */
import { act, fireEvent, render } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import Hub from './Hub';
import { IntlTestWrapper } from '../i18n/test-utils';
import { createSession } from '../sessions';
import { UserInput } from '../types/message';

type ChatInputCapture = {
  draftSuggestion?: { text: string; revision: number };
  welcomePrompts?: readonly string[];
  draftRef?: { current: string };
  droppedFiles?: Array<{ id: string; name: string; path: string }>;
  handleSubmit: (input: UserInput) => Promise<boolean>;
  onNextChatExtensionDraftChange?: (draft: { selectedNames: Set<string> }) => void;
};

type Session = Awaited<ReturnType<typeof createSession>>;

const captured = vi.hoisted(() => ({
  chatInput: null as ChatInputCapture | null,
  onTryCase: null as ((id: 'shear' | 'wake') => void) | null,
  selectProject: vi.fn(),
  refreshProjects: vi.fn(),
}));

vi.mock('./ChatInput', () => ({
  default: (props: ChatInputCapture) => {
    captured.chatInput = props;
    return <div data-testid="chat-input" />;
  },
}));

vi.mock('./brand/SimulationShowcase', () => ({
  SimulationShowcase: ({ onTryCase }: { onTryCase?: (id: 'shear' | 'wake') => void }) => {
    captured.onTryCase = onTryCase ?? null;
    return (
      <button type="button" data-testid="mock-try-shear" onClick={() => onTryCase?.('shear')}>
        Try shear
      </button>
    );
  },
}));

vi.mock('../projects/ProjectDialog', () => ({
  ProjectDialog: ({ onClose }: { onClose: () => void }) => (
    <div data-testid="mock-project-dialog">
      <button type="button" onClick={onClose}>
        Close dialog
      </button>
    </div>
  ),
}));

vi.mock('./LoadingIndicator', () => ({ default: () => <div /> }));

vi.mock('./ConfigContext', () => ({
  useConfig: () => ({ extensionsList: [] }),
}));

vi.mock('../projects/ProjectContext', () => ({
  useProject: () => ({
    activeProject: { id: 'p-test', name: 'Test project', rootPath: '/tmp/project', createdAt: '', updatedAt: '2026-01-01T00:00:00Z' },
    projects: [
      { id: 'p-1', name: 'Slope stability', rootPath: '/tmp/slope', createdAt: '', updatedAt: '2026-03-02T00:00:00Z' },
      { id: 'p-2', name: 'Wave tank', rootPath: '/tmp/wave', createdAt: '', updatedAt: '2026-03-01T00:00:00Z' },
    ],
    refreshProjects: captured.refreshProjects,
    selectProject: captured.selectProject,
  }),
}));

vi.mock('../sessions', () => ({ createSession: vi.fn() }));

vi.mock('../utils/workingDir', () => ({
  getInitialWorkingDir: () => '/tmp/particraft',
  getEffectiveWorkingDir: () => Promise.resolve('/tmp/particraft'),
}));

vi.mock('../utils/nextChatExtensions', () => ({
  createNextChatExtensionDraft: () => ({}),
  selectNextChatExtensions: () => [],
}));

vi.mock('../acp/errors', () => ({ formatAcpError: (error: unknown) => String(error) }));

vi.mock('../toasts', () => ({ toastError: vi.fn() }));

const DRAFT = 'a half-written thought';
const TYPED_WHILE_STARTING = 'and one more thought';

/** Holds session creation open, so the test can edit the draft while it is pending. */
function pendingSession() {
  const settle: { started?: () => void; failed?: () => void } = {};
  vi.mocked(createSession).mockImplementation(
    () =>
      new Promise<Session>((resolve, reject) => {
        settle.started = () => resolve({ id: 'session-1' } as Session);
        settle.failed = () => reject(new Error('no agent'));
      })
  );
  return settle;
}

function renderHub(draftRef: { current: string }, setView = vi.fn()) {
  return render(
    <IntlTestWrapper>
      <Hub setView={setView} draftRef={draftRef} />
    </IntlTestWrapper>
  );
}

async function submit() {
  await act(async () => {
    captured.chatInput?.handleSubmit({ msg: DRAFT, images: [] });
  });
}

describe('Hub', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    captured.chatInput = null;
  });

  it('shows only the composer for a project entry and restores the global homepage', () => {
    const draftRef = { current: DRAFT };
    const props = { setView: vi.fn(), draftRef };
    const view = render(
      <IntlTestWrapper>
        <Hub {...props} projectScoped />
      </IntlTestWrapper>
    );
    expect(view.queryByRole('heading')).toBeNull();
    expect(view.queryByRole('button', { name: 'Create geometry' })).toBeNull();
    expect(view.getByTestId('chat-input')).toBeTruthy();
    expect(captured.chatInput?.draftRef).toBe(draftRef);
    view.rerender(
      <IntlTestWrapper>
        <Hub {...props} projectScoped={false} />
      </IntlTestWrapper>
    );
    expect(view.getByRole('heading', { level: 1 })).toBeTruthy();
    expect(view.queryByRole('button', { name: 'Create geometry' })).toBeNull();
    expect(view.container.querySelector('.pc-home-tasks')).toBeNull();
    expect(captured.chatInput?.welcomePrompts).toHaveLength(7);
    expect(draftRef.current).toBe(DRAFT);
  });

  it('uses the project destination only for project-scoped conversations', async () => {
    vi.mocked(createSession).mockResolvedValue({ id: 'session-1' } as Session);
    const view = render(
      <IntlTestWrapper>
        <Hub setView={vi.fn()} draftRef={{ current: '' }} projectScoped />
      </IntlTestWrapper>
    );
    expect(view.getByText('Project: Test project')).toBeTruthy();
    await submit();
    expect(createSession).toHaveBeenCalledWith('/tmp/project', { allExtensions: [] });
  });

  it('removes below-composer task capsules and passes 7 standalone welcome prompts without starting a session', () => {
    const { container, queryByRole, queryByText } = renderHub({ current: '' });
    expect(container.querySelector('.pc-home-tasks')).toBeNull();
    expect(container.querySelector('.pc-home-entries')).toBeNull();
    expect(container.querySelector('.pc-composer-welcome')).not.toBeNull();
    expect(container.querySelector('.pc-composer-ring')).not.toBeNull();
    for (const label of [
      'Create geometry',
      'Import a model',
      'Set up physics',
      'Explore results',
    ]) {
      expect(queryByRole('button', { name: label })).toBeNull();
    }
    expect(captured.chatInput?.welcomePrompts).toEqual([
      'Simulate an offshore wind helical pile above sea level penetrating water and screwing into a submerged saturated sand seabed after geostatic equilibrium',
      'Simulate a high-speed spillway jet impacting a trapezoidal stilling basin and baffle piers',
      'Simulate wave impact bending a bottom-clamped flexible wave baffle',
      'Simulate a grousered rover wheel climbing a loose sand slope with sinkage and traction',
      'Simulate seepage-driven slope sliding of an impounded earth-rockfill dam',
      'Simulate free-fall water-entry slamming and buoyant rebound of a conical return capsule',
      'Simulate dual-finger gripper compression and large-deformation drainage of a water-saturated sponge',
    ]);
    expect(createSession).not.toHaveBeenCalled();
    for (const name of [
      'Dam break',
      'Cantilever loading',
      'Heat conduction',
      'Particle settling',
    ]) {
      expect(queryByText(name)).toBeNull();
    }
  });

  it('starts a chat with no extensions when the user cleared the picker', async () => {
    vi.mocked(createSession).mockResolvedValue({ id: 'session-1' } as Session);
    renderHub({ current: '' });

    // Touching the picker is what turns "not specified" into a real choice, and
    // clearing it is the case the composer already promises in a toast.
    await act(async () => {
      captured.chatInput?.onNextChatExtensionDraftChange?.({ selectedNames: new Set() });
    });
    await submit();

    expect(createSession).toHaveBeenCalledWith('/tmp/particraft', {
      extensionConfigs: [],
      temporary: true,
    });
  });

  it('leaves the set unspecified when the picker was never touched', async () => {
    vi.mocked(createSession).mockResolvedValue({ id: 'session-1' } as Session);
    renderHub({ current: '' });

    await submit();

    expect(createSession).toHaveBeenCalledWith('/tmp/particraft', {
      allExtensions: [],
      temporary: true,
    });
  });

  it('hands the draft to the input', () => {
    const draftRef = { current: DRAFT };
    renderHub(draftRef);

    expect(captured.chatInput?.draftRef).toBe(draftRef);
  });
  it('reports successful creation to the composer snapshot owner', async () => {
    vi.mocked(createSession).mockResolvedValue({ id: 'session-1' } as Session);
    renderHub({ current: DRAFT });
    let accepted: boolean | undefined;
    await act(async () => {
      accepted = await captured.chatInput?.handleSubmit({ msg: DRAFT, images: [] });
    });
    expect(accepted).toBe(true);
  });
  it('reports failed creation without claiming the composer draft was accepted', async () => {
    vi.mocked(createSession).mockRejectedValue(new Error('no agent'));
    renderHub({ current: DRAFT });
    let accepted: boolean | undefined;
    await act(async () => {
      accepted = await captured.chatInput?.handleSubmit({ msg: DRAFT, images: [] });
    });
    expect(accepted).toBe(false);
  });

  it('drops the draft once the chat starts', async () => {
    const session = pendingSession();
    const draftRef = { current: DRAFT };
    renderHub(draftRef);

    await submit();
    await act(async () => session.started?.());

    expect(draftRef.current).toBe('');
  });

  it('keeps the draft when the chat fails to start', async () => {
    const session = pendingSession();
    const draftRef = { current: DRAFT };
    renderHub(draftRef);

    await submit();
    await act(async () => session.failed?.());

    expect(draftRef.current).toBe(DRAFT);
  });

  // The input stays editable while the session is being created, so what is in the
  // draft when creation ends is not necessarily what was submitted.
  it('keeps text typed while the chat was starting', async () => {
    const session = pendingSession();
    const draftRef = { current: DRAFT };
    renderHub(draftRef);

    await submit();
    draftRef.current = TYPED_WHILE_STARTING;
    await act(async () => session.started?.());

    expect(draftRef.current).toBe(TYPED_WHILE_STARTING);
  });

  it('keeps text typed while a failing chat was starting', async () => {
    const session = pendingSession();
    const draftRef = { current: DRAFT };
    renderHub(draftRef);

    await submit();
    draftRef.current = TYPED_WHILE_STARTING;
    await act(async () => session.failed?.());

    expect(draftRef.current).toBe(TYPED_WHILE_STARTING);
  });

  it('leaves the draft empty when the input was cleared while the chat was starting', async () => {
    const session = pendingSession();
    const draftRef = { current: DRAFT };
    renderHub(draftRef);

    await submit();
    draftRef.current = '';
    await act(async () => session.failed?.());

    expect(draftRef.current).toBe('');
  });

  it('opens recent projects and New project dialog when clicking Temporary conversation', async () => {
    vi.mocked(createSession).mockResolvedValue({ id: 'session-proj' } as Session);
    const view = renderHub({ current: '' });
    fireEvent.click(view.getByTestId('hub-context-trigger'));
    expect(view.getByTestId('hub-context-popover')).toBeTruthy();
    expect(view.getByText('Slope stability')).toBeTruthy();
    expect(view.getByText('Wave tank')).toBeTruthy();
    expect(view.getByTestId('hub-new-project-button')).toBeTruthy();

    // Selecting a recent project switches the pill and creates a non-temporary session in that project
    fireEvent.click(view.getByText('Slope stability'));
    expect(captured.selectProject).toHaveBeenCalledWith(
      expect.objectContaining({ id: 'p-1', rootPath: '/tmp/slope' })
    );
    expect(view.getByText('Project: Slope stability')).toBeTruthy();
    await submit();
    expect(createSession).toHaveBeenCalledWith('/tmp/slope', { allExtensions: [] });

    // Opening the dropdown again and clicking New project launches ProjectDialog
    fireEvent.click(view.getByTestId('hub-context-trigger'));
    fireEvent.click(view.getByTestId('hub-new-project-button'));
    expect(view.getByTestId('mock-project-dialog')).toBeTruthy();
  });

  it('renders ambient water-wave welcome backdrop without SimulationShowcase video or AI context dots', () => {
    const view = renderHub({ current: '' });
    expect(view.getByTestId('project-new-chat').getAttribute('data-home-background')).toBe('ambient');
    const backdrop = view.getByTestId('hub-bg-ambient');
    expect(backdrop).toBeTruthy();
    expect(backdrop.querySelector('canvas')).not.toBeNull();
    expect(view.queryByTestId('mock-try-shear')).toBeNull();
    expect(view.container.querySelector('video')).toBeNull();
    expect(view.container.querySelector('.pc-chat-context-dot')).toBeNull();
    expect(view.getByRole('heading', { level: 1 })).toBeTruthy();
  });
});
