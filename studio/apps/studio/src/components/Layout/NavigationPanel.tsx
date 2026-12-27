import { useJobUpdates } from '../../jobs/useJobUpdates';
import React, {
  useCallback,
  useEffect,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import { useLocation, useNavigate } from 'react-router';
import {
  AlertTriangle,
  Archive,
  ChevronDown,
  ChevronRight,
  Folder,
  FolderOpen,
  MoreHorizontal,
  Pin,
  PinOff,
  Plus,
  Search,
  Settings,
  Trash2,
  User,
  X,
} from 'lucide-react';
import { motion, useReducedMotion } from 'framer-motion';
import { useNavigationContext } from './NavigationContext';
import { useConfig } from '../ConfigContext';
import { useNavigationSessions } from '../../hooks/useNavigationSessions';
import {
  NAV_ITEMS,
  SETTINGS_NAV_ITEM,
  getNavItemLabel,
  type NavItem,
} from '../../hooks/useNavigationItems';
import { initialSessionStatuses } from '../../acp/sessionActivity';
import { AppEvents } from '../../constants/events';
import { InlineEditText } from '../common/InlineEditText';
import { SessionIndicators } from '../SessionIndicators';
import { getModelDisplayName } from '../settings/models/predefinedModelsUtils';
import {
  acpDeleteSession,
  acpListRecentSessions,
  acpRenameSession,
  type SessionListItem,
} from '../../acp/sessions';
import { finalizeSessionDeletion } from '../../acp/sessionDeletion';
import { errorMessage } from '../../utils/conversionUtils';
import { toast } from 'react-toastify';
import { HintTooltip, Tooltip, TooltipContent, TooltipTrigger } from '../ui/Tooltip';
import { formatMessageTimestamp } from '../../utils/timeUtils';
import { cn } from '../../utils';
import type { ProjectGroup } from '../../utils/projectSessions';
import { useProviderAccounts } from '../../acp/providerAccounts';
import { CodexAccountLabel } from '../settings/providers/ChatGptSubscriptionSignIn';
import { defineMessages, useIntl } from '../../i18n';
import { useProject } from '../../projects/ProjectContext';
import { ProjectDialog } from '../../projects/ProjectDialog';
import { ArchiveExportDialog } from '../../projects/ArchiveExportDialog';
import { projectMessages } from '../../projects/messages';
import { getProjectRootFromWorkingDir, normalizeProjectPath } from '../../utils/projectSessions';
import { ensureProject, listTemporaryProjects, saveProjectArchive } from '../../projects/projectStore';
import { ProjectResources } from '../Geometry/ProjectResources';
import { CollapsedNavigationRail } from './CollapsedNavigationRail';
import {
  clearSessionUnread,
  filterAndSortSessions,
  isSessionArchived,
  isSessionPinned,
  isSessionUnread,
  markSessionUnread,
  pruneDeletedSessionOrganization,
  toggleArchiveSession,
  togglePinSession,
  useSessionOrganization,
} from '../../utils/sessionOrganization';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '../ui/dialog';

type StreamState = 'idle' | 'loading' | 'streaming' | 'error';

interface SessionStatus {
  streamState: StreamState;
  hasUnreadActivity: boolean;
}

type DeleteConfirmation =
  { kind: 'project'; path: string; label: string } | { kind: 'session'; id: string; label: string };

type SidebarMenuTarget =
  { kind: 'project'; path: string; label: string } | { kind: 'session'; session: SessionListItem };

type SidebarContextMenu = SidebarMenuTarget & {
  x: number;
  y: number;
  trigger: HTMLElement | null;
};

const i18n = defineMessages({
  chats: {
    id: 'navigationPanel.chats',
    defaultMessage: 'Chats',
  },
  noChats: {
    id: 'navigationPanel.noChats',
    defaultMessage: 'No recent chats',
  },
  loadingChats: {
    id: 'navigationPanel.loadingChats',
    defaultMessage: 'Loading chats…',
  },
  untitledSession: {
    id: 'navigationPanel.untitledSession',
    defaultMessage: 'Untitled session',
  },
  metaModel: {
    id: 'navigationPanel.metaModel',
    defaultMessage: 'Model',
  },
  metaDirectory: {
    id: 'navigationPanel.metaDirectory',
    defaultMessage: 'Directory',
  },
  metaStatus: {
    id: 'navigationPanel.metaStatus',
    defaultMessage: 'Status',
  },
  metaCreated: {
    id: 'navigationPanel.metaCreated',
    defaultMessage: 'Created',
  },
  metaUpdated: {
    id: 'navigationPanel.metaUpdated',
    defaultMessage: 'Updated',
  },
  statusStreaming: {
    id: 'navigationPanel.statusStreaming',
    defaultMessage: 'Streaming',
  },
  statusError: {
    id: 'navigationPanel.statusError',
    defaultMessage: 'Error',
  },
  statusUnread: {
    id: 'navigationPanel.statusUnread',
    defaultMessage: 'Unread activity',
  },
  statusIdle: {
    id: 'navigationPanel.statusIdle',
    defaultMessage: 'Idle',
  },
  deleteFailed: {
    id: 'sessions.toast.deleteFailed',
    defaultMessage: 'Failed to delete session "{name}": {error}',
  },
  projectActions: {
    id: 'navigationPanel.projectActions',
    defaultMessage: 'Project actions',
  },
  sessionActions: {
    id: 'sessionActionsHeader.actionsLabel',
    defaultMessage: 'Session actions',
  },
  renameTitle: { id: 'navigationPanel.renameTitle', defaultMessage: 'Rename' },
  renameName: { id: 'navigationPanel.renameName', defaultMessage: 'Name' },
  renameSave: { id: 'sessions.save', defaultMessage: 'Save' },
  renameCancel: { id: 'sessions.cancel', defaultMessage: 'Cancel' },
  renameFailed: { id: 'navigationPanel.renameFailed', defaultMessage: 'Could not rename: {error}' },
  openFolder: { id: 'navigationPanel.openFolder', defaultMessage: 'Open Folder' },
  exportProject: { id: 'navigationPanel.exportProject', defaultMessage: 'Save Project' },
  saveProjectCopy: { id: 'navigationPanel.saveProjectCopy', defaultMessage: 'Save a Project Copy' },
  deleteProject: { id: 'navigationPanel.deleteProject', defaultMessage: 'Delete Project' },
  deleteChat: { id: 'navigationPanel.deleteChat', defaultMessage: 'Delete Chat' },
  deleteConfirmDescription: {
    id: 'navigationPanel.deleteConfirmDescription',
    defaultMessage: 'Delete "{name}"? This will remove related items from the list.',
  },
  deleteProjectFiles: {
    id: 'navigationPanel.deleteProjectFiles',
    defaultMessage: 'Also delete all files in the project folder',
  },
  deleteProjectFilesHint: {
    id: 'navigationPanel.deleteProjectFilesHint',
    defaultMessage: 'The folder is kept by default; if checked, files will be permanently deleted.',
  },
  deleting: { id: 'navigationPanel.deleting', defaultMessage: 'Deleting…' },
  confirmDelete: { id: 'navigationPanel.confirmDelete', defaultMessage: 'Confirm Delete' },
  actionFailed: { id: 'navigationPanel.actionFailed', defaultMessage: 'Action failed: {error}' },
  pinChat: { id: 'navigationPanel.pinChat', defaultMessage: 'Pin' },
  unpinChat: { id: 'navigationPanel.unpinChat', defaultMessage: 'Unpin' },
  archiveChat: { id: 'navigationPanel.archiveChat', defaultMessage: 'Archive' },
  unarchiveChat: { id: 'navigationPanel.unarchiveChat', defaultMessage: 'Unarchive' },
  filterPlaceholder: { id: 'navigationPanel.filterPlaceholder', defaultMessage: 'Filter chats…' },
  clearFilter: { id: 'navigationPanel.clearFilter', defaultMessage: 'Clear filter' },
  archivedToggle: { id: 'navigationPanel.archivedToggle', defaultMessage: 'Archived' },
  noArchivedChats: { id: 'navigationPanel.noArchivedChats', defaultMessage: 'No archived chats' },
  noMatchingChats: { id: 'navigationPanel.noMatchingChats', defaultMessage: 'No matching chats' },
  accountTitle: { id: 'navigationPanel.accountTitle', defaultMessage: 'Local Account' },
  accountSubtitle: { id: 'navigationPanel.accountSubtitle', defaultMessage: 'Local Workspace' },
  dashboard: { id: 'navigationPanel.dashboard', defaultMessage: 'Dashboard' },
});

// Each named group belongs to one row: hovering another row must not reveal
// its neighbours. Focus remains usable while visually hidden, and an open
// menu pins its own controls even after focus moves into the shared menu.
const sidebarActionsClass = (menuOpen = false) =>
  cn(
    'flex shrink-0 items-center gap-0.5 transition-opacity',
    'opacity-0 pointer-events-none group-hover/sidebar-item:opacity-100 group-hover/sidebar-item:pointer-events-auto',
    'group-focus-within/sidebar-item:opacity-100 group-focus-within/sidebar-item:pointer-events-auto',
    menuOpen && 'opacity-100 pointer-events-auto'
  );

const SidebarMenuButton: React.FC<{
  label: string;
  open: boolean;
  menuId: string;
  onOpen: (
    event: React.MouseEvent<HTMLButtonElement> | React.KeyboardEvent<HTMLButtonElement>
  ) => void;
}> = ({ label, open, menuId, onOpen }) => (
  <HintTooltip content={label} open={open ? false : undefined} side="top">
    <button
      type="button"
      aria-label={label}
      aria-haspopup="menu"
      aria-expanded={open}
      aria-controls={open ? menuId : undefined}
      className="shrink-0 rounded p-1 text-text-secondary hover:bg-background-tertiary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-border-primary"
      onPointerDown={(event) => event.stopPropagation()}
      onClick={(event) => {
        event.stopPropagation();
        onOpen(event);
      }}
      onKeyDown={(event) => {
        if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
          event.preventDefault();
          event.stopPropagation();
          onOpen(event);
        }
      }}
    >
      <MoreHorizontal className="h-3.5 w-3.5" />
    </button>
  </HintTooltip>
);

