import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent,
} from 'react';
import { flushSync } from 'react-dom';
import { ChevronDown, Copy, Download, Edit2, LoaderCircle } from 'lucide-react';
import { toast } from 'react-toastify';
import { ArchiveExportDialog } from '../projects/ArchiveExportDialog';
import { AppEvents } from '../constants/events';
import { defineMessages, useIntl } from '../i18n';
import { acpExportSession, acpForkSession, acpRenameSession } from '../acp/sessions';
import { getSessionDisplayName } from '../sessions';
import type { Session } from '../types/session';
import { errorMessage } from '../utils/conversionUtils';
import { cn } from '../utils';
import { Button } from './ui/button';
import { HintTooltip } from './ui/Tooltip';
import { Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle } from './ui/dialog';
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from './ui/dropdown-menu';

const i18n = defineMessages({
  actionsLabel: {
    id: 'sessionActionsHeader.actionsLabel',
    defaultMessage: 'Session actions',
  },
  renameSession: {
    id: 'sessionActionsHeader.renameSession',
    defaultMessage: 'Rename session',
  },
  duplicateSession: {
    id: 'sessionActionsHeader.duplicateSession',
    defaultMessage: 'Duplicate session',
  },
  exportSession: {
    id: 'sessionActionsHeader.exportSession',
    defaultMessage: 'Export conversation',
  },
  renameTitle: {
    id: 'sessionActionsHeader.renameTitle',
    defaultMessage: 'Rename Session',
  },
  renamePlaceholder: {
    id: 'sessionActionsHeader.renamePlaceholder',
    defaultMessage: 'Enter session name',
  },
  cancel: {
    id: 'sessionActionsHeader.cancel',
    defaultMessage: 'Cancel',
  },
  save: {
    id: 'sessionActionsHeader.save',
    defaultMessage: 'Save',
  },
  saving: {
    id: 'sessionActionsHeader.saving',
    defaultMessage: 'Saving...',
  },
  renamed: {
    id: 'sessionActionsHeader.renamed',
    defaultMessage: 'Session renamed',
  },
  renameFailed: {
    id: 'sessionActionsHeader.renameFailed',
    defaultMessage: 'Failed to rename session: {error}',
  },
  duplicated: {
    id: 'sessionActionsHeader.duplicated',
    defaultMessage: 'Session duplicated',
  },
  duplicateFailed: {
    id: 'sessionActionsHeader.duplicateFailed',
    defaultMessage: 'Failed to duplicate session: {error}',
  },
  exported: {
    id: 'sessionActionsHeader.exported',
    defaultMessage: 'Conversation exported',
  },
  exportFailed: {
    id: 'sessionActionsHeader.exportFailed',
    defaultMessage: 'Failed to export conversation: {error}',
  },
});

interface SessionActionsHeaderProps {
  session?: Session;
  active?: boolean;
  onSessionChange: (updater: (session: Session) => Session) => void;
  className?: string;
}

function visualLength(text: string): number {
  let units = 0;
  for (const ch of text) {
    units += /[\u2E80-\u9FFF\uF900-\uFAFF\uFF00-\uFFEF]/.test(ch) ? 2 : 1;
  }
  return units;
}

function truncateVisual(text: string, maxUnits: number): string {
  if (visualLength(text) <= maxUnits) return text;
  let units = 0;
  let out = '';
  for (const ch of text) {
    const w = /[\u2E80-\u9FFF\uF900-\uFAFF\uFF00-\uFFEF]/.test(ch) ? 2 : 1;
    if (units + w > maxUnits - 1) break;
    out += ch;
    units += w;
  }
  return `${out.trimEnd()}…`;
}

/** Produce a concise top-bar short title while preserving full title in tooltip and rename input. */
export function formatShortSessionTitle(fullTitle: string): string {
  const normalized = fullTitle.replace(/\s+/g, ' ').trim();
  if (!normalized) return '';

  const stripped = normalized
    .replace(/^(?:请帮我|请给我|麻烦帮我|帮我|帮忙|麻烦|请你|请|please\s+help\s+me\s+|please\s+|help\s+me\s+)/i, '')
    .trim();
  const base = stripped.length >= 4 ? stripped : normalized;

  const maxUnits = 44;
  if (visualLength(base) <= maxUnits) {
    return base;
  }

  const clauseMatch = base.match(/^([^，,。！？!?;；\n]+)[，,。！？!?;；]/);
  if (clauseMatch) {
    const clause = clauseMatch[1].trim();
    const clauseLen = visualLength(clause);
    if (clauseLen >= 8 && clauseLen <= maxUnits) {
      return clause;
    }
  }

  return truncateVisual(base, maxUnits);
}

