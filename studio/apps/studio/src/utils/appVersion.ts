import packageJson from '../../package.json';

export const FALLBACK_APP_VERSION =
  typeof packageJson?.version === 'string'
    ? packageJson.version.trim().replace(/^[vV]+/, '') || '0.1.0'
    : '0.1.0';

/** Strip whitespace and leading v/V prefixes, e.g. "v1.9.2" -> "1.9.2". */
export function normalizeAppVersion(raw: unknown, fallback = FALLBACK_APP_VERSION): string {
  if (typeof raw === 'string') {
    const cleaned = raw.trim().replace(/^[vV]+/, '');
    if (cleaned) return cleaned;
  }
  const normalizedFallback = fallback.trim().replace(/^[vV]+/, '');
  return normalizedFallback || '0.1.0';
}

/** Return standardized display version tag, e.g. "v1.9.2". */
export function formatAppVersionTag(raw: unknown, fallback = FALLBACK_APP_VERSION): string {
  return `v${normalizeAppVersion(raw, fallback)}`;
}

/** Safe filesystem/registry version token keeping only [A-Za-z0-9._-]. */
export function toSafeVersionToken(raw: unknown, fallback = FALLBACK_APP_VERSION): string {
  const normalized = normalizeAppVersion(raw, fallback);
  const safe = normalized.replace(/[^A-Za-z0-9._-]+/g, '_').replace(/^_+|_+$/g, '');
  return safe || '0.1.0';
}

/** Windows AppUserModelId version token replacing non-[A-Za-z0-9] with '_'. */
export function toAumidVersionToken(raw: unknown, fallback = FALLBACK_APP_VERSION): string {
  const normalized = normalizeAppVersion(raw, fallback);
  const underscored = normalized.replace(/[^A-Za-z0-9]+/g, '_').replace(/^_+|_+$/g, '');
  return underscored || '0_1_0';
}

export function buildAppDisplayName(version: unknown, isPreview = false): string {
  const base = isPreview ? 'PartiCraft Preview' : 'PartiCraft';
  return `${base} ${formatAppVersionTag(version)}`;
}

export function buildAppUserModelId(version: unknown, isPreview = false): string {
  const prefix = isPreview ? 'PartiCraft.Preview' : 'PartiCraft.Studio';
  return `${prefix}.v${toAumidVersionToken(version)}`;
}

/** Read single-source runtime version in renderer from window.appConfig. */
export function getRendererAppVersion(): string {
  const appConfig =
    typeof window !== 'undefined'
      ? (window as { appConfig?: { get?: (key: string) => unknown } }).appConfig
      : undefined;
  const raw = appConfig?.get?.('PARTICRAFT_VERSION');
  return normalizeAppVersion(raw);
}

export function getRendererAppVersionTag(): string {
  return formatAppVersionTag(getRendererAppVersion());
}

export function isRendererPreviewEdition(): boolean {
  const appConfig =
    typeof window !== 'undefined'
      ? (window as { appConfig?: { get?: (key: string) => unknown } }).appConfig
      : undefined;
  return appConfig?.get?.('PARTICRAFT_EDITION') === 'preprocessing';
}