const navItemClass = () => 'pc-nav-item no-drag outline-none';

interface NavRowProps {
  item: NavItem;
  active: boolean;
  onClick: () => void;
}

const NavRow: React.FC<NavRowProps> = ({ item, active, onClick }) => {
  const intl = useIntl();
  const Icon = item.icon;
  const jobs = useJobUpdates();
  return (
    <button
      onClick={onClick}
      className={navItemClass()}
      data-active={active}
      aria-current={active ? 'page' : undefined}
    >
      <Icon className="h-4 w-4 flex-shrink-0" strokeWidth={1.75} />
      <span className="text-left flex-1 truncate">{getNavItemLabel(item, intl)}</span>
      {item.path === '/jobs' && jobs.active_count > 0 && (
        <span className="rounded-full bg-accent-soft px-1.5 text-xs font-medium tabular-nums text-accent-strong">
          {jobs.active_count}
        </span>
      )}
      {item.getTag && (
        <span className="text-xs font-mono text-text-secondary">{item.getTag()}</span>
      )}
    </button>
  );
};

interface SessionRowProps {
  session: SessionListItem;
  active: boolean;
  pinned?: boolean;
  status: SessionStatus | undefined;
  onClick: () => void;
  onRenamed: () => void;
  onContextMenu: (event: React.MouseEvent) => void;
  menuOpen: boolean;
  menuId: string;
  onOpenMenu: React.ComponentProps<typeof SidebarMenuButton>['onOpen'];
}

const formatTimestamp = (value?: string): string | null => {
  if (!value) return null;
  const parsed = Date.parse(value);
  if (Number.isNaN(parsed)) return null;
  return formatMessageTimestamp(parsed / 1000);
};

const MetaRow: React.FC<{ label: string; value: string }> = ({ label, value }) => (
  <div className="flex gap-2">
    <span className="text-text-secondary flex-shrink-0">{label}</span>
    <span className="text-right ml-auto break-all text-text-primary">{value}</span>
  </div>
);

interface SessionTooltipContentProps {
  session: SessionListItem;
  statusLabel: string;
}

const SessionTooltipContent: React.FC<SessionTooltipContentProps> = ({ session, statusLabel }) => {
  const intl = useIntl();
  const modelName = session.modelId && getModelDisplayName(session.modelId);
  const model = modelName && session.providerId
    ? `${modelName} (${session.providerId})`
    : modelName || session.providerId;
  const created = formatTimestamp(session.createdAt);
  const updated = formatTimestamp(session.lastMessageAt ?? session.updatedAt);

  return (
    <div className="flex flex-col gap-1 text-xs">
      <div className="font-medium break-words">
        {session.name || intl.formatMessage(i18n.untitledSession)}
      </div>
      <div className="flex flex-col gap-0.5">
        {model && <MetaRow label={intl.formatMessage(i18n.metaModel)} value={model} />}
        {session.workingDir && (
          <MetaRow label={intl.formatMessage(i18n.metaDirectory)} value={session.workingDir} />
        )}
        <MetaRow label={intl.formatMessage(i18n.metaStatus)} value={statusLabel} />
        {created && <MetaRow label={intl.formatMessage(i18n.metaCreated)} value={created} />}
        {updated && <MetaRow label={intl.formatMessage(i18n.metaUpdated)} value={updated} />}
      </div>
    </div>
  );
};

const SessionRow: React.FC<SessionRowProps> = ({
  session,
  active,
  pinned = false,
  status,
  onClick,
  onRenamed,
  onContextMenu,
  menuOpen,
  menuId,
  onOpenMenu,
}) => {
  const intl = useIntl();
  const [isEditing, setIsEditing] = useState(false);
  const [tooltipOpen, setTooltipOpen] = useState(false);
  const isStreaming = status?.streamState === 'streaming';
  const hasError = status?.streamState === 'error';
  const hasUnread = status?.hasUnreadActivity ?? false;

  const statusLabel = isStreaming
    ? intl.formatMessage(i18n.statusStreaming)
    : hasError
      ? intl.formatMessage(i18n.statusError)
      : hasUnread
        ? intl.formatMessage(i18n.statusUnread)
        : intl.formatMessage(i18n.statusIdle);

  return (
    <Tooltip
      open={tooltipOpen && !isEditing && !menuOpen}
      onOpenChange={setTooltipOpen}
      delayDuration={400}
    >
      <TooltipTrigger asChild>
        <div
          onClick={() => !isEditing && onClick()}
          onContextMenu={onContextMenu}
          data-sidebar-session-id={session.id}
          data-pinned={pinned ? 'true' : undefined}
          aria-current={active ? 'page' : undefined}
          className={cn(
            'group/sidebar-item relative flex items-center gap-2 pl-3 pr-1 h-8 ml-5 rounded-lg cursor-pointer text-sm',
            'text-text-primary hover:bg-background-tertiary transition-colors',
            active && 'pc-session-active font-medium'
          )}
        >
          {pinned && (
            <Pin
              data-testid="session-pinned-indicator"
              className="h-3 w-3 shrink-0 text-text-tertiary"
              strokeWidth={1.85}
              aria-hidden="true"
            />
          )}
          <InlineEditText
            value={session.name}
            onSave={async (newName) => {
              await acpRenameSession(session.id, newName);
              window.dispatchEvent(
                new CustomEvent(AppEvents.SESSION_RENAMED, {
                  detail: { sessionId: session.id, newName, userInitiated: true },
                })
              );
              onRenamed();
            }}
            placeholder={intl.formatMessage(i18n.untitledSession)}
            disabled={isStreaming}
            singleClickEdit={false}
            hideNativeTitle
            className="truncate text-inherit flex-1 !px-0 !py-0 hover:bg-transparent"
            editClassName="!text-sm"
            onEditStart={() => setIsEditing(true)}
            onEditEnd={() => setIsEditing(false)}
          />
          <SessionIndicators isStreaming={isStreaming} hasUnread={hasUnread} hasError={hasError} />
          <div className={sidebarActionsClass(menuOpen)}>
            <HintTooltip
              content={intl.formatMessage(pinned ? i18n.unpinChat : i18n.pinChat)}
              side="top"
            >
              <button
                type="button"
                data-testid="session-hover-pin-button"
                aria-pressed={pinned}
                aria-label={intl.formatMessage(pinned ? i18n.unpinChat : i18n.pinChat)}
                className={cn(
                  'shrink-0 rounded p-1 transition-colors hover:bg-background-tertiary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-border-primary',
                  pinned ? 'text-accent-strong' : 'text-text-secondary hover:text-text-primary'
                )}
                onPointerDown={(event) => event.stopPropagation()}
                onClick={(event) => {
                  event.stopPropagation();
                  togglePinSession(session.id);
                }}
              >
                {pinned ? (
                  <PinOff className="h-3.5 w-3.5" strokeWidth={1.8} aria-hidden="true" />
                ) : (
                  <Pin className="h-3.5 w-3.5" strokeWidth={1.8} aria-hidden="true" />
                )}
              </button>
            </HintTooltip>
            <SidebarMenuButton
              label={intl.formatMessage(i18n.sessionActions)}
              open={menuOpen}
              menuId={menuId}
              onOpen={onOpenMenu}
            />
          </div>
        </div>
      </TooltipTrigger>
      <TooltipContent side="right" align="start" className="max-w-xs text-left">
        <SessionTooltipContent session={session} statusLabel={statusLabel} />
      </TooltipContent>
    </Tooltip>
  );
};

