import React, { useCallback, useEffect, useRef, useState } from 'react';
import { IpcRendererEvent } from 'electron';
import { Outlet, useLocation, useNavigate } from 'react-router';
import { motion } from 'framer-motion';
import { ArrowLeft, PanelLeft } from 'lucide-react';
import { defineMessages, useIntl } from '../../i18n';
import { Button } from '../ui/button';
import { HintTooltip } from '../ui/Tooltip';
import { PartiCraftLogo, PartiCraftMark } from '../PartiCraftLogo';
import ChatSessionsContainer from '../ChatSessionsContainer';
import { useChatContext } from '../../contexts/ChatContext';
import { NavigationProvider, useNavigationContext } from './NavigationContext';
import { AmbientWaterWaveBackdrop } from '../AmbientWaterWaveBackdrop';
import { useUiPreferences } from '../../utils/uiPreferences';
import { Navigation } from './NavigationPanel';
import { SidebarUpdateNotice, updateMessages, useAppUpdates } from './UpdateNotificationPopover';
import { UpdateStartupDialog } from './UpdateStartupDialog';
import { NAV_DIMENSIONS, Z_INDEX } from './constants';
import { cn } from '../../utils';
import { UserInput } from '../../types/message';
import SimulationWorkspace from '../Simulation/SimulationWorkspace';
import { ProjectProvider } from '../../projects/ProjectContext';
import { useJobNotifications } from '../../jobs/useJobNotifications';
import { lastConversationUrl, rememberConversation } from '../../utils/lastConversation';
import { formatAppVersionTag, getRendererAppVersionTag } from '../../utils/appVersion';

const i18n = defineMessages({
  openNavigation: {
    id: 'appLayout.openNavigation',
    defaultMessage: 'Open navigation',
  },
  collapseNavigation: {
    id: 'appLayout.collapseNavigation',
    defaultMessage: 'Collapse navigation',
  },
  returnToConversation: { id: 'navigation.returnToConversation', defaultMessage: 'Return to last conversation' },
});

const DISMISSED_UPDATE_KEY = 'PARTICRAFT_DISMISSED_UPDATE';

interface AppLayoutContentProps {
  activeSessions: Array<{
    sessionId: string;
    initialMessage?: UserInput;
    noAutoSubmit?: boolean;
  }>;
}

