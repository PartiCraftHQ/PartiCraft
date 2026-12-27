export const getInitialWorkingDir = (): string => {
  // Fall back to initial config from app startup
  return (window.appConfig?.get('PARTICRAFT_WORKING_DIR') as string) ?? '';
};

/**
 * Resolve the working directory for a new chat in the current window.
 */
export const getEffectiveWorkingDir = async (): Promise<string> => {
  const initial = getInitialWorkingDir();
  const boundUrl = window.appConfig?.get('PARTICRAFT_EXTERNAL_BACKEND_URL') as string | undefined;
  const source = window.appConfig?.get('PARTICRAFT_EXTERNAL_BACKEND_SOURCE') as string | undefined;
  if (window.appConfig?.get('PARTICRAFT_EXTERNAL_BACKEND') !== true || !boundUrl) {
    return initial;
  }
  try {
    const external = await window.electron.getSetting('externalAgent');
    const remote = external?.workingDir?.trim();
    if (!remote) {
      return initial;
    }
    if (source === 'env') {
      return remote;
    }
    if (
      external?.enabled &&
      external?.url &&
      normalizeUrl(boundUrl) === normalizeUrl(external.url)
    ) {
      return remote;
    }
  } catch {
    // Settings unavailable; fall back to the remembered directory.
  }
  return initial;
};

const normalizeUrl = (url: string): string => url.trim().replace(/\/+$/, '');

export const resolveWorkingDir = (
  externalWorkingDir: string | undefined,
  requestedWorkingDir: string | undefined,
  homeDir: string
): string => externalWorkingDir?.trim() || requestedWorkingDir || homeDir;
