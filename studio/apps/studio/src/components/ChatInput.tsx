import type { AttachmentStage } from '../main/workflow';
import { AppEvents } from '../constants/events';
import React, { useRef, useState, useEffect, useMemo, useCallback } from 'react';
import { ArrowUp, FileText, Link2, LoaderCircle, ScrollText } from 'lucide-react';
import { MessageLinkIcon } from './MessageLinkIcon';
import { HintTooltip, Tooltip, TooltipContent, TooltipTrigger } from './ui/Tooltip';
import { Button } from './ui/button';
import type { View } from '../utils/navigationUtils';
import Stop from './ui/Stop';
import { Attach, Close, Microphone } from './icons';
import { ChatState } from '../types/chatState';
import debounce from 'lodash/debounce';
import { LocalMessageStorage } from '../utils/localMessageStorage';
import { DirSwitcher } from './bottom_menu/DirSwitcher';
import ModelsBottomBar from './settings/models/bottom_bar/ModelsBottomBar';
import { AutomationSelector, WorkflowDecisionCard } from '../workflow/WorkflowControls';
import { useWorkflow } from '../workflow/useWorkflow';
import { BottomMenuExtensionSelection } from './bottom_menu/BottomMenuExtensionSelection';
import { cn } from '../utils';
import { AlertType, useAlerts } from './alerts';
import { useModelAndProvider } from './ModelAndProviderContext';
import { acpGetProviderDetails } from '../acp/providers';
import { useAudioRecorder } from '../hooks/useAudioRecorder';
import { DictationSettings } from './settings/dictation/DictationSettings';
import { Dialog, DialogContent, DialogHeader, DialogTitle } from './ui/dialog';
import { useFocusOnTyping } from '../hooks/useFocusOnTyping';
import { toastError } from '../toasts';
import MentionPopover, { DisplayItemWithMatch } from './MentionPopover';
import { DroppedFile, MAX_DROPPED_FILE_SIZE_BYTES, useFileDrop } from '../hooks/useFileDrop';
import { Recipe } from '../recipe';
import { MessageQueue, QueuedMessage } from './MessageQueue';
import { detectInterruption } from '../utils/interruptionDetector';
import type { Message } from '../types/message';
import { getInitialWorkingDir } from '../utils/workingDir';
import { getPredefinedModelsFromEnv } from './settings/models/predefinedModelsUtils';
import { trackFileAttached, trackVoiceDictation } from '../utils/analytics';
import { UserInput, ImageData } from '../types/message';
import { compressImageDataUrl } from '../utils/conversionUtils';
import { getAttachmentPath } from '../utils/fileAttachment';
import { useReferenceAttachments } from '../hooks/useReferenceAttachments';
import { useChatDraftState } from '../hooks/useChatDraftState';
import { useDraftImagePreviews } from '../hooks/useDraftImagePreviews';
import {
  chatDraftKey,
  decodeDraftText,
  encodeDraftText,
  mergePendingDraftText,
} from '../utils/chatDraftStorage';
import { mergePendingDraftItems } from '../utils/draftFiles';
import { encodeDraftImages, restoreDraftImage, storeDraftImage } from '../utils/draftImages';
import { formatReferenceInstructions, referenceFilePresentation } from '../utils/referenceAttachments';
import { fetchCanonicalModelInfo } from '../utils/canonical';
import { getTextDirection } from '../utils/textDirection';
import { defineMessages, useIntl } from '../i18n';
import TurndownService from 'turndown';
import type { NextChatExtensionDraft } from '../utils/nextChatExtensions';
import { captureSessionLifecycle, isCurrentSessionLifecycle } from '../acp/sessionLifecycle';
import { useWindowRoutingPolicy } from '../acp/windowRoutingPolicy';
import { prismVisible } from '../types/prismVisibility';
import { isChatGptUsageNotice } from '../acp/chatGptUsage';
import { useUiPreferences } from '../utils/uiPreferences';
import {
  composeMessageWithPastedTexts,
  createPastedTextChip,
  decodePastedTextChips,
  encodePastedTextChips,
  shouldCollapsePastedText,
  type PastedTextChip,
} from '../utils/pastedTextChips';

const turndown = new TurndownService({
  headingStyle: 'atx',
  bulletListMarker: '-',
  codeBlockStyle: 'fenced',
});

turndown.addRule('complexLinks', {
  filter: (node) => {
    return (
      node.nodeName === 'A' && !!node.getAttribute('href') && /\n/.test(node.textContent || '')
    );
  },
  replacement: (content, node) => {
    const el = node as HTMLElement;
    const href = el.getAttribute('href')!;
    const label = content.replace(/\n+/g, ' ').trim();
    return `[${label}](${href})`;
  },
});

interface PastedImage {
  id: string;
  dataUrl: string;
  isLoading: boolean;
  error?: string;
  imagePath?: string;
  persistenceError?: string;
}

function decodePastedImages(value: unknown): PastedImage[] {
  return Array.isArray(value)
    ? value
        .filter((item): item is PastedImage => item && typeof item.id === 'string')
        .map(restoreDraftImage)
    : [];
}

const moveQueuedMessageToFront = (
  messages: QueuedMessage[],
  messageId: string
): QueuedMessage[] => {
  const selectedMessage = messages.find((msg) => msg.id === messageId);
  if (!selectedMessage) return messages;
  return [selectedMessage, ...messages.filter((msg) => msg.id !== messageId)];
};

const removeQueuedMessage = (messages: QueuedMessage[], messageId: string): QueuedMessage[] =>
  messages.filter((msg) => msg.id !== messageId);

const MAX_IMAGES_PER_MESSAGE = 10;

const TOKEN_LIMIT_DEFAULT = 128000; // used before a session has a backend-resolved limit

const getContextAlertType = (totalTokens: number, tokenLimit: number): AlertType => {
  const percentage = tokenLimit ? (totalTokens / tokenLimit) * 100 : 0;

  if (percentage > 90) return AlertType.Error;
  if (percentage > 75) return AlertType.Warning;
  return AlertType.Info;
};

// Manual compact trigger message - must match backend constant
const MANUAL_COMPACT_TRIGGER = '/compact';

const i18n = defineMessages({
  attach: { id: 'chatInput.attach', defaultMessage: 'Attach file' },
  stop: { id: 'chatInput.stop', defaultMessage: 'Stop' },
  dictationSetup: {
    id: 'chatInput.dictationSetup',
    defaultMessage: 'Configure dictation in Settings',
  },
  dictation: { id: 'chatInput.dictation', defaultMessage: 'Voice dictation' },
  dictationStarting: { id: 'chatInput.dictationStarting', defaultMessage: 'Opening microphone…' },

  dictationError: {
    id: 'chatInput.dictationError',
    defaultMessage: 'Dictation Error',
  },
  removeImage: {
    id: 'chatInput.removeImage',
    defaultMessage: 'Remove image',
  },
  removeFile: {
    id: 'chatInput.removeFile',
    defaultMessage: 'Remove file',
  },
  referenceInstruction: {
    id: 'chatInput.referenceInstruction',
    defaultMessage: 'Instruction for {label}',
  },
  referenceInstructionPlaceholder: {
    id: 'chatInput.referenceInstructionPlaceholder',
    defaultMessage: 'Describe what to do with this selection…',
  },
  referenceInstructions: {
    id: 'chatInput.referenceInstructions',
    defaultMessage: 'Instructions for individual selections:',
  },
  referenceBatchHint: {
    id: 'chatInput.referenceBatchHint',
    defaultMessage: 'Add an instruction to each selection, then send them together.',
  },
  unknownType: {
    id: 'chatInput.unknownType',
    defaultMessage: 'Unknown type',
  },
  contextWindow: {
    id: 'chatInput.contextWindow',
    defaultMessage: 'Context window',
  },
  waitingForImages: {
    id: 'chatInput.waitingForImages',
    defaultMessage: 'Waiting for images to save...',
  },
  processingDroppedFiles: {
    id: 'chatInput.processingDroppedFiles',
    defaultMessage: 'Processing dropped files...',
  },
  recording: {
    id: 'chatInput.recording',
    defaultMessage: 'Recording...',
  },
  transcribing: {
    id: 'chatInput.transcribing',
    defaultMessage: 'Transcribing...',
  },
  restartingSession: {
    id: 'chatInput.restartingSession',
    defaultMessage: 'Restarting session...',
  },
  typeMessage: {
    id: 'chatInput.typeMessage',
    defaultMessage: 'Type a message to send',
  },
  send: {
    id: 'chatInput.send',
    defaultMessage: 'Send',
  },
  waitingForCancellation: {
    id: 'chatInput.waitingForCancellation',
    defaultMessage: 'Waiting for cancellation to finish',
  },
  failedToReadImage: {
    id: 'chatInput.failedToReadImage',
    defaultMessage: 'Failed to read image file',
  },
  viewEditRecipe: {
    id: 'chatInput.viewEditRecipe',
    defaultMessage: 'View/Edit Recipe',
  },
  pastedTextChipLabel: {
    id: 'chatInput.pastedTextChipLabel',
    defaultMessage: 'Pasted text · {lines} lines',
  },
  pastedTextPreviewTitle: {
    id: 'chatInput.pastedTextPreviewTitle',
    defaultMessage: 'Pasted text ({lines} lines · {chars} chars)',
  },
  expandIntoEditor: {
    id: 'chatInput.expandIntoEditor',
    defaultMessage: 'Expand into editor',
  },
  removePastedText: {
    id: 'chatInput.removePastedText',
    defaultMessage: 'Remove pasted text',
  },
  closePreview: {
    id: 'chatInput.closePreview',
    defaultMessage: 'Close',
  },
  sendHintEnter: {
    id: 'chatInput.sendHintEnter',
    defaultMessage: 'Enter to send',
  },
  sendHintCtrlEnter: {
    id: 'chatInput.sendHintCtrlEnter',
    defaultMessage: 'Ctrl+Enter to send',
  },
  sendHintCmdEnter: {
    id: 'chatInput.sendHintCmdEnter',
    defaultMessage: 'Cmd+Enter to send',
  },
  welcomeTabFill: {
    id: 'chatInput.welcomeTabFill',
    defaultMessage: 'to fill',
  },
});

interface ChatInputProps {
  sessionId: string | null;
  handleSubmit: (input: UserInput) => void | boolean | Promise<void | boolean>;
  chatState: ChatState;
  hasActiveRun: boolean;
  onStop?: () => void;
  onSteerQueuedMessage?: (input: UserInput) => Promise<boolean>;
  pauseQueueOnStop?: boolean;
  queueProcessingBlocked?: boolean;
  commandHistory?: string[];
  initialValue?: string;
  draftSuggestion?: { text: string; revision: number };
  welcomePrompts?: readonly string[];
  /**
   * Unsent input, held above the route outlet so it outlives the unmount.
   * Only New Chat passes it: every other chat stays mounted in
   * `ChatSessionsContainer` and keeps its text in local state.
   */
  draftRef?: React.RefObject<string>;
  droppedFiles?: DroppedFile[];
  onComposerImageCount?: (count: number) => void;
  onFilesProcessed?: (ids?: readonly string[]) => void;
  attachmentDraftError?: string | null;
  setView: (view: View) => void;
  totalTokens?: number;
  contextLimit?: number;
  accumulatedInputTokens?: number;
  accumulatedOutputTokens?: number;
  accumulatedCost?: number | null;
  messages?: Message[];
  disableAnimation?: boolean;
  recipe?: Recipe | null;
  recipeId?: string | null;
  initialPrompt?: string;
  append?: (message: Message) => void;
  onWorkingDirChange?: (newDir: string) => Promise<void> | void;
  inputRef?: React.RefObject<HTMLTextAreaElement | null>;
  sessionModel?: string | null;
  sessionProvider?: string | null;
  sessionLoaded?: boolean;
  workingDir?: string | null;
  latestInference?: Message['metadata']['inference'] | null;
  nextChatExtensionDraft?: NextChatExtensionDraft;
  onNextChatExtensionDraftChange?: (draft: NextChatExtensionDraft) => void;
  appendQuote?: string | null;
  onAppendQuoteConsumed?: () => void;
}

