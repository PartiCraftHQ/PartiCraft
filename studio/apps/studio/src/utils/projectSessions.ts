import type { SessionListItem } from '../acp/sessions';

export interface ProjectGroup {
  path: string;
  label: string;
  sessions: SessionListItem[];
  lastActivityAt: string;
}

function getSessionActivityTime(session: SessionListItem): string {
  return session.lastMessageAt ?? session.updatedAt;
}

const UNKNOWN_PROJECT_LABEL = 'Unknown';

export function normalizeProjectPath(workingDir: string): string {
  const normalized = workingDir.trim();
  if (!normalized) {
    return '';
  }

  const withoutTrailingSeparators = normalized.replace(/[\\/]+$/, '');
  return withoutTrailingSeparators || normalized;
}

/**
 * Session workspaces live below <project>/conversations/<conversation>. Keep
 * navigation grouped by the project root instead of treating every session
 * workspace as its own project. Legacy sessions that still point directly at
 * a working directory continue to group by that directory.
 */
export function getProjectRootFromWorkingDir(workingDir: string): string {
  const normalized = normalizeProjectPath(workingDir);
  if (!normalized) return '';
  const match = /[\\/]conversations[\\/][^\\/]+$/i.exec(normalized);
  if (match) return normalizeProjectPath(normalized.slice(0, match.index));
  return normalized;
}

export function getProjectLabel(workingDir: string): string {
  const normalized = workingDir.trim();
  if (!normalized) {
    return UNKNOWN_PROJECT_LABEL;
  }

  const withoutTrailingSeparators = normalizeProjectPath(workingDir);
  if (!withoutTrailingSeparators) {
    return normalized;
  }

  const parts = withoutTrailingSeparators.split(/[\\/]+/);
  return parts[parts.length - 1] || normalized;
}

export function groupSessionsByProject(
  sessions: SessionListItem[],
  order: 'activity' | 'created' = 'activity'
): ProjectGroup[] {
  const groups = new Map<string, SessionListItem[]>();

  for (const session of sessions) {
    const path = getProjectRootFromWorkingDir(session.workingDir);
    const existing = groups.get(path);
    if (existing) {
      existing.push(session);
    } else {
      groups.set(path, [session]);
    }
  }

  const baseGroups = Array.from(groups.entries()).map(([path, projectSessions]) => {
    const created = (session: SessionListItem) => Date.parse(session.createdAt) || 0;
    const sortedSessions = [...projectSessions].sort((a, b) =>
      order === 'created'
        ? created(b) - created(a) || a.id.localeCompare(b.id)
        : new Date(getSessionActivityTime(b)).getTime() -
          new Date(getSessionActivityTime(a)).getTime()
    );
    return {
      path,
      label: getProjectLabel(path),
      sessions: sortedSessions,
      lastActivityAt: projectSessions.reduce(
        (latest, session) =>
          Date.parse(getSessionActivityTime(session)) > (Date.parse(latest) || 0)
            ? getSessionActivityTime(session)
            : latest,
        ''
      ),
    };
  });

  const labelCounts = baseGroups.reduce((counts, group) => {
    counts.set(group.label, (counts.get(group.label) ?? 0) + 1);
    return counts;
  }, new Map<string, number>());

  return baseGroups
    .map((group) => ({
      ...group,
      label:
        (labelCounts.get(group.label) ?? 0) > 1
          ? getDisambiguatedProjectLabel(group.path)
          : group.label,
    }))
    .sort((a, b) =>
      order === 'created'
        ? (Date.parse(b.sessions[0]?.createdAt) || 0) -
            (Date.parse(a.sessions[0]?.createdAt) || 0) || a.path.localeCompare(b.path)
        : new Date(b.lastActivityAt).getTime() - new Date(a.lastActivityAt).getTime()
    );
}

function getDisambiguatedProjectLabel(workingDir: string): string {
  const withoutTrailingSeparators = normalizeProjectPath(workingDir);
  if (!withoutTrailingSeparators) {
    return UNKNOWN_PROJECT_LABEL;
  }
  const parts = withoutTrailingSeparators.split(/[\\/]+/).filter(Boolean);
  if (parts.length >= 2) {
    return `${parts[parts.length - 2]}/${parts[parts.length - 1]}`;
  }

  return getProjectLabel(workingDir);
}