const sameProjectPath = (value: string) =>
  normalizeProjectPath(value).replaceAll('\\', '/').toLowerCase();

export const Navigation: React.FC<{
  className?: string;
  updateNotice?: React.ReactNode;
}> = ({ className, updateNotice }) => {
  const intl = useIntl();
  const reduceMotion = useReducedMotion();
  const { isNavExpanded } = useNavigationContext();
  const codex = useProviderAccounts().chatgpt_codex;
  const accountTitle = codex?.email || codex?.name || intl.formatMessage(i18n.accountTitle);
  const location = useLocation();
  const navigate = useNavigate();
  const latestLocationRef = useRef(location);
  latestLocationRef.current = location;
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);
  const { extensionsList } = useConfig();
  const { projects, activeProject, selectProject, refreshProjects } = useProject();
  const [projectDialogOpen, setProjectDialogOpen] = useState(false);
  const [contextMenu, setContextMenu] = useState<SidebarContextMenu | null>(null);
  const menuId = useId();
  const menuRef = useRef<HTMLDivElement>(null);
  const [deleteConfirmation, setDeleteConfirmation] = useState<DeleteConfirmation | null>(null);
  const [deleteProjectFiles, setDeleteProjectFiles] = useState(false);
  const [deleteBusy, setDeleteBusy] = useState(false);
  const [renameTarget, setRenameTarget] = useState<SidebarMenuTarget | null>(null);
  const [renameValue, setRenameValue] = useState('');
  const [renameBusy, setRenameBusy] = useState(false);
  const [renameError, setRenameError] = useState<string | null>(null);
  const navFocusRef = useRef<HTMLDivElement>(null);
  const jobs = useJobUpdates();
  const [renamePlacement, setRenamePlacement] = useState({ left: 12, top: 64, width: 280 });
  useEffect(() => {
    if (!isNavExpanded) {
      setRenameTarget(null);
      setContextMenu(null);
    }
  }, [isNavExpanded]);
  const openRename = (target: SidebarMenuTarget) => {
    setRenameTarget(target);
    setRenameValue(target.kind === 'project' ? target.label : target.session.name || '');
    setRenameError(null);
    setContextMenu(null);
  };
  useLayoutEffect(() => {
    if (!renameTarget) return;
    const panel = navFocusRef.current;
    if (!panel) return;
    const place = () => {
      const rect = panel.getBoundingClientRect();
      if (rect.width <= 0 || rect.height <= 0) return;
      setRenamePlacement({
        left: rect.left + 12,
        top: rect.top + Math.min(120, Math.max(16, rect.height / 4)),
        width: Math.max(0, rect.width - 24),
      });
    };
    place();
    const observer = new ResizeObserver(place);
    observer.observe(panel);
    window.addEventListener('resize', place);
    return () => {
      observer.disconnect();
      window.removeEventListener('resize', place);
    };
  }, [renameTarget]);
  const saveRename = async () => {
    const name = renameValue.trim();
    if (!renameTarget || !name || renameBusy) return;
    setRenameBusy(true);
    setRenameError(null);
    try {
      if (renameTarget.kind === 'project') {
        await window.electron.projects.rename(renameTarget.path, name);
        await refreshProjects();
      } else {
        await acpRenameSession(renameTarget.session.id, name);
        window.dispatchEvent(
          new CustomEvent(AppEvents.SESSION_RENAMED, {
            detail: { sessionId: renameTarget.session.id, newName: name, userInitiated: true },
          })
        );
        await fetchSessions();
      }
      setRenameTarget(null);
    } catch (error) {
      setRenameError(intl.formatMessage(i18n.renameFailed, { error: errorMessage(error) }));
    } finally {
      setRenameBusy(false);
    }
  };

  const openMenuAtButton = useCallback((target: SidebarMenuTarget, trigger: HTMLButtonElement) => {
    const rect = trigger.getBoundingClientRect();
    setContextMenu((current) =>
      current?.trigger === trigger ? null : { ...target, x: rect.left, y: rect.bottom + 4, trigger }
    );
  }, []);

  useLayoutEffect(() => {
    const menu = menuRef.current;
    if (!contextMenu || !menu) return;
    const rect = menu.getBoundingClientRect();
    menu.style.left = `${Math.max(8, Math.min(contextMenu.x, window.innerWidth - rect.width - 8))}px`;
    menu.style.top = `${Math.max(8, Math.min(contextMenu.y, window.innerHeight - rect.height - 8))}px`;
    menu.querySelector<HTMLButtonElement>('[role="menuitem"]')?.focus();
  }, [contextMenu]);

  useEffect(() => {
    if (!contextMenu) return;
    const close = () => setContextMenu(null);
    const onScroll = (event: Event) => {
      if (event.target instanceof Node && menuRef.current?.contains(event.target)) return;
      close();
    };
    const escape = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return;
      event.preventDefault();
      setContextMenu(null);
      contextMenu.trigger?.focus();
    };
    window.addEventListener('pointerdown', close);
    window.addEventListener('resize', close);
    window.addEventListener('scroll', onScroll, true);
    window.addEventListener('keydown', escape);
    return () => {
      window.removeEventListener('pointerdown', close);
      window.removeEventListener('resize', close);
      window.removeEventListener('scroll', onScroll, true);
      window.removeEventListener('keydown', escape);
    };
  }, [contextMenu]);

  const appsExtensionEnabled = !!extensionsList?.find((ext) => ext.name === 'apps')?.enabled;

  const visibleItems = useMemo<NavItem[]>(() => {
    return NAV_ITEMS.filter((item) => {
      if (item.path === '/apps') return appsExtensionEnabled;
      return true;
    });
  }, [appsExtensionEnabled]);

  const isActive = useCallback((path: string) => location.pathname === path, [location.pathname]);

  const {
    recentSessionsByProject,
    isLoadingSessions,
    activeSessionId,
    fetchSessions,
    ensureSessionsLoaded,
    handleNavClick,
    handleSessionClick,
  } = useNavigationSessions();
  const resourceDirectory =
    recentSessionsByProject
      .flatMap((group) => group.sessions)
      .find((session) => session.id === activeSessionId)?.workingDir ?? activeProject?.rootPath;

  const confirmDelete = useCallback(async () => {
    if (!deleteConfirmation || deleteBusy) return;
    setDeleteBusy(true);
    try {
      if (deleteConfirmation.kind === 'project') {
        // A project's conversations are part of it: leaving them would keep
        // the project visible in the list as a group of orphaned sessions.
        const projectKey = sameProjectPath(deleteConfirmation.path);
        const sessions = (await acpListRecentSessions(Number.MAX_SAFE_INTEGER)).filter(
          (session) =>
            sameProjectPath(getProjectRootFromWorkingDir(session.workingDir)) === projectKey
        );
        const current = latestLocationRef.current;
        const currentSession =
          current.pathname === '/pair'
            ? new URLSearchParams(current.search).get('resumeSessionId')
            : null;
        for (const session of sessions) {
          await acpDeleteSession(session.id);
          finalizeSessionDeletion(session.id);
          pruneDeletedSessionOrganization(session.id);
        }
        if (mountedRef.current && sessions.some((session) => session.id === currentSession))
          navigate('/', { replace: true });
        await window.electron.projects.remove(deleteConfirmation.path, deleteProjectFiles);
        await refreshProjects();
        await fetchSessions();
      } else {
        await acpDeleteSession(deleteConfirmation.id);
        // Navigation may have changed while the backend was deleting. Leave
        // only the still-current deleted route, before App removes its host.
        const current = latestLocationRef.current;
        if (
          mountedRef.current &&
          current.pathname === '/pair' &&
          new URLSearchParams(current.search).get('resumeSessionId') === deleteConfirmation.id
        )
          navigate('/', { replace: true });
        finalizeSessionDeletion(deleteConfirmation.id);
        pruneDeletedSessionOrganization(deleteConfirmation.id);
        await fetchSessions();
      }
      setDeleteConfirmation(null);
      setDeleteProjectFiles(false);
    } catch (error) {
      console.error('Failed to delete item', error);
      toast.error(
        intl.formatMessage(i18n.deleteFailed, {
          name: deleteConfirmation.label,
          error: errorMessage(error, 'Unknown error'),
        })
      );
      if (deleteConfirmation.kind === 'project') {
        // Partial progress (some conversations removed) must still show.
        await refreshProjects();
        await fetchSessions();
      }
    } finally {
      setDeleteBusy(false);
    }
  }, [
    deleteBusy,
    deleteConfirmation,
    deleteProjectFiles,
    fetchSessions,
    refreshProjects,
    navigate,
    intl,
  ]);

  const [sessionStatuses, setSessionStatuses] = useState<Map<string, SessionStatus>>(initialSessionStatuses);
  const sessionOrg = useSessionOrganization();
  const [archiveRoot, setArchiveRoot] = useState<string | null>(null);
  const [sessionFilterQuery, setSessionFilterQuery] = useState('');
  const [showArchivedSessions, setShowArchivedSessions] = useState(false);
  const searchInputRef = useRef<HTMLInputElement>(null);
  const activeSessionIdRef = useRef(activeSessionId);
  activeSessionIdRef.current = activeSessionId;

  useEffect(() => {
    if (activeSessionId && location.pathname === '/pair') {
      clearSessionUnread(activeSessionId);
    }
  }, [activeSessionId, location.pathname]);

  useEffect(() => {
    const handleStatusUpdate = (event: Event) => {
      const { sessionId, streamState } = (event as CustomEvent).detail;
      setSessionStatuses((prev) => {
        const existing = prev.get(sessionId);
        if (existing?.streamState === streamState) return prev;
        const isBackgroundSession =
          latestLocationRef.current.pathname !== '/pair' ||
          sessionId !== activeSessionIdRef.current;
        const shouldMarkUnread =
          existing?.streamState === 'streaming' &&
          streamState === 'idle' &&
          isBackgroundSession;
        if (shouldMarkUnread) {
          markSessionUnread(sessionId);
        }
        const next = new Map(prev);
        next.set(sessionId, {
          streamState,
          hasUnreadActivity: (existing?.hasUnreadActivity || shouldMarkUnread) && isBackgroundSession,
        });
        return next;
      });
    };

    window.addEventListener(AppEvents.SESSION_STATUS_UPDATE, handleStatusUpdate);
    return () => window.removeEventListener(AppEvents.SESSION_STATUS_UPDATE, handleStatusUpdate);
  }, []);

  useEffect(() => {
    if (!isNavExpanded) return;
    const handleGlobalFilterShortcut = (event: KeyboardEvent) => {
      if (
        (event.ctrlKey || event.metaKey) &&
        !event.shiftKey &&
        !event.altKey &&
        event.key.toLowerCase() === 'k'
      ) {
        if (document.querySelector('[role="dialog"]')) return;
        event.preventDefault();
        searchInputRef.current?.focus();
        searchInputRef.current?.select();
      }
    };
    window.addEventListener('keydown', handleGlobalFilterShortcut);
    return () => window.removeEventListener('keydown', handleGlobalFilterShortcut);
  }, [isNavExpanded]);

  const clearUnread = useCallback((sessionId: string) => {
    clearSessionUnread(sessionId);
    setSessionStatuses((prev) => {
      const status = prev.get(sessionId);
      if (status?.hasUnreadActivity) {
        const next = new Map(prev);
        next.set(sessionId, { ...status, hasUnreadActivity: false });
        return next;
      }
      return prev;
    });
  }, []);

  const prevNavExpandedRef = useRef(isNavExpanded);
  useEffect(() => {
    const wasExpanded = prevNavExpandedRef.current;
    prevNavExpandedRef.current = isNavExpanded;
    if (isNavExpanded) {
      if (!wasExpanded) {
        fetchSessions();
      }
      requestAnimationFrame(() => navFocusRef.current?.focus());
    }
  }, [isNavExpanded, fetchSessions]);

  const [isChatsExpanded, setIsChatsExpanded] = useState(true);
  const [isTemporaryExpanded, setIsTemporaryExpanded] = useState(true);
  const { projectGroups, temporarySessions, archivedCount } = useMemo(() => {
    const pathKey = (path: string) => normalizeProjectPath(path).replaceAll('\\', '/').toLowerCase();
    const temporaryRoots = new Set(listTemporaryProjects().map((project) => pathKey(project.rootPath)));
    const temporaryGroups = recentSessionsByProject.filter((group) => temporaryRoots.has(pathKey(group.path)));

    const allKnownSessions = recentSessionsByProject.flatMap((group) => group.sessions);
    const archivedSet = new Set(sessionOrg.archivedIds);
    const totalArchived = allKnownSessions.filter((s) => archivedSet.has(s.id)).length;

    const filterOpts = { query: sessionFilterQuery, showArchived: showArchivedSessions };
    const hasFilter = sessionFilterQuery.trim().length > 0 || showArchivedSessions;

    const byPath = new Map(
      recentSessionsByProject.filter((group) => !temporaryRoots.has(pathKey(group.path))).map((group) => [
        normalizeProjectPath(group.path).replaceAll('\\', '/').toLowerCase(),
        group,
      ])
    );
    const known = projects.map((project) => {
      const group = byPath.get(
        normalizeProjectPath(project.rootPath).replaceAll('\\', '/').toLowerCase()
      );
      if (group)
        byPath.delete(normalizeProjectPath(group.path).replaceAll('\\', '/').toLowerCase());
      return {
        path: project.rootPath,
        label: project.name,
        sessions: filterAndSortSessions(group?.sessions ?? [], sessionOrg, filterOpts),
        lastActivityAt: project.updatedAt,
      };
    });
    const extraGroups = [...byPath.values()].map((group) => ({
      ...group,
      sessions: filterAndSortSessions(group.sessions, sessionOrg, filterOpts),
    }));
    const combinedProjects = [...known, ...extraGroups];
    const filteredProjects = hasFilter
      ? combinedProjects.filter((group) => group.sessions.length > 0)
      : combinedProjects;

    const sortedTemporary = temporaryGroups
      .flatMap((group) => group.sessions)
      .sort(
        (a, b) => (Date.parse(b.createdAt) || 0) - (Date.parse(a.createdAt) || 0) || a.id.localeCompare(b.id)
      );

    return {
      projectGroups: filteredProjects,
      temporarySessions: filterAndSortSessions(sortedTemporary, sessionOrg, filterOpts),
      archivedCount: totalArchived,
    };
  }, [projects, recentSessionsByProject, sessionOrg, sessionFilterQuery, showArchivedSessions]);
  const [collapsedProjects, setCollapsedProjects] = useState<Set<string>>(() => {
    try {
      return new Set(JSON.parse(localStorage.getItem('mpm.project-collapse') ?? '[]'));
    } catch {
      return new Set();
    }
  });

  const toggleProjectCollapsed = useCallback((path: string) => {
    setCollapsedProjects((prev) => {
      const next = new Set(prev);
      if (next.has(path)) {
        next.delete(path);
      } else {
        next.add(path);
      }
      localStorage.setItem('mpm.project-collapse', JSON.stringify([...next]));
      return next;
    });
  }, []);

  if (!isNavExpanded) {
    return (
      <CollapsedNavigationRail
        className={className}
        updateNotice={updateNotice}
        visibleItems={visibleItems}
        isActive={isActive}
        onNavClick={(path) => {
          if (path === '/jobs' && location.pathname !== '/jobs') {
            window.sessionStorage.setItem(
              'tianix.jobs.return',
              location.pathname + location.search
            );
          }
          handleNavClick(path);
        }}
        projectGroups={projectGroups}
        temporarySessions={temporarySessions}
        isLoadingSessions={isLoadingSessions}
        onRequestSessionsLoad={ensureSessionsLoaded}
        activeSessionId={activeSessionId}
        collapsedProjects={collapsedProjects}
        onToggleProjectCollapsed={toggleProjectCollapsed}
        isTemporaryExpanded={isTemporaryExpanded}
        onToggleTemporaryExpanded={() => setIsTemporaryExpanded((value) => !value)}
        sessionStatuses={sessionStatuses}
        sessionOrg={sessionOrg}
        onSelectProjectSession={(groupPath, sessionId) => {
          const project = projects.find((item) => item.rootPath === groupPath);
          if (project) selectProject(project);
          clearUnread(sessionId);
          handleSessionClick(sessionId);
        }}
        onSelectTemporarySession={(sessionId) => {
          clearUnread(sessionId);
          handleSessionClick(sessionId);
        }}
        resourceDirectory={resourceDirectory}
        activeJobCount={jobs.active_count}
        onOpenSettings={() => handleNavClick(SETTINGS_NAV_ITEM.path)}
        isSettingsActive={isActive(SETTINGS_NAV_ITEM.path)}
        labels={{
          untitledSession: intl.formatMessage(i18n.untitledSession),
          statusStreaming: intl.formatMessage(i18n.statusStreaming),
          statusError: intl.formatMessage(i18n.statusError),
          statusUnread: intl.formatMessage(i18n.statusUnread),
          statusIdle: intl.formatMessage(i18n.statusIdle),
          temporaryChats: intl.formatMessage(projectMessages.temporaryChats),
          emptyProject: intl.formatMessage(projectMessages.empty),
          loadingChats: intl.formatMessage(i18n.loadingChats),
          noChats: intl.formatMessage(i18n.noChats),
          accountTitle,
          accountSubtitle: intl.formatMessage(i18n.accountSubtitle),
          dashboard: intl.formatMessage(i18n.dashboard),
          settings: getNavItemLabel(SETTINGS_NAV_ITEM, intl),
        }}
      />
    );
  }

  return (
    <motion.div
      ref={navFocusRef}
      tabIndex={-1}
      initial={{ opacity: 0 }}
      animate={{ opacity: 1 }}
      exit={{ opacity: 0 }}
      transition={{ duration: 0.15 }}
      className={cn('bg-transparent outline-none flex flex-col h-full', className)}
    >
      <div className="px-2 flex flex-col gap-0.5">
        {visibleItems.map((item) => (
          <NavRow
            key={item.id}
            item={item}
            active={isActive(item.path)}
            onClick={() => {
              if (item.path === '/jobs' && location.pathname !== '/jobs')
                window.sessionStorage.setItem(
                  'tianix.jobs.return',
                  location.pathname + location.search
                );
              handleNavClick(item.path);
            }}
          />
        ))}
      </div>

      <div className="px-2 pt-2 pb-1 flex items-center gap-1.5">
        <div className="relative flex-1 min-w-0">
          <Search
            className="pointer-events-none absolute left-2 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-text-tertiary"
            strokeWidth={1.75}
            aria-hidden="true"
          />
          <input
            ref={searchInputRef}
            type="search"
            data-testid="sidebar-session-search"
            value={sessionFilterQuery}
            onChange={(event) => setSessionFilterQuery(event.target.value)}
            placeholder={intl.formatMessage(i18n.filterPlaceholder)}
            aria-label={intl.formatMessage(i18n.filterPlaceholder)}
            className="h-8 w-full rounded-[10px] border border-transparent bg-background-tertiary/60 pl-7 pr-6 text-xs text-text-primary placeholder:text-text-tertiary transition-colors focus:border-border-secondary/70 focus:bg-background-primary focus:outline-none"
          />
          {sessionFilterQuery && (
            <button
              type="button"
              onClick={() => setSessionFilterQuery('')}
              aria-label={intl.formatMessage(i18n.clearFilter)}
              className="absolute right-1.5 top-1/2 -translate-y-1/2 rounded-md p-0.5 text-text-tertiary hover:text-text-primary"
            >
              <X className="h-3 w-3" />
            </button>
          )}
        </div>
        <HintTooltip content={intl.formatMessage(i18n.archivedToggle)} side="top">
          <button
            type="button"
            data-testid="sidebar-archive-toggle"
            aria-pressed={showArchivedSessions}
            onClick={() => setShowArchivedSessions((value) => !value)}
            aria-label={intl.formatMessage(i18n.archivedToggle)}
            className={cn(
              'inline-flex h-8 shrink-0 items-center gap-1 rounded-[10px] px-2 text-xs leading-[1.45] transition-colors',
              showArchivedSessions
                ? 'bg-background-tertiary font-medium text-text-primary'
                : 'bg-transparent text-text-secondary hover:bg-background-tertiary/70 hover:text-text-primary'
            )}
          >
            <Archive className="h-3 w-3 shrink-0" strokeWidth={1.75} aria-hidden="true" />
            {archivedCount > 0 && (
              <span className="font-mono tabular-nums text-xs">{archivedCount}</span>
            )}
          </button>
        </HintTooltip>
      </div>

      <div className="pc-navigation-tree flex-1 min-h-0 overflow-y-auto mt-1 px-1">
        <div className="pc-navigation-section-heading group/sidebar-item flex items-center justify-between px-2.5">
          <button
            onClick={() => setIsChatsExpanded((v) => !v)}
            aria-expanded={isChatsExpanded}
            className="pc-navigation-section-title flex items-center gap-1.5 transition-colors"
          >
            {isChatsExpanded ? (
              <ChevronDown className="w-3 h-3" />
            ) : (
              <ChevronRight className="w-3 h-3" />
            )}
            <span>{intl.formatMessage(projectMessages.projects)}</span>
          </button>
          <HintTooltip content={intl.formatMessage(projectMessages.create)} side="top">
            <button
              className={cn(
                sidebarActionsClass(),
                'rounded-md p-1 text-text-secondary hover:bg-background-tertiary hover:text-text-primary transition-colors'
              )}
              onClick={() => setProjectDialogOpen(true)}
              aria-label={intl.formatMessage(projectMessages.create)}
            >
              <Plus className="h-3.5 w-3.5" />
            </button>
          </HintTooltip>
        </div>
        {isChatsExpanded && (
          <div className="px-1">
            {projectGroups.length === 0 ? (
              <div className="px-3 py-2 text-xs text-text-secondary">
                <span className={isLoadingSessions ? 'pc-text-shimmer' : undefined}>
                  {intl.formatMessage(
                    isLoadingSessions
                      ? i18n.loadingChats
                      : sessionFilterQuery.trim()
                        ? i18n.noMatchingChats
                        : showArchivedSessions
                          ? i18n.noArchivedChats
                          : i18n.noChats
                  )}
                </span>
              </div>
            ) : projectGroups.length > 0 ? (
              projectGroups.map((group: ProjectGroup) => {
                const isCollapsed = collapsedProjects.has(group.path);
                const isActiveProject = activeProject?.rootPath === group.path;
                return (
                  <React.Fragment key={group.path}>
                    <div className="pc-navigation-folder group/sidebar-item flex items-center">
                      <HintTooltip content={group.path} side="right" delayDuration={380}>
                        <button
                          onClick={async () => {
                            toggleProjectCollapsed(group.path);
                            if (!group.path) return;
                            try {
                              selectProject(await ensureProject(group.path));
                            } catch (error) {
                              console.error('Failed to select project', error);
                              toast.error(
                                intl.formatMessage(i18n.actionFailed, {
                                  error: errorMessage(error, 'Unknown error'),
                                })
                              );
                            }
                          }}
                          aria-expanded={!isCollapsed}
                          className="flex min-w-0 flex-1 items-center gap-2 px-2.5 h-8 text-sm font-medium text-text-primary transition-colors"
                          onContextMenu={(event) => {
                            event.preventDefault();
                            event.stopPropagation();
                            setContextMenu({
                              kind: 'project',
                              x: event.clientX,
                              y: event.clientY,
                              path: group.path,
                              label: group.label,
                              trigger: null,
                            });
                          }}
                        >
                          {isCollapsed ? (
                            <Folder
                              className={cn(
                                'h-3.5 w-3.5 flex-shrink-0',
                                isActiveProject ? 'text-text-primary' : 'text-text-tertiary'
                              )}
                              strokeWidth={1.75}
                            />
                          ) : (
                            <FolderOpen
                              className={cn(
                                'h-3.5 w-3.5 flex-shrink-0',
                                isActiveProject ? 'text-text-primary' : 'text-text-tertiary'
                              )}
                              strokeWidth={1.75}
                            />
                          )}
                          <span
                            className={cn(
                              'truncate',
                              isActiveProject && 'text-text-primary font-semibold'
                            )}
                          >
                            {group.label}
                          </span>
                        </button>
                      </HintTooltip>
                      <div
                        className={cn(
                          sidebarActionsClass(
                            contextMenu?.kind === 'project' && contextMenu.path === group.path
                          ),
                          'mr-1'
                        )}
                      >
                        <HintTooltip content={intl.formatMessage(projectMessages.newChat)} side="top">
                          <button
                            type="button"
                            className="shrink-0 rounded p-1 text-text-secondary hover:bg-background-tertiary hover:text-text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-border-primary"
                            aria-label={intl.formatMessage(projectMessages.newChat)}
                            onClick={async (event) => {
                              event.stopPropagation();
                              try {
                                if (group.path) selectProject(await ensureProject(group.path));
                                handleNavClick('/?projectChat=1');
                              } catch (error) {
                                console.error('Failed to open new project chat', error);
                                toast.error(
                                  intl.formatMessage(i18n.actionFailed, {
                                    error: errorMessage(error, 'Unknown error'),
                                  })
                                );
                              }
                            }}
                          >
                            <Plus className="h-3.5 w-3.5" />
                          </button>
                        </HintTooltip>
                        <SidebarMenuButton
                          label={intl.formatMessage(i18n.projectActions)}
                          open={contextMenu?.kind === 'project' && contextMenu.path === group.path}
                          menuId={menuId}
                          onOpen={(event) =>
                            openMenuAtButton(
                              { kind: 'project', path: group.path, label: group.label },
                              event.currentTarget
                            )
                          }
                        />
                      </div>
                    </div>
                    <motion.div
                      initial={false}
                      animate={{ height: isCollapsed ? 0 : 'auto', opacity: isCollapsed ? 0 : 1 }}
                      transition={{ duration: reduceMotion ? 0 : 0.22, ease: 'easeInOut' }}
                      className="pc-navigation-project-chats overflow-hidden"
                      inert={isCollapsed}
                      aria-hidden={isCollapsed}
                    >
                      {group.sessions.length === 0 && (
                        <div className="px-2.5 py-1.5 text-xs text-text-tertiary">
                          {intl.formatMessage(projectMessages.empty)}
                        </div>
                      )}
                      {group.sessions.map((session) => {
                        const liveStatus = sessionStatuses.get(session.id);
                        const mergedStatus: SessionStatus | undefined =
                          liveStatus || isSessionUnread(session.id, sessionOrg)
                            ? {
                                streamState: liveStatus?.streamState ?? 'idle',
                                hasUnreadActivity:
                                  Boolean(liveStatus?.hasUnreadActivity) ||
                                  isSessionUnread(session.id, sessionOrg),
                              }
                            : undefined;
                        return (
                          <SessionRow
                            key={session.id}
                            session={session}
                            active={session.id === activeSessionId}
                            pinned={isSessionPinned(session.id, sessionOrg)}
                            status={mergedStatus}
                            onClick={() => {
                              const project = projects.find((item) => item.rootPath === group.path);
                              if (project) selectProject(project);
                              clearUnread(session.id);
                              handleSessionClick(session.id);
                            }}
                            onRenamed={fetchSessions}
                            menuOpen={
                              contextMenu?.kind === 'session' && contextMenu.session.id === session.id
                            }
                            menuId={menuId}
                            onOpenMenu={(event) =>
                              openMenuAtButton({ kind: 'session', session }, event.currentTarget)
                            }
                            onContextMenu={(event) => {
                              event.preventDefault();
                              event.stopPropagation();
                              setContextMenu({
                                kind: 'session',
                                x: event.clientX,
                                y: event.clientY,
                                session,
                                trigger: null,
                              });
                            }}
                          />
                        );
                      })}
                    </motion.div>
                  </React.Fragment>
                );
              })
            ) : null}
          </div>
        )}
        <section aria-label={intl.formatMessage(projectMessages.temporaryChats)} className="pc-navigation-temporary pb-2">
          <button
            onClick={() => setIsTemporaryExpanded((value) => !value)}
            aria-expanded={isTemporaryExpanded}
            className="pc-navigation-section-title pc-navigation-section-heading flex w-full items-center gap-1.5 px-2.5 transition-colors"
          >
            {isTemporaryExpanded ? <ChevronDown className="w-3 h-3" /> : <ChevronRight className="w-3 h-3" />}
            <span>{intl.formatMessage(projectMessages.temporaryChats)}</span>
          </button>
          {isTemporaryExpanded && (
            <div className="px-1">
              {temporarySessions.length === 0 && (
                <div className="px-3 py-2 text-xs text-text-secondary">
                  <span className={isLoadingSessions ? 'pc-text-shimmer' : undefined}>
                    {intl.formatMessage(isLoadingSessions ? i18n.loadingChats : i18n.noChats)}
                  </span>
                </div>
              )}
              {temporarySessions.map((session) => {
                const liveStatus = sessionStatuses.get(session.id);
                const mergedStatus: SessionStatus | undefined =
                  liveStatus || isSessionUnread(session.id, sessionOrg)
                    ? {
                        streamState: liveStatus?.streamState ?? 'idle',
                        hasUnreadActivity:
                          Boolean(liveStatus?.hasUnreadActivity) ||
                          isSessionUnread(session.id, sessionOrg),
                      }
                    : undefined;
                return (
                  <SessionRow
                    key={session.id}
                    session={session}
                    active={session.id === activeSessionId}
                    pinned={isSessionPinned(session.id, sessionOrg)}
                    status={mergedStatus}
                    onClick={() => {
                      clearUnread(session.id);
                      handleSessionClick(session.id);
                    }}
                    onRenamed={fetchSessions}
                    menuOpen={
                      contextMenu?.kind === 'session' && contextMenu.session.id === session.id
                    }
                    menuId={menuId}
                    onOpenMenu={(event) =>
                      openMenuAtButton({ kind: 'session', session }, event.currentTarget)
                    }
                    onContextMenu={(event) => {
                      event.preventDefault();
                      event.stopPropagation();
                      setContextMenu({
                        kind: 'session',
                        x: event.clientX,
                        y: event.clientY,
                        session,
                        trigger: null,
                      });
                    }}
                  />
                );
              })}
            </div>
          )}
        </section>
      </div>

      {updateNotice}
      <div className="flex items-center gap-1.5 px-2.5 pb-2.5 pt-1.5">
        <HintTooltip content={accountTitle} side="top">
          <div
            data-testid="sidebar-account-slot"
            className="no-drag flex flex-1 min-w-0 items-center gap-2.5 rounded-xl px-2 py-1.5 transition-colors hover:bg-background-tertiary/60 select-none"
          >
            <div className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-background-tertiary text-text-secondary">
              <User className="h-3.5 w-3.5" strokeWidth={1.75} aria-hidden="true" />
            </div>
            <div className="min-w-0 flex-1 leading-[1.45]">
              <div className="truncate text-sm font-medium text-text-primary">
                {codex?.email || codex?.name ? <CodexAccountLabel account={codex} /> : accountTitle}
              </div>
              <div className="truncate text-xs text-text-secondary">
                {intl.formatMessage(i18n.accountSubtitle)}
              </div>
            </div>
          </div>
        </HintTooltip>
        <ProjectResources
          directory={resourceDirectory}
          triggerLabel={intl.formatMessage(i18n.dashboard)}
          triggerTestId="sidebar-dashboard-button"
          className="ml-0"
        />
        <Tooltip>
          <TooltipTrigger asChild>
            <button
              type="button"
              data-testid="sidebar-settings-button"
              onClick={() => handleNavClick(SETTINGS_NAV_ITEM.path)}
              aria-label={getNavItemLabel(SETTINGS_NAV_ITEM, intl)}
              aria-current={isActive(SETTINGS_NAV_ITEM.path) ? 'page' : undefined}
              className={cn(
                'no-drag inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-xl transition-colors outline-none focus-visible:ring-2 focus-visible:ring-ring-primary',
                isActive(SETTINGS_NAV_ITEM.path)
                  ? 'bg-background-tertiary text-text-primary'
                  : 'text-text-tertiary hover:bg-background-tertiary/70 hover:text-text-primary'
              )}
            >
              <Settings className="h-[18px] w-[18px]" strokeWidth={1.8} aria-hidden="true" />
            </button>
          </TooltipTrigger>
          <TooltipContent side="top">
            {getNavItemLabel(SETTINGS_NAV_ITEM, intl)}
          </TooltipContent>
        </Tooltip>
      </div>
      {projectDialogOpen && (
        <ProjectDialog
          onClose={() => setProjectDialogOpen(false)}
          onCreated={(project) => {
            selectProject(project);
            void refreshProjects();
            handleNavClick('/?projectChat=1');
          }}
        />
      )}
      {archiveRoot && <ArchiveExportDialog onClose={() => setArchiveRoot(null)}
        onExport={(include) => saveProjectArchive(archiveRoot, true, include)} />}
      {deleteConfirmation && (
        <Dialog
          open
          onOpenChange={(open) => {
            if (!open && !deleteBusy) {
              setDeleteConfirmation(null);
              setDeleteProjectFiles(false);
            }
          }}
        >
          <DialogContent className="max-w-md overflow-hidden rounded-2xl border-border-primary bg-surface-raised p-6 shadow-2xl">
            <DialogHeader className="mb-4 gap-3 text-left">
              <div className="flex items-center gap-3">
                <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl border border-border-danger/25 bg-background-danger/12 text-text-danger">
                  <AlertTriangle className="h-5 w-5" />
                </div>
                <DialogTitle className="text-lg font-semibold text-text-primary">
                  {intl.formatMessage(
                    deleteConfirmation.kind === 'project' ? i18n.deleteProject : i18n.deleteChat
                  )}
                </DialogTitle>
              </div>
              <DialogDescription className="pl-[52px] leading-6 text-text-secondary">
                {intl.formatMessage(i18n.deleteConfirmDescription, {
                  name: deleteConfirmation.label,
                })}
              </DialogDescription>
            </DialogHeader>
            {deleteConfirmation.kind === 'project' && (
              <label className="mb-5 flex cursor-pointer items-start gap-3 rounded-xl border border-border-danger/30 bg-background-danger/10 p-3 text-sm text-text-primary">
                <input
                  type="checkbox"
                  checked={deleteProjectFiles}
                  onChange={(event) => setDeleteProjectFiles(event.target.checked)}
                  className="mt-0.5 h-4 w-4 accent-[var(--color-text-danger)]"
                />
                <span>
                  <span className="block font-medium">
                    {intl.formatMessage(i18n.deleteProjectFiles)}
                  </span>
                  <span className="mt-1 block text-xs text-text-secondary">
                    {intl.formatMessage(i18n.deleteProjectFilesHint)}
                  </span>
                </span>
              </label>
            )}
            <DialogFooter className="flex-row justify-end gap-2">
              <button
                type="button"
                disabled={deleteBusy}
                onClick={() => setDeleteConfirmation(null)}
                className="rounded-lg border border-border-primary px-4 py-2 text-sm text-text-primary transition-colors hover:bg-background-secondary disabled:opacity-50"
              >
                {intl.formatMessage(i18n.renameCancel)}
              </button>
              <button
                type="button"
                disabled={deleteBusy}
                onClick={() => void confirmDelete()}
                className="inline-flex items-center gap-2 rounded-lg bg-[#c8432f] px-4 py-2 text-sm font-medium text-white transition-colors hover:bg-[#b23a28] disabled:cursor-wait disabled:opacity-60"
              >
                <Trash2 className="h-4 w-4" />
                <span className={deleteBusy ? 'pc-text-shimmer pc-text-shimmer-on-color' : undefined}>
                  {intl.formatMessage(deleteBusy ? i18n.deleting : i18n.confirmDelete)}
                </span>
              </button>
            </DialogFooter>
          </DialogContent>
        </Dialog>
      )}
      {renameTarget && (
        <Dialog modal={false} open onOpenChange={(open) => { if (!open && !renameBusy) setRenameTarget(null); }}>
          <DialogContent
            className="max-w-none translate-x-0 translate-y-0 rounded-xl border-border-primary bg-surface-raised p-4 shadow-xl"
            style={{ ...renamePlacement, transform: 'none' }}
            onFocusOutside={(event) => event.preventDefault()}
            onInteractOutside={(event) => { if (renameBusy) event.preventDefault(); }}
          >
            <DialogHeader>
              <DialogTitle className="text-base">{intl.formatMessage(i18n.renameTitle)}</DialogTitle>
              <DialogDescription className="sr-only">{intl.formatMessage(i18n.renameName)}</DialogDescription>
            </DialogHeader>
            <form className="min-w-0" onSubmit={(event) => { event.preventDefault(); void saveRename(); }}>
              <input
                autoFocus
                aria-label={intl.formatMessage(i18n.renameName)}
                value={renameValue}
                onChange={(event) => setRenameValue(event.target.value)}
                onFocus={(event) => event.target.select()}
                onKeyDown={(event) => {
                  if (event.key === 'Escape' && !renameBusy) {
                    event.preventDefault();
                    setRenameTarget(null);
                  }
                }}
                disabled={renameBusy}
                className="min-w-0 w-full rounded-lg border border-border-primary bg-background-primary px-3 py-2 text-sm text-text-primary outline-none transition-colors focus:border-border-tertiary"
              />
              {renameError && <p role="alert" className="mt-2 text-sm text-text-danger">{renameError}</p>}
              <DialogFooter className="mt-4 flex-row flex-wrap gap-2">
                <button type="button" disabled={renameBusy} onClick={() => setRenameTarget(null)} className="rounded-lg border border-border-primary px-3.5 py-1.5 text-sm text-text-primary transition-colors hover:bg-background-secondary">{intl.formatMessage(i18n.renameCancel)}</button>
                <button type="submit" disabled={renameBusy || !renameValue.trim()} className="rounded-lg bg-background-inverse px-3.5 py-1.5 text-sm font-medium text-text-inverse transition-opacity hover:opacity-90 disabled:opacity-40">{intl.formatMessage(i18n.renameSave)}</button>
              </DialogFooter>
            </form>
          </DialogContent>
        </Dialog>
      )}
      {contextMenu && (
        <div
          ref={menuRef}
          id={menuId}
          role="menu"
          className="fixed z-[200] min-w-44 max-h-[calc(100vh-16px)] overflow-y-auto rounded-xl border border-border-primary bg-surface-raised p-1 text-sm text-text-primary shadow-xl"
          style={{ left: contextMenu.x, top: contextMenu.y }}
          onPointerDown={(event) => event.stopPropagation()}
          onBlur={(event) => {
            if (
              !event.currentTarget.contains(event.relatedTarget) &&
              event.relatedTarget !== contextMenu.trigger
            )
              setContextMenu(null);
          }}
          onKeyDown={(event) => {
            const items = Array.from(
              event.currentTarget.querySelectorAll<HTMLButtonElement>('[role="menuitem"]')
            );
            const index = items.indexOf(document.activeElement as HTMLButtonElement);
            const next =
              event.key === 'Home'
                ? 0
                : event.key === 'End'
                  ? items.length - 1
                  : event.key === 'ArrowDown'
                    ? (index + 1) % items.length
                    : event.key === 'ArrowUp'
                      ? (index - 1 + items.length) % items.length
                      : null;
            if (next !== null) {
              event.preventDefault();
              items[next]?.focus();
            }
          }}
        >
          {contextMenu.kind === 'project' ? (
            <>
              <button
                role="menuitem"
                className="block w-full rounded-lg px-2.5 py-1.5 text-left transition-colors hover:bg-background-tertiary focus-visible:bg-background-tertiary focus-visible:outline-none"
                onClick={() => openRename(contextMenu)}
              >
                {intl.formatMessage(i18n.renameTitle)}
              </button>
              <button
                role="menuitem"
                className="block w-full rounded-lg px-2.5 py-1.5 text-left transition-colors hover:bg-background-tertiary focus-visible:bg-background-tertiary focus-visible:outline-none"
                onClick={async () => {
                  const projectPath = contextMenu.path;
                  try {
                    await window.electron.projects.reveal(projectPath);
                  } catch (error) {
                    console.error('Failed to open project folder', error);
                    toast.error(
                      intl.formatMessage(i18n.actionFailed, {
                        error: errorMessage(error, 'Unknown error'),
                      })
                    );
                  } finally {
                    setContextMenu(null);
                  }
                }}
              >
                {intl.formatMessage(i18n.openFolder)}
              </button>
              <button
                role="menuitem"
                className="block w-full rounded-lg px-2.5 py-1.5 text-left transition-colors hover:bg-background-tertiary focus-visible:bg-background-tertiary focus-visible:outline-none"
                onClick={async () => {
                  const projectPath = contextMenu.path;
                  try {
                    const saved = await saveProjectArchive(projectPath);
                    if (saved) {
                      await refreshProjects();
                      toast.success(saved);
                    }
                  } catch (error) {
                    console.error('Failed to export project', error);
                    toast.error(
                      intl.formatMessage(i18n.actionFailed, {
                        error: errorMessage(error, 'Unknown error'),
                      })
                    );
                  } finally {
                    setContextMenu(null);
                  }
                }}
              >
                {intl.formatMessage(i18n.exportProject)}
              </button>
              <button
                role="menuitem"
                className="block w-full rounded-lg px-2.5 py-1.5 text-left transition-colors hover:bg-background-tertiary focus-visible:bg-background-tertiary focus-visible:outline-none"
                onClick={async () => {
                  setArchiveRoot(contextMenu.path);
                  setContextMenu(null);
                }}
              >
                {intl.formatMessage(i18n.saveProjectCopy)}
              </button>
              <div className="my-1 border-t border-border-primary" role="separator" />
              <button
                role="menuitem"
                className="block w-full rounded-lg px-2.5 py-1.5 text-left text-text-danger transition-colors hover:bg-background-danger/12 focus-visible:bg-background-danger/12 focus-visible:outline-none"
                onClick={() => {
                  setDeleteProjectFiles(false);
                  setDeleteConfirmation({
                    kind: 'project',
                    path: contextMenu.path,
                    label: contextMenu.label,
                  });
                  setContextMenu(null);
                }}
              >
                {intl.formatMessage(i18n.deleteProject)}
              </button>
            </>
          ) : (
            <>
              <button
                role="menuitem"
                className="block w-full rounded-lg px-2.5 py-1.5 text-left transition-colors hover:bg-background-tertiary focus-visible:bg-background-tertiary focus-visible:outline-none"
                onClick={() => {
                  togglePinSession(contextMenu.session.id);
                  setContextMenu(null);
                }}
              >
                {intl.formatMessage(
                  isSessionPinned(contextMenu.session.id, sessionOrg)
                    ? i18n.unpinChat
                    : i18n.pinChat
                )}
              </button>
              <button
                role="menuitem"
                className="block w-full rounded-lg px-2.5 py-1.5 text-left transition-colors hover:bg-background-tertiary focus-visible:bg-background-tertiary focus-visible:outline-none"
                onClick={() => openRename(contextMenu)}
              >
                {intl.formatMessage(i18n.renameTitle)}
              </button>
              {contextMenu.session.workingDir && (
                <button
                  role="menuitem"
                  className="block w-full rounded-lg px-2.5 py-1.5 text-left transition-colors hover:bg-background-tertiary focus-visible:bg-background-tertiary focus-visible:outline-none"
                  onClick={async () => {
                    const workingDir = contextMenu.session.workingDir!;
                    try {
                      await window.electron.projects.revealConversation(workingDir);
                    } catch (error) {
                      console.error('Failed to open conversation folder', error);
                      toast.error(
                        intl.formatMessage(i18n.actionFailed, {
                          error: errorMessage(error, 'Unknown error'),
                        })
                      );
                    } finally {
                      setContextMenu(null);
                    }
                  }}
                >
                  {intl.formatMessage(i18n.openFolder)}
                </button>
              )}
              <button
                role="menuitem"
                className="block w-full rounded-lg px-2.5 py-1.5 text-left transition-colors hover:bg-background-tertiary focus-visible:bg-background-tertiary focus-visible:outline-none"
                onClick={() => {
                  toggleArchiveSession(contextMenu.session.id);
                  setContextMenu(null);
                }}
              >
                {intl.formatMessage(
                  isSessionArchived(contextMenu.session.id, sessionOrg)
                    ? i18n.unarchiveChat
                    : i18n.archiveChat
                )}
              </button>
              <div className="my-1 border-t border-border-primary" role="separator" />
              <button
                role="menuitem"
                className="block w-full rounded-lg px-2.5 py-1.5 text-left text-text-danger transition-colors hover:bg-background-danger/12 focus-visible:bg-background-danger/12 focus-visible:outline-none"
                onClick={() => {
                  setDeleteConfirmation({
                    kind: 'session',
                    id: contextMenu.session.id,
                    label:
                      contextMenu.session.name || intl.formatMessage(i18n.untitledSession),
                  });
                  setContextMenu(null);
                }}
              >
                {intl.formatMessage(i18n.deleteChat)}
              </button>
            </>
          )}
        </div>
      )}
    </motion.div>
  );
};
