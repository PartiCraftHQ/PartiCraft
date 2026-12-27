import { memo, useCallback, useEffect, useRef, useState } from 'react';
import ImagePreview from './ImagePreview';
import MarkdownContent from './MarkdownContent';
import {
  getTextAndImageContent,
  imageDataFromMessage,
  type ImageData,
  type Message,
} from '../types/message';
import MessageCopyLink from './MessageCopyLink';
import { HintTooltip } from './ui/Tooltip';
import { formatMessageTimestamp } from '../utils/timeUtils';
import { getTextDirection } from '../utils/textDirection';
import Close from './icons/Close';
import Edit from './icons/Edit';
import { Button } from './ui/button';
import { defineMessages, useIntl } from '../i18n';
import { messageAttachments } from '../utils/messageAttachments';
import {
  legacyReferencePresentation,
  restoreMessageAttachments,
} from '../utils/referenceAttachments';
import { stripGlobalInstructionsBlock } from '../utils/stripMarkdown';
import { MessageAttachmentCards } from './MessageAttachmentCards';

const i18n = defineMessages({
  editPlaceholder: {
    id: 'userMessage.editPlaceholder',
    defaultMessage: 'Edit your message...',
  },
  editAriaLabel: {
    id: 'userMessage.editAriaLabel',
    defaultMessage: 'Edit message content',
  },
  emptyError: {
    id: 'userMessage.emptyError',
    defaultMessage: 'Message cannot be empty',
  },
  cancel: {
    id: 'userMessage.cancel',
    defaultMessage: 'Cancel',
  },
  cancelAriaLabel: {
    id: 'userMessage.cancelAriaLabel',
    defaultMessage: 'Cancel editing',
  },
  editInPlace: {
    id: 'userMessage.editInPlace',
    defaultMessage: 'Edit in Place',
  },
  editInPlaceAriaLabel: {
    id: 'userMessage.editInPlaceAriaLabel',
    defaultMessage: 'Edit message in place',
  },
  editInPlaceTitle: {
    id: 'userMessage.editInPlaceTitle',
    defaultMessage: 'Update the message in this session',
  },
  forkSession: {
    id: 'userMessage.forkSession',
    defaultMessage: 'Fork Session',
  },
  forkSessionAriaLabel: {
    id: 'userMessage.forkSessionAriaLabel',
    defaultMessage: 'Fork session with edited message',
  },
  forkSessionTitle: {
    id: 'userMessage.forkSessionTitle',
    defaultMessage: 'Create a new session with the edited message',
  },
  editButton: {
    id: 'userMessage.editButton',
    defaultMessage: 'Edit',
  },
  editMessageAriaLabel: {
    id: 'userMessage.editMessageAriaLabel',
    defaultMessage: 'Edit message: {preview}',
  },
  editMessageTitle: {
    id: 'userMessage.editMessageTitle',
    defaultMessage: 'Edit & resend',
  },
  removeImageFromEdit: {
    id: 'userMessage.removeImageFromEdit',
    defaultMessage: 'Remove image from message',
  },
  editImagesHeading: {
    id: 'userMessage.editImagesHeading',
    defaultMessage: 'Attached images:',
  },
  steerAccepted: {
    id: 'userMessage.steerAccepted',
    defaultMessage: 'Received. Waiting for a safe point to apply.',
  },
  steerApplied: {
    id: 'userMessage.steerApplied',
    defaultMessage: 'Applied to this turn',
  },
  steerNotApplied: {
    id: 'userMessage.steerNotApplied',
    defaultMessage: 'Turn ended before this instruction was applied',
  },
});

interface UserMessageProps {
  message: Message;
  onMessageUpdate?: (
    messageId: string,
    newContent: string,
    editType: 'fork' | 'edit',
    retainedImages: ImageData[]
  ) => void;
}

