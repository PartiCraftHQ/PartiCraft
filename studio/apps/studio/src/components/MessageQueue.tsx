import React, { useRef, useState } from 'react';
import {
  ChevronDown,
  ChevronUp,
  GripVertical,
  ListOrdered,
  Pencil,
  Send,
  X,
} from 'lucide-react';
import { Button } from './ui/button';
import { HintTooltip } from './ui/Tooltip';
import { ImageData } from '../types/message';
import { getTextDirection } from '../utils/textDirection';
import { defineMessages, useIntl } from '../i18n';
import { messageAttachments } from '../utils/messageAttachments';
import {
  legacyReferencePresentation,
  restoreMessageAttachments,
} from '../utils/referenceAttachments';
import { MessageAttachmentCards } from './MessageAttachmentCards';

const i18n = defineMessages({
  paused: {
    id: 'messageQueue.paused',
    defaultMessage: 'Paused',
  },
  sendNow: {
    id: 'messageQueue.sendNow',
    defaultMessage: 'Send now',
  },
  steerCurrentTurn: {
    id: 'messageQueue.steerCurrentTurn',
    defaultMessage: 'Apply this instruction to the current turn',
  },
  expandQueue: {
    id: 'messageQueue.expandQueue',
    defaultMessage: 'Expand queue',
  },
  messageQueue: {
    id: 'messageQueue.messageQueue',
    defaultMessage: 'Message Queue',
  },
  clearAll: {
    id: 'messageQueue.clearAll',
    defaultMessage: 'Clear All',
  },
  collapseQueue: {
    id: 'messageQueue.collapseQueue',
    defaultMessage: 'Collapse queue',
  },
  save: {
    id: 'messageQueue.save',
    defaultMessage: 'Save',
  },
  cancel: {
    id: 'messageQueue.cancel',
    defaultMessage: 'Cancel',
  },
  clickToEdit: {
    id: 'messageQueue.clickToEdit',
    defaultMessage: '{content} (Click to edit)',
  },
  editMessage: {
    id: 'messageQueue.editMessage',
    defaultMessage: 'Edit message',
  },
  cannotSendWhileEditing: {
    id: 'messageQueue.cannotSendWhileEditing',
    defaultMessage: 'Cannot send while editing',
  },
  stopAndSend: {
    id: 'messageQueue.stopAndSend',
    defaultMessage: 'Stop current processing and send this message now',
  },
  removeFromQueue: {
    id: 'messageQueue.removeFromQueue',
    defaultMessage: 'Remove this message from queue',
  },
});

export interface QueuedMessage {
  id: string;
  content: string;
  timestamp: number;
  images: ImageData[];
  attachmentPaths?: string[];
}

interface MessageQueueProps {
  queuedMessages: QueuedMessage[];
  onRemoveMessage: (id: string) => void;
  onClearQueue: () => void;
  onStopAndSend?: (messageId: string) => void;
  onEditMessage?: (messageId: string, newContent: string) => void;
  onTriggerQueueProcessing?: () => void;
  editingMessageIdRef?: React.MutableRefObject<string | null>;
  onReorderMessages?: (reorderedMessages: QueuedMessage[]) => void;
  sendingMessageIds?: ReadonlySet<string>;
  className?: string;
  isPaused?: boolean;
  canSteer?: boolean;
}

