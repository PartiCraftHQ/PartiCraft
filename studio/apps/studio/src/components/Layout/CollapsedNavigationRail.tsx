import React, { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { ChevronDown, ChevronRight, Folder, FolderOpen, Settings, User } from 'lucide-react';
import { motion, useReducedMotion } from 'framer-motion';
import { useIntl } from '../../i18n';
import { getNavItemLabel, type NavItem } from '../../hooks/useNavigationItems';
import type { SessionListItem } from '../../acp/sessions';
import type { ProjectGroup } from '../../utils/projectSessions';
import { isSessionUnread, type SessionOrganizationState } from '../../utils/sessionOrganization';
import { ProjectResources } from '../Geometry/ProjectResources';
import { cn } from '../../utils';

export type RailStreamState = 'idle' | 'loading' | 'streaming' | 'error';

export interface RailSessionStatus {
  streamState: RailStreamState;
  hasUnreadActivity: boolean;
}

export interface CollapsedNavigationRailLabels {
  untitledSession: string;
  statusStreaming: string;
  statusError: string;
  statusUnread: string;
  statusIdle: string;
  temporaryChats: string;
  emptyProject: string;
  loadingChats: string;
  noChats: string;
  accountTitle: string;
  accountSubtitle: string;
  dashboard: string;
  settings: string;
}

interface CollapsedNavigationRailProps {
  updateNotice?: React.ReactNode;
  className?: string;
  visibleItems: NavItem[];
  isActive: (path: string) => boolean;
  onNavClick: (path: string) => void;
  projectGroups: ProjectGroup[];
  temporarySessions: SessionListItem[];
  isLoadingSessions?: boolean;
  onRequestSessionsLoad?: () => void;
  activeSessionId?: string | null;
  collapsedProjects: Set<string>;
  onToggleProjectCollapsed: (path: string) => void;
  isTemporaryExpanded: boolean;
  onToggleTemporaryExpanded: () => void;
  sessionStatuses: Map<string, RailSessionStatus>;
  sessionOrg: SessionOrganizationState;
  onSelectProjectSession: (groupPath: string, sessionId: string) => void;
  onSelectTemporarySession: (sessionId: string) => void;
  resourceDirectory?: string;
  activeJobCount: number;
  onOpenSettings: () => void;
  isSettingsActive: boolean;
  labels: CollapsedNavigationRailLabels;
}

interface AnchorRect {
  right: number;
  top: number;
  height: number;
}

type FlyoutState =
  | {
      kind: 'nav';
      anchorRect: AnchorRect;
      triggerEl: HTMLElement;
      label: string;
      badge?: string;
    }
  | {
      kind: 'session';
      anchorRect: AnchorRect;
      triggerEl: HTMLElement;
      groupLabel: string;
      sessionName: string;
      sessionId: string;
      isTemporary: boolean;
    }
  | {
      kind: 'project';
      anchorRect: AnchorRect;
      triggerEl: HTMLElement;
      groupPath: string;
    }
  | {
      kind: 'temporary';
      anchorRect: AnchorRect;
      triggerEl: HTMLElement;
    }
  | {
      kind: 'footer';
      anchorRect: AnchorRect;
      triggerEl: HTMLElement;
      title: string;
      subtitle?: string;
    };

/** 13.5px monochrome dashed rounded chat bubble icon for the temporary-sessions capsule. */
const TemporaryBubbleIcon: React.FC<{ className?: string }> = ({ className }) => (
  <svg
    viewBox="0 0 16 16"
    fill="none"
    stroke="currentColor"
    strokeWidth="1.5"
    strokeLinecap="round"
    strokeLinejoin="round"
    strokeDasharray="2.2 1.6"
    className={cn('h-[13.5px] w-[13.5px] shrink-0', className)}
    aria-hidden="true"
  >
    <path d="M4.2 2.5h7.6A2.2 2.2 0 0 1 14 4.7v4.6a2.2 2.2 0 0 1-2.2 2.2H7.2L4 13.8v-2.3H4.2A2.2 2.2 0 0 1 2 9.3V4.7A2.2 2.2 0 0 1 4.2 2.5Z" />
  </svg>
);

export const CollapsedNavigationRail: React.FC<CollapsedNavigationRailProps> = ({
  updateNotice,
  className,
  visibleItems,
  isActive,
  onNavClick,
  projectGroups,
  temporarySessions,
  isLoadingSessions = false,
  onRequestSessionsLoad,
  activeSessionId,
  collapsedProjects,
  onToggleProjectCollapsed,
  isTemporaryExpanded,
  onToggleTemporaryExpanded,
  sessionStatuses,
  sessionOrg,
  onSelectProjectSession,
  onSelectTemporarySession,
  resourceDirectory,
  activeJobCount,
  onOpenSettings,
  isSettingsActive,
  labels,
}) => {
  const intl = useIntl();
  const reduceMotion = useReducedMotion();
  const [flyout, setFlyout] = useState<FlyoutState | null>(null);
  const flyoutRef = useRef<HTMLDivElement>(null);
  const [flyoutPos, setFlyoutPos] = useState<{ left: number; top: number }>({ left: 50, top: 8 });

  const hideFlyoutNow = useCallback(() => {
    setFlyout(null);
  }, []);

  const isStreamingState = useCallback(
    (sessionId: string): boolean => {
      const state = sessionStatuses.get(sessionId)?.streamState;
      return state === 'streaming';
    },
    [sessionStatuses]
  );

  const getStatusLabel = useCallback(
    (sessionId: string): string => {
      const status = sessionStatuses.get(sessionId);
      if (status?.streamState === 'streaming') {
        return labels.statusStreaming;
      }
      if (status?.streamState === 'error') {
        return labels.statusError;
      }
      if (status?.hasUnreadActivity || isSessionUnread(sessionId, sessionOrg)) {
        return labels.statusUnread;
      }
      return labels.statusIdle;
    },
    [labels, sessionOrg, sessionStatuses]
  );

  useLayoutEffect(() => {
    if (!flyout) return;
    const isInteractive = flyout.kind === 'project' || flyout.kind === 'temporary';
    const baseLeft = isInteractive
      ? Math.round(flyout.anchorRect.right)
      : Math.round(flyout.anchorRect.right + 8);
    const el = flyoutRef.current;
    const height = el?.getBoundingClientRect().height ?? 44;
    const idealTop = isInteractive
      ? Math.round(flyout.anchorRect.top - 6)
      : Math.round(flyout.anchorRect.top + flyout.anchorRect.height / 2 - height / 2);
    const clampedTop = Math.max(8, Math.min(idealTop, Math.max(8, window.innerHeight - height - 8)));
    setFlyoutPos({ left: baseLeft, top: clampedTop });
  }, [flyout, collapsedProjects, isTemporaryExpanded, projectGroups, temporarySessions]);

  useEffect(() => {
    if (!flyout) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setFlyout(null);
    };
    const onResize = () => setFlyout(null);
    window.addEventListener('keydown', onKeyDown);
    window.addEventListener('resize', onResize);
    return () => {
      window.removeEventListener('keydown', onKeyDown);
      window.removeEventListener('resize', onResize);
    };
  }, [flyout]);

  const handleInteractiveTriggerLeave = useCallback((event: React.MouseEvent<HTMLElement>) => {
    const next = event.relatedTarget;
    if (next instanceof Node && flyoutRef.current?.contains(next)) {
      return;
    }
    setFlyout(null);
  }, []);

  const handleInteractiveFlyoutLeave = useCallback(
    (event: React.MouseEvent<HTMLDivElement>) => {
      const next = event.relatedTarget;
      if (next instanceof Node && flyout?.triggerEl.contains(next)) {
        return;
      }
      setFlyout(null);
    },
    [flyout]
  );

  const activeFlyoutProject =
    flyout?.kind === 'project'
      ? projectGroups.find((group) => group.path === flyout.groupPath) ?? null
      : null;

  const hasActiveTempSession = temporarySessions.some((session) => session.id === activeSessionId);
  const hasStreamingTempSession = temporarySessions.some((session) => isStreamingState(session.id));

  const renderFlyout = () => {
    if (!flyout || typeof document === 'undefined') return null;

    if (flyout.kind === 'nav') {
      return createPortal(
        <div
          ref={flyoutRef}
          data-testid="rail-flyout"
          data-flyout-kind="nav"
          role="tooltip"
          style={{ left: flyoutPos.left, top: flyoutPos.top }}
          className="pointer-events-none fixed z-[240] flex items-center gap-2 rounded-lg border border-border-primary bg-surface-raised px-2.5 py-1.5 text-xs font-medium text-text-primary shadow-lg"
        >
          <span className="whitespace-nowrap">{flyout.label}</span>
          {flyout.badge && (
            <span className="rounded-full bg-background-tertiary px-1.5 py-0.5 font-mono text-xs tabular-nums text-text-secondary">
              {flyout.badge}
            </span>
          )}
        </div>,
        document.body
      );
    }

    if (flyout.kind === 'session') {
      return createPortal(
        <div
          ref={flyoutRef}
          data-testid="rail-flyout"
          data-flyout-kind="session"
          role="tooltip"
          style={{ left: flyoutPos.left, top: flyoutPos.top }}
          className="pointer-events-none fixed z-[240] max-w-[236px] rounded-xl border border-border-primary bg-surface-raised px-3 py-2 text-xs text-text-primary shadow-lg"
        >
          <div className="flex items-center gap-1.5 text-xs text-text-tertiary">
            <span className="truncate">{flyout.groupLabel}</span>
            <span aria-hidden="true">·</span>
            <span className={cn('shrink-0', isStreamingState(flyout.sessionId) && 'text-text-primary font-medium')}>
              {getStatusLabel(flyout.sessionId)}
            </span>
          </div>
          <div className="mt-0.5 truncate font-medium text-text-primary">{flyout.sessionName}</div>
        </div>,
        document.body
      );
    }

    if (flyout.kind === 'footer') {
      return createPortal(
        <div
          ref={flyoutRef}
          data-testid="rail-flyout"
          data-flyout-kind="footer"
          role="tooltip"
          style={{ left: flyoutPos.left, top: flyoutPos.top }}
          className="pointer-events-none fixed z-[240] rounded-lg border border-border-primary bg-surface-raised px-2.5 py-1.5 text-xs text-text-primary shadow-lg"
        >
          <div className="whitespace-nowrap font-medium">{flyout.title}</div>
          {flyout.subtitle && (
            <div className="whitespace-nowrap text-xs text-text-secondary">
              {flyout.subtitle}
            </div>
          )}
        </div>,
        document.body
      );
    }

    if (flyout.kind === 'project') {
      if (!activeFlyoutProject) return null;
      const isCollapsed = collapsedProjects.has(activeFlyoutProject.path);
      return createPortal(
        <div
          ref={flyoutRef}
          data-testid="rail-flyout"
          data-flyout-kind="project"
          style={{ left: flyoutPos.left, top: flyoutPos.top }}
          onMouseLeave={handleInteractiveFlyoutLeave}
          className="fixed z-[240] pl-2"
        >
          <div className="w-[228px] max-w-[calc(100vw-60px)] rounded-xl border border-border-primary bg-surface-raised p-1.5 text-xs text-text-primary shadow-xl">
            <div className="flex items-center justify-between gap-1.5 px-2 py-1">
              <div className="flex min-w-0 items-center gap-1.5 font-medium text-text-primary">
                {isCollapsed ? (
                  <Folder className="h-3.5 w-3.5 shrink-0 text-text-tertiary" strokeWidth={1.75} />
                ) : (
                  <FolderOpen
                    className="h-3.5 w-3.5 shrink-0 text-text-tertiary"
                    strokeWidth={1.75}
                  />
                )}
                <span className="truncate">{activeFlyoutProject.label}</span>
              </div>
              <button
                type="button"
                data-testid="rail-flyout-toggle-collapse"
                aria-label={activeFlyoutProject.label}
                aria-expanded={!isCollapsed}
                onClick={() => onToggleProjectCollapsed(activeFlyoutProject.path)}
                className="flex h-5 w-5 shrink-0 items-center justify-center rounded-md text-text-secondary transition-colors hover:bg-background-tertiary hover:text-text-primary"
              >
                {isCollapsed ? (
                  <ChevronRight className="h-3.5 w-3.5" strokeWidth={1.75} />
                ) : (
                  <ChevronDown className="h-3.5 w-3.5" strokeWidth={1.75} />
                )}
              </button>
            </div>
            <div className="mt-0.5 max-h-[240px] overflow-y-auto">
              {activeFlyoutProject.sessions.length === 0 ? (
                isLoadingSessions ? (
                  <div
                    data-testid="rail-flyout-loading"
                    className="px-2 py-1.5 text-xs text-text-tertiary"
                  >
                    <span className="pc-text-shimmer">{labels.loadingChats}</span>
                  </div>
                ) : (
                  <div className="px-2 py-1.5 text-xs text-text-tertiary">
                    {labels.emptyProject}
                  </div>
                )
              ) : (
                activeFlyoutProject.sessions.map((session) => {
                  const isSessionActive = session.id === activeSessionId;
                  const isStreaming = isStreamingState(session.id);
                  const title = session.name || labels.untitledSession;
                  return (
                    <button
                      key={session.id}
                      type="button"
                      data-testid="rail-flyout-session-item"
                      data-session-id={session.id}
                      aria-current={isSessionActive ? 'page' : undefined}
                      onClick={() => {
                        hideFlyoutNow();
                        onSelectProjectSession(activeFlyoutProject.path, session.id);
                      }}
                      className={cn(
                        'flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-left transition-colors',
                        isSessionActive
                          ? 'bg-background-tertiary font-medium text-text-primary'
                          : 'text-text-primary hover:bg-background-tertiary/70'
                      )}
                    >
                      <span
                        aria-hidden="true"
                        className={cn(
                          'shrink-0 rounded-full',
                          isSessionActive
                            ? 'h-[5px] w-[5px] bg-text-primary'
                            : 'h-[4.5px] w-[4.5px] bg-text-primary/30',
                          isStreaming && 'pc-rail-reply'
                        )}
                      />
                      <span className="min-w-0 flex-1 truncate">{title}</span>
                    </button>
                  );
                })
              )}
            </div>
          </div>
        </div>,
        document.body
      );
    }

    // flyout.kind === 'temporary'
    return createPortal(
      <div
        ref={flyoutRef}
        data-testid="rail-flyout"
        data-flyout-kind="temporary"
        style={{ left: flyoutPos.left, top: flyoutPos.top }}
        onMouseLeave={handleInteractiveFlyoutLeave}
        className="fixed z-[240] pl-2"
      >
        <div className="w-[228px] max-w-[calc(100vw-60px)] rounded-xl border border-border-primary bg-surface-raised p-1.5 text-xs text-text-primary shadow-xl">
          <div className="flex items-center justify-between gap-1.5 px-2 py-1">
            <div className="flex min-w-0 items-center gap-1.5 font-medium text-text-primary">
              <TemporaryBubbleIcon className="text-text-tertiary" />
              <span className="truncate">{labels.temporaryChats}</span>
            </div>
            <button
              type="button"
              data-testid="rail-flyout-toggle-collapse"
              aria-label={labels.temporaryChats}
              aria-expanded={isTemporaryExpanded}
              onClick={onToggleTemporaryExpanded}
              className="flex h-5 w-5 shrink-0 items-center justify-center rounded-md text-text-secondary transition-colors hover:bg-background-tertiary hover:text-text-primary"
            >
              {isTemporaryExpanded ? (
                <ChevronDown className="h-3.5 w-3.5" strokeWidth={1.75} />
              ) : (
                <ChevronRight className="h-3.5 w-3.5" strokeWidth={1.75} />
              )}
            </button>
          </div>
          <div className="mt-0.5 max-h-[240px] overflow-y-auto">
            {temporarySessions.length === 0 ? (
              isLoadingSessions ? (
                <div
                  data-testid="rail-flyout-loading"
                  className="px-2 py-1.5 text-xs text-text-tertiary"
                >
                  <span className="pc-text-shimmer">{labels.loadingChats}</span>
                </div>
              ) : (
                <div className="px-2 py-1.5 text-xs text-text-tertiary">{labels.noChats}</div>
              )
            ) : (
              temporarySessions.map((session) => {
                const isSessionActive = session.id === activeSessionId;
                const isStreaming = isStreamingState(session.id);
                const title = session.name || labels.untitledSession;
                return (
                  <button
                    key={session.id}
                    type="button"
                    data-testid="rail-flyout-session-item"
                    data-session-id={session.id}
                    aria-current={isSessionActive ? 'page' : undefined}
                    onClick={() => {
                      hideFlyoutNow();
                      onSelectTemporarySession(session.id);
                    }}
                    className={cn(
                      'flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-left transition-colors',
                      isSessionActive
                        ? 'bg-background-tertiary font-medium text-text-primary'
                        : 'text-text-primary hover:bg-background-tertiary/70'
                    )}
                  >
                    <span
                      aria-hidden="true"
                      className={cn(
                        'shrink-0 rounded-full',
                        isSessionActive
                          ? 'h-[5px] w-[5px] bg-text-primary'
                          : 'h-[4.5px] w-[4.5px] border-[1.35px] border-text-primary/35 bg-transparent',
                        isStreaming && 'pc-rail-reply'
                      )}
                    />
                    <span className="min-w-0 flex-1 truncate">{title}</span>
                  </button>
                );
              })
            )}
          </div>
        </div>
      </div>,
      document.body
    );
  };

  return (
    <div
      data-testid="sidebar-collapsed-rail"
      className={cn(
        'flex h-full w-full flex-col items-center bg-transparent outline-none select-none',
        className
      )}
    >
      {/* Top 4 navigation icons */}
      <div className="flex shrink-0 flex-col items-center gap-1 pt-0.5">
        {visibleItems.map((item) => {
          const Icon = item.icon;
          const active = isActive(item.path);
          const itemLabel = getNavItemLabel(item, intl);
          const jobsBadge = item.path === '/jobs' && activeJobCount > 0 ? String(activeJobCount) : undefined;
          return (
            <button
              key={item.id}
              type="button"
              data-testid={`rail-nav-item-${item.id}`}
              aria-label={itemLabel}
              aria-current={active ? 'page' : undefined}
              onClick={() => {
                hideFlyoutNow();
                onNavClick(item.path);
              }}
              onMouseEnter={(event) =>
                setFlyout({
                  kind: 'nav',
                  anchorRect: event.currentTarget.getBoundingClientRect(),
                  triggerEl: event.currentTarget,
                  label: itemLabel,
                  badge: jobsBadge,
                })
              }
              onMouseLeave={hideFlyoutNow}
              onFocus={(event) =>
                setFlyout({
                  kind: 'nav',
                  anchorRect: event.currentTarget.getBoundingClientRect(),
                  triggerEl: event.currentTarget,
                  label: itemLabel,
                  badge: jobsBadge,
                })
              }
              onBlur={hideFlyoutNow}
              className={cn(
                'no-drag relative flex h-7 w-7 items-center justify-center rounded-lg transition-colors outline-none focus-visible:ring-2 focus-visible:ring-ring-primary',
                active
                  ? 'bg-background-tertiary text-text-primary'
                  : 'text-text-primary hover:bg-background-tertiary/70'
              )}
            >
              <Icon className="h-[16.5px] w-[16.5px]" strokeWidth={1.75} aria-hidden="true" />
              {jobsBadge && (
                <span
                  data-testid="rail-jobs-active-indicator"
                  aria-hidden="true"
                  className="absolute right-1 top-1 h-1.5 w-1.5 rounded-full bg-text-primary"
                />
              )}
            </button>
          );
        })}
      </div>

      {/* 16px centered hairline divider */}
      <div aria-hidden="true" className="my-2 h-px w-4 shrink-0 bg-border-primary/70" />

      {/* Middle sessions zone: A1 24px equal-diameter slim stadium capsules */}
      <div
        onScroll={hideFlyoutNow}
        className="flex min-h-0 w-full flex-1 flex-col items-center gap-2 overflow-y-auto overflow-x-hidden py-0.5 [scrollbar-width:none] [&::-webkit-scrollbar]:hidden"
      >
        {projectGroups.map((group) => {
          const isCollapsed = collapsedProjects.has(group.path);
          const hasActiveSession = group.sessions.some((session) => session.id === activeSessionId);
          const hasStreamingSession = group.sessions.some((session) => isStreamingState(session.id));

          return (
            <div
              key={group.path}
              data-testid="rail-project-capsule"
              data-project-path={group.path}
              data-collapsed={String(isCollapsed)}
              data-has-active={String(hasActiveSession)}
              className={cn(
                'flex w-6 shrink-0 flex-col items-center rounded-full border py-1 transition-colors',
                isCollapsed && hasActiveSession
                  ? 'border-border-secondary bg-background-primary text-text-primary'
                  : 'border-border-primary/55 bg-text-primary/[0.045]'
              )}
            >
              <button
                type="button"
                data-testid="rail-project-folder-button"
                aria-label={group.label}
                aria-expanded={!isCollapsed}
                onClick={() => onToggleProjectCollapsed(group.path)}
                onMouseEnter={(event) => {
                  onRequestSessionsLoad?.();
                  setFlyout({
                    kind: 'project',
                    anchorRect: event.currentTarget.getBoundingClientRect(),
                    triggerEl: event.currentTarget,
                    groupPath: group.path,
                  });
                }}
                onMouseLeave={handleInteractiveTriggerLeave}
                className="no-drag relative flex h-5 w-5 shrink-0 items-center justify-center rounded-full text-text-secondary transition-colors hover:text-text-primary focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring-primary"
              >
                {isCollapsed ? (
                  <Folder className="h-[13.5px] w-[13.5px]" strokeWidth={1.75} aria-hidden="true" />
                ) : (
                  <FolderOpen
                    className="h-[13.5px] w-[13.5px]"
                    strokeWidth={1.75}
                    aria-hidden="true"
                  />
                )}
                {isCollapsed && hasStreamingSession && (
                  <span
                    data-testid="rail-collapsed-streaming-dot"
                    aria-hidden="true"
                    className="absolute right-0.5 top-0.5 h-[3px] w-[3px] rounded-full bg-text-primary pc-rail-reply"
                  />
                )}
              </button>

              {isCollapsed ? (
                group.sessions.length > 0 && (
                  <div
                    data-testid="rail-collapsed-micro-dots"
                    aria-hidden="true"
                    className="mt-0.5 mb-0.5 flex items-center justify-center gap-[2px]"
                  >
                    {group.sessions.slice(0, 3).map((session) => (
                      <span
                        key={session.id}
                        className={cn(
                          'h-[2px] w-[2px] rounded-full',
                          hasActiveSession ? 'bg-text-primary/75' : 'bg-text-primary/35'
                        )}
                      />
                    ))}
                  </div>
                )
              ) : (
                <motion.div
                  initial={false}
                  animate={{ height: 'auto', opacity: 1 }}
                  transition={{ duration: reduceMotion ? 0 : 0.16, ease: 'easeOut' }}
                  className="flex flex-col items-center"
                >
                  {group.sessions.map((session) => {
                    const isSessionActive = session.id === activeSessionId;
                    const isStreaming = isStreamingState(session.id);
                    const title = session.name || labels.untitledSession;
                    return (
                      <button
                        key={session.id}
                        type="button"
                        data-testid="rail-session-dot"
                        data-rail-session-id={session.id}
                        data-active={String(isSessionActive)}
                        data-streaming={String(isStreaming)}
                        aria-busy={isStreaming}
                        aria-description={isStreaming ? labels.statusStreaming : undefined}
                        aria-label={title}
                        aria-current={isSessionActive ? 'page' : undefined}
                        onClick={() => {
                          hideFlyoutNow();
                          onSelectProjectSession(group.path, session.id);
                        }}
                        onMouseEnter={(event) =>
                          setFlyout({
                            kind: 'session',
                            anchorRect: event.currentTarget.getBoundingClientRect(),
                            triggerEl: event.currentTarget,
                            groupLabel: group.label,
                            sessionName: title,
                            sessionId: session.id,
                            isTemporary: false,
                          })
                        }
                        onMouseLeave={hideFlyoutNow}
                        onFocus={(event) =>
                          setFlyout({
                            kind: 'session',
                            anchorRect: event.currentTarget.getBoundingClientRect(),
                            triggerEl: event.currentTarget,
                            groupLabel: group.label,
                            sessionName: title,
                            sessionId: session.id,
                            isTemporary: false,
                          })
                        }
                        onBlur={hideFlyoutNow}
                        className="group/dot no-drag flex h-[14px] w-5 shrink-0 items-center justify-center focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring-primary rounded-full"
                      >
                        <span
                          data-testid="rail-session-dot-glyph"
                          aria-hidden="true"
                          className={cn(
                            'rounded-full transition-colors',
                            isSessionActive
                              ? 'h-[5px] w-[5px] bg-text-primary'
                              : 'h-[4.5px] w-[4.5px] bg-text-primary/25 group-hover/dot:bg-text-primary/60',
                            isStreaming && 'pc-rail-reply'
                          )}
                        />
                      </button>
                    );
                  })}
                </motion.div>
              )}
            </div>
          );
        })}

        {/* 12px hairline divider + 24px vertical dashed temporary capsule */}
        {temporarySessions.length > 0 && (
          <>
            {projectGroups.length > 0 && (
              <div aria-hidden="true" className="h-px w-3 shrink-0 bg-border-primary/70" />
            )}
            <div
              data-testid="rail-temporary-capsule"
              data-collapsed={String(!isTemporaryExpanded)}
              data-has-active={String(hasActiveTempSession)}
              className={cn(
                'flex w-6 shrink-0 flex-col items-center rounded-full border border-dashed py-1 transition-colors',
                !isTemporaryExpanded && hasActiveTempSession
                  ? 'border-text-primary/45 bg-background-primary text-text-primary'
                  : 'border-border-secondary/85 bg-transparent'
              )}
            >
              <button
                type="button"
                data-testid="rail-temporary-toggle-button"
                aria-label={labels.temporaryChats}
                aria-expanded={isTemporaryExpanded}
                onClick={onToggleTemporaryExpanded}
                onMouseEnter={(event) => {
                  onRequestSessionsLoad?.();
                  setFlyout({
                    kind: 'temporary',
                    anchorRect: event.currentTarget.getBoundingClientRect(),
                    triggerEl: event.currentTarget,
                  });
                }}
                onMouseLeave={handleInteractiveTriggerLeave}
                className="no-drag relative flex h-5 w-5 shrink-0 items-center justify-center rounded-full text-text-secondary transition-colors hover:text-text-primary focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring-primary"
              >
                <TemporaryBubbleIcon />
                {!isTemporaryExpanded && hasStreamingTempSession && (
                  <span
                    data-testid="rail-collapsed-streaming-dot"
                    aria-hidden="true"
                    className="absolute right-0.5 top-0.5 h-[3px] w-[3px] rounded-full bg-text-primary pc-rail-reply"
                  />
                )}
              </button>

              {!isTemporaryExpanded ? (
                <div
                  data-testid="rail-collapsed-micro-dots"
                  aria-hidden="true"
                  className="mt-0.5 mb-0.5 flex items-center justify-center gap-[2px]"
                >
                  {temporarySessions.slice(0, 3).map((session) => (
                    <span
                      key={session.id}
                      className={cn(
                        'h-[2px] w-[2px] rounded-full',
                        hasActiveTempSession ? 'bg-text-primary/75' : 'bg-text-primary/35'
                      )}
                    />
                  ))}
                </div>
              ) : (
                <div className="flex flex-col items-center">
                  {temporarySessions.map((session) => {
                    const isSessionActive = session.id === activeSessionId;
                    const isStreaming = isStreamingState(session.id);
                    const title = session.name || labels.untitledSession;
                    return (
                      <button
                        key={session.id}
                        type="button"
                        data-testid="rail-temp-session-dot"
                        data-rail-session-id={session.id}
                        data-active={String(isSessionActive)}
                        data-streaming={String(isStreaming)}
                        aria-busy={isStreaming}
                        aria-description={isStreaming ? labels.statusStreaming : undefined}
                        aria-label={title}
                        aria-current={isSessionActive ? 'page' : undefined}
                        onClick={() => {
                          hideFlyoutNow();
                          onSelectTemporarySession(session.id);
                        }}
                        onMouseEnter={(event) =>
                          setFlyout({
                            kind: 'session',
                            anchorRect: event.currentTarget.getBoundingClientRect(),
                            triggerEl: event.currentTarget,
                            groupLabel: labels.temporaryChats,
                            sessionName: title,
                            sessionId: session.id,
                            isTemporary: true,
                          })
                        }
                        onMouseLeave={hideFlyoutNow}
                        onFocus={(event) =>
                          setFlyout({
                            kind: 'session',
                            anchorRect: event.currentTarget.getBoundingClientRect(),
                            triggerEl: event.currentTarget,
                            groupLabel: labels.temporaryChats,
                            sessionName: title,
                            sessionId: session.id,
                            isTemporary: true,
                          })
                        }
                        onBlur={hideFlyoutNow}
                        className="group/dot no-drag flex h-[14px] w-5 shrink-0 items-center justify-center focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring-primary rounded-full"
                      >
                        <span
                          data-testid="rail-session-dot-glyph"
                          aria-hidden="true"
                          className={cn(
                            'rounded-full transition-colors',
                            isSessionActive
                              ? 'h-[5px] w-[5px] bg-text-primary'
                              : 'h-[4.5px] w-[4.5px] border-[1.35px] border-text-primary/30 bg-transparent group-hover/dot:border-text-primary/65',
                            isStreaming && 'pc-rail-reply'
                          )}
                        />
                      </button>
                    );
                  })}
                </div>
              )}
            </div>
          </>
        )}
      </div>

      {/* Keep the account at the bottom, even when an update is available. */}
      <div
        data-testid="sidebar-collapsed-footer"
        className="flex shrink-0 flex-col items-center gap-1.5 pt-1.5 pb-2"
      >
        <div aria-hidden="true" className="mb-0.5 h-px w-4 bg-border-primary/70" />
        <ProjectResources
          directory={resourceDirectory}
          triggerLabel={labels.dashboard}
          triggerTestId="sidebar-dashboard-button"
          className="ml-0"
          popoverSide="right"
          popoverAlign="end"
          compact
          onTriggerPointerEnter={hideFlyoutNow}
        />
        {updateNotice}
        <button
          type="button"
          data-testid="sidebar-settings-button"
          onClick={() => {
            hideFlyoutNow();
            onOpenSettings();
          }}
          onMouseEnter={(event) =>
            setFlyout({
              kind: 'footer',
              anchorRect: event.currentTarget.getBoundingClientRect(),
              triggerEl: event.currentTarget,
              title: labels.settings,
            })
          }
          onMouseLeave={hideFlyoutNow}
          onFocus={(event) =>
            setFlyout({
              kind: 'footer',
              anchorRect: event.currentTarget.getBoundingClientRect(),
              triggerEl: event.currentTarget,
              title: labels.settings,
            })
          }
          onBlur={hideFlyoutNow}
          aria-label={labels.settings}
          aria-current={isSettingsActive ? 'page' : undefined}
          className={cn(
            'no-drag inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-lg transition-colors outline-none focus-visible:ring-2 focus-visible:ring-ring-primary',
            isSettingsActive
              ? 'bg-background-tertiary text-text-primary'
              : 'text-text-tertiary hover:bg-background-tertiary/70 hover:text-text-primary'
          )}
        >
          <Settings className="h-4 w-4" strokeWidth={1.75} aria-hidden="true" />
        </button>
        <div
          data-testid="sidebar-account-slot"
          tabIndex={0}
          aria-label={labels.accountTitle}
          onMouseEnter={(event) =>
            setFlyout({
              kind: 'footer',
              anchorRect: event.currentTarget.getBoundingClientRect(),
              triggerEl: event.currentTarget,
              title: labels.accountTitle,
              subtitle: labels.accountSubtitle,
            })
          }
          onMouseLeave={hideFlyoutNow}
          onFocus={(event) =>
            setFlyout({
              kind: 'footer',
              anchorRect: event.currentTarget.getBoundingClientRect(),
              triggerEl: event.currentTarget,
              title: labels.accountTitle,
              subtitle: labels.accountSubtitle,
            })
          }
          onBlur={hideFlyoutNow}
          className="no-drag flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-background-tertiary text-text-secondary transition-colors hover:text-text-primary select-none outline-none focus-visible:ring-2 focus-visible:ring-ring-primary"
        >
          <User className="h-3.5 w-3.5" strokeWidth={1.75} aria-hidden="true" />
        </div>
      </div>

      {renderFlyout()}
    </div>
  );
};