function sanitizeFilename(name: string): string {
  const cleaned = name
    .replace(/[<>:"/\\|?*\x00-\x1F]+/g, '-')
    .replace(/\s+/g, ' ')
    .trim()
    .slice(0, 64);
  return cleaned || 'conversation';
}

function extractMessageText(message: Record<string, unknown>): string {
  const content = message.content;
  if (typeof content === 'string') return content.trim();
  if (!Array.isArray(content)) return '';

  const parts: string[] = [];
  for (const block of content) {
    if (!block || typeof block !== 'object') continue;
    const item = block as Record<string, unknown>;
    if (typeof item.text === 'string' && item.text.trim()) {
      parts.push(item.text.trim());
    } else if (item.type === 'toolRequest' && item.toolCall && typeof item.toolCall === 'object') {
      const tc = item.toolCall as Record<string, unknown>;
      const val = tc.value && typeof tc.value === 'object' ? (tc.value as Record<string, unknown>) : tc;
      const toolName = typeof val.name === 'string' ? val.name : 'tool';
      parts.push(`> [Tool] \`${toolName}\``);
    }
  }
  return parts.join('\n\n').trim();
}

function formatExportedConversationMarkdown(rawJson: string, fallbackTitle: string): string {
  let parsed: Record<string, unknown> | null = null;
  try {
    const value = JSON.parse(rawJson) as unknown;
    if (value && typeof value === 'object' && !Array.isArray(value)) {
      parsed = value as Record<string, unknown>;
    }
  } catch {
    return rawJson;
  }

  if (!parsed) return rawJson;

  const title =
    (typeof parsed.name === 'string' && parsed.name.trim()) ||
    (typeof parsed.title === 'string' && parsed.title.trim()) ||
    fallbackTitle;
  const sessionId = typeof parsed.id === 'string' ? parsed.id : '';
  const workingDir = typeof parsed.working_dir === 'string' ? parsed.working_dir : '';
  const exportedAt = new Date().toISOString();

  const lines: string[] = [`# ${title}`, ''];
  if (sessionId) lines.push(`- Session ID: \`${sessionId}\``);
  if (workingDir) lines.push(`- Workspace: \`${workingDir}\``);
  lines.push(`- Exported: ${exportedAt}`, '', '---', '');

  const conversation = Array.isArray(parsed.conversation)
    ? parsed.conversation
    : Array.isArray(parsed.messages)
      ? parsed.messages
      : [];

  for (const entry of conversation) {
    if (!entry || typeof entry !== 'object') continue;
    const msg = entry as Record<string, unknown>;
    const roleRaw = typeof msg.role === 'string' ? msg.role.toLowerCase() : 'assistant';
    const text = extractMessageText(msg);
    if (!text) continue;
    const roleHeading =
      roleRaw === 'user' ? '## User' : roleRaw === 'assistant' ? '## Assistant' : `## ${roleRaw}`;
    lines.push(roleHeading, '', text, '');
  }

  return lines.join('\n');
}

export default function SessionActionsHeader({
  session,
  active = true,
  onSessionChange,
  className,
}: SessionActionsHeaderProps) {
  const intl = useIntl();
  const [isRenameOpen, setIsRenameOpen] = useState(false);
  const headerRef = useRef<HTMLDivElement>(null);
  const renameRequestedRef = useRef(false);
  const [renamePlacement, setRenamePlacement] = useState({ left: 16, top: 64, width: 320 });
  const [renameValue, setRenameValue] = useState('');
  const [isRenaming, setIsRenaming] = useState(false);
  const [isDuplicating, setIsDuplicating] = useState(false);
  const [archiveOpen, setArchiveOpen] = useState(false);
  useEffect(() => {
    if (!active || !session) {
      setArchiveOpen(false);
      return;
    }
    return window.electron?.projects?.onArchiveAction?.((action) => {
      if (action === 'exportConversation') setArchiveOpen(true);
    });
  }, [active, session]);
  const [isExporting, setIsExporting] = useState(false);

  const title = useMemo(() => (session ? getSessionDisplayName(session) : ''), [session]);
  const shortTitle = useMemo(() => formatShortSessionTitle(title) || title, [title]);

  useEffect(() => {
    if (session && isRenameOpen) {
      setRenameValue(getSessionDisplayName(session));
    }
  }, [isRenameOpen, session]);

  useEffect(() => {
    if (!active) setIsRenameOpen(false);
  }, [active]);

  useLayoutEffect(() => {
    if (!isRenameOpen) return;
    const header = headerRef.current;
    const pane = header?.parentElement;
    if (!header || !pane) return;
    const place = () => {
      const rect = pane.getBoundingClientRect();
      const anchor = header.getBoundingClientRect();
      if (rect.width <= 0) return;
      const width = Math.max(0, Math.min(448, rect.width - 32));
      setRenamePlacement({
        left: rect.left + (rect.width - width) / 2,
        top: Math.max(rect.top + 16, Math.min(anchor.bottom + 8, window.innerHeight - 220)),
        width,
      });
    };
    place();
    const observer = new ResizeObserver(place);
    observer.observe(pane);
    window.addEventListener('resize', place);
    return () => {
      observer.disconnect();
      window.removeEventListener('resize', place);
    };
  }, [isRenameOpen]);

  const handleRename = useCallback(async () => {
    if (!session || isRenaming) return;

    const trimmedName = renameValue.trim();
    if (!trimmedName) return;

    if (trimmedName === session.name) {
      setIsRenameOpen(false);
      return;
    }

    setIsRenaming(true);
    try {
      await acpRenameSession(session.id, trimmedName);
      flushSync(() => setIsRenameOpen(false));
      document.body.style.removeProperty('pointer-events');
      onSessionChange((current) => ({ ...current, name: trimmedName, user_set_name: true }));
      window.dispatchEvent(
        new CustomEvent(AppEvents.SESSION_RENAMED, {
          detail: { sessionId: session.id, newName: trimmedName, userInitiated: true },
        })
      );
      toast.success(intl.formatMessage(i18n.renamed));
    } catch (error) {
      toast.error(
        intl.formatMessage(i18n.renameFailed, {
          error: errorMessage(error, 'Unknown error'),
        })
      );
    } finally {
      setIsRenaming(false);
    }
  }, [intl, isRenaming, onSessionChange, renameValue, session]);

  const handleDuplicate = useCallback(async () => {
    if (!session || isDuplicating) return;

    setIsDuplicating(true);
    try {
      await acpForkSession(session.id);
      window.dispatchEvent(new CustomEvent(AppEvents.SESSION_CREATED));
      toast.success(intl.formatMessage(i18n.duplicated));
    } catch (error) {
      toast.error(
        intl.formatMessage(i18n.duplicateFailed, {
          error: errorMessage(error, 'Unknown error'),
        })
      );
    } finally {
      setIsDuplicating(false);
    }
  }, [intl, isDuplicating, session]);

  const handleExport = useCallback(async () => {
    if (!session || isExporting) return;

    setIsExporting(true);
    try {
      const rawJson = await acpExportSession(session.id);
      const baseName = sanitizeFilename(shortTitle || session.id);
      if (typeof window.electron?.showSaveDialog !== 'function') {
        const markdown = formatExportedConversationMarkdown(rawJson, title);
        const blob = new Blob([markdown], { type: 'text/markdown;charset=utf-8' });
        const url = URL.createObjectURL(blob);
        const link = document.createElement('a');
        link.href = url;
        link.download = `${baseName}.md`;
        document.body.appendChild(link);
        link.click();
        document.body.removeChild(link);
        URL.revokeObjectURL(url);
        toast.success(intl.formatMessage(i18n.exported));
        return;
      }
      const dialog = await window.electron.showSaveDialog({
        title: intl.formatMessage(i18n.exportSession),
        defaultPath: `${baseName}.md`,
        filters: [
          { name: 'Markdown', extensions: ['md'] },
          { name: 'JSON', extensions: ['json'] },
        ],
      });
      if (!dialog || dialog.canceled || !dialog.filePath) {
        return;
      }

      const targetPath = dialog.filePath;
      let outputText: string;
      if (targetPath.toLowerCase().endsWith('.json')) {
        try {
          outputText = JSON.stringify(JSON.parse(rawJson), null, 2);
        } catch {
          outputText = rawJson;
        }
      } else {
        outputText = formatExportedConversationMarkdown(rawJson, title);
      }

      const bytes = new TextEncoder().encode(outputText);
      const writeResult = await window.electron?.writeBinaryFile?.(targetPath, bytes);
      if (writeResult === false) {
        throw new Error('Failed to write file');
      }
      toast.success(intl.formatMessage(i18n.exported));
    } catch (error) {
      toast.error(
        intl.formatMessage(i18n.exportFailed, {
          error: errorMessage(error, 'Unknown error'),
        })
      );
    } finally {
      setIsExporting(false);
    }
  }, [intl, isExporting, session, shortTitle, title]);

  const handleRenameKeyDown = useCallback(
    (event: KeyboardEvent<HTMLInputElement>) => {
      if (event.key === 'Enter') {
        void handleRename();
      } else if (event.key === 'Escape' && !isRenaming) {
        event.preventDefault();
        setIsRenameOpen(false);
      }
    },
    [handleRename, isRenaming]
  );

  if (!session) {
    return null;
  }

  return (
    <>
      <div
        ref={headerRef}
        className={cn(
          'no-drag absolute top-[6px] left-1/2 flex max-w-[min(34rem,calc(100%-7rem))] -translate-x-1/2 items-center gap-1',
          isRenameOpen ? 'z-30' : 'z-50',
          className
        )}
      >
        <DropdownMenu>
          <HintTooltip content={title} side="bottom">
            <DropdownMenuTrigger asChild>
              <button
                type="button"
                className="no-drag flex min-h-8 max-w-full items-center gap-1 rounded-md py-1 px-3 text-text-primary transition-colors hover:bg-background-secondary focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-border-active"
                aria-label={intl.formatMessage(i18n.actionsLabel)}
              >
                <span
                  className="truncate text-sm leading-5 font-medium tracking-tight"
                  data-testid="session-short-title"
                >
                  {shortTitle}
                </span>
                <ChevronDown className="size-3.5 shrink-0 text-text-secondary" />
              </button>
            </DropdownMenuTrigger>
          </HintTooltip>
          <DropdownMenuContent
            align="center"
            className="w-48"
            onCloseAutoFocus={(event) => {
              if (renameRequestedRef.current) {
                event.preventDefault();
                renameRequestedRef.current = false;
              }
            }}
          >
            <DropdownMenuItem
              onSelect={() => {
                renameRequestedRef.current = true;
                setTimeout(() => setIsRenameOpen(true), 0);
              }}
            >
              <Edit2 className="size-4" />
              {intl.formatMessage(i18n.renameSession)}
            </DropdownMenuItem>
            <DropdownMenuItem disabled={isDuplicating} onSelect={() => void handleDuplicate()}>
              {isDuplicating ? (
                <LoaderCircle className="size-4 animate-spin" />
              ) : (
                <Copy className="size-4" />
              )}
              {intl.formatMessage(i18n.duplicateSession)}
            </DropdownMenuItem>
            {window.electron?.projects?.exportConversation && (
              <DropdownMenuItem onSelect={() => setArchiveOpen(true)}>
                <Download className="size-4" />
                {intl.formatMessage(i18n.exportSession)} .pac
              </DropdownMenuItem>
            )}
            <DropdownMenuItem disabled={isExporting} onSelect={() => void handleExport()}>
              {isExporting ? (
                <LoaderCircle className="size-4 animate-spin" />
              ) : (
                <Download className="size-4" />
              )}
              {window.electron?.projects?.exportConversation ? 'Markdown / JSON' : intl.formatMessage(i18n.exportSession)}
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      </div>

      {archiveOpen && active && (
        <ArchiveExportDialog onClose={() => setArchiveOpen(false)} onExport={(include) =>
          window.electron.projects.exportConversation!(session.working_dir, session.id, title, include)} />
      )}
      <Dialog
        modal={false}
        open={active && isRenameOpen}
        onOpenChange={(open) => {
          if (!isRenaming) setIsRenameOpen(open);
        }}
      >
        <DialogContent
          className="max-w-none translate-x-0 translate-y-0 rounded-xl p-4"
          style={{ ...renamePlacement, transform: 'none' }}
          onFocusOutside={(event) => event.preventDefault()}
          onInteractOutside={(event) => {
            if (isRenaming) event.preventDefault();
          }}
        >
          <DialogHeader>
            <DialogTitle>{intl.formatMessage(i18n.renameTitle)}</DialogTitle>
          </DialogHeader>
          <input
            type="text"
            value={renameValue}
            onChange={(event) => setRenameValue(event.target.value)}
            onKeyDown={handleRenameKeyDown}
            placeholder={intl.formatMessage(i18n.renamePlaceholder)}
            className="w-full rounded-lg border border-border-primary bg-background-primary p-3 text-text-primary outline-none focus:ring-2 focus:ring-border-active"
            disabled={isRenaming}
            maxLength={200}
            autoFocus
          />
          <DialogFooter>
            <Button
              variant="outline"
              onClick={() => setIsRenameOpen(false)}
              disabled={isRenaming}
            >
              {intl.formatMessage(i18n.cancel)}
            </Button>
            <Button
              onClick={() => void handleRename()}
              disabled={isRenaming || !renameValue.trim()}
            >
              {isRenaming ? intl.formatMessage(i18n.saving) : intl.formatMessage(i18n.save)}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}
