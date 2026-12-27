/** New conversation welcome screen; examples fill a draft without starting work. */

import { useCallback, useEffect, useMemo, useRef, useState, type RefObject } from 'react';
import { useOutletContext } from 'react-router';
import type { HomePageBackground } from '../utils/settings';
import * as Popover from '@radix-ui/react-popover';
import { HintTooltip } from './ui/Tooltip';
import { defineMessages, useIntl } from '../i18n';
import { AppEvents } from '../constants/events';
import ChatInput from './ChatInput';
import { ChatInputCard } from './ChatInputCard';
import { ChatState } from '../types/chatState';
import { View, ViewOptions } from '../utils/navigationUtils';
import { useConfig } from './ConfigContext';
import { getEffectiveWorkingDir, getInitialWorkingDir } from '../utils/workingDir';
import { createSession } from '../sessions';
import LoadingIndicator from './LoadingIndicator';
import { UserInput } from '../types/message';
import type { DroppedFile } from '../hooks/useFileDrop';
import {
  createNextChatExtensionDraft,
  selectNextChatExtensions,
  type NextChatExtensionDraft,
} from '../utils/nextChatExtensions';
import { formatAcpError } from '../acp/errors';
import { toastError } from '../toasts';
import {
  Check,
  ChevronDown,
  Folder,
  FolderPlus,
  MessageSquareDashed,
} from 'lucide-react';
import { useProject } from '../projects/ProjectContext';
import { ProjectDialog } from '../projects/ProjectDialog';
import { ensureProject } from '../projects/projectStore';
import type { ProjectRecord } from '../projects/types';
import { transitionFromHome } from '../utils/homeChatTransition';
import { AmbientWaterWaveBackdrop } from './AmbientWaterWaveBackdrop';

const i18n = defineMessages({
  temporary: { id: 'hub.temporary', defaultMessage: 'Temporary conversation' },
  projectLabel: { id: 'hub.projectLabel', defaultMessage: 'Project: {name}' },
  recentProjects: { id: 'hub.context.recentProjects', defaultMessage: 'Recent projects' },
  noRecentProjects: { id: 'hub.context.noRecentProjects', defaultMessage: 'No recent projects' },
  newProject: { id: 'hub.context.newProject', defaultMessage: 'New project' },
  switchContext: { id: 'hub.context.switch', defaultMessage: 'Switch conversation project' },
  welcome: { id: 'hub.welcome', defaultMessage: 'Explore the real world through simulation' },
  subtitle: { id: 'hub.subtitle', defaultMessage: 'Start with a question. Let physics answer.' },
  model: { id: 'hub.example.model', defaultMessage: 'Create geometry' },
  import: { id: 'hub.example.import', defaultMessage: 'Import a model' },
  physics: { id: 'hub.task.physics', defaultMessage: 'Set up physics' },
  results: { id: 'hub.task.results', defaultMessage: 'Explore results' },
  modelPrompt: {
    id: 'hub.example.modelPrompt',
    defaultMessage:
      'Help me create a geometry model. First clarify the shape, dimensions and units; preview the geometry before computing.',
  },
  importPrompt: {
    id: 'hub.example.importPrompt',
    defaultMessage:
      'Help me inspect the model I attach: display its geometry and check dimensions and whether it is closed.',
  },
  physicsPrompt: {
    id: 'hub.task.physicsPrompt',
    defaultMessage:
      'Help me define a physical problem: clarify the materials, boundary conditions and quantities of interest, and prepare the setup without submitting a computation.',
  },
  resultsPrompt: {
    id: 'hub.task.resultsPrompt',
    defaultMessage:
      'Help me explore the computation results I provide: first identify the available fields, units and time steps, then suggest useful visualizations.',
  },
  tasks: { id: 'hub.tasks', defaultMessage: 'Start your task' },
  demos: { id: 'hub.demos', defaultMessage: 'Explore examples' },
  dam: { id: 'hub.demo.dam', defaultMessage: 'Dam break' },
  beam: { id: 'hub.demo.beam', defaultMessage: 'Cantilever loading' },
  heat: { id: 'hub.demo.heat', defaultMessage: 'Heat conduction' },
  sediment: { id: 'hub.demo.sediment', defaultMessage: 'Particle settling' },
  startFailed: { id: 'hub.startFailed', defaultMessage: 'Could not start the conversation' },
  attachFailed: { id: 'hub.showcase.attachFailed', defaultMessage: 'Could not attach example YAML' },
  welcomePromptHelicalPile: {
    id: 'hub.welcomePrompt.helicalPile',
    defaultMessage:
      'Simulate an offshore wind helical pile above sea level penetrating water and screwing into a submerged saturated sand seabed after geostatic equilibrium',
  },
  welcomePromptSpillwayBasin: {
    id: 'hub.welcomePrompt.spillwayBasin',
    defaultMessage:
      'Simulate a high-speed spillway jet impacting a trapezoidal stilling basin and baffle piers',
  },
  welcomePromptFlexWaveBaffle: {
    id: 'hub.welcomePrompt.flexWaveBaffle',
    defaultMessage:
      'Simulate wave impact bending a bottom-clamped flexible wave baffle',
  },
  welcomePromptRoverWheelSlope: {
    id: 'hub.welcomePrompt.roverWheelSlope',
    defaultMessage:
      'Simulate a grousered rover wheel climbing a loose sand slope with sinkage and traction',
  },
  welcomePromptEarthDamSeepage: {
    id: 'hub.welcomePrompt.earthDamSeepage',
    defaultMessage:
      'Simulate seepage-driven slope sliding of an impounded earth-rockfill dam',
  },
  welcomePromptCapsuleWaterEntry: {
    id: 'hub.welcomePrompt.capsuleWaterEntry',
    defaultMessage:
      'Simulate free-fall water-entry slamming and buoyant rebound of a conical return capsule',
  },
  welcomePromptGripperSpongeDrainage: {
    id: 'hub.welcomePrompt.gripperSpongeDrainage',
    defaultMessage:
      'Simulate dual-finger gripper compression and large-deformation drainage of a water-saturated sponge',
  },
});