const AppLayoutContent: React.FC<AppLayoutContentProps> = ({ activeSessions }) => {
  useJobNotifications();
  const intl = useIntl();
  const location = useLocation();
  const navigate = useNavigate();
  useEffect(() => rememberConversation(location.pathname, location.search), [location.pathname, location.search]);
  const safeIsMacOS = (window?.electron?.platform || 'darwin') === 'darwin';
  const chatContext = useChatContext();
  const { transparentSidebar, homePageBackground } = useUiPreferences();
  const [transparencyQuery] = useState(() =>
    window.matchMedia?.('(prefers-reduced-transparency: reduce), (forced-colors: active)')
  );
  const [reduceTransparency, setReduceTransparency] = useState(transparencyQuery?.matches);
  useEffect(() => {
    if (!transparencyQuery) return;
    const sync = () => setReduceTransparency(transparencyQuery.matches);
    sync();
    transparencyQuery.addEventListener('change', sync);
    return () => transparencyQuery.removeEventListener('change', sync);
  }, [transparencyQuery]);
  const sharedBackdrop =
    location.pathname === '/' &&
    homePageBackground === 'ambient' &&
    transparentSidebar &&
    !reduceTransparency;
  const isOnPairRoute = location.pathname === '/pair';
  const isOnSettingsRoute = location.pathname === '/settings';
  const hasScheduleBack =
    location.pathname === '/schedules' && Boolean(new URLSearchParams(location.search).get('scheduleId'));

  const [isFullScreen, setIsFullScreen] = useState(false);

  useEffect(() => {
    if (!safeIsMacOS) return;
    window.electron
      .getIsFullScreen()
      .then(setIsFullScreen)
      .catch(() => {});
    const handler = (_event: IpcRendererEvent, ...args: unknown[]) => {
      setIsFullScreen(Boolean(args[0]));
    };
    window.electron.on('fullscreen-change', handler);
    return () => window.electron.off('fullscreen-change', handler);
  }, [safeIsMacOS]);

  const { isNavExpanded, setIsNavExpanded, navWidth, setNavWidth } = useNavigationContext();
  const updates = useAppUpdates();
  const release = updates?.updateAvailable ? updates.release : null;
  const [updateRequested, setUpdateRequested] = useState(false);
  const [dismissedUpdate, setDismissedUpdate] = useState(() =>
    window.sessionStorage.getItem(DISMISSED_UPDATE_KEY)
  );
  const showUpdate = () => setUpdateRequested(true);
  const [isDragging, setIsDragging] = useState(false);
  const isResizing = useRef(false);
  const startX = useRef(0);
  const startWidth = useRef(0);

  const handleResizeMouseDown = useCallback(
    (e: React.MouseEvent) => {
      isResizing.current = true;
      startX.current = e.clientX;
      startWidth.current = navWidth;
      setIsDragging(true);
      e.preventDefault();
    },
    [navWidth]
  );

  useEffect(() => {
    const handleMouseMove = (e: MouseEvent) => {
      if (!isResizing.current) return;
      setNavWidth(startWidth.current + (e.clientX - startX.current));
    };
    const handleMouseUp = () => {
      if (isResizing.current) {
        isResizing.current = false;
        setIsDragging(false);
      }
    };
    window.addEventListener('mousemove', handleMouseMove);
    window.addEventListener('mouseup', handleMouseUp);
    return () => {
      window.removeEventListener('mousemove', handleMouseMove);
      window.removeEventListener('mouseup', handleMouseUp);
    };
  }, [setNavWidth]);

  if (!chatContext) {
    throw new Error('AppLayoutContent must be used within ChatProvider');
  }

  const { setChat } = chatContext;

  if (isOnSettingsRoute) {
    return (
      <div className="pc-app-shell relative flex h-full w-full flex-1 bg-background-secondary">
        <Outlet />
        <div className="hidden">
          <ChatSessionsContainer
            setChat={setChat}
            activeSessions={activeSessions}
          />
        </div>
      </div>
    );
  }

  const needsTrafficLightInset = safeIsMacOS && !isFullScreen;
  const compactHeader = navWidth < 220;
  const appVersionTag = getRendererAppVersionTag();
  const navToggleTitle = intl.formatMessage(
    isNavExpanded ? i18n.collapseNavigation : i18n.openNavigation
  );

  return (
    <div
      className="pc-app-shell flex min-w-0 flex-1 w-full h-full relative animate-fade-in bg-background-secondary flex-row"
      data-shared-backdrop={sharedBackdrop || undefined}
    >
      {sharedBackdrop && <AmbientWaterWaveBackdrop />}
      {release && (
        <UpdateStartupDialog
          release={release}
          requested={updateRequested}
          onClose={() => setUpdateRequested(false)}
          sidebarWidth={isNavExpanded ? navWidth : NAV_DIMENSIONS.RAIL_WIDTH}
        />
      )}
      <div
        style={{
          zIndex: Z_INDEX.HEADER,
          width: isNavExpanded ? navWidth : NAV_DIMENSIONS.RAIL_WIDTH,
        }}
        className={cn(
          'pc-nav-header absolute left-0 flex h-10 items-center',
          isNavExpanded ? 'justify-between gap-2 pl-3 pr-2' : 'justify-center px-0',
          isNavExpanded && compactHeader && 'gap-1.5 pl-1.5 pr-1',
          needsTrafficLightInset ? 'top-8' : 'top-0'
        )}
      >
        {isNavExpanded ? (
          <>
            <div className={cn('flex min-w-0 items-center gap-2', compactHeader && 'gap-1')}>
              <PartiCraftLogo className="h-5 w-auto min-w-0 shrink object-contain object-left" />
              <div
                data-testid="sidebar-app-version"
                className={cn(
                  'flex shrink-0 select-none items-center gap-1.5 pl-1 leading-none',
                  compactHeader && 'gap-1 pl-0'
                )}
              >
                <span
                  data-testid="sidebar-beta-badge"
                  className={cn('pc-beta-badge', compactHeader && 'px-1! text-[10px]!')}
                >
                  Beta
                </span>
                {release ? (
                  <button
                    type="button"
                    className="no-drag relative cursor-pointer py-1 font-mono text-xs leading-[1.45] text-text-secondary tabular-nums hover:text-text-primary"
                    aria-haspopup="dialog"
                    aria-label={intl.formatMessage(updateMessages.availableVersion, {
                      version: formatAppVersionTag(release.version),
                    })}
                    onClick={showUpdate}
                  >
                    {appVersionTag}
                    <span
                      aria-hidden="true"
                      data-testid="sidebar-version-dot"
                      className="absolute -right-1.5 top-0.5 h-1.5 w-1.5 rounded-full bg-accent"
                    />
                  </button>
                ) : (
                  <span className="font-mono text-xs leading-[1.45] tabular-nums text-text-secondary">
                    {appVersionTag}
                  </span>
                )}
              </div>
            </div>
            <HintTooltip content={navToggleTitle} side="bottom">
              <Button
                onClick={() => setIsNavExpanded(false)}
                className={cn('no-drag shrink-0 rounded-lg', compactHeader && 'w-6 has-[>svg]:px-0')}
                variant="ghost"
                size="xs"
                aria-label={navToggleTitle}
                aria-expanded={true}
                aria-controls="workspace-navigation"
              >
                <PanelLeft className="h-4 w-4" strokeWidth={1.75} />
              </Button>
            </HintTooltip>
          </>
        ) : (
          <HintTooltip content={navToggleTitle} side="right">
            <Button
              type="button"
              data-testid="sidebar-rail-expand-button"
              onClick={() => setIsNavExpanded(true)}
              className="pc-rail-toggle group/rail-logo no-drag relative flex h-8 w-8 shrink-0 items-center justify-center rounded-lg p-0"
              variant="ghost"
              size="xs"
              aria-label={navToggleTitle}
              aria-expanded={false}
              aria-controls="workspace-navigation"
            >
              <PartiCraftMark
                size={22}
                className="pc-rail-mark transition-opacity duration-150 group-hover/rail-logo:opacity-0 group-focus-visible/rail-logo:opacity-0"
              />
              <PanelLeft
                className="pc-rail-open pointer-events-none absolute h-4 w-4 opacity-0 transition-opacity duration-150 group-hover/rail-logo:opacity-100 group-focus-visible/rail-logo:opacity-100"
                strokeWidth={1.75}
                aria-hidden="true"
              />
              {release && (
                <span
                  aria-hidden="true"
                  data-testid="sidebar-update-dot"
                  className="pointer-events-none absolute right-0.5 top-0.5 h-2 w-2 rounded-full bg-accent ring-2 ring-background-secondary"
                />
              )}
            </Button>
          </HintTooltip>
        )}
      </div>

      {/* Unified calm outer shell with inset floating rounded canvas sheets (18px). */}
      <div className="flex min-w-0 flex-1 w-full h-full min-h-0 flex-row pb-2 pr-2">
        <motion.div
          key="nav"
          initial={false}
          animate={{ width: isNavExpanded ? navWidth : NAV_DIMENSIONS.RAIL_WIDTH }}
          transition={
            isDragging ? { duration: 0 } : { type: 'spring', stiffness: 400, damping: 40 }
          }
          // Cover the row's pb-2 gutter without shifting any navigation controls.
          style={{ height: sharedBackdrop ? 'calc(100% + 0.5rem)' : '100%' }}
          className="relative flex-shrink-0 overflow-hidden h-full"
          data-nav-expanded={String(isNavExpanded)}
        >
          <div
            id="workspace-navigation"
            className={cn(
              'pc-pane h-full w-full overflow-hidden',
              sharedBackdrop && 'pb-2',
              needsTrafficLightInset ? 'pt-[72px]' : 'pt-10'
            )}
          >
            <Navigation
              updateNotice={
                release && (!isNavExpanded || dismissedUpdate !== release.version) && (
                  <SidebarUpdateNotice
                    release={release}
                    compact={!isNavExpanded}
                    onOpen={showUpdate}
                    onDismiss={() => {
                      window.sessionStorage.setItem(DISMISSED_UPDATE_KEY, release.version);
                      setDismissedUpdate(release.version);
                    }}
                  />
                )
              }
            />
          </div>
          {isNavExpanded && (
            <div
              aria-hidden="true"
              className={cn(
                'absolute right-0 top-2 bottom-2 z-10 w-1.5 cursor-col-resize rounded-full transition-colors hover:bg-border-tertiary/50 active:bg-text-tertiary/45',
                isDragging && 'bg-text-tertiary/45'
              )}
              onMouseDown={handleResizeMouseDown}
            />
          )}
        </motion.div>

        {/* Main conversation & workspace inset floating rounded sheet. */}
        <div className="pc-chat-surface pc-inset-sheet relative ml-2 flex-1 min-w-0 overflow-hidden min-h-0 rounded-[18px]">
          {!isOnPairRoute && !hasScheduleBack && location.pathname !== '/' && location.pathname !== '/jobs' && (
            <HintTooltip content={intl.formatMessage(i18n.returnToConversation)} side="right">
              <Button
                variant="ghost"
                size="xs"
                className="absolute left-5 top-10 z-20 no-drag rounded-lg"
                aria-label={intl.formatMessage(i18n.returnToConversation)}
                onClick={() => navigate(lastConversationUrl())}
              ><ArrowLeft className="h-5 w-5" /></Button>
            </HintTooltip>
          )}
          <Outlet context={sharedBackdrop ? 'shared' : homePageBackground} />
          {/* Always render ChatSessionsContainer to keep SSE connections alive.
              When navigating away from /pair, hide it with CSS */}
          <div className={isOnPairRoute ? 'contents' : 'hidden'}>
            <ChatSessionsContainer
              setChat={setChat}
              activeSessions={activeSessions}
            />
          </div>
        </div>
        <SimulationWorkspace hidden={location.pathname === '/jobs'} />
      </div>
    </div>
  );
};

interface AppLayoutProps {
  activeSessions: Array<{
    sessionId: string;
    initialMessage?: UserInput;
    noAutoSubmit?: boolean;
  }>;
}

export const AppLayout: React.FC<AppLayoutProps> = ({ activeSessions }) => {
  return (
    <NavigationProvider>
      <ProjectProvider>
        <AppLayoutContent activeSessions={activeSessions} />
      </ProjectProvider>
    </NavigationProvider>
  );
};