function UserMessage({ message, onMessageUpdate }: UserMessageProps) {
  const intl = useIntl();
  const contentRef = useRef<HTMLDivElement | null>(null);
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const [isEditing, setIsEditing] = useState(false);
  const [editContent, setEditContent] = useState('');
  const [error, setError] = useState<string | null>(null);

  const { textContent: rawTextContent, imagePaths } = getTextAndImageContent(message);
  const textContent = stripGlobalInstructionsBlock(rawTextContent);
  const presentation = messageAttachments(textContent);
  const referencePresentation = legacyReferencePresentation(presentation.body);
  const timestamp = formatMessageTimestamp(message.created);
  const steerLabel = {
    accepted: i18n.steerAccepted,
    applied: i18n.steerApplied,
    notApplied: i18n.steerNotApplied,
  }[message.metadata.steerStatus ?? (message.metadata.steer ? 'applied' : 'accepted')];
  const messageDir = getTextDirection(textContent) ?? undefined;
  const editDir = getTextDirection(editContent) ?? undefined;

  const messageImages: ImageData[] = imageDataFromMessage(message);

  const [removedImageIndices, setRemovedImageIndices] = useState<Set<number>>(new Set());

  useEffect(() => {
    if (!isEditing) {
      setEditContent(referencePresentation.body);
    }
  }, [message.content, textContent, message.id, isEditing]);

  const initializeEditMode = useCallback(() => {
    setEditContent(referencePresentation.body);
    setError(null);
    setRemovedImageIndices(new Set());
  }, [referencePresentation.body]);

  const handleRemoveImage = useCallback((index: number) => {
    setRemovedImageIndices((prev) => {
      const next = new Set(prev);
      next.add(index);
      return next;
    });
  }, []);

  const handleEditClick = useCallback(() => {
    const newEditingState = !isEditing;
    setIsEditing(newEditingState);

    if (newEditingState) {
      initializeEditMode();
      window.electron.logInfo(`Edit interface shown for message: ${message.id}`);

      setTimeout(() => {
        if (textareaRef.current) {
          textareaRef.current.focus();
          textareaRef.current.setSelectionRange(
            textareaRef.current.value.length,
            textareaRef.current.value.length
          );
        }
      }, 50);
    }

    window.electron.logInfo(`Edit state toggled: ${newEditingState} for message: ${message.id}`);
  }, [isEditing, initializeEditMode, message.id]);

  const handleContentChange = useCallback((e: React.ChangeEvent<HTMLTextAreaElement>) => {
    const newContent = e.target.value;
    setEditContent(newContent);
    setError(null);
  }, []);

  const handleSave = useCallback(
    (editType: 'fork' | 'edit') => {
      const retainedImages = messageImages.filter((_, index) => !removedImageIndices.has(index));

      if (
        editContent.trim().length === 0 &&
        retainedImages.length === 0 &&
        !presentation.files.length &&
        !referencePresentation.references.length
      ) {
        setError(intl.formatMessage(i18n.emptyError));
        return;
      }

      setIsEditing(false);
      // An unchanged in-place edit is a deliberate restart from this message.

      if (onMessageUpdate && message.id) {
        onMessageUpdate(
          message.id,
          restoreMessageAttachments(
            editContent,
            presentation.files,
            referencePresentation.references
          ),
          editType,
          retainedImages
        );
      }
    },
    [
      editContent,
      textContent,
      onMessageUpdate,
      message.id,
      intl,
      messageImages,
      removedImageIndices,
    ]
  );

  const handleCancel = useCallback(() => {
    window.electron.logInfo('Cancel clicked - reverting to original content');
    setIsEditing(false);
    setEditContent(textContent);
    setError(null);
  }, [textContent]);

  const handleKeyDown = useCallback(
    (e: React.KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault();
        handleCancel();
      } else if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) {
        e.preventDefault();
        handleSave('fork');
      }
    },
    [handleCancel, handleSave]
  );

  useEffect(() => {
    if (textareaRef.current && isEditing) {
      textareaRef.current.style.height = 'auto';
      textareaRef.current.style.height = `${Math.min(textareaRef.current.scrollHeight, 200)}px`;
    }
  }, [editContent, isEditing]);

  return (
    <div className="w-full mt-[16px] opacity-0 animate-[appear_150ms_ease-in_forwards]">
      <div className="flex flex-col group">
        {isEditing ? (
          <div className="w-full max-w-4xl mx-auto text-text-primary rounded-[20px] bg-surface-raised shadow-md p-3.5 my-2 transition-colors duration-150">
            <textarea
              ref={textareaRef}
              dir={editDir}
              value={editContent}
              onChange={handleContentChange}
              onKeyDown={handleKeyDown}
              className="w-full resize-none bg-transparent text-text-primary placeholder:text-text-secondary border-0 rounded-lg focus:outline-none focus:ring-0 transition-all duration-200"
              style={{
                minHeight: '120px',
                maxHeight: '300px',
                padding: '8px 10px',
                fontFamily: 'inherit',
                fontSize: 'var(--pc-chat-font-size, 14px)',
                lineHeight: 1.68,
                wordBreak: 'break-word',
                overflowWrap: 'break-word',
              }}
              placeholder={intl.formatMessage(i18n.editPlaceholder)}
              aria-label={intl.formatMessage(i18n.editAriaLabel)}
              aria-describedby={error ? `error-${message.id}` : undefined}
            />
            <MessageAttachmentCards
              files={presentation.files}
              references={referencePresentation.references}
            />
            {messageImages.length > 0 && (
              <div className="mt-3">
                <p className="text-xs text-text-secondary mb-2">
                  {intl.formatMessage(i18n.editImagesHeading)}
                </p>
                <div className="flex flex-wrap gap-2">
                  {messageImages.map((img, index) => {
                    if (removedImageIndices.has(index)) return null;
                    const dataUrl = `data:${img.mimeType};base64,${img.data}`;
                    return (
                      <div key={index} className="relative group/image">
                        <ImagePreview src={dataUrl} />
                        <button
                          onClick={() => handleRemoveImage(index)}
                          className="absolute -top-1.5 -right-1.5 bg-text-primary text-background-primary rounded-full p-0.5 shadow-sm transition-opacity hover:cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent"
                          aria-label={intl.formatMessage(i18n.removeImageFromEdit)}
                        >
                          <Close className="h-3 w-3" />
                        </button>
                      </div>
                    );
                  })}
                </div>
              </div>
            )}
            {error && (
              <div
                id={`error-${message.id}`}
                className="text-text-danger text-xs mt-2 mb-2"
                role="alert"
                aria-live="polite"
              >
                {error}
              </div>
            )}
            <div className="flex justify-end items-center mt-3 pt-2.5 border-t border-border-primary/70">
              <div className="flex gap-2.5">
                <Button
                  onClick={handleCancel}
                  variant="ghost"
                  aria-label={intl.formatMessage(i18n.cancelAriaLabel)}
                >
                  {intl.formatMessage(i18n.cancel)}
                </Button>
                <HintTooltip content={intl.formatMessage(i18n.editInPlaceTitle)} side="top">
                  <Button
                    onClick={() => handleSave('edit')}
                    variant="secondary"
                    aria-label={intl.formatMessage(i18n.editInPlaceAriaLabel)}
                  >
                    {intl.formatMessage(i18n.editInPlace)}
                  </Button>
                </HintTooltip>
                <HintTooltip content={intl.formatMessage(i18n.forkSessionTitle)} side="top">
                  <Button
                    onClick={() => handleSave('fork')}
                    aria-label={intl.formatMessage(i18n.forkSessionAriaLabel)}
                  >
                    {intl.formatMessage(i18n.forkSession)}
                  </Button>
                </HintTooltip>
              </div>
            </div>
          </div>
        ) : (
          <div className="message flex justify-end w-full">
            <div className="flex-col max-w-[85%] w-fit">
              <div className="flex flex-col group">
                {textContent.trim() && (
                  <div
                    className="user-message-bubble flex bg-text-primary text-background-primary rounded-[20px] rounded-br-[6px] py-2.5 px-4"
                    dir={messageDir}
                  >
                    <div ref={contentRef}>
                      <MarkdownContent
                        content={referencePresentation.body}
                        className="!text-inherit prose-a:!text-inherit prose-headings:!text-inherit prose-strong:!text-inherit prose-em:!text-inherit prose-li:!text-inherit prose-p:!text-inherit user-message"
                      />
                      <MessageAttachmentCards
                        files={presentation.files}
                        references={referencePresentation.references}
                      />
                    </div>
                  </div>
                )}

                {imagePaths.length > 0 && (
                  <div className="flex flex-wrap gap-2 mt-2">
                    {imagePaths.map((imagePath, index) => (
                      <ImagePreview key={index} src={imagePath} />
                    ))}
                  </div>
                )}

                {message.metadata.steer && (
                  <div role="status" className="pt-1 text-right text-xs text-text-secondary">
                    {intl.formatMessage(steerLabel)}
                  </div>
                )}
                <div className="relative flex h-[26px] items-center justify-end text-right">
                  <div className="font-mono text-xs text-text-tertiary transition-opacity duration-150 group-hover:opacity-0 group-focus-within:opacity-0">
                    {timestamp}
                  </div>
                  <div className="absolute right-0 flex items-center gap-1 opacity-0 transition-opacity duration-150 group-hover:opacity-100 group-focus-within:opacity-100 focus-within:opacity-100">
                    <HintTooltip content={intl.formatMessage(i18n.editMessageTitle)} side="top">
                      <button
                        onClick={handleEditClick}
                        onKeyDown={(e) => {
                          if (e.key === 'Enter' || e.key === ' ') {
                            e.preventDefault();
                            handleEditClick();
                          }
                        }}
                        className="flex h-6 w-6 items-center justify-center rounded-md text-xs text-text-secondary hover:cursor-pointer hover:bg-background-secondary hover:text-text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent"
                        aria-label={intl.formatMessage(i18n.editMessageAriaLabel, {
                          preview: `${textContent.substring(0, 50)}${textContent.length > 50 ? '...' : ''}`,
                        })}
                        aria-expanded={isEditing}
                      >
                        <Edit className="h-3.5 w-3.5" />
                      </button>
                    </HintTooltip>
                    <MessageCopyLink text={textContent} contentRef={contentRef} iconOnly />
                  </div>
                </div>
              </div>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}

export default memo(UserMessage);
