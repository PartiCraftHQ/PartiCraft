import { useState, useEffect, useRef, useCallback, useMemo } from 'react';
import { useNavigate, useLocation, useSearchParams } from 'react-router';
import { useChatContext } from '../contexts/ChatContext';
import { getSessionDisplayName } from '../sessions';
import { AppEvents } from '../constants/events';
import type { Session } from '../types/session';
import {
  acpGetSessionListItem,
  acpListRecentSessions,
  type SessionListItem,
} from '../acp/sessions';
import { groupSessionsByProject } from '../utils/projectSessions';
import { captureSessionLifecycle, isCurrentSessionLifecycle } from '../acp/sessionLifecycle';

// A project tree must not silently lose older conversations after 25 chats.
// Only session metadata is loaded here; conversation content stays lazy.
const MAX_RECENT_SESSIONS = Number.POSITIVE_INFINITY;
const COLD_START_RETRY_DELAYS_MS = [400, 1200] as const;

function pairSessionPath(sessionId: string): string {
  const searchParams = new URLSearchParams({ resumeSessionId: sessionId });
  return `/pair?${searchParams.toString()}`;
}

export function prependUnique(
  prev: SessionListItem[],
  session: SessionListItem
): SessionListItem[] {
  if (prev.some((s) => s.id === session.id)) return prev;
  return [session, ...prev].slice(0, MAX_RECENT_SESSIONS);
}

function mergeWithEmptyLocals(
  prev: SessionListItem[],
  listed: SessionListItem[]
): SessionListItem[] {
  const emptyLocals = prev.filter(
    (local) => local.messageCount === 0 && !listed.some((s) => s.id === local.id)
  );
  return [...emptyLocals, ...listed].slice(0, MAX_RECENT_SESSIONS);
}

export function sessionToListItem(s: Session): SessionListItem {
  return {
    id: s.id,
    name: getSessionDisplayName(s),
    workingDir: s.working_dir,
    updatedAt: s.updated_at,
    messageCount: s.message_count,
    lastMessageAt: s.last_message_at ?? undefined,
    createdAt: s.created_at,
    archivedAt: s.archived_at ?? undefined,
    projectId: s.project_id ?? undefined,
    providerId: s.provider_name ?? undefined,
    modelId: s.model_config?.model_name ?? undefined,
    userSetName: s.user_set_name ?? undefined,
    hasRecipe: !!s.recipe,
  };
}

