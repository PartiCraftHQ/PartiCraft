import { AppEvents } from '../constants/events';
import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { defineMessages, useIntl } from '../i18n';
import { useLocation, useNavigate } from 'react-router';
import { SearchView } from './conversation/SearchView';
import LoadingIndicator from './LoadingIndicator';
import ProgressiveMessageList from './ProgressiveMessageList';
import { MainPanelLayout } from './Layout/MainPanelLayout';
import ChatInput from './ChatInput';
import { ChatInputCard } from './ChatInputCard';
import { InterruptedPythonBanner } from './InterruptedPythonBanner';
import { ComposerJobProgressDock } from './Jobs/ChatJobProgressBar';
import { extractSessionJobLinks } from '../jobs/jobReceipts';
import { Button } from './ui/button';
import { ScrollArea, ScrollAreaHandle } from './ui/scroll-area';
import { useFileDrop } from '../hooks/useFileDrop';
import { ChatState } from '../types/chatState';
import { ChatType } from '../types/chat';
import { useIsMobile } from '../hooks/use-mobile';
import { useNavigationContextSafe } from './Layout/NavigationContext';
import { cn } from '../utils';
import { useChatSession } from '../hooks/useChatSession';
import { acpUpdateWorkingDir } from '../acp/sessions';
import { useNavigation } from '../hooks/useNavigation';
import { RecipeHeader } from './RecipeHeader';
import type { Recipe } from '../recipe';
import RecipeActivities from './recipes/RecipeActivities';
import {
  getTextAndImageContent,
  imageDataFromMessage,
  type ImageData,
  type Message,
  type UserInput,
} from '../types/message';
import { substituteParameters } from '../utils/parameterSubstitution';
import { useAutoSubmit } from '../hooks/useAutoSubmit';
import SessionActionsHeader from './SessionActionsHeader';
import { isAcpRecovering, subscribeToAcpRecovery } from '../acp/acpConnection';
import { RevealCachedHistory } from './revealCachedHistory';
import { historyStart } from '../sessionHistory';
import { loadEarlierHistory, loadHistoryThroughMessage } from '../acp/historyPagination';
import { captureHistoryScrollAnchor, type HistoryScrollAnchor } from './historyScrollAnchor';
import { acpChatSessionStore } from '../acp/chatSessionStore';
import { useUiPreferences } from '../utils/uiPreferences';
import { stripGlobalInstructionsBlock } from '../utils/stripMarkdown';
import { ArrowDown } from 'lucide-react';

const i18n = defineMessages({
  earlier: { id: 'chat.history.earlier', defaultMessage: 'Load earlier messages' },
  historyLoading: { id: 'chat.history.loading', defaultMessage: 'Loading earlier messages…' },
  historyFailed: {
    id: 'chat.history.failed',
    defaultMessage: 'Could not load earlier messages. Retry',
  },
  referenceSelection: {
    id: 'mpm.viewer.referenceSurface',
    defaultMessage: 'Reference in chat',
  },
  failedToLoadSession: {
    id: 'baseChat.failedToLoadSession',
    defaultMessage: 'Failed to Load Session',
  },
  goHome: {
    id: 'baseChat.goHome',
    defaultMessage: 'Go home',
  },
  retry: {
    id: 'baseChat.retry',
    defaultMessage: 'Retry',
  },
  reconnecting: {
    id: 'baseChat.reconnecting',
    defaultMessage: 'Connection lost. Reconnecting…',
  },
  backToLatest: {
    id: 'baseChat.backToLatest',
    defaultMessage: 'Back to latest',
  },
});

const isUserMessage = (message: Message) => message.role === 'user';

interface BaseChatProps {
  setChat: (chat: ChatType) => void;
  onMessageSubmit?: (message: string) => void;
  renderHeader?: () => React.ReactNode;
  customChatInputProps?: Record<string, unknown>;
  customMainLayoutProps?: Record<string, unknown>;
  contentClassName?: string;
  disableSearch?: boolean;
  suppressEmptyState: boolean;
  sessionId: string;
  isActiveSession: boolean;
  initialMessage?: UserInput;
  noAutoSubmit?: boolean;
}