export default function Hub({
  setView,
  draftRef,
  projectScoped = false,
}: {
  setView: (view: View, viewOptions?: ViewOptions) => void;
  /** Unsent input of this screen, kept above the route outlet across the unmount. */
  draftRef: RefObject<string>;
  projectScoped?: boolean;
}) {
  const intl = useIntl();
  const backdrop = useOutletContext<'shared' | HomePageBackground | null>();
  const { extensionsList } = useConfig();
  const { activeProject, projects, refreshProjects, selectProject } = useProject();
  const [selectedProject, setSelectedProject] = useState<ProjectRecord | null>(null);
  const [contextMenuOpen, setContextMenuOpen] = useState(false);
  const [creatingProject, setCreatingProject] = useState(false);
  const [droppedFiles, setDroppedFiles] = useState<DroppedFile[]>([]);
  const [workingDir, setWorkingDir] = useState(getInitialWorkingDir());
  const userSelectedWorkingDirRef = useRef(false);
  const [isCreatingSession, setIsCreatingSession] = useState(false);
  const [nextChatExtensionDraft, setNextChatExtensionDraft] =
    useState<NextChatExtensionDraft | null>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);

  const welcomePrompts = useMemo(
    () => [
      intl.formatMessage(i18n.welcomePromptHelicalPile),
      intl.formatMessage(i18n.welcomePromptSpillwayBasin),
      intl.formatMessage(i18n.welcomePromptFlexWaveBaffle),
      intl.formatMessage(i18n.welcomePromptRoverWheelSlope),
      intl.formatMessage(i18n.welcomePromptEarthDamSeepage),
      intl.formatMessage(i18n.welcomePromptCapsuleWaterEntry),
      intl.formatMessage(i18n.welcomePromptGripperSpongeDrainage),
    ],
    [intl]
  );

  const effectiveProject = projectScoped ? activeProject : selectedProject;
  const isProjectMode = Boolean(projectScoped || selectedProject);

  const recentProjects = useMemo(() => {
    return (projects ?? [])
      .filter((project) => !project.temporary)
      .slice()
      .sort((a, b) => Date.parse(b.updatedAt || '') - Date.parse(a.updatedAt || ''))
      .slice(0, 8);
  }, [projects]);

  // A route change resets the destination, not the user's unsent message.
  useEffect(() => {
    setSelectedProject(null);
  }, [projectScoped]);

  useEffect(() => {
    let current = true;
    userSelectedWorkingDirRef.current = false;
    if (isProjectMode && effectiveProject?.rootPath) setWorkingDir(effectiveProject.rootPath);
    else
      void getEffectiveWorkingDir().then((dir) => {
        if (current && !userSelectedWorkingDirRef.current) setWorkingDir(dir);
      });
    return () => {
      current = false;
    };
  }, [isProjectMode, effectiveProject?.rootPath]);

  const draftForMenu = useMemo(
    () => nextChatExtensionDraft ?? createNextChatExtensionDraft(extensionsList),
    [extensionsList, nextChatExtensionDraft]
  );

  // rAF is more reliable than autoFocus across async render boundaries.
  useEffect(() => {
    const frameId = requestAnimationFrame(() => {
      inputRef.current?.focus();
    });
    return () => cancelAnimationFrame(frameId);
  }, []);

  const handleNextChatExtensionDraftChange = useCallback((draft: NextChatExtensionDraft) => {
    setNextChatExtensionDraft(draft);
  }, []);

  const handleWorkingDirChange = useCallback(
    async (dir: string) => {
      userSelectedWorkingDirRef.current = true;
      setWorkingDir(dir);
      if (isProjectMode && window.electron?.projects) {
        const project = await ensureProject(dir);
        selectProject(project);
        if (!projectScoped) setSelectedProject(project);
      }
    },
    [selectProject, isProjectMode, projectScoped]
  );

  const handleChooseProject = useCallback(
    (project: ProjectRecord) => {
      selectProject(project);
      if (!projectScoped) setSelectedProject(project);
      userSelectedWorkingDirRef.current = true;
      setWorkingDir(project.rootPath);
      setContextMenuOpen(false);
      inputRef.current?.focus();
    },
    [selectProject, projectScoped]
  );

  const handleChooseTemporary = useCallback(() => {
    setSelectedProject(null);
    userSelectedWorkingDirRef.current = false;
    void getEffectiveWorkingDir().then((dir) => {
      if (!userSelectedWorkingDirRef.current) setWorkingDir(dir);
    });
    setContextMenuOpen(false);
    inputRef.current?.focus();
  }, []);

  const handleFilesProcessed = useCallback((processedIds?: readonly string[]) => {
    if (!processedIds) {
      setDroppedFiles([]);
      return;
    }
    setDroppedFiles((prev) => prev.filter((file) => !processedIds.includes(file.id)));
  }, []);

  const createHubSession = async () => {
    if (isCreatingSession) return null;
    setIsCreatingSession(true);

    try {
      // A draft exists only once the user has opened the picker, so its absence is
      // "not specified" while an empty draft is "start with no extensions".
      const sessionOptions = nextChatExtensionDraft
        ? {
            extensionConfigs: selectNextChatExtensions(extensionsList, nextChatExtensionDraft),
          }
        : { allExtensions: extensionsList };

      // Resolve the effective directory at submit time: the IPC lookup may still
      // be pending when the user submits, and an explicit pick must win.
      const dir = userSelectedWorkingDirRef.current
        ? workingDir
        : (isProjectMode && effectiveProject?.rootPath) || (await getEffectiveWorkingDir());
      if (isProjectMode && window.electron?.projects) {
        const project = await ensureProject(dir);
        selectProject(project);
      }
      const session = await createSession(dir, {
        ...sessionOptions,
        ...(!isProjectMode ? { temporary: true } : {}),
      });
      setNextChatExtensionDraft(null);
      return session;
    } catch (error) {
      console.error('Failed to create session:', error);
      toastError({ title: intl.formatMessage(i18n.startFailed), msg: formatAcpError(error) });
      setIsCreatingSession(false);
      return null;
    }
  };

  const handleSubmit = async (input: UserInput) => {
    const { msg: userMessage, images } = input;
    if (!(images.length > 0 || userMessage.trim())) return false;

    const draftAtSubmit = draftRef.current;
    const session = await createHubSession();
    if (!session) return false;

    window.dispatchEvent(new CustomEvent(AppEvents.SESSION_CREATED));
    window.dispatchEvent(
      new CustomEvent(AppEvents.ADD_ACTIVE_SESSION, {
        detail: { sessionId: session.id, initialMessage: { msg: userMessage, images } },
      })
    );

    // Preserve edits made while the session was being created.
    if (draftRef.current === draftAtSubmit) {
      draftRef.current = '';
    }

    transitionFromHome(() =>
      setView('pair', {
        disableAnimation: true,
        resumeSessionId: session.id,
        initialMessage: { msg: userMessage, images },
      })
    );
    return true;
  };

  const contextLabel = isProjectMode
    ? intl.formatMessage(i18n.projectLabel, {
        name:
          effectiveProject?.name ||
          workingDir.split(/[\\/]/).filter(Boolean).pop() ||
          workingDir,
      })
    : intl.formatMessage(i18n.temporary);

  return (
    <div
      data-testid="project-new-chat"
      data-home-background={backdrop === 'blank' ? 'blank' : 'ambient'}
      className="pc-home relative flex h-full min-h-0 flex-col overflow-hidden"
    >
      {backdrop !== 'blank' && backdrop !== 'shared' && <AmbientWaterWaveBackdrop />}
      <div
        data-testid="hub-scroll-container"
        className="relative z-10 flex min-h-0 flex-1 flex-col overflow-y-auto px-6"
      >
        <div className={`pc-home-layout shrink-0${projectScoped ? ' pc-home-project' : ''}`}>
          <div className="pc-home-primary">
            {!projectScoped && (
              <div className="pc-home-heading">
                <div className="pc-home-intro">
                  <h1>{intl.formatMessage(i18n.welcome)}</h1>
                  <p>{intl.formatMessage(i18n.subtitle)}</p>
                </div>
              </div>
            )}
            <div className="pc-home-workspace">
              <Popover.Root open={contextMenuOpen} onOpenChange={setContextMenuOpen}>
                <HintTooltip content={workingDir} side="top">
                  <Popover.Trigger asChild>
                    <button
                      type="button"
                      data-testid="hub-context-trigger"
                      className="pc-chat-context pc-chat-context-btn"
                      aria-label={contextLabel}
                    >
                      {isProjectMode ? (
                        <Folder className="h-3.5 w-3.5 shrink-0 opacity-75" strokeWidth={1.5} aria-hidden="true" />
                      ) : (
                        <MessageSquareDashed className="h-3.5 w-3.5 shrink-0 opacity-75" strokeWidth={1.5} aria-hidden="true" />
                      )}
                      <span className="truncate">{contextLabel}</span>
                      <ChevronDown size={12} strokeWidth={1.75} className="shrink-0 opacity-65" aria-hidden="true" />
                    </button>
                  </Popover.Trigger>
                </HintTooltip>
                <Popover.Portal>
                  <Popover.Content
                    align="start"
                    sideOffset={6}
                    data-testid="hub-context-popover"
                    aria-label={intl.formatMessage(i18n.switchContext)}
                    className="z-[160] w-64 max-w-[calc(100vw-24px)] rounded-2xl border border-border-primary bg-surface-raised p-1.5 text-xs text-text-primary shadow-lg"
                  >
                    {!projectScoped && (
                      <button
                        type="button"
                        onClick={handleChooseTemporary}
                        className="flex w-full items-center gap-2 rounded-xl px-2 py-1.5 text-left transition-colors hover:bg-background-tertiary"
                      >
                        <MessageSquareDashed className="h-3.5 w-3.5 shrink-0 text-text-secondary" strokeWidth={1.5} aria-hidden="true" />
                        <span className="min-w-0 flex-1 truncate">
                          {intl.formatMessage(i18n.temporary)}
                        </span>
                        {!isProjectMode && <Check className="h-3.5 w-3.5 shrink-0 opacity-75" aria-hidden="true" />}
                      </button>
                    )}
                    <div className="px-2 pb-1 pt-1.5 text-xs leading-[1.45] font-medium uppercase tracking-wider text-text-secondary">
                      {intl.formatMessage(i18n.recentProjects)}
                    </div>
                    {recentProjects.length > 0 ? (
                      <div className="max-h-52 space-y-0.5 overflow-y-auto">
                        {recentProjects.map((project) => {
                          const selected = isProjectMode && effectiveProject?.id === project.id;
                          return (
                            <HintTooltip key={project.id} content={project.rootPath} side="right">
                              <button
                                type="button"
                                onClick={() => handleChooseProject(project)}
                                className="flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-left transition-colors hover:bg-background-tertiary"
                              >
                                <Folder className="h-3.5 w-3.5 shrink-0 text-text-secondary" aria-hidden="true" />
                                <span className="min-w-0 flex-1 truncate">{project.name}</span>
                                {selected && <Check className="h-3.5 w-3.5 shrink-0 opacity-75" aria-hidden="true" />}
                              </button>
                            </HintTooltip>
                          );
                        })}
                      </div>
                    ) : (
                      <div className="px-2 py-1.5 text-xs leading-[1.45] text-text-secondary">
                        {intl.formatMessage(i18n.noRecentProjects)}
                      </div>
                    )}
                    <div className="mt-1 border-t border-border-primary pt-1">
                      <button
                        type="button"
                        data-testid="hub-new-project-button"
                        onClick={() => {
                          setContextMenuOpen(false);
                          setCreatingProject(true);
                        }}
                        className="flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-left font-medium text-text-primary transition-colors hover:bg-background-tertiary"
                      >
                        <FolderPlus className="h-3.5 w-3.5 shrink-0 text-text-secondary" aria-hidden="true" />
                        <span>{intl.formatMessage(i18n.newProject)}</span>
                      </button>
                    </div>
                  </Popover.Content>
                </Popover.Portal>
              </Popover.Root>
              <ChatInputCard welcomeDemo>
                <ChatInput
                  sessionId={null}
                  draftRef={draftRef}
                  handleSubmit={handleSubmit}
                  chatState={isCreatingSession ? ChatState.LoadingConversation : ChatState.Idle}
                  hasActiveRun={false}
                  onStop={() => {}}
                  initialValue=""
                  welcomePrompts={welcomePrompts}
                  setView={setView}
                  totalTokens={0}
                  accumulatedInputTokens={0}
                  accumulatedOutputTokens={0}
                  droppedFiles={droppedFiles}
                  onFilesProcessed={handleFilesProcessed}
                  messages={[]}
                  disableAnimation={false}
                  workingDir={workingDir}
                  onWorkingDirChange={handleWorkingDirChange}
                  inputRef={inputRef}
                  nextChatExtensionDraft={draftForMenu}
                  onNextChatExtensionDraftChange={handleNextChatExtensionDraftChange}
                />
              </ChatInputCard>
            </div>
          </div>
        </div>
      </div>

      {creatingProject && (
        <ProjectDialog
          onClose={() => setCreatingProject(false)}
          onCreated={(project) => {
            selectProject(project);
            if (!projectScoped) setSelectedProject(project);
            userSelectedWorkingDirRef.current = true;
            setWorkingDir(project.rootPath);
            void refreshProjects?.();
            inputRef.current?.focus();
          }}
        />
      )}

      {isCreatingSession && (
        <div className="absolute bottom-4 left-4 z-20 pointer-events-none">
          <LoadingIndicator chatState={ChatState.LoadingConversation} />
        </div>
      )}
    </div>
  );
}