export const MessageQueue: React.FC<MessageQueueProps> = ({
  queuedMessages,
  onRemoveMessage,
  onClearQueue,
  onStopAndSend,
  onEditMessage,
  onTriggerQueueProcessing,
  editingMessageIdRef,
  onReorderMessages,
  sendingMessageIds,
  className = '',
  isPaused = false,
  canSteer = false,
}) => {
  const intl = useIntl();
  const [isExpanded, setIsExpanded] = useState(true);
  const [draggedItem, setDraggedItem] = useState<string | null>(null);
  const [dragOverItem, setDragOverItem] = useState<string | null>(null);
  const [editingMessage, setEditingMessage] = useState<string | null>(null);
  const [editContent, setEditContent] = useState<string>('');
  const onTriggerQueueProcessingRef = useRef(onTriggerQueueProcessing);
  onTriggerQueueProcessingRef.current = onTriggerQueueProcessing;
  const isSendingMessage = (messageId: string) => sendingMessageIds?.has(messageId) ?? false;

  if (queuedMessages.length === 0) {
    return null;
  }

  const handleDragStart = (e: React.DragEvent, messageId: string) => {
    if (isSendingMessage(messageId)) {
      e.preventDefault();
      return;
    }
    setDraggedItem(messageId);
    e.dataTransfer.effectAllowed = 'move';
    e.dataTransfer.setData('text/html', messageId);
  };

  const handleDragOver = (e: React.DragEvent, messageId: string) => {
    if (isSendingMessage(messageId)) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = 'move';
    setDragOverItem(messageId);
  };

  const handleDragLeave = () => {
    setDragOverItem(null);
  };

  const handleDrop = (e: React.DragEvent, targetMessageId: string) => {
    e.preventDefault();
    if (!draggedItem || !onReorderMessages || isSendingMessage(targetMessageId)) return;

    const draggedIndex = queuedMessages.findIndex((msg) => msg.id === draggedItem);
    const targetIndex = queuedMessages.findIndex((msg) => msg.id === targetMessageId);
    if (draggedIndex === -1 || targetIndex === -1 || draggedIndex === targetIndex) {
      setDraggedItem(null);
      setDragOverItem(null);
      return;
    }

    const newMessages = [...queuedMessages];
    const [removed] = newMessages.splice(draggedIndex, 1);
    newMessages.splice(targetIndex, 0, removed);
    onReorderMessages(newMessages);
    setDraggedItem(null);
    setDragOverItem(null);
  };

  const handleDragEnd = () => {
    setDraggedItem(null);
    setDragOverItem(null);
  };

  const startEditing = (messageId: string, body: string) => {
    if (isSendingMessage(messageId)) return;
    setEditingMessage(messageId);
    if (editingMessageIdRef) editingMessageIdRef.current = messageId;
    setEditContent(body);
  };

  const nextMessage = queuedMessages[0];
  const nextAttachments = messageAttachments(nextMessage.content);
  const nextPresentation = legacyReferencePresentation(nextAttachments.body);
  const nextMessageIsSending = isSendingMessage(nextMessage.id);
  const hasSendingMessages = queuedMessages.some((message) => isSendingMessage(message.id));

  if (!isExpanded) {
    return (
      <div
        data-testid="message-queue"
        className={`relative bg-background-secondary/40 ${className}`}
      >
        <div
          className="flex cursor-pointer items-center justify-between gap-2.5 px-3.5 py-2 transition-colors hover:bg-background-secondary/70"
          onClick={() => setIsExpanded(true)}
        >
          <div className="flex min-w-0 flex-1 items-center gap-2">
            <ListOrdered
              className="h-3.5 w-3.5 shrink-0 text-text-secondary"
              strokeWidth={1.75}
              aria-hidden="true"
            />
            <span className="shrink-0 text-xs font-medium text-text-primary tabular-nums">
              {intl.formatMessage(i18n.messageQueue)} · {queuedMessages.length}
            </span>
            {isPaused && (
              <span
                data-testid="message-queue-paused"
                className="shrink-0 rounded-full bg-background-warning/15 px-2 py-0.5 text-xs leading-[1.45] font-medium text-text-warning"
              >
                {intl.formatMessage(i18n.paused)}
              </span>
            )}
            <HintTooltip content={nextPresentation.body} side="top">
              <p
                dir={getTextDirection(nextPresentation.body) ?? undefined}
                className="min-w-0 flex-1 truncate text-xs leading-[1.45] text-text-secondary"
              >
                {nextPresentation.body}
              </p>
            </HintTooltip>
          </div>

          <div className="flex shrink-0 items-center gap-1">
            {onStopAndSend && (
              <HintTooltip
                content={intl.formatMessage(canSteer ? i18n.steerCurrentTurn : i18n.stopAndSend)}
                side="top"
              >
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  onClick={(e) => {
                    e.stopPropagation();
                    if (nextMessageIsSending) return;
                    onStopAndSend(nextMessage.id);
                  }}
                  disabled={nextMessageIsSending}
                  aria-label={intl.formatMessage(canSteer ? i18n.steerCurrentTurn : i18n.stopAndSend)}
                  className="h-6 w-6 rounded-md p-0 text-text-secondary hover:bg-background-tertiary hover:text-text-primary"
                >
                  <Send className="h-3 w-3" strokeWidth={1.75} />
                </Button>
              </HintTooltip>
            )}
            <HintTooltip content={intl.formatMessage(i18n.expandQueue)} side="top">
              <Button
                type="button"
                variant="ghost"
                size="sm"
                aria-label={intl.formatMessage(i18n.expandQueue)}
                className="h-6 w-6 rounded-md p-0 text-text-secondary hover:bg-background-tertiary hover:text-text-primary"
              >
                <ChevronDown className="h-3.5 w-3.5" strokeWidth={1.75} />
              </Button>
            </HintTooltip>
          </div>
        </div>
      </div>
    );
  }

  return (
    <div
      data-testid="message-queue"
      className={`relative bg-background-secondary/35 ${className}`}
    >
      <div className="flex items-center justify-between gap-2 px-3.5 py-2">
        <div className="flex min-w-0 items-center gap-2">
          <ListOrdered
            className="h-3.5 w-3.5 shrink-0 text-text-secondary"
            strokeWidth={1.75}
            aria-hidden="true"
          />
          <span className="text-xs font-medium text-text-secondary tabular-nums">
            {intl.formatMessage(i18n.messageQueue)} · {queuedMessages.length}
          </span>
          {isPaused && (
            <span
              data-testid="message-queue-paused"
              className="rounded-full bg-background-warning/15 px-2 py-0.5 text-xs leading-[1.45] font-medium text-text-warning"
            >
              {intl.formatMessage(i18n.paused)}
            </span>
          )}
        </div>

        <div className="flex shrink-0 items-center gap-1">
          {queuedMessages.length > 1 && (
            <Button
              type="button"
              variant="ghost"
              size="sm"
              onClick={onClearQueue}
              disabled={hasSendingMessages}
              className="h-6 rounded-md px-2 text-xs leading-[1.45] text-text-secondary hover:bg-background-danger/10 hover:text-text-danger"
            >
              {intl.formatMessage(i18n.clearAll)}
            </Button>
          )}
          <HintTooltip content={intl.formatMessage(i18n.collapseQueue)} side="top">
            <Button
              type="button"
              variant="ghost"
              size="sm"
              onClick={() => setIsExpanded(false)}
              aria-label={intl.formatMessage(i18n.collapseQueue)}
              className="h-6 w-6 rounded-md p-0 text-text-secondary hover:bg-background-tertiary hover:text-text-primary"
            >
              <ChevronUp className="h-3.5 w-3.5" strokeWidth={1.75} />
            </Button>
          </HintTooltip>
        </div>
      </div>

      <div className="max-h-56 divide-y divide-border-primary/40 overflow-y-auto border-t border-border-primary/40">
        {queuedMessages.map((message, index) => {
          const isSending = isSendingMessage(message.id);
          const isEditing = editingMessage === message.id;
          const attachments = messageAttachments(message.content);
          const presentation = legacyReferencePresentation(attachments.body);
          const isDragOver = dragOverItem === message.id && draggedItem !== message.id;

          return (
            <div
              key={message.id}
              data-testid="message-queue-item"
              draggable={Boolean(onReorderMessages && !isSending && !isEditing)}
              onDragStart={(e) => handleDragStart(e, message.id)}
              onDragOver={(e) => handleDragOver(e, message.id)}
              onDragLeave={handleDragLeave}
              onDrop={(e) => handleDrop(e, message.id)}
              onDragEnd={handleDragEnd}
              className={`group flex items-start gap-2 px-3.5 py-2 transition-colors hover:bg-background-tertiary/35 ${
                draggedItem === message.id ? 'opacity-50' : ''
              } ${isDragOver ? 'border-t-2 border-t-accent' : ''} ${
                isSending ? 'opacity-60' : ''
              }`}
            >
              <div className="flex shrink-0 items-center gap-1 pt-0.5">
                {onReorderMessages && !isSending && !isEditing && (
                  <GripVertical
                    className="h-3.5 w-3.5 cursor-grab text-text-tertiary transition-colors group-hover:text-text-secondary active:cursor-grabbing"
                    strokeWidth={1.75}
                    aria-hidden="true"
                  />
                )}
                <span className="w-4 text-center font-mono text-xs leading-[1.45] tabular-nums text-text-secondary">
                  {index + 1}
                </span>
              </div>

              <div className="min-w-0 flex-1">
                {isEditing ? (
                  <div className="space-y-1.5">
                    <textarea
                      value={editContent}
                      onChange={(e) => setEditContent(e.target.value)}
                      disabled={isSending}
                      dir={getTextDirection(editContent) ?? undefined}
                      className="w-full resize-none rounded-lg border border-border-primary bg-background-primary px-2.5 py-1.5 text-xs leading-relaxed text-text-primary outline-none focus:border-border-tertiary"
                      rows={Math.min(Math.max(Math.ceil(editContent.length / 60), 2), 4)}
                      autoFocus
                    />
                    <div className="flex items-center gap-1.5">
                      <Button
                        type="button"
                        variant="secondary"
                        size="sm"
                        disabled={isSending}
                        onClick={() => {
                          if (isSending) return;
                          if (onEditMessage) {
                            onEditMessage(
                              message.id,
                              restoreMessageAttachments(
                                editContent,
                                attachments.files,
                                presentation.references
                              )
                            );
                          }
                          setEditingMessage(null);
                          if (editingMessageIdRef) editingMessageIdRef.current = null;
                          if (onTriggerQueueProcessing) {
                            setTimeout(() => onTriggerQueueProcessingRef.current?.(), 100);
                          }
                          setEditContent('');
                        }}
                        className="h-6 rounded-md px-2.5 text-xs"
                      >
                        {intl.formatMessage(i18n.save)}
                      </Button>
                      <Button
                        type="button"
                        variant="ghost"
                        size="sm"
                        onClick={() => {
                          setEditingMessage(null);
                          if (editingMessageIdRef) editingMessageIdRef.current = null;
                          if (onTriggerQueueProcessing) {
                            setTimeout(() => onTriggerQueueProcessingRef.current?.(), 100);
                          }
                          setEditContent('');
                        }}
                        className="h-6 rounded-md px-2 text-xs text-text-secondary"
                      >
                        {intl.formatMessage(i18n.cancel)}
                      </Button>
                    </div>
                  </div>
                ) : (
                  <HintTooltip
                    content={intl.formatMessage(i18n.clickToEdit, { content: presentation.body })}
                    side="top"
                  >
                    <p
                      dir={getTextDirection(presentation.body) ?? undefined}
                      className={`truncate text-[13px] leading-snug text-text-primary ${
                        isSending ? 'cursor-not-allowed' : 'cursor-pointer'
                      }`}
                      onClick={() => startEditing(message.id, presentation.body)}
                    >
                      {presentation.body}
                    </p>
                  </HintTooltip>
                )}
                <MessageAttachmentCards
                  files={attachments.files}
                  references={presentation.references}
                />
              </div>

              {!isEditing && (
                <div className="flex shrink-0 items-center gap-0.5">
                  {onStopAndSend && (
                    <HintTooltip
                      content={intl.formatMessage(
                        canSteer ? i18n.steerCurrentTurn : i18n.stopAndSend
                      )}
                      side="top"
                    >
                      <Button
                        type="button"
                        variant="ghost"
                        size="sm"
                        onClick={() => onStopAndSend(message.id)}
                        disabled={isSending}
                        aria-label={intl.formatMessage(
                          canSteer ? i18n.steerCurrentTurn : i18n.stopAndSend
                        )}
                        className="h-6 w-6 rounded-md p-0 text-text-secondary hover:bg-background-tertiary hover:text-accent-strong"
                      >
                        <Send className="h-3 w-3" strokeWidth={1.75} />
                      </Button>
                    </HintTooltip>
                  )}
                  {onEditMessage && (
                    <HintTooltip content={intl.formatMessage(i18n.editMessage)} side="top">
                      <Button
                        type="button"
                        variant="ghost"
                        size="sm"
                        disabled={isSending}
                        onClick={() => startEditing(message.id, presentation.body)}
                        aria-label={intl.formatMessage(i18n.editMessage)}
                        className="h-6 w-6 rounded-md p-0 text-text-secondary hover:bg-background-tertiary hover:text-text-primary"
                      >
                        <Pencil className="h-3 w-3" strokeWidth={1.75} />
                      </Button>
                    </HintTooltip>
                  )}
                  <HintTooltip content={intl.formatMessage(i18n.removeFromQueue)} side="top">
                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      disabled={isSending}
                      onClick={() => onRemoveMessage(message.id)}
                      aria-label={intl.formatMessage(i18n.removeFromQueue)}
                      className="h-6 w-6 rounded-md p-0 text-text-tertiary hover:bg-background-danger/10 hover:text-text-danger"
                    >
                      <X className="h-3 w-3" strokeWidth={1.75} />
                    </Button>
                  </HintTooltip>
                </div>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
};

export default MessageQueue;