export function useNavigationSessions() {
  const navigate = useNavigate();
  const location = useLocation();
  const [searchParams] = useSearchParams();
  const chatContext = useChatContext();

  const [recentSessions, setRecentSessions] = useState<SessionListItem[]>([]);
  const [isLoadingSessions, setIsLoadingSessions] = useState(true);
  const [hasLoadedSessions, setHasLoadedSessions] = useState(false);
  const latestFetchIdRef = useRef(0);
  const hasLoadedSessionsRef = useRef(false);
  const isFetchingRef = useRef(false);
  const mountedRef = useRef(true);
  const retryTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const recentSessionsByProject = useMemo(
    // Background replies update activity continuously. Keep the project tree
    // stationary so the active/hovered row cannot jump under the pointer.
    () => groupSessionsByProject(recentSessions, 'created'),
    [recentSessions]
  );
  const lastSessionIdRef = useRef<string | null>(null);

  const activeSessionId = searchParams.get('resumeSessionId') ?? undefined;
  const currentSessionId =
    location.pathname === '/pair' ? searchParams.get('resumeSessionId') : null;

  useEffect(() => {
    if (currentSessionId) {
      lastSessionIdRef.current = currentSessionId;
    }
  }, [currentSessionId]);

  const runFetchSessions = useCallback(async (retryAttempt: number) => {
    if (retryTimerRef.current !== null) {
      clearTimeout(retryTimerRef.current);
      retryTimerRef.current = null;
    }
    const fetchId = ++latestFetchIdRef.current;
    isFetchingRef.current = true;
    setIsLoadingSessions(true);
    try {
      const sessions = await acpListRecentSessions(MAX_RECENT_SESSIONS);
      if (mountedRef.current && fetchId === latestFetchIdRef.current) {
        hasLoadedSessionsRef.current = true;
        setHasLoadedSessions(true);
        setRecentSessions(sessions);
        isFetchingRef.current = false;
        setIsLoadingSessions(false);
      }
    } catch (error) {
      console.error('Failed to fetch sessions:', error);
      if (mountedRef.current && fetchId === latestFetchIdRef.current) {
        const nextDelay =
          !hasLoadedSessionsRef.current && retryAttempt < COLD_START_RETRY_DELAYS_MS.length
            ? COLD_START_RETRY_DELAYS_MS[retryAttempt]
            : null;
        if (nextDelay !== null) {
          retryTimerRef.current = setTimeout(() => {
            retryTimerRef.current = null;
            if (mountedRef.current && fetchId === latestFetchIdRef.current) {
              void runFetchSessions(retryAttempt + 1);
            }
          }, nextDelay);
        } else {
          isFetchingRef.current = false;
          setIsLoadingSessions(false);
        }
      }
    }
  }, []);

  const fetchSessions = useCallback(async () => {
    await runFetchSessions(0);
  }, [runFetchSessions]);

  const ensureSessionsLoaded = useCallback(() => {
    if (!hasLoadedSessionsRef.current && !isFetchingRef.current) {
      void runFetchSessions(0);
    }
  }, [runFetchSessions]);

  useEffect(() => {
    mountedRef.current = true;
    void runFetchSessions(0);
    const handleWindowFocus = () => {
      if (!hasLoadedSessionsRef.current && !isFetchingRef.current) {
        void runFetchSessions(0);
      }
    };
    window.addEventListener('focus', handleWindowFocus);
    return () => {
      mountedRef.current = false;
      if (retryTimerRef.current !== null) {
        clearTimeout(retryTimerRef.current);
        retryTimerRef.current = null;
      }
      window.removeEventListener('focus', handleWindowFocus);
    };
  }, [runFetchSessions]);

  // A list refresh that still omits the active session must not restart an in-flight lookup,
  // while a completed failed lookup must remain retryable on the next list refresh.
  const activeSessionListed = useMemo(
    () => !!activeSessionId && recentSessions.some((s) => s.id === activeSessionId),
    [activeSessionId, recentSessions]
  );
  const activeLookupRef = useRef<{
    sessionId: string;
    generation: number;
    disposed: boolean;
  } | null>(null);

  useEffect(() => {
    return () => {
      if (activeLookupRef.current) {
        activeLookupRef.current.disposed = true;
        activeLookupRef.current = null;
      }
    };
  }, [activeSessionId, activeSessionListed]);

  useEffect(() => {
    if (!activeSessionId || activeSessionListed) return;
    const generation = captureSessionLifecycle(activeSessionId);
    if (!isCurrentSessionLifecycle(activeSessionId, generation)) return;
    const current = activeLookupRef.current;
    if (
      current &&
      !current.disposed &&
      current.sessionId === activeSessionId &&
      current.generation === generation
    ) {
      return;
    }
    if (current) {
      current.disposed = true;
    }
    const lookup = { sessionId: activeSessionId, generation, disposed: false };
    activeLookupRef.current = lookup;

    acpGetSessionListItem(activeSessionId)
      .then((item) => {
        if (activeLookupRef.current === lookup) {
          activeLookupRef.current = null;
        }
        if (lookup.disposed || !mountedRef.current || !isCurrentSessionLifecycle(activeSessionId, generation)) return;
        setRecentSessions((prev) => prependUnique(prev, item));
      })
      .catch((error) => {
        if (activeLookupRef.current === lookup) {
          activeLookupRef.current = null;
        }
        if (lookup.disposed || !mountedRef.current || !isCurrentSessionLifecycle(activeSessionId, generation)) return;
        console.error('Failed to fetch active session:', error);
      });
  }, [activeSessionId, activeSessionListed, recentSessions]);

  useEffect(() => {
    let pollingTimeouts: ReturnType<typeof setTimeout>[] = [];
    let isPolling = false;

    const handleSessionCreated = (event: Event) => {
      const { session } = (event as CustomEvent<{ session?: Session }>).detail || {};
      if (session) {
        setRecentSessions((prev) => prependUnique(prev, sessionToListItem(session)));
      }

      if (isPolling) return;
      isPolling = true;

      const pollIntervalMs = 300;
      const maxPollDurationMs = 10000;
      const maxPolls = maxPollDurationMs / pollIntervalMs;
      let pollCount = 0;

      const pollForUpdates = async () => {
        pollCount++;
        try {
          const listed = await acpListRecentSessions(MAX_RECENT_SESSIONS);
          setRecentSessions((prev) => mergeWithEmptyLocals(prev, listed));
        } catch (error) {
          console.error('Failed to poll sessions:', error);
        }

        if (pollCount < maxPolls) {
          const timeout = setTimeout(pollForUpdates, pollIntervalMs);
          pollingTimeouts.push(timeout);
        } else {
          isPolling = false;
        }
      };

      pollForUpdates();
    };

    window.addEventListener(AppEvents.SESSION_CREATED, handleSessionCreated);
    return () => {
      window.removeEventListener(AppEvents.SESSION_CREATED, handleSessionCreated);
      pollingTimeouts.forEach(clearTimeout);
    };
  }, []);

  useEffect(() => {
    let fetchVersion = 0;

    const handleSessionDeleted = (event: Event) => {
      const { sessionId } = (event as CustomEvent<{ sessionId: string }>).detail;

      setRecentSessions((prev) => prev.filter((session) => session.id !== sessionId));

      if (lastSessionIdRef.current === sessionId) {
        lastSessionIdRef.current = null;
      }
      const version = ++fetchVersion;
      acpListRecentSessions(MAX_RECENT_SESSIONS)
        .then((sessions) => {
          if (version !== fetchVersion) return;
          setRecentSessions(sessions.filter((session) => session.id !== sessionId));
        })
        .catch((error) => console.error('Failed to fetch sessions:', error));
    };

    const handleSessionRenamed = (event: Event) => {
      const { sessionId, newName, userInitiated } = (
        event as CustomEvent<{ sessionId: string; newName: string; userInitiated?: boolean }>
      ).detail;

      setRecentSessions((prev) =>
        prev.map((session) =>
          session.id === sessionId
            ? { ...session, name: newName, ...(userInitiated && { user_set_name: true }) }
            : session
        )
      );
    };

    window.addEventListener(AppEvents.SESSION_DELETED, handleSessionDeleted);
    window.addEventListener(AppEvents.SESSION_RENAMED, handleSessionRenamed);

    return () => {
      window.removeEventListener(AppEvents.SESSION_DELETED, handleSessionDeleted);
      window.removeEventListener(AppEvents.SESSION_RENAMED, handleSessionRenamed);
    };
  }, []);

  const handleNavClick = useCallback(
    (path: string) => {
      if (path === '/pair') {
        const sessionId =
          currentSessionId || lastSessionIdRef.current || chatContext?.chat?.sessionId;
        if (sessionId && sessionId.length > 0) {
          navigate(pairSessionPath(sessionId));
        } else {
          navigate('/');
        }
      } else {
        navigate(path);
      }
    },
    [navigate, currentSessionId, chatContext?.chat?.sessionId]
  );

  const handleSessionClick = useCallback(
    (sessionId: string) => {
      navigate(pairSessionPath(sessionId));
    },
    [navigate]
  );

  return {
    recentSessions,
    recentSessionsByProject,
    isLoadingSessions,
    hasLoadedSessions,
    activeSessionId,
    fetchSessions,
    ensureSessionsLoaded,
    handleNavClick,
    handleSessionClick,
  };
}