export default function BaseChat({
  setChat,
  renderHeader,
  customChatInputProps = {},
  customMainLayoutProps = {},
  sessionId,
  initialMessage,
  noAutoSubmit,
  isActiveSession,
}: BaseChatProps) {
  const intl = useIntl();
  const location = useLocation();
  const navigate = useNavigate();
  const scrollRef = useRef<ScrollAreaHandle>(null);
  const chatInputRef = useRef<HTMLTextAreaElement>(null);
  const disableAnimation = location.state?.disableAnimation || false;
  const [hasStartedUsingRecipe, setHasStartedUsingRecipe] = React.useState(false);
  const [acpRecovering, setAcpRecovering] = useState(isAcpRecovering);
  const isMobile = useIsMobile();
  const navContext = useNavigationContextSafe();
  const setView = useNavigation();
  const isNavCollapsed = !navContext?.isNavExpanded;
  const contentClassName = cn('pr-1 pb-10 pt-12', (isMobile || isNavCollapsed) && 'pt-16');
  const onStreamFinish = useCallback(() => {}, []);

  const [pendingQuote, setPendingQuote] = useState<string | null>(null);
  const [quoteButtonPos, setQuoteButtonPos] = useState<{ x: number; y: number } | null>(null);
  const conversationRef = useRef<HTMLDivElement>(null);

  const conversationSelection = useCallback(() => {
    const selection = window.getSelection();
    const conversation = conversationRef.current;
    if (
      !isActiveSession ||
      !conversation?.isConnected ||
      !selection ||
      selection.isCollapsed ||
      selection.rangeCount !== 1
    )
      return null;
    const range = selection.getRangeAt(0);
    if (!conversation.contains(range.startContainer) || !conversation.contains(range.endContainer))
      return null;
    const text = selection.toString();
    return text.trim() ? { selection, range, text } : null;
  }, [isActiveSession]);

  useEffect(() => {
    const handleMouseUp = () => {
      const selected = conversationSelection();
      if (!selected) {
        setQuoteButtonPos(null);
        return;
      }
      const rect = selected.range.getBoundingClientRect();
      setQuoteButtonPos({ x: rect.left + rect.width / 2, y: rect.top - 8 });
    };
    const handleSelectionChange = () => {
      if (!conversationSelection()) setQuoteButtonPos(null);
    };

    setQuoteButtonPos(null);
    if (!isActiveSession) return;
    document.addEventListener('mouseup', handleMouseUp);
    document.addEventListener('selectionchange', handleSelectionChange);
    return () => {
      document.removeEventListener('mouseup', handleMouseUp);
      document.removeEventListener('selectionchange', handleSelectionChange);
    };
  }, [conversationSelection, isActiveSession]);

  useEffect(() => subscribeToAcpRecovery(setAcpRecovering), []);

  const {
    session,
    messages,
    history,
    chatState,
    progressMessage,
    promptActivity,
    activePromptAttemptId,
    updateSession,
    handleSubmit,
    onSteerQueuedMessage,
    submitElicitationResponse,
    stopStreaming,
    retrySessionLoad,
    sessionLoadError,
    tokenState,
    notifications: toolCallNotifications,
    pauseQueueOnStop,
    queueProcessingBlocked,
    hasActiveRun,
    onMessageUpdate,
  } = useChatSession({
    sessionId,
    onStreamFinish,
    isActiveSession,
  });
  // Reopening a cached or legacy ACP transcript must not mount every row.
  // Keep the start fixed during live appends so the reader never loses a row.
  const [start, setStart] = useState<number | null>(null);
  const offset = start === null || start >= messages.length ? historyStart(messages) : start;
  const visibleMessages = useMemo(() => offset ? messages.slice(offset) : messages, [messages, offset]);
  const jobLinks = useMemo(() => isActiveSession ? extractSessionJobLinks(messages) : [], [isActiveSession, messages]);
  const hasEarlier = offset > 0 || !!history?.nextCursor;
  useLayoutEffect(() => {
    if (!isActiveSession || !messages.length) setStart(null);
    else if (start !== offset) {
      setStart(offset);
      scrollRef.current?.scrollToBottom?.();
    }
  }, [isActiveSession, messages.length, offset, start]);
  const revealCached = useCallback(() => setStart(0), []);
  const windowRef = useRef({ offset, messages });
  useLayoutEffect(() => { windowRef.current = { offset, messages }; }, [offset, messages]);
  const [loadingHistory, setLoadingHistory] = useState(false);
  const [historyError, setHistoryError] = useState(false);
  const historyAnchorRef = useRef<HistoryScrollAnchor | null>(null);
  const historyRequestRef = useRef(0);
  const loadHistory = useCallback(
    async (all = false, messageId?: string) => {
      if (historyRequestRef.current && !all) return false;
      historyRequestRef.current++;
      setLoadingHistory(true);
      setHistoryError(false);
      try {
        if (all) {
          setStart(0);
          await loadHistoryThroughMessage(sessionId, messageId);
        } else {
          const capture = () => {
            const viewport = scrollRef.current?.viewportRef?.current;
            if (viewport) {
              scrollRef.current?.scrollToPosition({ top: viewport.scrollTop, behavior: 'auto' });
              historyAnchorRef.current = captureHistoryScrollAnchor(viewport);
            }
          };
          const { offset, messages } = windowRef.current;
          if (offset) {
            capture();
            setStart(historyStart(messages, offset));
          } else {
            await loadEarlierHistory(sessionId, (older) => {
              capture();
              // Older Agents may return many complete turns in a single page.
              setStart(historyStart(older));
            });
          }
        }
        return true;
      } catch (error) {
        console.error('Failed to load earlier history', error);
        setHistoryError(true);
        return false;
      } finally {
        historyRequestRef.current--;
        setLoadingHistory(historyRequestRef.current > 0);
      }
    },
    [sessionId]
  );
  useLayoutEffect(() => {
    if (!historyAnchorRef.current) return;
    const top = historyAnchorRef.current.restore();
    historyAnchorRef.current = null;
    scrollRef.current?.scrollToPosition({ top, behavior: 'auto' });
  }, [visibleMessages]);
  const { autoScrollStreaming } = useUiPreferences();
  const [showJumpToLatest, setShowJumpToLatest] = useState(false);

  const syncJumpToLatest = useCallback((viewport: HTMLDivElement | null | undefined) => {
    if (!viewport) {
      setShowJumpToLatest(false);
      return;
    }
    const distanceFromBottom = viewport.scrollHeight - viewport.scrollTop - viewport.clientHeight;
    setShowJumpToLatest(distanceFromBottom > 72);
  }, []);

  const handleHistoryScroll = useCallback(
    (viewport: HTMLDivElement, upward: boolean) => {
      syncJumpToLatest(viewport);
      if (
        isActiveSession &&
        upward && hasEarlier && !historyError &&
        viewport.scrollTop < 80 &&
        chatState !== ChatState.LoadingConversation &&
        !scrollRef.current?.isFollowing
      )
        void loadHistory();
    },
    [chatState, historyError, hasEarlier, isActiveSession, loadHistory, syncJumpToLatest]
  );

  useEffect(() => {
    syncJumpToLatest(scrollRef.current?.viewportRef?.current);
  }, [messages, autoScrollStreaming, syncJumpToLatest]);
  const beforeSearchHistory = useCallback(async () => {
    if (!(await loadHistory(true))) throw new Error('History search could not load all pages');
  }, [loadHistory]);

  useEffect(() => {
    const messageId = new URLSearchParams(location.search).get('messageId');
    if (!isActiveSession || !session || !messageId) return;
    let cancelled = false;
    void loadHistory(true, messageId).then(
      (loaded) =>
        loaded &&
        requestAnimationFrame(() => {
          if (cancelled) return;
          const root = conversationRef.current;
          let revealId = messageId;
          if (
            ![...(root?.querySelectorAll<HTMLElement>('[data-message-id]') ?? [])].some(
              (element) => element.dataset.messageId === messageId
            )
          ) {
            const current = acpChatSessionStore.getSnapshot(sessionId)?.messages ?? [];
            const requested = current.find((message) => message.id === messageId);
            const responseIds = new Set(
              requested?.content
                .filter((content) => content.type === 'toolResponse')
                .map((content) => content.id)
            );
            const input = current.find((message) =>
              message.content.some(
                (content) => content.type === 'toolRequest' && responseIds.has(content.id)
              )
            );
            revealId = input?.id ?? messageId;
          }
          const group = [...(root?.querySelectorAll<HTMLElement>('[data-message-ids]') ?? [])].find(
            (element) =>
              (JSON.parse(element.dataset.messageIds ?? '[]') as string[]).includes(revealId)
          );
          group?.dispatchEvent(new Event('reveal-work-history'));
          requestAnimationFrame(() => {
            const target = [
              ...(root?.querySelectorAll<HTMLElement>('[data-message-id]') ?? []),
            ].find((element) => element.dataset.messageId === revealId);
            const sequence = [...(group?.querySelectorAll<HTMLElement>('[data-work-messages]') ?? [])].find(
              (row) => (JSON.parse(row.dataset.workMessages ?? '[]') as string[]).includes(revealId)
            );
            (target ?? sequence ?? group)?.scrollIntoView({ block: 'center' });
          });
        })
    );
    return () => {
      cancelled = true;
    };
  }, [isActiveSession, loadHistory, location.search, session, sessionId]);
  const [composerImages, setComposerImages] = useState(0);
  const {
    droppedFiles,
    setDroppedFiles,
    handleDrop,
    handleDragOver,
    draftError: attachmentDraftError,
  } = useFileDrop(
    session?.working_dir ? { sessionId, directory: session.working_dir } : undefined,
    'parent-files',
    sessionId,
    { existingImageCount: composerImages }
  );
  const appendToChat = useCallback(
    (text: string) => handleSubmit({ msg: text, images: [] }),
    [handleSubmit]
  );

  const handleRegenerateTurn = useCallback(
    async (userMessage: Message) => {
      const textContent = stripGlobalInstructionsBlock(getTextAndImageContent(userMessage).textContent);
      const retainedImages = imageDataFromMessage(userMessage);
      if (userMessage.id && onMessageUpdate) {
        await onMessageUpdate(userMessage.id, textContent, 'edit', retainedImages);
      } else if (textContent.trim() || retainedImages.length > 0) {
        await handleSubmit({ msg: textContent, images: retainedImages });
      }
    },
    [handleSubmit, onMessageUpdate]
  );

  const sessionLoaded = session !== undefined;

  const handleWorkingDirChange = useCallback(
    async (newDir: string) => {
      if (!session) {
        throw new Error('Cannot update working directory before ACP session is loaded');
      }
      await acpUpdateWorkingDir(session.id, newDir);
      updateSession((currentSession) => ({ ...currentSession, working_dir: newDir }));
    },
    [session, updateSession]
  );

  const recipe = session?.recipe as Recipe | null | undefined;

  const resolvedInitialMessage = useMemo((): UserInput | undefined => {
    if (!initialMessage) return undefined;
    if (recipe?.prompt && session?.user_recipe_values) {
      return {
        ...initialMessage,
        msg: substituteParameters(initialMessage.msg, session.user_recipe_values),
      };
    }
    return initialMessage;
  }, [initialMessage, recipe?.prompt, session?.user_recipe_values]);

  // noAutoSubmit only suppresses auto-submitting the initial prompt of a fresh session
  // (particraft://new-session?prompt=...). Once the conversation has messages, later flows
  // such as forks or resumes should auto-submit normally.
  const suppressInitialAutoSubmit = noAutoSubmit && messages.length === 0;
  const canAutoSubmit = !acpRecovering && !suppressInitialAutoSubmit;

  useAutoSubmit({
    sessionId,
    session,
    messages,
    chatState,
    initialMessage: resolvedInitialMessage,
    canAutoSubmit,
    handleSubmit,
  });

  // Generate command history from user messages (most recent first)
  const commandHistory = useMemo(() => {
    return messages
      .reduce<string[]>((history, message) => {
        if (message.role === 'user') {
          const text = getTextAndImageContent(message).textContent.trim();
          if (text) {
            history.push(text);
          }
        }
        return history;
      }, [])
      .reverse();
  }, [messages]);

  const chatInputSubmit = (input: UserInput) => {
    if (recipe && input.msg.trim()) {
      setHasStartedUsingRecipe(true);
    }
    return handleSubmit(input);
  };

  const sessionModel = session?.model_config?.model_name ?? null;
  const sessionProvider = session?.provider_name ?? null;
  const sessionThinkingEffort =
    typeof session?.model_config?.request_params?.thinking_effort === 'string'
      ? session.model_config.request_params.thinking_effort
      : null;
  const pendingModel = useMemo(
    () =>
      session?.smart_routing?.policy === 'smart' || !sessionModel
        ? null
        : {
            provider: sessionProvider ?? '',
            model: sessionModel,
            ...(sessionThinkingEffort ? { thinkingEffort: sessionThinkingEffort } : {}),
          },
    [session?.smart_routing?.policy, sessionModel, sessionProvider, sessionThinkingEffort]
  );
  const latestInference = useMemo(() => {
    for (let i = messages.length - 1; i >= 0; i--) {
      const message = messages[i];
      if (
        message.role === 'assistant' &&
        message.metadata.userVisible &&
        message.metadata.inference
      ) {
        return message.metadata.inference;
      }
    }
    return null;
  }, [messages]);

  // Track if this is the initial render for session resuming
  const initialRenderRef = useRef(true);

  // Auto-scroll when messages are loaded (for session resuming)
  const handleRenderingComplete = React.useCallback(() => {
    // The scroll area owns subsequent size changes. Re-pinning again for every
    // message races its observer and can override a scroll made while loading.
    if (initialRenderRef.current && messages.length > 0) {
      initialRenderRef.current = false;
      if (scrollRef.current?.isFollowing) {
        scrollRef.current.scrollToBottom();
      }
    }
  }, [messages.length]);

  // Listen for global scroll-to-bottom requests (e.g., from MCP App message actions)
  const composerReady = chatState !== ChatState.LoadingConversation;
  useEffect(() => {
    const handleGlobalScrollRequest = () => {
      // Add a small delay to ensure content has been rendered
      setTimeout(() => {
        if (scrollRef.current?.scrollToBottom) {
          scrollRef.current.scrollToBottom();
        }
      }, 200);
    };

    window.addEventListener(AppEvents.SCROLL_CHAT_TO_BOTTOM, handleGlobalScrollRequest);
    return () =>
      window.removeEventListener(AppEvents.SCROLL_CHAT_TO_BOTTOM, handleGlobalScrollRequest);
  }, []);

  useEffect(() => {
    if (isActiveSession && sessionId && chatInputRef.current && composerReady) {
      const timeoutId = setTimeout(() => {
        if (document.hasFocus()) chatInputRef.current?.focus();
      }, 100);
      return () => clearTimeout(timeoutId);
    }
    return undefined;
  }, [isActiveSession, sessionId, composerReady]);

  useEffect(() => {
    const handleSessionForked = (event: Event) => {
      const customEvent = event as CustomEvent<{
        sourceSessionId?: string;
        newSessionId: string;
        shouldStartAgent: boolean;
        editedMessage: string;
        editedImages: ImageData[];
      }>;
      if (
        !isActiveSession ||
        (customEvent.detail.sourceSessionId && customEvent.detail.sourceSessionId !== sessionId)
      )
        return;
      window.dispatchEvent(new CustomEvent(AppEvents.SESSION_CREATED));
      const { newSessionId, shouldStartAgent, editedMessage, editedImages } = customEvent.detail;

      const params = new URLSearchParams();
      params.set('resumeSessionId', newSessionId);
      if (shouldStartAgent) {
        params.set('shouldStartAgent', 'true');
      }

      navigate(`/pair?${params.toString()}`, {
        state: {
          disableAnimation: true,
          ...(shouldStartAgent
            ? { initialMessage: { msg: editedMessage, images: editedImages } }
            : {}),
        },
      });
    };

    window.addEventListener(AppEvents.SESSION_FORKED, handleSessionForked);

    return () => {
      window.removeEventListener(AppEvents.SESSION_FORKED, handleSessionForked);
    };
  }, [location.pathname, navigate, isActiveSession, sessionId]);

  const lastSetNameRef = useRef<string>('');

  useEffect(() => {
    // Only the visible conversation owns the shared ChatContext. Hidden
    // sessions stay mounted for streaming, but must not overwrite the title
    // used by session-scoped integrations such as the MPM workspace.
    if (!isActiveSession) return;
    const currentSessionName = session?.name;
    if (currentSessionName && currentSessionName !== lastSetNameRef.current) {
      lastSetNameRef.current = currentSessionName;
      setChat({
        messages,
        recipe,
        sessionId,
        name: currentSessionName,
      });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isActiveSession, session?.name, setChat]);

  // If we have a recipe prompt and user recipe values, substitute parameters
  let recipePrompt = '';
  if (messages.length === 0 && recipe?.prompt) {
    recipePrompt = session?.user_recipe_values
      ? substituteParameters(recipe.prompt, session.user_recipe_values)
      : recipe.prompt;
  }

  const initialPrompt =
    noAutoSubmit && messages.length === 0 && resolvedInitialMessage?.msg
      ? resolvedInitialMessage.msg
      : recipePrompt;

  if (sessionLoadError) {
    return (
      <div className="h-full flex flex-col min-h-0">
        <MainPanelLayout
          backgroundColor={'bg-background-primary'}
          removeTopPadding={true}
          {...customMainLayoutProps}
        >
          {renderHeader && renderHeader()}
          <div className="flex flex-col flex-1 min-h-0 relative">
            <div className="flex-1 flex items-center justify-center">
              <div className="flex flex-col items-center justify-center p-8">
                <div className="text-red-700 dark:text-red-300 bg-red-400/50 p-4 rounded-lg mb-4 max-w-md">
                  <h3 className="font-semibold mb-2">
                    {intl.formatMessage(i18n.failedToLoadSession)}
                  </h3>
                  <p className="text-sm">{sessionLoadError}</p>
                </div>
                <div className="flex gap-2">
                  <Button variant="outline" onClick={() => void retrySessionLoad()}>
                    {intl.formatMessage(i18n.retry)}
                  </Button>
                  <Button variant="outline" onClick={() => setView('chat')}>
                    {intl.formatMessage(i18n.goHome)}
                  </Button>
                </div>
              </div>
            </div>
          </div>
        </MainPanelLayout>
      </div>
    );
  }

  return (
    <div className="h-full flex flex-col min-h-0">
      <MainPanelLayout
        backgroundColor={'bg-background-primary'}
        removeTopPadding={true}
        {...customMainLayoutProps}
      >
        {/* Custom header */}
        {renderHeader && renderHeader()}

        {/* Chat container with sticky recipe header */}
        <div className="flex flex-col flex-1 min-h-0 relative">
          <SessionActionsHeader
            session={session}
            onSessionChange={updateSession}
            active={isActiveSession && location.pathname === '/pair'}
          />

          <ScrollArea
            ref={scrollRef}
            className={`flex-1 min-h-0 relative ${contentClassName}`}
            autoScroll={autoScrollStreaming}
            onScrollChange={(following) => {
              if (following) {
                setShowJumpToLatest(false);
              } else {
                syncJumpToLatest(scrollRef.current?.viewportRef?.current);
              }
            }}
            handleScroll={handleHistoryScroll}
            onWheel={(event) => {
              if (
                event.deltaY < 0 &&
                scrollRef.current?.viewportRef?.current &&
                scrollRef.current.viewportRef.current.scrollTop < 80 &&
                isActiveSession && hasEarlier && !historyError
              )
                void loadHistory();
            }}
            onDrop={handleDrop}
            onDragOver={handleDragOver}
            data-drop-zone="true"
            paddingX={6}
            paddingY={0}
          >
            <div className="mx-auto w-full min-w-0 max-w-3xl" data-chat-reading-column>
              {recipe?.title && (
                <div className="sticky top-0 z-10 bg-background-primary mb-6 pt-6">
                  <RecipeHeader title={recipe.title} />
                </div>
              )}

              {recipe && (
                <div className={hasStartedUsingRecipe ? 'mb-6' : ''}>
                  <RecipeActivities
                    append={appendToChat}
                    activities={Array.isArray(recipe.activities) ? recipe.activities : null}
                    title={recipe.title}
                    parameterValues={session?.user_recipe_values || {}}
                  />
                </div>
              )}

              {messages.length > 0 || recipe ? (
                <>
                  <SearchView
                    beforeSearch={beforeSearchHistory}
                    active={isActiveSession && location.pathname === '/pair'}
                    scopeKey={sessionId}
                  >
                    {hasEarlier && (
                      <div className="h-8 flex items-center justify-center" aria-live="polite">
                        <button
                          type="button"
                          className="text-xs text-text-secondary"
                          disabled={loadingHistory}
                          onClick={() => void loadHistory()}
                        >
                          <span className={loadingHistory ? 'pc-text-shimmer' : undefined}>
                            {intl.formatMessage(
                              loadingHistory
                                ? i18n.historyLoading
                                : historyError
                                  ? i18n.historyFailed
                                  : i18n.earlier
                            )}
                          </span>
                        </button>
                      </div>
                    )}
                    <RevealCachedHistory.Provider value={revealCached}>
                    <div ref={conversationRef}>
                      <ProgressiveMessageList
                        showLoadingThreshold={history ? Number.MAX_SAFE_INTEGER : undefined}
                        messages={visibleMessages}
                        sessionId={sessionId}
                        pendingModel={pendingModel}
                        toolCallNotifications={toolCallNotifications}
                        append={appendToChat}
                        isUserMessage={isUserMessage}
                        isStreamingMessage={
                          hasActiveRun ||
                          (chatState !== ChatState.Idle &&
                            chatState !== ChatState.LoadingConversation)
                        }
                        chatState={chatState}
                        progressMessage={progressMessage}
                        promptActivity={promptActivity}
                        activePromptAttemptId={activePromptAttemptId}
                        onRenderingComplete={handleRenderingComplete}
                        onMessageUpdate={onMessageUpdate}
                        onRegenerateTurn={handleRegenerateTurn}
                        submitElicitationResponse={submitElicitationResponse}
                      />
                    </div>
                    </RevealCachedHistory.Provider>
                  </SearchView>

                  <div className="block h-8" />
                </>
              ) : null}
            </div>
          </ScrollArea>

          {showJumpToLatest && (
            <button
              type="button"
              data-testid="jump-to-latest-btn"
              onClick={() => {
                scrollRef.current?.scrollToBottom();
                setShowJumpToLatest(false);
              }}
              className="pc-jump-to-latest"
              aria-label={intl.formatMessage(i18n.backToLatest)}
            >
              <ArrowDown className="h-3.5 w-3.5 shrink-0" strokeWidth={2} aria-hidden="true" />
              <span>{intl.formatMessage(i18n.backToLatest)}</span>
            </button>
          )}

          {chatState === ChatState.LoadingConversation && (
            <div className="absolute bottom-1 left-4 z-20 pointer-events-none">
              <LoadingIndicator chatState={chatState} message={progressMessage} />
            </div>
          )}
        </div>

        {acpRecovering && (
          <div role="status" className="mx-4 mb-2 text-sm text-text-secondary">
            <span className="pc-text-shimmer">{intl.formatMessage(i18n.reconnecting)}</span>
          </div>
        )}

        {isActiveSession && quoteButtonPos && (
          <button
            className="fixed z-50 -translate-x-1/2 -translate-y-full rounded-md bg-background-inverse px-2 py-1 text-xs font-medium text-text-inverse shadow-md hover:opacity-90"
            style={{ left: quoteButtonPos.x, top: quoteButtonPos.y }}
            onMouseDown={(e) => {
              e.preventDefault();
              const selected = conversationSelection();
              if (selected) {
                setPendingQuote(selected.text);
                selected.selection.removeAllRanges();
              }
              setQuoteButtonPos(null);
            }}
          >
            {intl.formatMessage(i18n.referenceSelection)}
          </button>
        )}

        <div className="relative z-30 px-6 pb-4">
          <div className="mx-auto w-full min-w-0 max-w-3xl" data-chat-reading-column>
            <InterruptedPythonBanner
              sessionId={sessionId}
              isActiveSession={isActiveSession}
              chatState={chatState}
              onSubmitPrompt={appendToChat}
            />
            <ComposerJobProgressDock links={jobLinks} />
            <ChatInputCard
              className={cn(
                'w-full min-w-0',
                !disableAnimation && 'animate-[fadein_400ms_ease-in_forwards]'
              )}
            >
            <ChatInput
              inputRef={chatInputRef}
              sessionId={sessionId}
              handleSubmit={chatInputSubmit}
              chatState={chatState}
              hasActiveRun={hasActiveRun}
              onStop={stopStreaming}
              onSteerQueuedMessage={onSteerQueuedMessage}
              pauseQueueOnStop={pauseQueueOnStop}
              queueProcessingBlocked={queueProcessingBlocked || acpRecovering}
              commandHistory={commandHistory}
              initialValue={initialPrompt}
              setView={setView}
              totalTokens={tokenState?.totalTokens ?? session?.usage?.total_tokens ?? undefined}
              contextLimit={tokenState?.contextLimit}
              accumulatedInputTokens={
                tokenState?.accumulatedInputTokens ??
                session?.accumulated_usage?.input_tokens ??
                undefined
              }
              accumulatedOutputTokens={
                tokenState?.accumulatedOutputTokens ??
                session?.accumulated_usage?.output_tokens ??
                undefined
              }
              accumulatedCost={
                tokenState?.accumulatedCost ?? session?.accumulated_cost ?? undefined
              }
              droppedFiles={droppedFiles}
              onComposerImageCount={setComposerImages}
              attachmentDraftError={attachmentDraftError}
              onFilesProcessed={(ids) =>
                setDroppedFiles((files) =>
                  ids ? files.filter((file) => !ids.includes(file.id)) : []
                )
              }
              messages={messages}
              disableAnimation={disableAnimation}
              recipe={recipe}
              initialPrompt={initialPrompt}
              sessionModel={sessionModel}
              sessionProvider={sessionProvider}
              sessionLoaded={sessionLoaded}
              workingDir={session?.working_dir}
              onWorkingDirChange={handleWorkingDirChange}
              latestInference={latestInference}
              appendQuote={pendingQuote}
              onAppendQuoteConsumed={() => setPendingQuote(null)}
              {...customChatInputProps}
            />
            </ChatInputCard>
          </div>
        </div>
      </MainPanelLayout>
    </div>
  );
}