export default function ChatInput({
  sessionId,
  handleSubmit,
  chatState = ChatState.Idle,
  hasActiveRun,
  onStop,
  onSteerQueuedMessage,
  pauseQueueOnStop = false,
  queueProcessingBlocked = false,
  commandHistory = [],
  initialValue = '',
  draftSuggestion,
  welcomePrompts,
  draftRef,
  droppedFiles = [],
  onComposerImageCount,
  onFilesProcessed,
  attachmentDraftError,
  setView,
  totalTokens,
  contextLimit,
  messages = [],
  disableAnimation = false,
  recipe: _recipe,
  recipeId: _recipeId,
  initialPrompt,
  append: _append,
  onWorkingDirChange,
  inputRef,
  sessionModel,
  sessionProvider,
  sessionLoaded,
  workingDir,
  latestInference,
  nextChatExtensionDraft,
  onNextChatExtensionDraftChange,
  appendQuote,
  onAppendQuoteConsumed,
}: ChatInputProps) {
  const submissionGeneration = useMemo(() => captureSessionLifecycle(sessionId), [sessionId]);
  const isSubmissionCurrent = useCallback(
    () => isCurrentSessionLifecycle(sessionId, submissionGeneration),
    [sessionId, submissionGeneration]
  );
  const [workingDirOverride, setWorkingDirOverride] = useState<string | null>(null);
  const currentWorkingDir = workingDirOverride ?? workingDir ?? getInitialWorkingDir();
  const draftScope = useMemo(
    () => (sessionId && !workingDir ? undefined : { sessionId, directory: currentWorkingDir }),
    [sessionId, workingDir, currentWorkingDir]
  );
  const draftScopeKey = draftScope
    ? chatDraftKey(draftScope, 'text')
    : JSON.stringify(['pending', sessionId, 'text']);
  const activeDraftScope = useRef(draftScopeKey);
  activeDraftScope.current = draftScopeKey;
  const seededDraftScope = useRef(draftScopeKey);
  const [displayValue, setDisplayValue, textDraftError, textDraftRevision] = useChatDraftState(
    draftScope,
    'text',
    seededDraftScope.current === draftScopeKey
      ? draftRef?.current || initialValue || initialPrompt || ''
      : '',
    decodeDraftText,
    encodeDraftText,
    { identity: sessionId, merge: mergePendingDraftText }
  );
  const [isFocused, setIsFocused] = useState(false);
  const [pastedImages, setPastedImages, imagesDraftError] = useChatDraftState<PastedImage[]>(
    draftScope,
    'pasted-images',
    [],
    decodePastedImages,
    encodeDraftImages,
    { identity: sessionId, merge: mergePendingDraftItems }
  );
  const [pastedTexts, setPastedTexts, pastedTextsDraftError] = useChatDraftState<PastedTextChip[]>(
    draftScope,
    'pasted-texts',
    [],
    decodePastedTextChips,
    encodePastedTextChips,
    { identity: sessionId, merge: mergePendingDraftItems }
  );
  const pendingImageWrites = useRef(new Map<string, Set<typeof setPastedImages>>());
  const unsentDraft = useRef<{
    key: string;
    text: string;
    images: PastedImage[];
    texts: PastedTextChip[];
  } | null>(null);
  React.useLayoutEffect(() => {
    const previous = unsentDraft.current;
    if (sessionId !== null) {
      unsentDraft.current = null;
      return;
    }
    if (previous && previous.key !== draftScopeKey) {
      seededDraftScope.current = draftScopeKey;
      // Treat the destination as one draft so attachments never mix with saved text.
      if (!displayValue && !pastedImages.length && !pastedTexts.length) {
        const text = draftRef?.current || previous.text;
        if (text) setDisplayValue(text);
        if (previous.images.length) {
          setPastedImages(previous.images);
          for (const image of previous.images) {
            pendingImageWrites.current.get(image.id)?.add(setPastedImages);
          }
        }
        if (previous.texts.length) setPastedTexts(previous.texts);
      }
    }
    unsentDraft.current = {
      key: draftScopeKey, text: displayValue, images: pastedImages, texts: pastedTexts,
    };
  }, [sessionId, draftScopeKey, draftRef, displayValue, pastedImages, pastedTexts,
    setDisplayValue, setPastedImages, setPastedTexts]);

  const [previewingChipId, setPreviewingChipId] = useState<string | null>(null);
  const previewingChip = useMemo(
    () => pastedTexts.find((chip) => chip.id === previewingChipId) ?? null,
    [pastedTexts, previewingChipId]
  );
  const { sendKeyMode, busySendMode, reduceMotion } = useUiPreferences();
  const isMac = typeof window !== 'undefined' && window.electron?.platform === 'darwin';
  useDraftImagePreviews(pastedImages, setPastedImages);
  const [isFilePickerOpen, setIsFilePickerOpen] = useState(false);
  const [isStagingMessage, setIsStagingMessage] = useState(false);
  const stagingMessageRef = useRef(false);
  const internalTextAreaRef = useRef<HTMLTextAreaElement>(null);
  const textAreaRef = inputRef || internalTextAreaRef;

  // Every path that puts text in the input goes through here, so the draft cannot
  // miss one: typing, dictation, link paste, history, file and mention insertion.
  const applyInputValue = useCallback(
    (next: string) => {
      setDisplayValue(next);
      if (draftRef && activeDraftScope.current === draftScopeKey) {
        draftRef.current = next;
      }
    },
    [draftRef, setDisplayValue, draftScopeKey]
  );

  // Derived state - chatState != Idle means we're in some form of loading state
  const isLoading = chatState !== ChatState.Idle;
  const isSubmissionBusy = isLoading || hasActiveRun;
  const isSubmissionBusyRef = useRef(isSubmissionBusy);
  const composerDir = useMemo(() => getTextDirection(displayValue) ?? undefined, [displayValue]);
  const queueProcessingBlockedRef = useRef(queueProcessingBlocked);
  const wasSubmissionBusyRef = useRef(isSubmissionBusy);
  const wasQueueProcessingBlockedRef = useRef(queueProcessingBlocked);
  isSubmissionBusyRef.current = isSubmissionBusy;
  queueProcessingBlockedRef.current = queueProcessingBlocked;

  // Queue functionality - ephemeral, only exists in memory for this chat instance
  const [queuedMessages, setQueuedMessages] = useState<QueuedMessage[]>([]);
  const queuePausedRef = useRef(false);
  const editingMessageIdRef = useRef<string | null>(null);
  const sendAfterStopMessageIdRef = useRef<string | null>(null);
  const sendNowInFlightMessageIdsRef = useRef<Set<string>>(new Set());
  const [sendNowInFlightMessageIds, setSendNowInFlightMessageIds] = useState<ReadonlySet<string>>(
    new Set()
  );
  const [lastInterruption, setLastInterruption] = useState<string | null>(null);

  const setSendNowInFlightMessage = useCallback((messageId: string, isInFlight: boolean) => {
    const nextMessageIds = new Set(sendNowInFlightMessageIdsRef.current);
    if (isInFlight) {
      nextMessageIds.add(messageId);
    } else {
      nextMessageIds.delete(messageId);
    }
    sendNowInFlightMessageIdsRef.current = nextMessageIds;
    setSendNowInFlightMessageIds(nextMessageIds);
  }, []);

  const pauseRemainingQueue = useCallback(() => {
    queuePausedRef.current = true;
  }, []);

  const clearPendingSendAfterStop = useCallback((messageId?: string) => {
    if (!messageId || sendAfterStopMessageIdRef.current === messageId) {
      sendAfterStopMessageIdRef.current = null;
    }
  }, []);

  const clearQueueState = useCallback(() => {
    queuePausedRef.current = false;
    sendAfterStopMessageIdRef.current = null;
    setLastInterruption(null);
  }, []);

  const { addAlert, clearAlerts } = useAlerts();
  const dropdownRef: React.RefObject<HTMLDivElement> = useRef<HTMLDivElement>(
    null
  ) as React.RefObject<HTMLDivElement>;
  const intl = useIntl();
  const {
    getCurrentModelAndProvider,
    currentModel: configModel,
    currentProvider: configProvider,
    newChatModel,
  } = useModelAndProvider();

  // Local override for when the user changes the model in the modal,
  // before the session object is re-fetched from the backend.
  const [modelOverride, setModelOverride] = useState<{ model: string; provider: string } | null>(
    null
  );
  useEffect(() => {
    setModelOverride(null);
  }, [sessionId]);
  const windowRouting = useWindowRoutingPolicy();
  const smartDraft = prismVisible && !sessionId && windowRouting.policy === 'smart';
  const effectiveModel = sessionId
    ? (modelOverride?.model ?? sessionModel ?? configModel)
    : smartDraft
      ? 'deepseek-flash'
      : (newChatModel?.name ?? configModel);
  const effectiveProvider = sessionId
    ? (modelOverride?.provider ?? sessionProvider ?? configProvider)
    : smartDraft
      ? (windowRouting.providerId ?? null)
      : (newChatModel?.provider ?? configProvider);

  // Clear override when the underlying data catches up (session props for
  // active chats, config defaults for Hub / no-session contexts).
  useEffect(() => {
    if (!modelOverride) return;
    const sessionCaughtUp =
      sessionModel === modelOverride.model && sessionProvider === modelOverride.provider;
    const configCaughtUp =
      !sessionId &&
      configModel === modelOverride.model &&
      configProvider === modelOverride.provider;
    if (sessionCaughtUp || configCaughtUp) {
      setModelOverride(null);
    }
  }, [sessionModel, sessionProvider, configModel, configProvider, sessionId, modelOverride]);
  const [tokenLimit, setTokenLimit] = useState<number>(TOKEN_LIMIT_DEFAULT);
  const [isTokenLimitLoaded, setIsTokenLimitLoaded] = useState(false);
  const { state: workflow } = useWorkflow(currentWorkingDir);
  const referenceAttachments = useReferenceAttachments(
    currentWorkingDir,
    workflow?.references,
    () => textAreaRef.current?.focus(),
    sessionId
  );

  // Hide non-essential bottom-bar controls when the chat input is narrow.
  // Only the model selector, mic, and send button remain visible.
  const bottomBarRef = useRef<HTMLDivElement>(null);
  const [isBottomBarNarrow, setIsBottomBarNarrow] = useState(false);
  useEffect(() => {
    const el = bottomBarRef.current;
    if (!el) return;
    const observer = new ResizeObserver((entries) => {
      const width = entries[0]?.contentRect.width ?? 0;
      setIsBottomBarNarrow(width < 760);
    });
    observer.observe(el);
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    setWorkingDirOverride(null);
  }, [sessionId, workingDir]);

  // Save queue state (paused/interrupted) to storage
  useEffect(() => {
    try {
      window.sessionStorage.setItem('particraft-queue-paused', JSON.stringify(queuePausedRef.current));
    } catch (error) {
      console.error('Error saving queue pause state:', error);
    }
  }, [queuedMessages]); // Save when queue changes

  useEffect(() => {
    try {
      window.sessionStorage.setItem('particraft-queue-interruption', JSON.stringify(lastInterruption));
    } catch (error) {
      console.error('Error saving queue interruption state:', error);
    }
  }, [lastInterruption]);

  // Cleanup effect - save final state on component unmount
  useEffect(() => {
    return () => {
      // Save final queue state when component unmounts
      try {
        window.sessionStorage.setItem('particraft-queue-paused', JSON.stringify(queuePausedRef.current));
        window.sessionStorage.setItem('particraft-queue-interruption', JSON.stringify(lastInterruption));
      } catch (error) {
        console.error('Error saving queue state on unmount:', error);
      }
    };
  }, [lastInterruption]); // Include lastInterruption in dependency array

  // Queue processing
  const reportSubmissionError = useCallback(
    (error: unknown) => toastError({ title: intl.formatMessage(i18n.send), msg: String(error) }),
    [intl]
  );

  const submitWithAttachments = useCallback(async (
    paths: string[],
    input: UserInput,
    submit: ChatInputProps['handleSubmit'],
    steer = false
  ) => {
    if (input.images.length > MAX_IMAGES_PER_MESSAGE) return false;
    // The preload is a single-argument pass-through. The legacy [] call also
    // clears any unscoped draft left by an older renderer.
    const stage = window.electron?.workflow?.stageAttachments as
      ((grant: AttachmentStage | string[]) => Promise<void>) | undefined;
    let grant: AttachmentStage | undefined;
    let accepted = false;
    let newSessionStage: Promise<boolean> | undefined;
    let expiry: ReturnType<typeof setTimeout> | undefined;
    const release = () => {
      clearTimeout(expiry);
      window.removeEventListener(AppEvents.SESSION_PROMPT_FINISHED, onFinish);
      if (grant) void stage?.({ ...grant, paths: [], revoke: true }).catch(reportSubmissionError);
      grant = undefined;
    };
    const onFinish = (event: Event) => {
      if ((event as CustomEvent).detail?.sessionId === grant?.sessionId) release();
    };
    const bind = (id: string, directory?: string) => {
      grant = { paths, directory, sessionId: id, token: window.crypto.randomUUID() };
      window.addEventListener(AppEvents.SESSION_PROMPT_FINISHED, onFinish);
      expiry = setTimeout(release, 60_000);
      return stage!(grant);
    };
    // On the home screen the conversation directory does not exist yet.
    // Hub passes the same image array to the new-session event synchronously.
    const onCreated = (event: Event) => {
      const detail = (event as CustomEvent).detail;
      if (!newSessionStage && detail?.sessionId && detail.initialMessage?.images === input.images) {
        newSessionStage = bind(detail.sessionId).then(() => true, error => {
          reportSubmissionError(error);
          return false;
        });
      }
    };
    try {
      if (stage) {
        if (!paths.length) await stage([]);
        else if (sessionId) await bind(sessionId, draftScope?.directory);
        else window.addEventListener(AppEvents.ADD_ACTIVE_SESSION, onCreated, true);
      }
      if (!isSubmissionCurrent() || queueProcessingBlockedRef.current ||
          (!steer && isSubmissionBusyRef.current)) return false;
      const result = await submit(input);
      accepted = result !== false && (!newSessionStage || await newSessionStage);
      return accepted;
    } finally {
      window.removeEventListener(AppEvents.ADD_ACTIVE_SESSION, onCreated, true);
      if (!accepted) release();
    }
  }, [draftScope?.directory, isSubmissionCurrent, reportSubmissionError, sessionId]);

  const submitQueuedMessage = useCallback(
    async (message: QueuedMessage, pauseAfterSend = false) => {
      if (
        !isSubmissionCurrent() ||
        stagingMessageRef.current ||
        sendNowInFlightMessageIdsRef.current.size > 0
      )
        return;
      setSendNowInFlightMessage(message.id, true);
      try {
        const accepted = await submitWithAttachments(message.attachmentPaths ?? [],
          { msg: message.content, images: message.images }, handleSubmit);
        if (!isSubmissionCurrent()) return;
        if (accepted === false) {
          clearPendingSendAfterStop(message.id);
          pauseRemainingQueue();
          return;
        }
        LocalMessageStorage.addMessage(message.content);
        clearPendingSendAfterStop(message.id);
        setQueuedMessages((previous) => {
          const remaining = removeQueuedMessage(previous, message.id);
          if (remaining.length === 0) clearQueueState();
          else if (pauseAfterSend) pauseRemainingQueue();
          return remaining;
        });
      } catch (error) {
        if (!isSubmissionCurrent()) return;
        pauseRemainingQueue();
        reportSubmissionError(error);
      } finally {
        setSendNowInFlightMessage(message.id, false);
      }
    },
    [
      clearPendingSendAfterStop,
      clearQueueState,
      submitWithAttachments,
      handleSubmit,
      isSubmissionCurrent,
      pauseRemainingQueue,
      reportSubmissionError,
      setSendNowInFlightMessage,
    ]
  );

  useEffect(() => {
    const becameAvailable = wasSubmissionBusyRef.current && !isSubmissionBusy;
    const becameUnblocked = wasQueueProcessingBlockedRef.current && !queueProcessingBlocked;
    const hasSendNowInFlight = sendNowInFlightMessageIdsRef.current.size > 0;

    if (becameAvailable && messages.at(-1)?.content.some((content) =>
      content.type === 'systemNotification' &&
      content.notificationType === 'creditsExhausted' &&
      isChatGptUsageNotice(content.data)
    )) {
      pauseRemainingQueue();
      clearPendingSendAfterStop();
      setLastInterruption(null);
      wasSubmissionBusyRef.current = false;
      wasQueueProcessingBlockedRef.current = queueProcessingBlocked;
      return;
    }

    if (
      (becameAvailable || (becameUnblocked && !isSubmissionBusy)) &&
      !queueProcessingBlocked &&
      !workflow?.pending &&
      !hasSendNowInFlight &&
      queuedMessages.length > 0
    ) {
      const pendingSendAfterStopId = sendAfterStopMessageIdRef.current;
      const messageToSend = pendingSendAfterStopId
        ? queuedMessages.find((message) => message.id === pendingSendAfterStopId)
        : queuedMessages[0];

      if (pendingSendAfterStopId && !messageToSend) {
        clearPendingSendAfterStop(pendingSendAfterStopId);
        wasSubmissionBusyRef.current = isSubmissionBusy;
        wasQueueProcessingBlockedRef.current = queueProcessingBlocked;
        return;
      }

      if (!messageToSend) {
        wasSubmissionBusyRef.current = isSubmissionBusy;
        wasQueueProcessingBlockedRef.current = queueProcessingBlocked;
        return;
      }

      const shouldSendAfterStop = pendingSendAfterStopId === messageToSend.id;
      const shouldProcessQueue = !queuePausedRef.current || lastInterruption || shouldSendAfterStop;

      if (shouldProcessQueue) {
        void submitQueuedMessage(messageToSend, shouldSendAfterStop || !!lastInterruption);

        // Clear the interruption flag after processing the interruption message
        if (lastInterruption) {
          setLastInterruption(null);
          // Keep the queue paused after sending the interruption message
          // User can manually resume if they want to continue with queued messages
          pauseRemainingQueue();
        }
      }
    }
    wasSubmissionBusyRef.current = isSubmissionBusy;
    wasQueueProcessingBlockedRef.current = queueProcessingBlocked;
  }, [
    isSubmissionBusy,
    messages,
    workflow?.pending,
    queueProcessingBlocked,
    queuedMessages,
    handleSubmit,
    submitQueuedMessage,
    lastInterruption,
    clearPendingSendAfterStop,
    clearQueueState,
    pauseRemainingQueue,
  ]);
  const [mentionPopover, setMentionPopover] = useState<{
    isOpen: boolean;
    position: { x: number; y: number };
    query: string;
    mentionStart: number;
    selectedIndex: number;
    isSlashCommand: boolean;
  }>({
    isOpen: false,
    position: { x: 0, y: 0 },
    query: '',
    mentionStart: -1,
    selectedIndex: 0,
    isSlashCommand: false,
  });
  const mentionPopoverRef = useRef<{
    getDisplayFiles: () => DisplayItemWithMatch[];
    selectFile: (index: number) => void;
  }>(null);

  // Audio recorder hook for voice dictation
  const [dictationSetupOpen, setDictationSetupOpen] = useState(false);
  const {
    isEnabled,
    canConfigureDictation,
    dictationProvider,
    isRecording,
    isTranscribing,
    isStarting,
    startRecording,
    stopRecording,
  } = useAudioRecorder({
    onTranscription: (text) => {
      trackVoiceDictation('transcribed');

      const filteredText = text.trim();

      if (!filteredText) {
        return;
      }

      const currentValue = textAreaRef.current?.value ?? displayValue;
      const separator = currentValue && !/\s$/.test(currentValue) ? ' ' : '';
      const newValue = `${currentValue}${separator}${filteredText}`;

      applyInputValue(newValue);

      textAreaRef.current?.focus();
    },
    onError: (message) => {
      const errorType = 'DictationError';
      trackVoiceDictation('error', undefined, errorType);
      toastError({
        title: intl.formatMessage(i18n.dictationError),
        msg: message,
      });
    },
  });
  const timeoutRefsRef = useRef<Set<ReturnType<typeof setTimeout>>>(new Set());

  const initialValueRef = useRef(initialValue);
  useEffect(() => {
    if (initialValueRef.current === initialValue) return;
    initialValueRef.current = initialValue;
    applyInputValue(draftRef?.current || initialValue);
  }, [initialValue, draftRef, applyInputValue]);
  useEffect(() => {
    if (draftRef) draftRef.current = displayValue;
  }, [draftRef, displayValue]);

  const appliedDraftSuggestion = useRef<typeof draftSuggestion>(undefined);
  useEffect(() => {
    if (!draftSuggestion || appliedDraftSuggestion.current === draftSuggestion) return;
    appliedDraftSuggestion.current = draftSuggestion;
    applyInputValue(draftSuggestion.text);
    textAreaRef.current?.focus();
  }, [draftSuggestion, applyInputValue, textAreaRef]);

  useEffect(() => {
    if (initialPrompt && messages.length === 0) {
      setTimeout(() => {
        textAreaRef.current?.focus();
      }, 0);
    }
  }, [initialPrompt, messages.length, textAreaRef]);

  useEffect(() => {
    if (!appendQuote) return;
    void referenceAttachments.quote(appendQuote);
    onAppendQuoteConsumed?.();
  }, [appendQuote, referenceAttachments.quote]); // eslint-disable-line react-hooks/exhaustive-deps

  const [isComposing, setIsComposing] = useState(false);
  const [historyIndex, setHistoryIndex] = useState(-1);
  const [savedInput, setSavedInput] = useState('');
  const [isInGlobalHistory, setIsInGlobalHistory] = useState(false);
  const [hasUserTyped, setHasUserTyped] = useState(false);

  const existingExternalImageCount = useMemo(
    () =>
      pastedImages.filter((img) => !img.error).length +
      droppedFiles.filter((f) => f.isImage && !f.error).length +
      referenceAttachments.files.filter((f) => f.isImage && !f.error).length,
    [pastedImages, droppedFiles, referenceAttachments.files]
  );

  // Use shared file drop hook for ChatInput
  const {
    droppedFiles: localDroppedFiles,
    setDroppedFiles: setLocalDroppedFiles,
    handleDrop: handleLocalDrop,
    handleDragOver: handleLocalDragOver,
    draftError: localFilesDraftError,
  } = useFileDrop(draftScope, 'local-files', sessionId, {
    existingImageCount: existingExternalImageCount,
  });

  // Merge local dropped files with parent dropped files
  const allDroppedFiles = useMemo(
    () => [...droppedFiles, ...localDroppedFiles, ...referenceAttachments.files],
    [droppedFiles, localDroppedFiles, referenceAttachments.files]
  );

  const validMountedImageCount = useMemo(
    () =>
      pastedImages.filter((img) => !img.error).length +
      allDroppedFiles.filter((file) => file.isImage && !file.error).length,
    [pastedImages, allDroppedFiles]
  );

  React.useLayoutEffect(() => {
    const outerImages = droppedFiles.filter(file => file.isImage && !file.error).length;
    onComposerImageCount?.(validMountedImageCount - outerImages);
  }, [droppedFiles, validMountedImageCount, onComposerImageCount]);

  const handleRemoveDroppedFile = (idToRemove: string) => {
    if (referenceAttachments.files.some((file) => file.id === idToRemove)) {
      referenceAttachments.remove(idToRemove);
      return;
    }
    // Remove from local dropped files
    setLocalDroppedFiles((prev) => prev.filter((file) => file.id !== idToRemove));

    // If it's from parent, call the parent's callback
    if (onFilesProcessed && droppedFiles.some((file) => file.id === idToRemove)) {
      onFilesProcessed([idToRemove]);
    }
  };

  const handleRemovePastedImage = (idToRemove: string) => {
    setPastedImages((currentImages) => currentImages.filter((img) => img.id !== idToRemove));
  };

  const pastedImageReaders = useRef(new Set<FileReader>());
  useEffect(
    () => () => {
      for (const reader of pastedImageReaders.current) reader.abort();
      pastedImageReaders.current.clear();
    },
    []
  );
  const preparePastedImage = async (id: string, file: File) => {
    const destinations = new Set([setPastedImages]);
    pendingImageWrites.current.set(id, destinations);
    const updateImages = (update: (images: PastedImage[]) => PastedImage[]) => {
      for (const write of destinations) write(update);
    };
    try {
      const raw = await new Promise<string>((resolve, reject) => {
        const reader = new FileReader();
        pastedImageReaders.current.add(reader);
        const finish = () => pastedImageReaders.current.delete(reader);
        reader.onload = () => {
          finish();
          if (typeof reader.result === 'string' && reader.result) resolve(reader.result);
          else reject(new Error('图片内容为空。'));
        };
        reader.onerror = () => {
          finish();
          reject(reader.error ?? new Error('图片读取失败。'));
        };
        reader.onabort = () => {
          finish();
          reject(new Error('图片读取被中断，请重新选择。'));
        };
        reader.readAsDataURL(file);
      });
      const dataUrl = await compressImageDataUrl(raw);
      updateImages((previous) =>
        previous.map((image) => (image.id === id ? { ...image, dataUrl } : image))
      );
      try {
        const imagePath = await storeDraftImage(dataUrl, file.name);
        updateImages((previous) =>
          previous.map((image) =>
            image.id === id
              ? {
                  ...image,
                  dataUrl,
                  imagePath,
                  isLoading: false,
                  error: undefined,
                  persistenceError: undefined,
                }
              : image
          )
        );
      } catch (cause) {
        updateImages((previous) =>
          previous.map((image) =>
            image.id === id
              ? {
                  ...image,
                  dataUrl,
                  isLoading: false,
                  persistenceError: `图片草稿未能保存：${String(cause)}`,
                }
              : image
          )
        );
      }
    } catch {
      updateImages((previous) =>
        previous.map((image) =>
          image.id === id
            ? { ...image, isLoading: false, error: intl.formatMessage(i18n.failedToReadImage) }
            : image
        )
      );
    } finally {
      pendingImageWrites.current.delete(id);
    }
  };

  useEffect(() => {
    if (textAreaRef.current) {
      textAreaRef.current.focus();
    }
  }, [textAreaRef]);

  useFocusOnTyping(textAreaRef, !isRecording);

  // Load providers and get current model's token limit
  const loadProviderDetails = async () => {
    try {
      if (sessionId) {
        setTokenLimit(0);
        setIsTokenLimitLoaded(false);
        return;
      }
      setIsTokenLimitLoaded(false);

      // Use effective model/provider (includes overrides from in-session model changes),
      // fall back to config defaults
      let model = effectiveModel;
      let provider = effectiveProvider;
      if (!model || !provider) {
        const configModelAndProvider = await getCurrentModelAndProvider();
        model = configModelAndProvider.model;
        provider = configModelAndProvider.provider;
      }
      if (!model || !provider) {
        setIsTokenLimitLoaded(true);
        return;
      }

      // Priority 1: Check predefined models from environment
      const predefinedModels = getPredefinedModelsFromEnv();
      const predefinedModel = predefinedModels.find((m) => m.name === model);
      if (predefinedModel?.context_limit) {
        setTokenLimit(predefinedModel.context_limit);
        setIsTokenLimitLoaded(true);
        return;
      }

      // Priority 2: Check canonical model info (source of truth)
      const canonicalInfo = await fetchCanonicalModelInfo(provider, model);
      if (canonicalInfo?.contextLimit) {
        setTokenLimit(canonicalInfo.contextLimit);
        setIsTokenLimitLoaded(true);
        return;
      }

      // Priority 3: Fall back to provider metadata known_models (may be outdated)
      const currentProvider = await acpGetProviderDetails(provider);
      if (currentProvider?.metadata?.known_models) {
        const modelConfig = currentProvider.metadata.known_models.find((m) => m.name === model);
        if (modelConfig?.context_limit) {
          setTokenLimit(modelConfig.context_limit);
          setIsTokenLimitLoaded(true);
          return;
        }
      }

      // Priority 4: Use default if nothing else found
      setTokenLimit(TOKEN_LIMIT_DEFAULT);
      setIsTokenLimitLoaded(true);
    } catch (err) {
      console.error('Error loading providers or token limit:', err);
      // Set default limit on error
      setTokenLimit(TOKEN_LIMIT_DEFAULT);
      setIsTokenLimitLoaded(true);
    }
  };

  // Initial load and refresh when model changes (effective model includes overrides,
  // config model is the fallback for Hub/no-session contexts)
  useEffect(() => {
    loadProviderDetails();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [effectiveModel, effectiveProvider, configModel, configProvider, sessionId]);

  useEffect(() => {
    if (contextLimit === undefined) {
      if (sessionId) {
        setTokenLimit(0);
        setIsTokenLimitLoaded(false);
      }
      return;
    }

    setTokenLimit(contextLimit);
    setIsTokenLimitLoaded(true);
  }, [contextLimit, sessionId]);

  // Handle token usage alerts
  useEffect(() => {
    clearAlerts();

    // Show alert when either there is registered token usage, or we know the limit
    if ((totalTokens && totalTokens > 0) || (isTokenLimitLoaded && tokenLimit)) {
      addAlert({
        type: getContextAlertType(totalTokens || 0, tokenLimit),
        message: intl.formatMessage(i18n.contextWindow),
        progress: {
          current: totalTokens || 0,
          total: tokenLimit,
        },
        showCompactButton: true,
        compactButtonDisabled: !totalTokens || isLoading,
        onCompact: () => {
          window.dispatchEvent(new CustomEvent(AppEvents.HIDE_ALERT_POPOVER));
          handleSubmit({ msg: MANUAL_COMPACT_TRIGGER, images: [] });
        },
        compactIcon: <ScrollText size={12} />,
      });
    }

    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [totalTokens, tokenLimit, isTokenLimitLoaded, isLoading, addAlert, clearAlerts]);

  // Cleanup effect for component unmount - prevent memory leaks
  useEffect(() => {
    return () => {
      // Clear all tracked timeouts
      // eslint-disable-next-line react-hooks/exhaustive-deps
      const timeouts = timeoutRefsRef.current;
      timeouts.forEach((timeoutId) => {
        window.clearTimeout(timeoutId);
      });
      timeouts.clear();

      // Clear alerts to prevent memory leaks
      clearAlerts();
    };
  }, [clearAlerts]);

  const hasWelcomePrompts = !sessionId && Boolean(welcomePrompts && welcomePrompts.length > 0);
  const showWelcomeGhost =
    hasWelcomePrompts &&
    displayValue.length === 0 &&
    !isComposing &&
    !isRecording &&
    !isStarting &&
    !isTranscribing &&
    pastedTexts.length === 0 &&
    pastedImages.length === 0 &&
    allDroppedFiles.length === 0;

  const [welcomePromptIndex, setWelcomePromptIndex] = useState(0);
  const [welcomeCharCount, setWelcomeCharCount] = useState(0);
  const [welcomeDeleting, setWelcomeDeleting] = useState(false);

  const welcomePromptCount = welcomePrompts?.length ?? 0;
  const activeWelcomePrompt =
    hasWelcomePrompts && welcomePrompts && welcomePromptCount > 0
      ? (welcomePrompts[welcomePromptIndex % welcomePromptCount] ?? '')
      : '';

  useEffect(() => {
    if (!showWelcomeGhost) {
      setWelcomeCharCount(0);
      setWelcomeDeleting(false);
    }
  }, [showWelcomeGhost]);

  useEffect(() => {
    if (!showWelcomeGhost || !activeWelcomePrompt || welcomePromptCount === 0) return;

    if (reduceMotion) {
      if (welcomePromptCount <= 1) return;
      const timerId = window.setTimeout(() => {
        setWelcomePromptIndex((prev) => (prev + 1) % welcomePromptCount);
      }, 6000);
      return () => window.clearTimeout(timerId);
    }

    if (welcomeCharCount > activeWelcomePrompt.length) {
      setWelcomeCharCount(0);
      setWelcomeDeleting(false);
      return;
    }

    if (!welcomeDeleting) {
      if (welcomeCharCount < activeWelcomePrompt.length) {
        const timerId = window.setTimeout(() => {
          setWelcomeCharCount((count) => count + 1);
        }, 55);
        return () => window.clearTimeout(timerId);
      }
      const timerId = window.setTimeout(() => {
        setWelcomeDeleting(true);
      }, 2600);
      return () => window.clearTimeout(timerId);
    }

    if (welcomeCharCount > 0) {
      const timerId = window.setTimeout(() => {
        setWelcomeCharCount((count) => Math.max(0, count - 1));
      }, 24);
      return () => window.clearTimeout(timerId);
    }

    const timerId = window.setTimeout(() => {
      setWelcomeDeleting(false);
      setWelcomePromptIndex((prev) => (prev + 1) % welcomePromptCount);
    }, 400);
    return () => window.clearTimeout(timerId);
  }, [
    showWelcomeGhost,
    reduceMotion,
    activeWelcomePrompt,
    welcomePromptCount,
    welcomeCharCount,
    welcomeDeleting,
  ]);

  const displayedWelcomeGhostText = reduceMotion
    ? activeWelcomePrompt
    : activeWelcomePrompt.slice(0, welcomeCharCount);
  const isWelcomeTabHintVisible =
    showWelcomeGhost &&
    activeWelcomePrompt.length > 0 &&
    (reduceMotion || (!welcomeDeleting && welcomeCharCount >= activeWelcomePrompt.length));

  const acceptWelcomePrompt = useCallback(() => {
    if (!showWelcomeGhost || !activeWelcomePrompt) return;
    applyInputValue(activeWelcomePrompt);
    setHasUserTyped(true);
    const el = textAreaRef.current;
    if (el) {
      el.focus();
      const endOffset = activeWelcomePrompt.length;
      el.setSelectionRange(endOffset, endOffset);
      requestAnimationFrame(() => {
        const target = textAreaRef.current;
        if (!target) return;
        target.focus();
        target.setSelectionRange(endOffset, endOffset);
      });
    }
  }, [showWelcomeGhost, activeWelcomePrompt, applyInputValue, textAreaRef]);

  const maxHeight = 10 * 24;

  const minTextareaHeight = hasWelcomePrompts ? 58 : 38;

  const debouncedAutosize = useMemo(
    () =>
      debounce((element: HTMLTextAreaElement) => {
        // Store current scroll position to prevent jump
        const scrollTop = element.scrollTop;

        // Temporarily set to auto to measure natural height, but use minHeight to prevent collapse
        element.style.height = `${minTextareaHeight}px`;
        const scrollHeight = element.scrollHeight;
        const newHeight = Math.max(minTextareaHeight, Math.min(scrollHeight, maxHeight));
        element.style.height = `${newHeight}px`;

        // Restore scroll position
        element.scrollTop = scrollTop;
      }, 50),
    [maxHeight, minTextareaHeight]
  );

  useEffect(() => {
    if (textAreaRef.current) {
      debouncedAutosize(textAreaRef.current);
    }
  }, [debouncedAutosize, displayValue, textAreaRef]);

  // Set consistent minimum height when displayValue is empty
  useEffect(() => {
    if (textAreaRef.current && displayValue === '') {
      textAreaRef.current.style.height = `${minTextareaHeight}px`;
    }
  }, [displayValue, textAreaRef, minTextareaHeight]);

  const handleChange = (evt: React.ChangeEvent<HTMLTextAreaElement>) => {
    const val = evt.target.value;
    const cursorPosition = evt.target.selectionStart;

    applyInputValue(val);
    setHasUserTyped(true);
    checkForMentionOrSlash(val, cursorPosition, evt.target);
  };

  const checkForMentionOrSlash = (
    text: string,
    cursorPosition: number,
    textArea: HTMLTextAreaElement
  ) => {
    const isSlashCommand = text.startsWith('/');
    const beforeCursor = text.slice(0, cursorPosition);
    const lastAtIndex = isSlashCommand ? 0 : beforeCursor.lastIndexOf('@');

    if (lastAtIndex === -1) {
      // No @ found, close mention popover
      setMentionPopover((prev) => ({ ...prev, isOpen: false }));
      return;
    }

    // Check if there's a space between @ and cursor (which would end the mention)
    const afterAt = beforeCursor.slice(lastAtIndex + 1);
    if (afterAt.includes(' ') || afterAt.includes('\n')) {
      setMentionPopover((prev) => ({ ...prev, isOpen: false }));
      return;
    }

    // Calculate position for the popover - position it above the chat input
    const textAreaRect = textArea.getBoundingClientRect();

    setMentionPopover((prev) => ({
      ...prev,
      isOpen: true,
      position: {
        x: textAreaRect.left,
        y: textAreaRect.top, // Position at the top of the textarea
      },
      query: afterAt,
      mentionStart: lastAtIndex,
      selectedIndex: 0, // Reset selection when query changes
      isSlashCommand,
      // filteredFiles will be populated by the MentionPopover component
    }));
  };

  const convertImagesToImageData = useCallback((): ImageData[] => {
    const pastedImageData: ImageData[] = pastedImages
      .filter((img) => img.dataUrl && !img.error && !img.isLoading)
      .map((img) => {
        const matches = img.dataUrl.match(/^data:([^;]+);base64,(.+)$/);
        if (matches) {
          return {
            data: matches[2],
            mimeType: matches[1],
          };
        }
        return null;
      })
      .filter((img): img is ImageData => img !== null);

    const droppedImageData: ImageData[] = allDroppedFiles
      .filter((file) => file.isImage && file.dataUrl && !file.error && !file.isLoading)
      .map((file) => {
        const matches = file.dataUrl!.match(/^data:([^;]+);base64,(.+)$/);
        if (matches) {
          return {
            data: matches[2],
            mimeType: matches[1],
          };
        }
        return null;
      })
      .filter((img): img is ImageData => img !== null);

    return [...pastedImageData, ...droppedImageData];
  }, [pastedImages, allDroppedFiles]);

  const appendDroppedFilePaths = useCallback(
    (text: string): string => {
      const instructions = formatReferenceInstructions(
        referenceAttachments.files,
        intl.formatMessage(i18n.referenceInstructions)
      );
      const body = [text, instructions.text].filter(Boolean).join('\n\n');
      const droppedFilePaths = [...new Set(allDroppedFiles
        .filter((file) => !file.isImage && !file.error && !file.isLoading)
        .map((file) => file.path)
        .filter((path) => !instructions.paths.has(path)))];

      if (droppedFilePaths.length > 0) {
        // Keep paths with spaces as one attachment argument for geometry and
        // other project files. The native file chip still shows only the name.
        const pathsString = droppedFilePaths
          .map((path) => `"${path.replaceAll('"', '\\"')}"`)
          .join(' ');
        return body ? `${body} ${pathsString}` : pathsString;
      }
      return body;
    },
    [allDroppedFiles, referenceAttachments.files, intl]
  );

  const clearReferenceAttachments = referenceAttachments.clear;
  const clearInputState = useCallback(
    (submitted?: {
      revision: string | null;
      imageIds: readonly string[];
      pastedTextIds: readonly string[];
      fileIds: readonly string[];
      referenceInstructions: Readonly<Record<string, string>>;
    }) => {
      // Consume the submitted snapshot, leaving later typing and attachments alone.
      if (!submitted || textDraftRevision() === submitted.revision) applyInputValue('');
      setPastedImages((previous) =>
        submitted ? previous.filter((image) => !submitted.imageIds.includes(image.id)) : []
      );
      setPastedTexts((previous) =>
        submitted ? previous.filter((chip) => !submitted.pastedTextIds.includes(chip.id)) : []
      );
      clearReferenceAttachments(submitted?.fileIds, submitted?.referenceInstructions);
      if (onFilesProcessed && droppedFiles.length > 0) {
        onFilesProcessed(submitted?.fileIds);
      }
      if (localDroppedFiles.length > 0) {
        setLocalDroppedFiles((previous) =>
          submitted ? previous.filter((file) => !submitted.fileIds.includes(file.id)) : []
        );
      }
    },
    [
      applyInputValue,
      textDraftRevision,
      setPastedImages,
      setPastedTexts,
      clearReferenceAttachments,
      droppedFiles.length,
      localDroppedFiles.length,
      onFilesProcessed,
      setLocalDroppedFiles,
    ]
  );

  const handleRemovePastedText = useCallback(
    (idToRemove: string) => {
      setPastedTexts((previous) => previous.filter((chip) => chip.id !== idToRemove));
      setPreviewingChipId((current) => (current === idToRemove ? null : current));
    },
    [setPastedTexts]
  );

  const handleExpandPastedText = useCallback(
    (chip: PastedTextChip) => {
      const current = displayValue;
      const separator = current && !/\n$/.test(current) ? '\n\n' : '';
      applyInputValue(`${current}${separator}${chip.content}`);
      setPastedTexts((previous) => previous.filter((item) => item.id !== chip.id));
      setPreviewingChipId(null);
      setHasUserTyped(true);
      requestAnimationFrame(() => textAreaRef.current?.focus());
    },
    [applyInputValue, displayValue, setPastedTexts, textAreaRef]
  );

  const handlePaste = async (evt: React.ClipboardEvent<HTMLTextAreaElement>) => {
    if (isRecording) return;

    const files = Array.from(evt.clipboardData.files || []);
    const imageFiles = files.filter((file) => file.type.startsWith('image/'));

    if (imageFiles.length === 0) {
      const plainText = evt.clipboardData.getData('text/plain');
      if (plainText && shouldCollapsePastedText(plainText)) {
        evt.preventDefault();
        setPastedTexts((previous) => [...previous, createPastedTextChip(plainText)]);
        setHasUserTyped(true);
        return;
      }

      const html = evt.clipboardData.getData('text/html');
      if (html) {
        const doc = new DOMParser().parseFromString(html, 'text/html');
        const hasLinks = doc.querySelectorAll('a[href]').length > 0;
        if (hasLinks) {
          const markdown = turndown.turndown(doc.body).trim();
          if (markdown) {
            evt.preventDefault();
            const textarea = textAreaRef.current;
            if (textarea) {
              const start = textarea.selectionStart;
              const end = textarea.selectionEnd;
              const newValue =
                displayValue.substring(0, start) + markdown + displayValue.substring(end);
              const cursorPos = start + markdown.length;
              applyInputValue(newValue);
              setHasUserTyped(true);
              checkForMentionOrSlash(newValue, cursorPos, textarea);
              requestAnimationFrame(() => {
                textarea.selectionStart = textarea.selectionEnd = cursorPos;
              });
            }
          }
        }
      }
      return;
    }

    const isZh = intl.locale.toLowerCase().startsWith('zh');
    const validSizeImageFiles: File[] = [];
    const oversizeErrors: PastedImage[] = [];
    for (const file of imageFiles) {
      if (typeof file.size === 'number' && file.size > MAX_DROPPED_FILE_SIZE_BYTES) {
        const sizeMsg = isZh
          ? `文件“${file.name}”超过 50 MB 上限。`
          : `File "${file.name}" exceeds the 50 MB limit.`;
        oversizeErrors.push({
          id: `error-${Date.now()}-${Math.random().toString(36).substring(2, 9)}`,
          dataUrl: '',
          isLoading: false,
          error: sizeMsg,
        });
        toastError({ title: intl.formatMessage(i18n.attach), msg: sizeMsg });
      } else {
        validSizeImageFiles.push(file);
      }
    }

    if (oversizeErrors.length > 0) {
      evt.preventDefault();
      setPastedImages((prev) => [...prev, ...oversizeErrors]);
      const timeoutId = setTimeout(() => {
        setPastedImages((prev) => prev.filter((img) => !img.id.startsWith('error-')));
        timeoutRefsRef.current.delete(timeoutId);
      }, 5000);
      timeoutRefsRef.current.add(timeoutId);
      if (validSizeImageFiles.length === 0) return;
    }

    // Check if adding these images would exceed the unified cross-channel limit
    if (validMountedImageCount + validSizeImageFiles.length > MAX_IMAGES_PER_MESSAGE) {
      evt.preventDefault();
      const limitMsg = isZh
        ? `无法添加 ${validSizeImageFiles.length} 张图片：单条消息最多允许 ${MAX_IMAGES_PER_MESSAGE} 张图片（当前已有 ${validMountedImageCount} 张）。`
        : `Cannot paste ${validSizeImageFiles.length} image(s). Maximum ${MAX_IMAGES_PER_MESSAGE} images per message allowed. Currently have ${validMountedImageCount}.`;
      setPastedImages((prev) => [
        ...prev,
        {
          id: `error-${Date.now()}`,
          dataUrl: '',
          isLoading: false,
          error: limitMsg,
        },
      ]);

      // Remove the error message after 5 seconds with cleanup tracking
      const timeoutId = setTimeout(() => {
        setPastedImages((prev) => prev.filter((img) => !img.id.startsWith('error-')));
        timeoutRefsRef.current.delete(timeoutId);
      }, 5000);
      timeoutRefsRef.current.add(timeoutId);

      return;
    }

    evt.preventDefault();

    // Process each image file
    const newImages: PastedImage[] = [];

    for (const file of validSizeImageFiles) {
      const imageId = `img-${Date.now()}-${Math.random().toString(36).substring(2, 9)}`;

      // Add the image with loading state
      newImages.push({
        id: imageId,
        dataUrl: '',
        isLoading: true,
      });

      void preparePastedImage(imageId, file);
    }

    // Add all new images to the existing list
    setPastedImages((prev) => [...prev, ...newImages]);
  };

  // Cleanup debounced functions on unmount
  useEffect(() => {
    return () => {
      debouncedAutosize.cancel?.();
    };
  }, [debouncedAutosize]);

  // Handlers for composition events, which are crucial for proper IME behavior
  const handleCompositionStart = () => {
    setIsComposing(true);
  };

  const handleCompositionEnd = () => {
    setIsComposing(false);
  };

  const handleHistoryNavigation = (evt: React.KeyboardEvent<HTMLTextAreaElement>) => {
    const isUp = evt.key === 'ArrowUp';
    const isDown = evt.key === 'ArrowDown';

    if (!isUp && !isDown) {
      return;
    }

    // Bare ArrowUp on a completely empty composer (no text & no pasted-text chips)
    // recalls the most recent user message in the current session.
    const isBareArrow = !evt.metaKey && !evt.ctrlKey && !evt.altKey && !evt.shiftKey;
    if (isBareArrow) {
      if (isUp && displayValue === '' && pastedTexts.length === 0 && commandHistory.length > 0) {
        evt.preventDefault();
        setSavedInput('');
        setIsInGlobalHistory(false);
        setHistoryIndex(0);
        applyInputValue(commandHistory[0]);
        setHasUserTyped(false);
        requestAnimationFrame(() => {
          const el = textAreaRef.current;
          if (el) {
            const len = el.value.length;
            el.setSelectionRange(len, len);
          }
        });
      } else if (isDown && !hasUserTyped && historyIndex >= 0 && !isInGlobalHistory) {
        evt.preventDefault();
        const nextIndex = historyIndex - 1;
        setHistoryIndex(nextIndex);
        applyInputValue(nextIndex === -1 ? savedInput : commandHistory[nextIndex] || '');
      }
      return;
    }

    // Handle up/down keys with Cmd/Ctrl modifier
    if (!(evt.metaKey || evt.ctrlKey) || evt.altKey || evt.shiftKey) {
      return;
    }

    // Only prevent history navigation if the user has actively typed something
    // This allows history navigation when text is populated from history or other sources
    // but prevents it when the user is actively editing text
    if (hasUserTyped && displayValue.trim() !== '') {
      return;
    }

    evt.preventDefault();

    // Get global history once to avoid multiple calls
    const globalHistory = LocalMessageStorage.getRecentMessages() || [];

    // Save current input if we're just starting to navigate history
    if (historyIndex === -1) {
      setSavedInput(displayValue || '');
      setIsInGlobalHistory(commandHistory.length === 0);
    }

    // Determine which history we're using
    const currentHistory = isInGlobalHistory ? globalHistory : commandHistory;
    let newIndex = historyIndex;
    let newValue = '';

    // Handle navigation
    if (isUp) {
      // Moving up through history
      if (newIndex < currentHistory.length - 1) {
        // Still have items in current history
        newIndex = historyIndex + 1;
        newValue = currentHistory[newIndex];
      } else if (!isInGlobalHistory && globalHistory.length > 0) {
        // Switch to global history
        setIsInGlobalHistory(true);
        newIndex = 0;
        newValue = globalHistory[newIndex];
      }
    } else {
      // Moving down through history
      if (newIndex > 0) {
        // Still have items in current history
        newIndex = historyIndex - 1;
        newValue = currentHistory[newIndex];
      } else if (isInGlobalHistory && commandHistory.length > 0) {
        // Switch to chat history
        setIsInGlobalHistory(false);
        newIndex = commandHistory.length - 1;
        newValue = commandHistory[newIndex];
      } else {
        // Return to original input
        newIndex = -1;
        newValue = savedInput;
      }
    }

    // Update display if we have a new value
    if (newIndex !== historyIndex) {
      setHistoryIndex(newIndex);
      applyInputValue((newIndex === -1 ? savedInput : newValue) || '');
      // Reset hasUserTyped when we populate from history
      setHasUserTyped(false);
    }
  };

  const attachmentsLoading =
    validMountedImageCount > MAX_IMAGES_PER_MESSAGE ||
    isFilePickerOpen ||
    pastedImages.some((img) => img.isLoading) ||
    allDroppedFiles.some((file) => file.isLoading);

  const handleInterruptionAndQueue = () => {
    if (attachmentsLoading || !isSubmissionBusy || !hasSubmittableContent) {
      return false;
    }

    const imageData = convertImagesToImageData();
    const composedText = composeMessageWithPastedTexts(displayValue.trim(), pastedTexts);
    const contentToQueue = appendDroppedFilePaths(composedText);

    const interruptionMatch =
      busySendMode === 'interrupt' && isLoading ? detectInterruption(composedText) : null;

    if (interruptionMatch && interruptionMatch.shouldInterrupt) {
      setLastInterruption(interruptionMatch.matchedText);
      if (onStop) onStop();
      pauseRemainingQueue();

      // For interruptions, we need to queue the message to be sent after the stop completes
      // rather than trying to send it immediately while the system is still loading
      const interruptionMessage: QueuedMessage = {
        id: Date.now().toString() + Math.random().toString(36).substr(2, 9),
        content: contentToQueue,
        timestamp: Date.now(),
        images: imageData,
        attachmentPaths: allDroppedFiles
          .filter((file) => !file.error && !file.isImage)
          .map((file) => file.path),
      };

      // Add the interruption message to the front of the queue so it gets sent first
      setQueuedMessages((prev) => [interruptionMessage, ...prev]);

      clearInputState();
      return true;
    }

    const newMessage: QueuedMessage = {
      id: Date.now().toString() + Math.random().toString(36).substr(2, 9),
      content: contentToQueue,
      timestamp: Date.now(),
      images: imageData,
      attachmentPaths: allDroppedFiles
        .filter((file) => !file.error && !file.isImage)
        .map((file) => file.path),
    };
    setQueuedMessages((prev) => [...prev, newMessage]);
    clearInputState();
    // Default 'queue' mode waits quietly for the current turn to finish;
    // 'interrupt' mode immediately steers or interrupts the active turn.
    if (busySendMode === 'interrupt' && (onSteerQueuedMessage || onStop)) {
      void deliverQueuedMessageNow(newMessage);
    }
    return true;
  };

  const canSubmit =
    !isStagingMessage &&
    !isSubmissionBusy &&
    !queueProcessingBlocked &&
    (displayValue.trim() ||
      pastedTexts.length > 0 ||
      pastedImages.some((img) => img.dataUrl && !img.error && !img.isLoading) ||
      allDroppedFiles.some((file) => !file.error && !file.isLoading));

  const performSubmit = useCallback(
    async (text?: string) => {
      if (
        !isSubmissionCurrent() ||
        attachmentsLoading ||
        stagingMessageRef.current ||
        sendNowInFlightMessageIdsRef.current.size > 0
      )
        return;
      const imageData = convertImagesToImageData();
      const baseText =
        text !== undefined
          ? text
          : composeMessageWithPastedTexts(displayValue.trim(), pastedTexts);
      const textToSend = appendDroppedFilePaths(baseText);

      if (textToSend || imageData.length > 0) {
        stagingMessageRef.current = true;
        setIsStagingMessage(true);
        const submitted = {
          revision: textDraftRevision(),
          imageIds: pastedImages.map((image) => image.id),
          pastedTextIds: pastedTexts.map((chip) => chip.id),
          fileIds: allDroppedFiles.map((file) => file.id),
          referenceInstructions: Object.fromEntries(
            referenceAttachments.files.map((file) => [file.id, file.instruction ?? ''])
          ),
        };
        try {
          const accepted = await submitWithAttachments(
            allDroppedFiles.filter(file => !file.error && !file.isImage).map(file => file.path),
            { msg: textToSend, images: imageData }, handleSubmit
          );
          if (!isSubmissionCurrent()) return;
          if (accepted === false) return;
          if (displayValue.trim()) {
            LocalMessageStorage.addMessage(displayValue);
          } else if (baseText.trim()) {
            LocalMessageStorage.addMessage(baseText);
          } else {
            const paths = allDroppedFiles
              .filter((file) => !file.isImage && !file.error && !file.isLoading)
              .map((file) => file.path);
            if (paths.length) LocalMessageStorage.addMessage(paths.join(' '));
          }

          // Auto-resume queue after sending a NON-interruption message (if it was paused due to interruption)
          if (
            queuePausedRef.current &&
            lastInterruption &&
            textToSend &&
            !detectInterruption(textToSend)
          ) {
            queuePausedRef.current = false;
            setLastInterruption(null);
          }

          const submittedTextUnchanged = textDraftRevision() === submitted.revision;
          clearInputState(submitted);
          if (submittedTextUnchanged) {
            setHistoryIndex(-1);
            setSavedInput('');
            setIsInGlobalHistory(false);
            setHasUserTyped(false);
          }
        } catch (error) {
          if (isSubmissionCurrent()) reportSubmissionError(error);
        } finally {
          stagingMessageRef.current = false;
          setIsStagingMessage(false);
        }
      }
    },
    [
      convertImagesToImageData,
      submitWithAttachments,
      appendDroppedFilePaths,
      displayValue,
      pastedTexts,
      allDroppedFiles,
      pastedImages,
      referenceAttachments.files,
      handleSubmit,
      isSubmissionCurrent,
      lastInterruption,
      clearInputState,
      textDraftRevision,
      attachmentsLoading,
      reportSubmissionError,
    ]
  );

  const handleKeyDown = (evt: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (isComposing || evt.nativeEvent?.isComposing || evt.keyCode === 229) return;
    if (mentionPopover.isOpen && mentionPopoverRef.current) {
      if (evt.key === 'ArrowDown') {
        evt.preventDefault();
        const displayFiles = mentionPopoverRef.current.getDisplayFiles();
        const maxIndex = Math.max(0, displayFiles.length - 1);
        setMentionPopover((prev) => ({
          ...prev,
          selectedIndex: Math.min(prev.selectedIndex + 1, maxIndex),
        }));
        return;
      }
      if (evt.key === 'ArrowUp') {
        evt.preventDefault();
        setMentionPopover((prev) => ({
          ...prev,
          selectedIndex: Math.max(prev.selectedIndex - 1, 0),
        }));
        return;
      }
      if (evt.key === 'Enter') {
        evt.preventDefault();
        mentionPopoverRef.current.selectFile(mentionPopover.selectedIndex);
        return;
      }
      if (evt.key === 'Escape') {
        evt.preventDefault();
        setMentionPopover((prev) => ({ ...prev, isOpen: false }));
        return;
      }
    }

    if (
      evt.key === 'Tab' &&
      !evt.shiftKey &&
      !evt.ctrlKey &&
      !evt.altKey &&
      !evt.metaKey &&
      !mentionPopover.isOpen &&
      showWelcomeGhost
    ) {
      evt.preventDefault();
      acceptWelcomePrompt();
      return;
    }

    handleHistoryNavigation(evt);

    if (evt.key === 'Enter') {
      if (sendKeyMode === 'ctrl_enter') {
        if (!(evt.ctrlKey || evt.metaKey) || evt.shiftKey || evt.altKey) {
          return;
        }
      } else {
        if (evt.shiftKey) {
          return;
        }
        if (evt.altKey) {
          applyInputValue(displayValue + '\n');
          return;
        }
      }

      evt.preventDefault();

      if (stagingMessageRef.current) return;
      // Handle interruption and queue logic
      if (handleInterruptionAndQueue()) {
        return;
      }

      if (canSubmit) {
        performSubmit();
      }
    }
  };

  const onFormSubmit = (e: React.FormEvent | React.MouseEvent) => {
    e.preventDefault();
    if (queueProcessingBlocked || attachmentsLoading || stagingMessageRef.current) {
      return;
    }
    if (isSubmissionBusy && hasSubmittableContent) {
      handleInterruptionAndQueue();
      return;
    }
    const canSubmitNow =
      !isSubmissionBusy &&
      !queueProcessingBlocked &&
      (displayValue.trim() ||
        pastedTexts.length > 0 ||
        pastedImages.some((img) => img.dataUrl && !img.error && !img.isLoading) ||
        allDroppedFiles.some((file) => !file.error && !file.isLoading));
    if (canSubmitNow) {
      performSubmit();
    }
  };

  const fileInputRef = React.useRef<HTMLInputElement>(null);

  const handleFileSelect = () => {
    if (isFilePickerOpen) return;
    fileInputRef.current?.click();
  };

  const handleFileInputChange = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const target = e.currentTarget;
    const files = Array.from(target.files || []);
    if (!files.length) return;
    setIsFilePickerOpen(true);
    const isZh = intl.locale.toLowerCase().startsWith('zh');
    const imageCount = validMountedImageCount;
    const incomingValidSizeImages = files.filter(
      (file) =>
        file.type.startsWith('image/') &&
        !(typeof file.size === 'number' && file.size > MAX_DROPPED_FILE_SIZE_BYTES)
    );
    const rejectAllIncomingImages =
      incomingValidSizeImages.length > 0 &&
      imageCount + incomingValidSizeImages.length > MAX_IMAGES_PER_MESSAGE;

    if (rejectAllIncomingImages) {
      const limitId = `attachment-limit-${window.crypto.randomUUID()}`;
      const limitMsg = isZh
        ? `无法添加 ${incomingValidSizeImages.length} 张图片：单条消息最多允许 ${MAX_IMAGES_PER_MESSAGE} 张图片（当前已有 ${imageCount} 张）。`
        : `Cannot add ${incomingValidSizeImages.length} image(s). Maximum ${MAX_IMAGES_PER_MESSAGE} images per message allowed. Currently have ${imageCount}.`;
      setLocalDroppedFiles((previous) => [
        ...previous,
        {
          id: limitId,
          path: '',
          name: incomingValidSizeImages[0]?.name ?? 'images',
          type: 'image/*',
          isImage: true,
          isLoading: false,
          error: limitMsg,
        },
      ]);
      toastError({ title: intl.formatMessage(i18n.attach), msg: limitMsg });
    }

    try {
      for (const file of files) {
        const isImage = file.type.startsWith('image/');
        if (typeof file.size === 'number' && file.size > MAX_DROPPED_FILE_SIZE_BYTES) {
          const sizeId = `attachment-size-${window.crypto.randomUUID()}`;
          const sizeMsg = isZh
            ? `文件“${file.name}”超过 50 MB 上限。`
            : `File "${file.name}" exceeds the 50 MB limit.`;
          setLocalDroppedFiles((previous) => [
            ...previous,
            {
              id: sizeId,
              path: '',
              name: file.name,
              type: file.type || '',
              isImage,
              isLoading: false,
              error: sizeMsg,
            },
          ]);
          toastError({ title: intl.formatMessage(i18n.attach), msg: sizeMsg });
          continue;
        }
        if (isImage) {
          if (rejectAllIncomingImages) {
            continue;
          }
          trackFileAttached('file');
          const uniqueId = `upload-${window.crypto.randomUUID()}`;
          setPastedImages((prev) => [
            ...prev,
            { id: uniqueId, dataUrl: '', isLoading: true, error: undefined },
          ]);
          void preparePastedImage(uniqueId, file);
        } else {
          trackFileAttached('file');
          const id = `attachment-${window.crypto.randomUUID()}`;
          setLocalDroppedFiles((previous) => [
            ...previous,
            {
              id,
              path: '',
              name: file.name,
              type: file.type || '',
              isImage: false,
              isLoading: true,
            },
          ]);
          try {
            const path = await getAttachmentPath(file);
            if (!path?.trim()) throw new Error('附件未保存。');
            setLocalDroppedFiles((previous) =>
              previous.map((item) =>
                item.id === id ? { ...item, path, isLoading: false, error: undefined } : item
              )
            );
          } catch (error) {
            setLocalDroppedFiles((previous) =>
              previous.map((item) =>
                item.id === id ? { ...item, isLoading: false, error: String(error) } : item
              )
            );
            toastError({ title: intl.formatMessage(i18n.attach), msg: String(error) });
          }
        }
      }
    } finally {
      textAreaRef.current?.focus();
      setIsFilePickerOpen(false);
      target.value = '';
    }
  };

  const handleMentionItemSelect = (itemText: string) => {
    // Replace the @ mention with the file path
    const beforeMention = displayValue.slice(0, mentionPopover.mentionStart);
    const afterMention = displayValue.slice(
      mentionPopover.mentionStart + 1 + mentionPopover.query.length
    );
    const newValue = `${beforeMention}${itemText}${afterMention}`;

    applyInputValue(newValue);
    setMentionPopover((prev) => ({ ...prev, isOpen: false }));
    textAreaRef.current?.focus();

    // Set cursor position after the inserted file path
    setTimeout(() => {
      if (textAreaRef.current) {
        const newCursorPosition = beforeMention.length + itemText.length;
        textAreaRef.current.setSelectionRange(newCursorPosition, newCursorPosition);
      }
    }, 0);
  };

  const hasSubmittableContent =
    displayValue.trim() ||
    pastedTexts.length > 0 ||
    pastedImages.some((img) => img.dataUrl && !img.error && !img.isLoading) ||
    allDroppedFiles.some((file) => !file.error && !file.isLoading);
  const isAnyImageLoading = pastedImages.some((img) => img.isLoading);
  const isAnyDroppedFileLoading = allDroppedFiles.some((file) => file.isLoading);
  const isSubmitButtonDisabled =
    isStagingMessage ||
    sendNowInFlightMessageIds.size > 0 ||
    !hasSubmittableContent ||
    validMountedImageCount > MAX_IMAGES_PER_MESSAGE ||
    isAnyImageLoading ||
    isAnyDroppedFileLoading ||
    isFilePickerOpen ||
    isRecording ||
    isStarting ||
    isTranscribing ||
    queueProcessingBlocked ||
    chatState === ChatState.RestartingAgent;

  const getSubmitButtonTooltip = (): string => {
    if (queueProcessingBlocked) return intl.formatMessage(i18n.waitingForCancellation);
    if (isAnyImageLoading) return intl.formatMessage(i18n.waitingForImages);
    if (isAnyDroppedFileLoading || isFilePickerOpen)
      return intl.formatMessage(i18n.processingDroppedFiles);
    if (isRecording) return intl.formatMessage(i18n.recording);
    if (isStarting) return intl.formatMessage(i18n.dictationStarting);
    if (isTranscribing) return intl.formatMessage(i18n.transcribing);
    if (chatState === ChatState.RestartingAgent) return intl.formatMessage(i18n.restartingSession);
    if (!hasSubmittableContent) return intl.formatMessage(i18n.typeMessage);
    return intl.formatMessage(i18n.send);
  };

  // Queue management functions - no storage persistence, only in-memory
  const handleRemoveQueuedMessage = (messageId: string) => {
    if (sendNowInFlightMessageIdsRef.current.has(messageId)) return;
    clearPendingSendAfterStop(messageId);
    setQueuedMessages((prev) => prev.filter((msg) => msg.id !== messageId));
  };

  const handleClearQueue = () => {
    if (sendNowInFlightMessageIdsRef.current.size > 0) return;
    setQueuedMessages([]);
    clearQueueState();
  };

  const handleReorderMessages = (reorderedMessages: QueuedMessage[]) => {
    if (reorderedMessages.some((message) => sendNowInFlightMessageIdsRef.current.has(message.id))) {
      return;
    }
    setQueuedMessages(reorderedMessages);
  };

  const handleEditMessage = (messageId: string, newContent: string) => {
    if (sendNowInFlightMessageIdsRef.current.has(messageId)) return;
    setQueuedMessages((prev) =>
      prev.map((msg) => (msg.id === messageId ? { ...msg, content: newContent } : msg))
    );
  };

  const deliverQueuedMessageNow = async (messageToSend: QueuedMessage) => {
    if (!isSubmissionCurrent()) return;
    const messageId = messageToSend.id;
    if (queueProcessingBlocked) return;

    if (!isSubmissionBusy) {
      await submitQueuedMessage(messageToSend);
      return;
    }

    if (onSteerQueuedMessage) {
      if (sendNowInFlightMessageIdsRef.current.has(messageId)) {
        return;
      }

      const wasQueuePausedBeforeSteer = queuePausedRef.current;
      pauseRemainingQueue();
      setSendNowInFlightMessage(messageId, true);
      try {
        const steerAccepted = await submitWithAttachments(messageToSend.attachmentPaths ?? [],
          { msg: messageToSend.content, images: messageToSend.images }, onSteerQueuedMessage, true);
        if (!isSubmissionCurrent()) return;

        if (steerAccepted) {
          LocalMessageStorage.addMessage(messageToSend.content);
          clearPendingSendAfterStop(messageId);
          setQueuedMessages((prev) => {
            const newQueue = removeQueuedMessage(prev, messageId);
            if (newQueue.length === 0) {
              clearQueueState();
            } else {
              pauseRemainingQueue();
            }
            return newQueue;
          });
          return;
        }
      } catch (error) {
        if (isSubmissionCurrent()) reportSubmissionError(error);
        return;
      } finally {
        setSendNowInFlightMessage(messageId, false);
      }

      if (!isSubmissionCurrent()) return;
      if (!isSubmissionBusyRef.current && !queueProcessingBlockedRef.current) {
        queuePausedRef.current = wasQueuePausedBeforeSteer;
        await submitQueuedMessage(messageToSend);
        return;
      }
    }

    sendAfterStopMessageIdRef.current = messageId;
    pauseRemainingQueue();
    setQueuedMessages((prev) => moveQueuedMessageToFront(prev, messageId));
    if (onStop) onStop();
  };

  const handleStopAndSend = async (messageId: string) => {
    const message = queuedMessages.find((item) => item.id === messageId);
    if (message) await deliverQueuedMessageNow(message);
  };

  const handleStop = () => {
    if (pauseQueueOnStop && queuedMessages.length > 0) {
      pauseRemainingQueue();
      clearPendingSendAfterStop();
    }
    if (onStop) onStop();
  };

  const handleResumeQueue = () => {
    queuePausedRef.current = false;
    setLastInterruption(null);
    if (!isSubmissionBusy && !queueProcessingBlocked && queuedMessages.length > 0) {
      const nextMessage = queuedMessages[0];
      void submitQueuedMessage(nextMessage);
    }
  };

  return (
    <div
      className={`flex flex-col relative h-auto px-3 pt-2.5 pb-1.5 transition-colors ${
        disableAnimation ? '' : 'page-transition'
      } ${
        isFocused
          ? 'border-border-secondary hover:border-border-secondary'
          : 'border-border-primary hover:border-border-primary'
      } rounded-[inherit] bg-transparent z-10`}
      data-drop-zone="true"
      onDrop={(event) => {
        event.stopPropagation();
        void handleLocalDrop(event);
      }}
      onDragOver={handleLocalDragOver}
      onMouseDown={
        hasWelcomePrompts
          ? (evt) => {
              const target = evt.target;
              if (
                target instanceof HTMLElement &&
                target.closest(
                  'button, input, textarea, a, [role="button"], [role="combobox"], [role="listbox"], [role="menu"], [role="dialog"]'
                )
              ) {
                return;
              }
              evt.preventDefault();
              textAreaRef.current?.focus();
            }
          : undefined
      }
    >
      <input
        ref={fileInputRef}
        type="file"
        multiple
        onChange={handleFileInputChange}
        style={{ display: 'none' }}
        accept="*/*"
      />
      {/* Message Queue Display */}
      {queuedMessages.length > 0 && (
        <MessageQueue
          queuedMessages={queuedMessages}
          onRemoveMessage={handleRemoveQueuedMessage}
          onClearQueue={handleClearQueue}
          onStopAndSend={handleStopAndSend}
          onReorderMessages={handleReorderMessages}
          onEditMessage={handleEditMessage}
          onTriggerQueueProcessing={handleResumeQueue}
          editingMessageIdRef={editingMessageIdRef}
          sendingMessageIds={sendNowInFlightMessageIds}
          isPaused={queuePausedRef.current}
          canSteer={hasActiveRun && !!onSteerQueuedMessage}
          className="border-b border-border-primary/50"
        />
      )}
      {/* Input row with inline action buttons wrapped in form */}
      <WorkflowDecisionCard
        key={workflow?.pending?.id ?? 'none'}
        directory={currentWorkingDir}
        sessionId={sessionId}
        state={workflow}
        busy={isSubmissionBusy || queueProcessingBlocked || isStagingMessage}
        onContinue={(msg) => handleSubmit({ msg, images: [], continuation: true })}
      />
      <form onSubmit={onFormSubmit} className="relative">
        {[
          ...new Set(
            [
              textDraftError,
              imagesDraftError,
              pastedTextsDraftError,
              localFilesDraftError,
              attachmentDraftError,
              referenceAttachments.persistenceError,
              ...pastedImages.map((image) => image.persistenceError),
              ...allDroppedFiles.map((file) => file.persistenceError),
            ].filter(Boolean)
          ),
        ].map((error) => (
          <p key={error} role="status" className="px-3 pb-2 text-xs text-text-danger">
            {error}
          </p>
        ))}
        {/* Collapsed long pasted-text chips */}
        {pastedTexts.length > 0 && (
          <div
            data-testid="pasted-text-chips"
            className="mb-1.5 flex flex-wrap items-center gap-1.5 px-1.5"
          >
            {pastedTexts.map((chip) => (
              <div
                key={chip.id}
                data-testid="pasted-text-chip"
                className="inline-flex max-w-[260px] items-center gap-1 rounded-full bg-background-tertiary/75 pl-2.5 pr-1.5 py-0.5 text-xs text-text-primary"
              >
                <HintTooltip
                  content={intl.formatMessage(i18n.pastedTextPreviewTitle, {
                    lines: chip.lineCount,
                    chars: chip.charCount,
                  })}
                  side="top"
                >
                  <button
                    type="button"
                    onClick={() => setPreviewingChipId(chip.id)}
                    className="inline-flex min-w-0 items-center gap-1.5 truncate font-mono text-xs leading-[1.45] tabular-nums hover:underline"
                  >
                    <FileText className="h-3 w-3 shrink-0 text-text-secondary" aria-hidden="true" />
                    <span className="truncate">
                      {intl.formatMessage(i18n.pastedTextChipLabel, { lines: chip.lineCount })}
                    </span>
                  </button>
                </HintTooltip>
                <HintTooltip content={intl.formatMessage(i18n.removePastedText)} side="top">
                  <button
                    type="button"
                    onClick={() => handleRemovePastedText(chip.id)}
                    aria-label={intl.formatMessage(i18n.removePastedText)}
                    className="inline-flex h-4 w-4 shrink-0 items-center justify-center rounded-full text-text-secondary transition-colors hover:bg-background-tertiary hover:text-text-primary"
                  >
                    <Close className="h-3 w-3" />
                  </button>
                </HintTooltip>
              </div>
            ))}
          </div>
        )}
        <div className="relative">
          <textarea
            data-testid="chat-input"
            autoFocus
            id="dynamic-textarea"
            dir={composerDir}
            aria-label={intl.formatMessage(i18n.typeMessage)}
            placeholder={isRecording || showWelcomeGhost ? '' : intl.formatMessage(i18n.typeMessage)}
            value={displayValue}
            onChange={handleChange}
            onCompositionStart={handleCompositionStart}
            onCompositionEnd={handleCompositionEnd}
            onKeyDown={handleKeyDown}
            onPaste={handlePaste}
            onFocus={() => setIsFocused(true)}
            onBlur={() => setIsFocused(false)}
            ref={textAreaRef}
            rows={1}
            readOnly={isRecording}
            style={{
              minHeight: `${minTextareaHeight}px`,
              maxHeight: `${maxHeight}px`,
              overflowY: 'auto',
              caretColor: showWelcomeGhost ? 'transparent' : undefined,
            }}
            className={cn(
              'w-full outline-none border-none focus:ring-0 bg-transparent px-2 pt-1.5 pb-1 resize-none text-text-primary placeholder:text-text-secondary',
              'text-base leading-[1.58]'
            )}
          />
          {hasWelcomePrompts && (
            <div
              data-testid="welcome-composer-ghost"
              aria-hidden={!showWelcomeGhost}
              className={cn('pc-welcome-ghost', !showWelcomeGhost && 'is-hidden')}
            >
              <span data-testid="welcome-composer-ghost-text">{displayedWelcomeGhostText}</span>
              <span aria-hidden="true" className="pc-welcome-caret" />
              <button
                type="button"
                tabIndex={-1}
                data-testid="welcome-composer-tab-hint"
                onMouseDown={(event) => {
                  event.preventDefault();
                  event.stopPropagation();
                }}
                onClick={(event) => {
                  event.preventDefault();
                  event.stopPropagation();
                  acceptWelcomePrompt();
                }}
                className={cn('pc-welcome-tabhint', isWelcomeTabHintVisible && 'is-visible')}
              >
                <kbd>Tab</kbd>
                <span>{intl.formatMessage(i18n.welcomeTabFill)}</span>
              </button>
            </div>
          )}
          {/* Recording/transcribing status indicator (floats cleanly above the bottom bar) */}
          {(isRecording || isStarting || isTranscribing) && (
            <div className="absolute right-2.5 bottom-1.5 z-10 rounded-full border border-border-secondary bg-surface-raised/95 px-2.5 py-1 text-xs whitespace-nowrap shadow-md backdrop-blur-sm">
              <span className="flex items-center gap-2">
                {isStarting && (
                  <span role="status" className="text-text-secondary">
                    <span className="pc-text-shimmer">
                      {intl.formatMessage(i18n.dictationStarting)}
                    </span>
                  </span>
                )}
                {isRecording && (
                  <span className="flex items-center gap-1.5 font-medium text-text-primary">
                    <span className="inline-block h-2 w-2 rounded-full bg-background-danger animate-pulse" />
                    <span className="pc-text-shimmer">{intl.formatMessage(i18n.recording)}</span>
                  </span>
                )}
                {isRecording && isTranscribing && <span className="text-text-tertiary">•</span>}
                {isTranscribing && (
                  <span className="flex items-center gap-1.5 font-medium text-accent">
                    <span className="inline-block h-2 w-2 rounded-full bg-accent animate-pulse" />
                    <span className="pc-text-shimmer">
                      {intl.formatMessage(i18n.transcribing)}
                    </span>
                  </span>
                )}
              </span>
            </div>
          )}
        </div>
      </form>

      {/* Combined files and images preview */}
      {(pastedImages.length > 0 || allDroppedFiles.length > 0) && (
        <div className="flex max-h-64 flex-wrap gap-2.5 overflow-y-auto px-3.5 py-3 mt-1.5 border-t border-border-primary/80">
          {referenceAttachments.files.some((file) => file.origin !== 'text') && (
            <p className="w-full text-xs text-text-secondary">
              {intl.formatMessage(i18n.referenceBatchHint)}
            </p>
          )}
          {/* Render pasted images first */}
          {pastedImages.map((img) => (
            <div key={img.id} className="relative group w-20 h-20">
              {img.dataUrl && (
                <img
                  src={img.dataUrl}
                  alt={`Pasted image ${img.id}`}
                  className={`w-full h-full object-cover rounded-lg border transition-colors ${img.error ? 'border-border-danger' : 'border-border-primary group-hover:border-border-tertiary'}`}
                />
              )}
              {img.isLoading && (
                <div className="absolute inset-0 flex items-center justify-center rounded-lg bg-background-primary/70 backdrop-blur-[2px]">
                  <LoaderCircle className="h-5 w-5 animate-spin text-accent" />
                </div>
              )}
              {img.error && !img.isLoading && (
                <div
                  role="alert"
                  title={img.error}
                  className="absolute inset-0 flex flex-col items-center justify-center overflow-hidden rounded-lg border border-border-danger/60 bg-background-primary/90 p-1.5 text-center backdrop-blur-[2px]"
                >
                  <p className="line-clamp-3 text-text-danger text-xs leading-[1.45] break-all">
                    {img.error}
                  </p>
                </div>
              )}
              {!img.isLoading && (
                <Button
                  type="button"
                  shape="round"
                  onClick={() => handleRemovePastedImage(img.id)}
                  className="absolute -top-1.5 -right-1.5 bg-surface-raised shadow-sm opacity-75 group-hover:opacity-100 focus:opacity-100 transition-opacity z-10"
                  aria-label={intl.formatMessage(i18n.removeImage)}
                  variant="outline"
                  size="xs"
                >
                  <Close />
                </Button>
              )}
            </div>
          ))}

          {/* Render dropped files after pasted images */}
          {allDroppedFiles.map((file) => {
            const reference = referenceFilePresentation(file.name);
            const referenceDraft = referenceAttachments.files.find((item) => item.id === file.id);
            const canInstruct = referenceDraft && referenceDraft.origin !== 'text';
            return (
              <div key={file.id} className={cn('relative group', canInstruct && 'w-full')}>
                {file.isImage ? (
                  // Image preview
                  <div className="w-20 h-20">
                    {file.dataUrl && (
                      <img
                        src={file.dataUrl}
                        alt={file.name}
                        className={`w-full h-full object-cover rounded-lg border transition-colors ${file.error ? 'border-border-danger' : 'border-border-primary group-hover:border-border-tertiary'}`}
                      />
                    )}
                    {file.isLoading && (
                      <div className="absolute inset-0 flex items-center justify-center rounded-lg bg-background-primary/70 backdrop-blur-[2px]">
                        <LoaderCircle className="h-5 w-5 animate-spin text-accent" />
                      </div>
                    )}
                    {file.error && !file.isLoading && (
                      <div
                        role="alert"
                        title={file.error}
                        className="absolute inset-0 flex flex-col items-center justify-center overflow-hidden rounded-lg border border-border-danger/60 bg-background-primary/90 p-1.5 text-center backdrop-blur-[2px]"
                      >
                        <p className="line-clamp-3 text-text-danger text-xs leading-[1.45] break-all">
                          {file.error}
                        </p>
                      </div>
                    )}
                  </div>
                ) : (
                  // File box preview
                  <div
                    className={cn(
                      'flex items-center gap-2.5 px-2.5 py-2 bg-background-secondary/65 hover:bg-background-secondary border rounded-xl min-w-[140px] transition-colors',
                      file.error ? 'border-border-danger/70' : 'border-border-primary',
                      !canInstruct && 'max-w-[230px]'
                    )}
                  >
                    <div className="flex-shrink-0 w-8 h-8 bg-background-primary border border-border-primary rounded-lg flex items-center justify-center shadow-sm">
                      {reference ? (
                        <Link2 className="h-4 w-4 text-accent" aria-hidden="true" />
                      ) : (
                        <MessageLinkIcon
                          target={file.path}
                          label={file.name}
                          size={17}
                          className="shrink-0"
                        />
                      )}
                    </div>
                    <div className="flex-1 min-w-0">
                      <HintTooltip content={file.name} side="top">
                        <p className="text-xs font-medium text-text-primary truncate">
                          {reference?.label ?? file.name}
                        </p>
                      </HintTooltip>
                      <p className="text-xs leading-[1.45] text-text-secondary truncate">
                        {reference?.kind ?? (file.type || intl.formatMessage(i18n.unknownType))}
                      </p>
                      {file.error && (
                        <p className="text-xs text-text-danger break-words" role="alert">
                          {file.error}
                        </p>
                      )}
                    </div>
                  </div>
                )}
                {canInstruct && (
                  <textarea
                    aria-label={intl.formatMessage(i18n.referenceInstruction, {
                      label: reference?.label ?? file.name,
                    })}
                    placeholder={intl.formatMessage(i18n.referenceInstructionPlaceholder)}
                    value={referenceDraft.instruction ?? ''}
                    onChange={(event) =>
                      referenceAttachments.setInstruction(file.id, event.target.value)
                    }
                    rows={2}
                    onCompositionStart={handleCompositionStart}
                    onCompositionEnd={handleCompositionEnd}
                    onKeyDown={(event) => {
                      const nativeComposing =
                        Boolean(event.nativeEvent?.isComposing) || event.keyCode === 229;
                      if (event.key !== 'Enter' || isComposing || nativeComposing) return;
                      if (sendKeyMode === 'ctrl_enter') {
                        if ((event.ctrlKey || event.metaKey) && !event.shiftKey && !event.altKey) {
                          onFormSubmit(event);
                        }
                      } else if (!event.shiftKey && !event.altKey) {
                        onFormSubmit(event);
                      }
                    }}
                    className="mt-1.5 w-full resize-y rounded-lg border border-border-primary bg-background-primary px-3 py-2 text-sm text-text-primary placeholder:text-text-secondary focus:border-border-tertiary focus:outline-none"
                  />
                )}
                {(!file.isLoading || reference) && (
                  <Button
                    type="button"
                    shape="round"
                    onClick={() => handleRemoveDroppedFile(file.id)}
                    className="absolute -top-1.5 -right-1.5 bg-surface-raised shadow-sm opacity-75 group-hover:opacity-100 focus:opacity-100 transition-opacity z-10"
                    aria-label={intl.formatMessage(i18n.removeFile)}
                    variant="outline"
                    size="xs"
                  >
                    <Close />
                  </Button>
                )}
              </div>
            );
          })}
        </div>
      )}

      {/* Bottom action bar. Single flat row; no dividers. Left side: model
          + working dir. Right side (after spacer): context indicator,
          extensions, diagnostics, attach, mic, send. When the bar is narrow
          (e.g. on a small window), the secondary controls drop out so the
          model selector + send button always stay visible. */}
      <div
        ref={bottomBarRef}
        className="flex min-w-0 flex-row flex-nowrap items-center gap-2 px-1.5 pt-1 pb-0.5 relative [&>button]:shrink-0"
      >
        {/* Left: model selector */}
        <Tooltip>
          <div className="min-w-0 max-w-[45%] overflow-hidden">
            <ModelsBottomBar
              sessionId={sessionId}
              dropdownRef={dropdownRef}
              setView={setView}
              sessionModel={effectiveModel}
              sessionProvider={effectiveProvider}
              latestInference={latestInference}
              onModelChanged={setModelOverride}
              onRoutingChanged={() => setModelOverride(null)}
              sessionLoaded={sessionLoaded}
            />
          </div>
        </Tooltip>

        <AutomationSelector directory={currentWorkingDir} state={workflow} />
        {/* Left: working directory (leaf folder name only) */}
        {!isBottomBarNarrow && !sessionId && (
          <DirSwitcher
            className=""
            sessionId={sessionId ?? undefined}
            workingDir={currentWorkingDir}
            onWorkingDirChange={async (newDir) => {
              await onWorkingDirChange?.(newDir);
              setWorkingDirOverride(newDir);
            }}
          />
        )}

        <div className="flex-1" />
        {!isBottomBarNarrow && !window.electron?.workflow && (
          <BottomMenuExtensionSelection
            sessionId={sessionId}
            nextChatExtensionDraft={nextChatExtensionDraft}
            onNextChatExtensionDraftChange={onNextChatExtensionDraftChange}
          />
        )}
        {/* Right: attach */}
        <Tooltip>
          <TooltipTrigger asChild>
            <Button
              type="button"
              onClick={handleFileSelect}
              aria-label={intl.formatMessage(i18n.attach)}
              disabled={isFilePickerOpen}
              variant="ghost"
              size="sm"
              shape="round"
              className={cn(
                'text-text-primary/70 hover:text-text-primary transition-colors',
                isFilePickerOpen ? 'opacity-50 cursor-not-allowed' : 'cursor-pointer'
              )}
            >
              <Attach className="w-4 h-4" />
            </Button>
          </TooltipTrigger>
          <TooltipContent>{intl.formatMessage(i18n.attach)}</TooltipContent>
        </Tooltip>

        {/* Right: mic — ghost icon, no background when idle */}
        {(dictationProvider || canConfigureDictation) && (
          <Tooltip>
            <TooltipTrigger asChild>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                shape="round"
                onClick={() => {
                  if (!isEnabled) {
                    setDictationSetupOpen(true);
                    return;
                  }
                  if (isRecording || isStarting) {
                    trackVoiceDictation('stop');
                    stopRecording();
                  } else {
                    trackVoiceDictation('start');
                    startRecording();
                  }
                }}
                // Keep Stop available while a captured phrase is being recognized.
                disabled={isTranscribing && !isRecording}
                aria-label={intl.formatMessage(
                  isRecording || isStarting ? i18n.stop : i18n.dictation
                )}
                className={cn(
                  'transition-colors',
                  isRecording
                    ? 'text-text-danger hover:opacity-80'
                    : 'text-text-primary/70 hover:text-text-primary',
                  isTranscribing && 'animate-pulse',
                  !isEnabled && 'opacity-50'
                )}
              >
                <Microphone size={16} />
              </Button>
            </TooltipTrigger>
            <TooltipContent>
              {!isEnabled ? (
                <p>{intl.formatMessage(i18n.dictationSetup)}</p>
              ) : (
                <p>{intl.formatMessage(i18n.dictation)}</p>
              )}
            </TooltipContent>
          </Tooltip>
        )}

        <Dialog open={dictationSetupOpen} onOpenChange={setDictationSetupOpen}>
          <DialogContent className="max-h-[85vh] overflow-y-auto">
            <DialogHeader>
              <DialogTitle>{intl.formatMessage(i18n.dictation)}</DialogTitle>
            </DialogHeader>
            <DictationSettings />
          </DialogContent>
        </Dialog>

        <Dialog
          open={previewingChip !== null}
          onOpenChange={(open) => {
            if (!open) setPreviewingChipId(null);
          }}
        >
          <DialogContent className="max-w-2xl">
            <DialogHeader>
              <DialogTitle className="font-mono text-sm tabular-nums">
                {previewingChip
                  ? intl.formatMessage(i18n.pastedTextPreviewTitle, {
                      lines: previewingChip.lineCount,
                      chars: previewingChip.charCount,
                    })
                  : ''}
              </DialogTitle>
            </DialogHeader>
            {previewingChip && (
              <div className="space-y-3">
                <pre
                  data-testid="pasted-text-preview-body"
                  className="max-h-[50vh] overflow-auto rounded-xl border border-border-primary bg-background-secondary p-3 font-mono text-xs leading-relaxed whitespace-pre-wrap break-words text-text-primary"
                >
                  {previewingChip.content}
                </pre>
                <div className="flex items-center justify-end gap-2">
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    className="h-7 rounded-lg text-xs"
                    onClick={() => setPreviewingChipId(null)}
                  >
                    {intl.formatMessage(i18n.closePreview)}
                  </Button>
                  <Button
                    type="button"
                    size="sm"
                    variant="secondary"
                    data-testid="expand-pasted-text-btn"
                    className="h-7 rounded-lg text-xs"
                    onClick={() => handleExpandPastedText(previewingChip)}
                  >
                    {intl.formatMessage(i18n.expandIntoEditor)}
                  </Button>
                </div>
              </div>
            )}
          </DialogContent>
        </Dialog>

        {!isBottomBarNarrow && (
          <span
            data-testid="chat-send-key-hint"
            className="hidden sm:inline-block shrink-0 font-mono text-xs leading-[1.45] text-text-secondary select-none"
          >
            {intl.formatMessage(
              sendKeyMode === 'ctrl_enter'
                ? isMac
                  ? i18n.sendHintCmdEnter
                  : i18n.sendHintCtrlEnter
                : i18n.sendHintEnter
            )}
          </span>
        )}

        {/* Keep Stop available while a response runs, including with an unsent draft. */}
        {isSubmissionBusy && (
          <Button
            type="button"
            onClick={handleStop}
            size="sm"
            shape="round"
            variant="ghost"
            aria-label={intl.formatMessage(i18n.stop)}
            className="bg-background-tertiary text-text-primary hover:bg-background-tertiary/70"
          >
            <Stop />
          </Button>
        )}
        {(!isSubmissionBusy || hasSubmittableContent) && (
          <Tooltip>
            <TooltipTrigger asChild>
              <span className="ml-auto shrink-0">
                <Button
                  type="button"
                  size="sm"
                  shape="round"
                  variant="ghost"
                  disabled={isSubmitButtonDisabled}
                  aria-label={intl.formatMessage(i18n.send)}
                  onClick={onFormSubmit}
                  className={cn(
                    'transition-colors',
                    isSubmitButtonDisabled
                      ? 'bg-background-tertiary text-text-tertiary cursor-not-allowed'
                      : 'bg-background-inverse text-text-inverse hover:!bg-accent hover:!text-accent-contrast hover:cursor-pointer'
                  )}
                >
                  <ArrowUp className="w-4 h-4" strokeWidth={2.25} />
                </Button>
              </span>
            </TooltipTrigger>
            <TooltipContent>
              <p>{getSubmitButtonTooltip()}</p>
            </TooltipContent>
          </Tooltip>
        )}
        <MentionPopover
          ref={mentionPopoverRef}
          isOpen={mentionPopover.isOpen}
          isSlashCommand={mentionPopover.isSlashCommand}
          onClose={() => setMentionPopover((prev) => ({ ...prev, isOpen: false }))}
          onSelect={handleMentionItemSelect}
          position={mentionPopover.position}
          query={mentionPopover.query}
          selectedIndex={mentionPopover.selectedIndex}
          onSelectedIndexChange={(index) =>
            setMentionPopover((prev) => ({ ...prev, selectedIndex: index }))
          }
          workingDir={currentWorkingDir}
          sessionId={sessionId}
        />
      </div>
    </div>
  );
}
