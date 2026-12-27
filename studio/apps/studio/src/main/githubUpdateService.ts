import { app, BrowserWindow, net, powerMonitor, shell } from 'electron';
import { spawn } from 'node:child_process';
import { readFileSync, writeFileSync } from 'node:fs';
import path from 'node:path';
import { Readable } from 'node:stream';
import packageJson from '../../package.json';
import {
  type AppRelease,
  type AppUpdateState,
  type UpdateTransfer,
  isNewerRelease,
  parseReleaseNotesMarkdown,
  releaseVersion,
} from '../utils/appUpdates';
import { normalizeAppVersion } from '../utils/appVersion';
import { assetRequest } from './updateDownload';
import { resolveUpdate } from './managedUpdate';
import { findInstall, VerificationError } from './updateManifest';
import { version } from './configuration';
import { getSettings, writeSettingsFile } from './settings';

const START_DELAY = 5_000;
const INTERVAL = 4 * 60 * 60 * 1000;
const FETCH_TIMEOUT = 12_000;
const PROBE_TIMEOUT = 5_000;
const NOTES_TIMEOUT = 6_000;
const MAX_MIRROR_NOTES_BYTES = 256 * 1024;
const GITHUB_API = 'https://api.github.com';
const GITHUB_WEB_ORIGIN = 'https://github.com';
const TRUSTED_GITHUB_ASSET_ORIGINS = new Set([
  GITHUB_WEB_ORIGIN,
  'https://objects.githubusercontent.com',
  'https://objects-origin.githubusercontent.com',
  'https://release-assets.githubusercontent.com',
  'https://github-releases.githubusercontent.com',
]);

export const DEFAULT_GITHUB_REPO = 'PartiCraftHQ/PartiCraft';
export const DEFAULT_RELEASE_MIRROR_BASE = '';

interface RepositoryConfig {
  particraft?: { githubRepo?: string; releaseMirrorBase?: string };
  repository?: string | { url?: string };
}

function isValidRepoSlug(value: string): boolean {
  return (
    /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/.test(value) &&
    !value.split('/').some((part) => part === '.' || part === '..')
  );
}

function hasControlChar(value: string): boolean {
  for (let index = 0; index < value.length; index++) {
    const code = value.charCodeAt(index);
    if (code < 0x20 || code === 0x7f) return true;
  }
  return false;
}

function hasUnsafePathEncodingOrTraversal(raw: string): boolean {
  if (hasControlChar(raw) || /[\s\\]/.test(raw)) return true;
  // Reject percent-encoded slashes, backslashes, dots, NULs and double-encoding (%25).
  if (/%(?:2f|5c|2e|00|25)/i.test(raw)) return true;
  const withoutScheme = raw.replace(/^https?:\/\/[^/?#]*/i, '');
  const rawPath = withoutScheme.split(/[?#]/, 1)[0];
  if (rawPath.includes('//')) return true;
  const segments = rawPath.split('/');
  for (const segment of segments) {
    if (segment === '.' || segment === '..') return true;
    if (!segment) continue;
    let decoded: string;
    try {
      decoded = decodeURIComponent(segment);
    } catch {
      return true;
    }
    if (
      decoded === '.' ||
      decoded === '..' ||
      decoded.includes('/') ||
      decoded.includes('\\') ||
      decoded.includes('..') ||
      hasControlChar(decoded)
    ) {
      return true;
    }
  }
  return false;
}

function normalizeHttpsBase(value: unknown, trailingSlash: boolean): string | null {
  if (typeof value !== 'string') return null;
  const trimmed = value.trim();
  if (!trimmed || !/^https:\/\//i.test(trimmed) || hasUnsafePathEncodingOrTraversal(trimmed)) {
    return null;
  }
  try {
    const url = new URL(trimmed);
    if (url.protocol !== 'https:' || url.username || url.password || url.search || url.hash) {
      return null;
    }
    const cleanPath = trailingSlash
      ? url.pathname.endsWith('/')
        ? url.pathname
        : `${url.pathname}/`
      : url.pathname.replace(/\/+$/, '');
    return `${url.origin}${cleanPath}`;
  } catch {
    return null;
  }
}

function parseSha256(value: unknown): string | undefined {
  if (typeof value !== 'string') return undefined;
  const normalized = value.trim().replace(/^sha256:/i, '');
  return /^[a-f0-9]{64}$/i.test(normalized) ? normalized.toLowerCase() : undefined;
}

function isValidAssetSize(value: unknown): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value > 0;
}

function isSafeInstallerName(name: unknown, expectedVersion?: string): name is string {
  if (typeof name !== 'string') return false;
  if (
    !name ||
    name === '.' ||
    name === '..' ||
    name.includes('..') ||
    !/^[A-Za-z0-9._-]+\.exe$/i.test(name)
  ) {
    return false;
  }
  if (expectedVersion) {
    const tagged = /-v(\d+\.\d+\.\d+)-/i.exec(name);
    if (tagged && tagged[1] !== expectedVersion) return false;
  }
  return true;
}

function isSafeMirrorNotesFileName(name: string): boolean {
  return (
    !!name &&
    name !== '.' &&
    name !== '..' &&
    !name.includes('..') &&
    /^[A-Za-z0-9._-]+\.(?:md|txt)$/i.test(name)
  );
}

function resolveConfiguredRepoSlug(config: RepositoryConfig = packageJson): string {
  const repo = config.repository;
  const url = typeof repo === 'string' ? repo : repo?.url;
  const slug = url
    ?.trim()
    .replace(/^.*github\.com[:/]|^github:/i, '')
    .replace(/\/$/, '')
    .replace(/\.git$/, '');
  for (const value of [config.particraft?.githubRepo, slug]) {
    const candidate = value?.trim();
    if (candidate && isValidRepoSlug(candidate)) return candidate;
  }
  return DEFAULT_GITHUB_REPO;
}

export function resolveRepoSlug(config: RepositoryConfig = packageJson): string {
  const envRepo = process.env.PARTICRAFT_GITHUB_REPO?.trim();
  if (envRepo && isValidRepoSlug(envRepo)) return envRepo;
  return resolveConfiguredRepoSlug(config);
}

export function resolveReleaseMirrorBase(config: RepositoryConfig = packageJson): string {
  for (const candidate of [
    process.env.PARTICRAFT_RELEASE_MIRROR_BASE,
    config.particraft?.releaseMirrorBase,
  ]) {
    const normalized = normalizeHttpsBase(candidate, true);
    if (normalized) return normalized;
  }
  return DEFAULT_RELEASE_MIRROR_BASE;
}

interface GithubAssetPayload {
  name?: string;
  state?: string;
  draft?: boolean;
  size?: number;
  digest?: string | null;
  browser_download_url?: string;
}

interface ReleasePayload {
  draft?: boolean;
  prerelease?: boolean;
  tag_name?: string;
  html_url?: string;
  published_at?: string;
  body?: string;
  assets?: GithubAssetPayload[];
}

interface MirrorAssetPayload {
  name?: string;
  path?: string;
  url?: string;
  size?: number;
  sha256?: string;
}

interface MirrorReleasePayload {
  schemaVersion?: number;
  draft?: boolean;
  prerelease?: boolean;
  version?: string;
  tag?: string;
  tag_name?: string;
  repo?: string;
  publishedAt?: string;
  published_at?: string;
  notesPath?: string;
  notesUrl?: string;
  body?: string;
  releaseNotes?: string;
  assets?: MirrorAssetPayload[];
}

interface CachedReleaseEntry {
  etag: string;
  payload: unknown;
  notesBody?: string;
}

interface ReleaseCacheFile {
  endpoint?: string;
  etag?: string;
  payload?: unknown;
  entries?: Record<string, CachedReleaseEntry>;
}

type GithubFetchOutcome =
  | { kind: 'ok'; release: AppRelease | null }
  | { kind: 'fallback'; notFound: boolean; error: Error };

type ProbeStatus = 'ok' | 'unreachable' | 'untrusted';

interface HeadIntegrityExpectation {
  expectedSize?: number;
  expectedSha256?: string;
}

function parseStrictNonNegativeInt(raw: string): number | null {
  const trimmed = raw.trim();
  if (!/^\d+$/.test(trimmed)) return null;
  const parsed = Number(trimmed);
  return Number.isSafeInteger(parsed) && parsed >= 0 ? parsed : null;
}

function parseContentRangeTotal(raw: string): number | null {
  const match = /^bytes\s+(?:\d+-\d+|\*)\/(\d+)$/i.exec(raw.trim());
  if (!match) return null;
  return parseStrictNonNegativeInt(match[1]);
}

function verifyHeadIntegrityHeaders(
  response: Response,
  expectation?: HeadIntegrityExpectation
): boolean {
  if (!expectation) return true;
  if (expectation.expectedSize !== undefined) {
    if (response.status === 200) {
      const lengthHeader = response.headers.get('content-length');
      if (lengthHeader !== null) {
        const parsedLength = parseStrictNonNegativeInt(lengthHeader);
        if (parsedLength === null || parsedLength !== expectation.expectedSize) return false;
      }
    } else if (response.status === 206) {
      const rangeHeader = response.headers.get('content-range');
      if (rangeHeader !== null) {
        const total = parseContentRangeTotal(rangeHeader);
        if (total === null || total !== expectation.expectedSize) return false;
      }
    }
  }
  if (expectation.expectedSha256 !== undefined) {
    for (const headerName of [
      'x-oss-meta-sha256',
      'x-checksum-sha256',
      'content-sha256',
      'x-sha256',
    ]) {
      const shaHeader = response.headers.get(headerName);
      if (shaHeader !== null) {
        const parsedSha = parseSha256(shaHeader);
        if (!parsedSha || parsedSha !== expectation.expectedSha256) return false;
      }
    }
  }
  return true;
}

export class GithubUpdateService {
  private readonly repoSlug = resolveRepoSlug();
  private readonly apiBase =
    normalizeHttpsBase(process.env.PARTICRAFT_GITHUB_API_BASE, false) ?? GITHUB_API;
  private readonly apiOrigin = new URL(this.apiBase).origin;
  private readonly apiBasePath = new URL(this.apiBase).pathname.replace(/\/+$/, '');
  private readonly githubWebOrigin =
    this.apiBase === GITHUB_API ? GITHUB_WEB_ORIGIN : this.apiOrigin;
  private readonly githubEnterpriseHost =
    this.apiBase === GITHUB_API ? null : new URL(this.apiBase).hostname.toLowerCase();
  private readonly endpoint = `${this.apiBase}/repos/${this.repoSlug}/releases/latest`;
  private readonly mirrorBase: string | null;
  private readonly mirrorOrigin: string | null;
  private readonly mirrorBasePath: string | null;
  private readonly mirrorLatestEndpoint: string | null;
  private state?: AppUpdateState;
  private running = false;
  private timer?: ReturnType<typeof setTimeout>;
  private lastAttempt = 0;
  private inFlight?: Promise<AppUpdateState>;
  private manual = false;
  private managed?: Awaited<ReturnType<typeof resolveUpdate>>;

  constructor() {
    const configuredRepo = resolveConfiguredRepoSlug();
    const usesDefaultUpstream =
      this.apiBase === GITHUB_API && this.repoSlug.toLowerCase() === configuredRepo.toLowerCase();
    this.mirrorBase = resolveReleaseMirrorBase(usesDefaultUpstream ? packageJson : {}) || null;
    if (this.mirrorBase) {
      const parsed = new URL(this.mirrorBase);
      this.mirrorOrigin = parsed.origin;
      this.mirrorBasePath = parsed.pathname;
      this.mirrorLatestEndpoint = `${this.mirrorBase}latest.json`;
    } else {
      this.mirrorOrigin = null;
      this.mirrorBasePath = null;
      this.mirrorLatestEndpoint = null;
    }
  }

  getState(): AppUpdateState {
    return (this.state ??= {
      currentVersion: normalizeAppVersion(version),
      autoCheckUpdates: getSettings().autoCheckUpdates !== false,
      checking: false,
      checkedAt: null,
      manualCheckError: null,
      updateAvailable: false,
      release: null,
    });
  }

  private publish(patch: Partial<AppUpdateState>) {
    this.state = { ...this.getState(), ...patch };
    for (const win of BrowserWindow.getAllWindows()) {
      if (!win.isDestroyed() && !win.webContents.isDestroyed()) {
        win.webContents.send('updates:state-changed', this.state);
      }
    }
    return this.state;
  }

  start() {
    if (this.running) return;
    this.running = true;
    void import('../tianix/bootstrap')
      .then(({ unifiedSolverLauncher }) => {
        if (!unifiedSolverLauncher?.toLowerCase().endsWith('.exe')) return;
        const child = spawn(unifiedSolverLauncher, ['--sync-policy'], {
          stdio: 'ignore',
          windowsHide: true,
        });
        child.once('error', () => {});
        child.unref();
      })
      .catch(() => {});
    powerMonitor.on('resume', this.resume);
    this.schedule(START_DELAY);
  }

  stop() {
    this.running = false;
    clearTimeout(this.timer);
    powerMonitor.off('resume', this.resume);
  }

  private resume = () => {
    if (this.getState().autoCheckUpdates && Date.now() - this.lastAttempt >= INTERVAL) {
      void this.check();
    }
  };

  private schedule(delay: number) {
    clearTimeout(this.timer);
    if (this.running && this.getState().autoCheckUpdates) {
      this.timer = setTimeout(() => void this.check(), delay);
    }
  }

  setAutoCheck(enabled: boolean) {
    if (typeof enabled !== 'boolean') throw new TypeError('Expected a boolean');
    if (this.getState().autoCheckUpdates === enabled) return this.getState();
    writeSettingsFile({ ...getSettings(), autoCheckUpdates: enabled });
    const state = this.publish({ autoCheckUpdates: enabled });
    this.schedule(START_DELAY);
    return state;
  }

  check({ manual = false } = {}): Promise<AppUpdateState> {
    const phase = this.getState().release?.transfer?.phase;
    if (phase === 'downloading' || phase === 'applying' || phase === 'ready' || phase === 'busy') {
      this.schedule(INTERVAL);
      return Promise.resolve(this.getState());
    }
    // A manual request joining an automatic check must still receive any error.
    this.manual ||= manual;
    if (this.inFlight) return this.inFlight;
    this.lastAttempt = Date.now();
    this.schedule(INTERVAL);
    this.publish({ checking: true, manualCheckError: null });
    this.inFlight = this.fetchLatest()
      .then(async (release) => {
        this.managed = undefined;
        if (release) {
          await this.planRelease(release);
        }
        return this.publish({
          release,
          updateAvailable:
            !!release && isNewerRelease(release.version, this.getState().currentVersion),
          checkedAt: release ? Date.now() : null,
          checking: false,
          manualCheckError: !release && this.manual ? 'failed' : null,
        });
      })
      .catch(() =>
        this.publish({
          checking: false,
          checkedAt: null,
          manualCheckError: this.manual ? 'failed' : null,
        })
      )
      .finally(() => {
        this.manual = false;
        this.inFlight = undefined;
      });
    return this.inFlight;
  }

  private async planRelease(release: AppRelease) {
    try {
      const install = findInstall();
      if (!install) return;
      // A managed install never exposes a direct installer link, even on a failed check.
      delete release.downloadUrl;
      if (this.apiBase !== GITHUB_API || this.repoSlug !== DEFAULT_GITHUB_REPO) {
        throw new VerificationError();
      }
      const tag = release.source === 'mirror'
        ? 'v' + release.version
        : new URL(release.url).pathname.split('/').pop();
      if (!install.active.public_key_ed25519_b64?.trim()) {
        release.manualOnly = true;
        release.url = GITHUB_WEB_ORIGIN + '/' + this.repoSlug + '/releases/tag/' + tag;
        return;
      }
      if (!isNewerRelease(release.version, this.getState().currentVersion)) return;
      const bases = [GITHUB_WEB_ORIGIN + '/' + this.repoSlug + '/releases/download/' + tag + '/'];
      if (this.mirrorBase) bases.push(this.mirrorBase + 'v' + release.version + '/');
      if (release.source === 'mirror') bases.reverse();
      const cdn = new Set(TRUSTED_GITHUB_ASSET_ORIGINS);
      cdn.delete(GITHUB_WEB_ORIGIN);
      this.managed = await resolveUpdate(release.version, assetRequest(bases, cdn, this.getAssetFetch()), install);
      if (this.managed) {
        const { layer, size } = this.managed;
        release.transfer = { phase: 'available', layer, size };
        // Solver-only releases are handled by the launcher's startup policy.
        if (layer === 'L2') this.managed = undefined;
      }
    } catch (error) {
      delete release.downloadUrl;
      release.transfer = error instanceof VerificationError
        ? { phase: 'invalid', missingManifest: error.missingManifest }
        : { phase: 'failed' };
    }
  }

  private transfer(phase: UpdateTransfer['phase'], percent?: number) {
    const release = this.getState().release;
    if (!release) return;
    this.publish({ release: { ...release, transfer: { ...release.transfer, phase, percent } } });
  }

  async prepare(version: string) {
    const { release, checking } = this.getState();
    const plan = this.managed;
    if (!plan || checking || version !== plan.version || !release?.transfer ||
        !['available', 'failed'].includes(release.transfer.phase)) return;
    this.transfer('downloading', 0);
    try {
      await plan.prepare(percent => this.transfer('downloading', percent));
      const { jobHost } = await import('./jobs');
      this.transfer(await jobHost.idleForUpdate() ? 'ready' : 'busy');
    } catch (error) {
      this.transfer(error instanceof VerificationError ? 'invalid' : 'failed');
    }
  }

  async apply(version: string) {
    const { release, checking } = this.getState();
    const plan = this.managed;
    if (!plan || checking || plan.version !== version || !release?.transfer ||
        !['ready', 'busy'].includes(release.transfer.phase)) return;
    this.transfer('applying');
    try {
      await plan.revalidate();
      const { jobHost } = await import('./jobs');
      if (!(await jobHost.idleForUpdate())) {
        this.transfer('busy');
        return;
      }
      if (plan.installer) {
        plan.assertInstallUnchanged();
        const error = await shell.openPath(plan.installer);
        this.transfer(error ? 'failed' : 'ready');
        return;
      }
      const { quitCoordinator } = await import('./lifecycle');
      if (!(await quitCoordinator.request('update', plan.handoff))) this.transfer('failed');
    } catch (error) {
      this.transfer(error instanceof VerificationError ? 'invalid' : 'failed');
    }
  }

  private isTrustedGithubApiResponse(response: Response): boolean {
    if (!response.url) return true;
    if (hasUnsafePathEncodingOrTraversal(response.url)) return false;
    try {
      const parsed = new URL(response.url);
      if (parsed.protocol !== 'https:' || parsed.username || parsed.password) return false;
      if (parsed.origin !== this.apiOrigin) return false;
      const expectedPrefix = `${this.apiBasePath}/repos/${this.repoSlug}/releases/`.toLowerCase();
      return parsed.pathname.toLowerCase().startsWith(expectedPrefix);
    } catch {
      return false;
    }
  }

  private isTrustedMirrorResponse(
    response: Response,
    expectedVersion?: string,
    expectedFileName?: string
  ): boolean {
    if (!response.url) return true;
    if (!this.mirrorBasePath || !this.mirrorOrigin) return false;
    if (expectedVersion) {
      return this.isMirrorUrl(response.url, expectedVersion, expectedFileName);
    }
    if (hasUnsafePathEncodingOrTraversal(response.url)) return false;
    try {
      const parsed = new URL(response.url);
      if (
        parsed.protocol !== 'https:' ||
        parsed.username ||
        parsed.password ||
        parsed.search ||
        parsed.hash ||
        parsed.origin !== this.mirrorOrigin
      ) {
        return false;
      }
      return parsed.pathname === `${this.mirrorBasePath}latest.json`;
    } catch {
      return false;
    }
  }

  private isTrustedGithubPageResponse(response: Response): boolean {
    if (!response.url) return true;
    if (hasUnsafePathEncodingOrTraversal(response.url)) return false;
    try {
      const parsed = new URL(response.url);
      if (parsed.protocol !== 'https:' || parsed.username || parsed.password) return false;
      if (parsed.origin !== this.githubWebOrigin) return false;
      const expectedPrefix = `/${this.repoSlug}/releases/`.toLowerCase();
      return parsed.pathname.toLowerCase().startsWith(expectedPrefix);
    } catch {
      return false;
    }
  }

  private isTrustedGithubAssetResponse(response: Response): boolean {
    if (!response.url) return true;
    try {
      const parsed = new URL(response.url);
      if (parsed.protocol !== 'https:' || parsed.username || parsed.password) return false;
      if (this.apiBase === GITHUB_API) {
        if (parsed.origin === GITHUB_WEB_ORIGIN) {
          const expectedPrefix = `/${this.repoSlug}/releases/download/`.toLowerCase();
          return (
            !hasUnsafePathEncodingOrTraversal(response.url) &&
            parsed.pathname.toLowerCase().startsWith(expectedPrefix)
          );
        }
        return TRUSTED_GITHUB_ASSET_ORIGINS.has(parsed.origin);
      }
      if (parsed.origin === this.githubWebOrigin) return true;
      const host = parsed.hostname.toLowerCase();
      return !!this.githubEnterpriseHost && host.endsWith(`.${this.githubEnterpriseHost}`);
    } catch {
      return false;
    }
  }

  private isGithubReleasePageUrl(value: unknown, rawTag: string, ver: string): value is string {
    if (
      typeof value !== 'string' ||
      !/^https:\/\//i.test(value) ||
      hasUnsafePathEncodingOrTraversal(value)
    ) {
      return false;
    }
    const cleanTag = rawTag.trim();
    if (!cleanTag || releaseVersion(cleanTag) !== ver) return false;
    try {
      const url = new URL(value);
      if (
        url.protocol !== 'https:' ||
        url.username ||
        url.password ||
        url.search ||
        url.hash ||
        url.origin !== this.githubWebOrigin
      ) {
        return false;
      }
      const expectedPath = `/${this.repoSlug}/releases/tag/${cleanTag}`;
      return (
        url.pathname.toLowerCase() === expectedPath.toLowerCase() &&
        url.pathname.endsWith(`/releases/tag/${cleanTag}`)
      );
    } catch {
      return false;
    }
  }

  private isGithubReleaseAssetUrl(
    value: unknown,
    rawTag: string,
    ver: string,
    assetName: string
  ): value is string {
    if (
      typeof value !== 'string' ||
      !/^https:\/\//i.test(value) ||
      hasUnsafePathEncodingOrTraversal(value) ||
      !isSafeInstallerName(assetName, ver)
    ) {
      return false;
    }
    const cleanTag = rawTag.trim();
    if (!cleanTag || releaseVersion(cleanTag) !== ver) return false;
    try {
      const url = new URL(value);
      if (
        url.protocol !== 'https:' ||
        url.username ||
        url.password ||
        url.search ||
        url.hash ||
        url.origin !== this.githubWebOrigin
      ) {
        return false;
      }
      const expectedPath = `/${this.repoSlug}/releases/download/${cleanTag}/${assetName}`;
      return (
        url.pathname.toLowerCase() === expectedPath.toLowerCase() &&
        url.pathname.endsWith(`/releases/download/${cleanTag}/${assetName}`)
      );
    } catch {
      return false;
    }
  }

  private isGithubReleaseUrl(value: unknown): value is string {
    if (
      typeof value !== 'string' ||
      !/^https:\/\//i.test(value) ||
      hasUnsafePathEncodingOrTraversal(value)
    ) {
      return false;
    }
    try {
      const url = new URL(value);
      if (
        url.protocol !== 'https:' ||
        url.username ||
        url.password ||
        url.search ||
        url.hash ||
        url.origin !== this.githubWebOrigin
      ) {
        return false;
      }
      const prefix = `/${this.repoSlug}/releases/`.toLowerCase();
      if (!url.pathname.toLowerCase().startsWith(prefix)) return false;
      const tail = url.pathname.slice(prefix.length);
      const parts = tail.split('/');
      if (parts.length === 2 && parts[0] === 'tag') {
        return releaseVersion(parts[1]) !== null;
      }
      if (parts.length === 3 && parts[0] === 'download') {
        const ver = releaseVersion(parts[1]);
        return ver !== null && isSafeInstallerName(parts[2], ver);
      }
      return false;
    } catch {
      return false;
    }
  }

  isMirrorUrl(value: unknown, expectedVersion?: string, expectedFileName?: string): value is string {
    if (
      !this.mirrorOrigin ||
      !this.mirrorBasePath ||
      typeof value !== 'string' ||
      !/^https:\/\//i.test(value) ||
      hasUnsafePathEncodingOrTraversal(value)
    ) {
      return false;
    }
    try {
      const url = new URL(value);
      if (
        url.protocol !== 'https:' ||
        url.username ||
        url.password ||
        url.search ||
        url.hash ||
        url.origin !== this.mirrorOrigin
      ) {
        return false;
      }
      if (!url.pathname.startsWith(this.mirrorBasePath)) return false;
      const rel = url.pathname.slice(this.mirrorBasePath.length);
      const parts = rel.split('/');
      if (parts.length !== 2) return false;
      const [dirSegment, fileSegment] = parts;
      const ver = releaseVersion(dirSegment);
      if (!ver || dirSegment !== `v${ver}`) return false;
      if (expectedVersion && ver !== expectedVersion) return false;
      if (!fileSegment || fileSegment === '.' || fileSegment === '..') return false;
      if (expectedFileName !== undefined) {
        return fileSegment === expectedFileName;
      }
      return (
        isSafeInstallerName(fileSegment, ver) ||
        isSafeMirrorNotesFileName(fileSegment) ||
        fileSegment === 'release-info.json'
      );
    } catch {
      return false;
    }
  }

  isReleaseUrl(value: unknown): value is string {
    return this.isGithubReleaseUrl(value) || this.isMirrorUrl(value);
  }

  private resolveMirrorExactFileUrl(
    candidate: unknown,
    ver: string,
    expectedFileName: string,
    allowAnySafeNotesName = false
  ): string | null {
    if (!this.mirrorBase) return null;
    if (candidate === undefined || candidate === null || candidate === '') {
      const derived = `${this.mirrorBase}v${ver}/${expectedFileName}`;
      return this.isMirrorUrl(derived, ver, expectedFileName) ? derived : null;
    }
    if (typeof candidate !== 'string') return null;
    const trimmed = candidate.trim();
    if (!trimmed || hasUnsafePathEncodingOrTraversal(trimmed)) return null;
    let resolved: string;
    if (/^https:\/\//i.test(trimmed)) {
      resolved = trimmed;
    } else {
      if (
        /^[a-z][a-z0-9+.-]*:/i.test(trimmed) ||
        trimmed.startsWith('/') ||
        /[?#]/.test(trimmed)
      ) {
        return null;
      }
      try {
        resolved = new URL(trimmed, this.mirrorBase).href;
      } catch {
        return null;
      }
    }
    if (!allowAnySafeNotesName) {
      return this.isMirrorUrl(resolved, ver, expectedFileName) ? resolved : null;
    }
    if (!this.isMirrorUrl(resolved, ver)) return null;
    const tail = new URL(resolved).pathname.split('/').pop() ?? '';
    return isSafeMirrorNotesFileName(tail) ? resolved : null;
  }

  private parseRelease(payload: ReleasePayload): AppRelease | null {
    const rawTag = typeof payload?.tag_name === 'string' ? payload.tag_name.trim() : '';
    const tag = releaseVersion(rawTag);
    if (
      !tag ||
      payload.draft ||
      payload.prerelease ||
      !this.isGithubReleasePageUrl(payload.html_url, rawTag, tag)
    ) {
      return null;
    }
    const assets = Array.isArray(payload.assets)
      ? payload.assets.filter(
          (asset) =>
            asset &&
            !asset.draft &&
            (!asset.state || asset.state === 'uploaded') &&
            isSafeInstallerName(asset.name, tag) &&
            this.isGithubReleaseAssetUrl(asset.browser_download_url, rawTag, tag, asset.name)
        )
      : [];
    const installer =
      assets.find((asset) => /PartiCraft.*Setup\.exe$/i.test(asset.name ?? '')) ?? assets[0];
    const assetName = isSafeInstallerName(installer?.name, tag) ? installer.name : undefined;
    const assetSize = isValidAssetSize(installer?.size) ? installer.size : undefined;
    const assetSha256 = parseSha256(installer?.digest);
    return {
      version: tag,
      url: payload.html_url,
      downloadUrl: installer?.browser_download_url,
      source: 'github',
      ...(assetName ? { assetName } : {}),
      ...(assetSize ? { assetSize } : {}),
      ...(assetSha256 ? { assetSha256 } : {}),
      publishedAt: typeof payload.published_at === 'string' ? payload.published_at : undefined,
      notes: parseReleaseNotesMarkdown(typeof payload.body === 'string' ? payload.body : ''),
    };
  }

  private parseMirrorRelease(
    payload: MirrorReleasePayload,
    fallbackNotesMarkdown = ''
  ): AppRelease | null {
    if (!payload || typeof payload !== 'object' || Array.isArray(payload)) return null;
    if (payload.draft || payload.prerelease) return null;
    if (payload.schemaVersion !== undefined && payload.schemaVersion !== 1) return null;

    const fromVersion = payload.version !== undefined ? releaseVersion(payload.version) : null;
    const rawTag = payload.tag !== undefined ? payload.tag : payload.tag_name;
    const fromTag = rawTag !== undefined ? releaseVersion(rawTag) : null;
    if (payload.version !== undefined && !fromVersion) return null;
    if (rawTag !== undefined && !fromTag) return null;
    if (fromVersion && fromTag && fromVersion !== fromTag) return null;
    const ver = fromVersion ?? fromTag;
    if (!ver) return null;

    if (payload.repo !== undefined) {
      if (
        typeof payload.repo !== 'string' ||
        !isValidRepoSlug(payload.repo.trim()) ||
        payload.repo.trim().toLowerCase() !== this.repoSlug.toLowerCase()
      ) {
        return null;
      }
    }

    if (!Array.isArray(payload.assets) || payload.assets.length === 0) return null;
    const validAssets: Array<{
      name: string;
      size: number;
      sha256: string;
      downloadUrl: string;
    }> = [];
    for (const asset of payload.assets) {
      if (!asset || typeof asset !== 'object') continue;
      if (!isSafeInstallerName(asset.name, ver)) continue;
      if (!isValidAssetSize(asset.size)) continue;
      const sha256 = parseSha256(asset.sha256);
      if (!sha256) continue;
      const downloadUrl = this.resolveMirrorExactFileUrl(
        asset.url ?? asset.path,
        ver,
        asset.name
      );
      if (!downloadUrl) continue;
      validAssets.push({ name: asset.name, size: asset.size, sha256, downloadUrl });
    }
    if (!validAssets.length) return null;

    const installer =
      validAssets.find((asset) => /PartiCraft.*Setup\.exe$/i.test(asset.name)) ?? validAssets[0];
    const notesUrl = this.resolveMirrorExactFileUrl(
      payload.notesUrl ?? payload.notesPath,
      ver,
      'release-notes.md',
      true
    );
    if (!notesUrl) return null;

    const inlineBody =
      typeof payload.body === 'string' && payload.body.trim()
        ? payload.body
        : typeof payload.releaseNotes === 'string' && payload.releaseNotes.trim()
          ? payload.releaseNotes
          : fallbackNotesMarkdown;
    const publishedAt =
      typeof payload.publishedAt === 'string'
        ? payload.publishedAt
        : typeof payload.published_at === 'string'
          ? payload.published_at
          : undefined;

    return {
      version: ver,
      url: notesUrl,
      downloadUrl: installer.downloadUrl,
      source: 'mirror',
      assetName: installer.name,
      assetSize: installer.size,
      assetSha256: installer.sha256,
      publishedAt,
      notes: parseReleaseNotesMarkdown(inlineBody),
    };
  }

  private computeFallbackLinks(release: AppRelease): {
    url?: string;
    downloadUrl?: string;
  } {
    if (release.source === 'mirror') {
      if (this.apiBase !== GITHUB_API) return {};
      const tag = `v${release.version}`;
      const githubPage = `https://github.com/${this.repoSlug}/releases/tag/${tag}`;
      const githubDownload =
        release.assetName && isSafeInstallerName(release.assetName, release.version)
          ? `https://github.com/${this.repoSlug}/releases/download/${tag}/${release.assetName}`
          : undefined;
      return {
        url: this.isGithubReleasePageUrl(githubPage, tag, release.version) ? githubPage : undefined,
        downloadUrl:
          githubDownload &&
          release.assetName &&
          this.isGithubReleaseAssetUrl(githubDownload, tag, release.version, release.assetName)
            ? githubDownload
            : undefined,
      };
    }

    if (!this.mirrorBase) return {};
    const mirrorNotes =
      this.resolveMirrorExactFileUrl(undefined, release.version, 'release-notes.md') ?? undefined;
    const mirrorDownload =
      release.assetName && isSafeInstallerName(release.assetName, release.version)
        ? this.resolveMirrorExactFileUrl(undefined, release.version, release.assetName) ?? undefined
        : undefined;
    return {
      url: mirrorNotes,
      downloadUrl: mirrorDownload,
    };
  }

  private getFetch() {
    return net?.fetch ? net.fetch.bind(net) : globalThis.fetch;
  }

  private getAssetFetch(): typeof fetch {
    if (typeof net?.request !== 'function') return globalThis.fetch;
    return (input, init) => new Promise<Response>((resolve, reject) => {
      const signal = init?.signal;
      signal?.throwIfAborted();
      const url = typeof input === 'string' ? input : 'url' in input ? input.url : input.href;
      const req = net.request({ url, method: init?.method ?? 'GET', redirect: 'manual', credentials: 'omit' });
      const headers = new Headers(init?.headers);
      if (!headers.has('user-agent')) headers.set('User-Agent', this.getUserAgent());
      headers.forEach((value, name) => req.setHeader(name, value));
      let stream: ReadableStreamDefaultController<Uint8Array> | undefined;
      const cleanup = () => signal?.removeEventListener('abort', abort);
      const fail = (error: unknown) => {
        cleanup();
        stream?.error(error);
        reject(error);
      };
      const abort = () => {
        fail(signal?.reason);
        req.abort();
      };
      signal?.addEventListener('abort', abort, { once: true });
      req.on('error', fail);

      const respond = (status: number, fields: Electron.IncomingMessage['headers'],
        body: ReadableStream<Uint8Array> | null, location?: string) => {
        try {
          const headers = new Headers();
          for (const [name, values] of Object.entries(fields)) {
            for (const value of [values].flat()) headers.append(name, value);
          }
          if (location) headers.set('location', location);
          const res = new Response(body, { status, headers });
          resolve(Object.defineProperty(res, 'url', { value: url }));
        } catch (error) {
          fail(error);
          req.abort();
        }
      };
      // Electron fetch cancels manual redirects. Let assetRequest validate each hop.
      req.once('redirect', (status, _method, location, fields) => {
        cleanup();
        respond(status, fields, null, location);
        req.abort();
      });
      req.once('response', (incoming) => {
        const body = new ReadableStream<Uint8Array>({
          start(controller) {
            stream = controller;
            incoming.once('end', () => { cleanup(); controller.close(); });
            incoming.once('error', fail);
            incoming.on('data', (chunk) => {
              controller.enqueue(chunk);
              if (!controller.desiredSize && incoming instanceof Readable) incoming.pause();
            });
          },
          pull() {
            if (incoming instanceof Readable) incoming.resume();
          },
          cancel() { cleanup(); req.abort(); },
        });
        respond(incoming.statusCode || 200, incoming.headers, body);
      });
      req.end();
    });
  }

  private getUserAgent() {
    return `PartiCraft-Studio/${this.getState().currentVersion}`;
  }

  private readCacheStore(file: string): Record<string, CachedReleaseEntry> {
    try {
      const saved: ReleaseCacheFile = JSON.parse(readFileSync(file, 'utf8'));
      const entries: Record<string, CachedReleaseEntry> = {};
      if (saved && typeof saved === 'object') {
        if (saved.entries && typeof saved.entries === 'object') {
          for (const [key, entry] of Object.entries(saved.entries)) {
            if (
              entry &&
              typeof entry.etag === 'string' &&
              entry.etag &&
              !/[\r\n]/.test(entry.etag)
            ) {
              entries[key] = entry;
            }
          }
        } else if (
          typeof saved.endpoint === 'string' &&
          typeof saved.etag === 'string' &&
          saved.etag &&
          !/[\r\n]/.test(saved.etag)
        ) {
          entries[saved.endpoint] = { etag: saved.etag, payload: saved.payload };
        }
      }
      return entries;
    } catch {
      // A missing or truncated cache is a cold start.
      return {};
    }
  }

  private readCachedGithub(file: string): { etag: string; release: AppRelease } | undefined {
    const entry = this.readCacheStore(file)[this.endpoint];
    if (!entry) return undefined;
    const release = this.parseRelease(entry.payload as ReleasePayload);
    return release ? { etag: entry.etag, release } : undefined;
  }

  private readCachedMirror(file: string): { etag: string; release: AppRelease } | undefined {
    if (!this.mirrorLatestEndpoint) return undefined;
    const entry = this.readCacheStore(file)[this.mirrorLatestEndpoint];
    if (!entry) return undefined;
    const release = this.parseMirrorRelease(
      entry.payload as MirrorReleasePayload,
      typeof entry.notesBody === 'string' ? entry.notesBody : ''
    );
    return release ? { etag: entry.etag, release } : undefined;
  }

  private writeCacheEntry(file: string, endpoint: string, entry: CachedReleaseEntry) {
    if (!entry.etag || /[\r\n]/.test(entry.etag)) return;
    try {
      const entries = this.readCacheStore(file);
      entries[endpoint] = entry;
      writeFileSync(
        file,
        JSON.stringify({ endpoint, etag: entry.etag, payload: entry.payload, entries }),
        'utf8'
      );
    } catch {
      // A read-only cache must not discard a successful check.
    }
  }

  private async fetchGithubLatest(cacheFile: string): Promise<GithubFetchOutcome> {
    const cached = this.readCachedGithub(cacheFile);
    const request = this.getFetch();
    let response: Response;
    try {
      response = await request(this.endpoint, {
        headers: {
          Accept: 'application/vnd.github+json',
          'X-GitHub-Api-Version': '2022-11-28',
          'User-Agent': this.getUserAgent(),
          ...(cached ? { 'If-None-Match': cached.etag } : {}),
        },
        signal: AbortSignal.timeout(FETCH_TIMEOUT),
      });
    } catch (error) {
      return {
        kind: 'fallback',
        notFound: false,
        error: error instanceof Error ? error : new Error('GitHub request failed'),
      };
    }

    if (!this.isTrustedGithubApiResponse(response)) {
      return {
        kind: 'fallback',
        notFound: false,
        error: new Error('Untrusted GitHub API redirect'),
      };
    }
    if (response.status === 304 && cached) {
      return { kind: 'ok', release: cached.release };
    }
    if (response.status === 404) {
      return { kind: 'fallback', notFound: true, error: new Error('GitHub HTTP 404') };
    }
    if (response.status !== 200) {
      return {
        kind: 'fallback',
        notFound: false,
        error: new Error(`GitHub HTTP ${response.status}`),
      };
    }

    let payload: ReleasePayload;
    try {
      payload = (await response.json()) as ReleasePayload;
    } catch {
      return {
        kind: 'fallback',
        notFound: false,
        error: new Error('Invalid GitHub release JSON'),
      };
    }
    const release = this.parseRelease(payload);
    const etag = response.headers.get('etag');
    if (etag && release) {
      this.writeCacheEntry(cacheFile, this.endpoint, { etag, payload });
    }
    return { kind: 'ok', release };
  }

  private async fetchMirrorNotes(notesUrl: string, ver: string): Promise<string> {
    if (!this.isMirrorUrl(notesUrl, ver)) return '';
    const fileName = new URL(notesUrl).pathname.split('/').pop() ?? '';
    if (!isSafeMirrorNotesFileName(fileName)) return '';
    try {
      const response = await this.getFetch()(notesUrl, {
        headers: {
          Accept: 'text/plain, text/markdown;q=0.9',
          'User-Agent': this.getUserAgent(),
        },
        signal: AbortSignal.timeout(NOTES_TIMEOUT),
      });
      if (response.status !== 200 || !this.isTrustedMirrorResponse(response, ver, fileName)) {
        return '';
      }
      const text = await response.text();
      if (Buffer.byteLength(text, 'utf8') > MAX_MIRROR_NOTES_BYTES) return '';
      return text;
    } catch {
      return '';
    }
  }

  private async fetchMirrorLatest(cacheFile: string): Promise<AppRelease | null> {
    if (!this.mirrorLatestEndpoint || !this.mirrorOrigin) return null;
    const cached = this.readCachedMirror(cacheFile);
    const response = await this.getFetch()(this.mirrorLatestEndpoint, {
      headers: {
        Accept: 'application/json',
        'User-Agent': this.getUserAgent(),
        ...(cached ? { 'If-None-Match': cached.etag } : {}),
      },
      signal: AbortSignal.timeout(FETCH_TIMEOUT),
    });
    if (!this.isTrustedMirrorResponse(response)) {
      throw new Error('Untrusted mirror redirect');
    }
    if (response.status === 304 && cached) return cached.release;
    if (response.status === 404) return null;
    if (response.status !== 200) throw new Error(`Mirror HTTP ${response.status}`);

    const payload = (await response.json()) as MirrorReleasePayload;
    let release = this.parseMirrorRelease(payload);
    if (!release) return null;

    let fetchedNotesBody: string | undefined;
    const hasInlineNotes =
      (typeof payload.body === 'string' && payload.body.trim().length > 0) ||
      (typeof payload.releaseNotes === 'string' && payload.releaseNotes.trim().length > 0);
    if (!hasInlineNotes) {
      fetchedNotesBody = await this.fetchMirrorNotes(release.url, release.version);
      if (fetchedNotesBody) {
        release = this.parseMirrorRelease(payload, fetchedNotesBody);
        if (!release) return null;
      }
    }

    const etag = response.headers.get('etag');
    if (etag) {
      this.writeCacheEntry(cacheFile, this.mirrorLatestEndpoint, {
        etag,
        payload,
        ...(fetchedNotesBody ? { notesBody: fetchedNotesBody } : {}),
      });
    }
    return release;
  }

  private async fetchLatest(): Promise<AppRelease | null> {
    const cacheFile = path.join(app.getPath('userData'), 'github-release-cache.json');
    const githubOutcome = await this.fetchGithubLatest(cacheFile);
    if (githubOutcome.kind === 'ok') return githubOutcome.release;

    if (this.mirrorLatestEndpoint) {
      return this.fetchMirrorLatest(cacheFile);
    }
    if (githubOutcome.notFound) return null;
    throw githubOutcome.error;
  }

  private async probeUrl(
    url: string,
    validateFinalResponse: (response: Response) => boolean,
    integrity?: HeadIntegrityExpectation,
    allowMethodNotAllowed = true
  ): Promise<ProbeStatus> {
    let response: Response;
    try {
      response = await this.getFetch()(url, {
        method: 'HEAD',
        headers: { 'User-Agent': this.getUserAgent() },
        signal: AbortSignal.timeout(PROBE_TIMEOUT),
      });
    } catch {
      return 'unreachable';
    }
    if (!validateFinalResponse(response)) return 'untrusted';
    if (response.status === 200 || response.status === 206) {
      return verifyHeadIntegrityHeaders(response, integrity) ? 'ok' : 'untrusted';
    }
    if (allowMethodNotAllowed && response.status === 405) {
      return 'ok';
    }
    return 'unreachable';
  }

  private async fetchVerifiedMirrorManifest(release: AppRelease): Promise<AppRelease | null> {
    if (!this.mirrorBase || !this.mirrorOrigin) return null;
    const candidates: Array<{ url: string; version?: string; fileName?: string }> = [
      {
        url: `${this.mirrorBase}v${release.version}/release-info.json`,
        version: release.version,
        fileName: 'release-info.json',
      },
      { url: `${this.mirrorBase}latest.json` },
    ];
    for (const candidate of candidates) {
      let response: Response;
      try {
        response = await this.getFetch()(candidate.url, {
          headers: {
            Accept: 'application/json',
            'User-Agent': this.getUserAgent(),
          },
          signal: AbortSignal.timeout(PROBE_TIMEOUT),
        });
      } catch {
        continue;
      }
      if (response.status === 404) continue;
      if (
        response.status !== 200 ||
        !this.isTrustedMirrorResponse(response, candidate.version, candidate.fileName)
      ) {
        return null;
      }
      let payload: MirrorReleasePayload;
      try {
        payload = (await response.json()) as MirrorReleasePayload;
      } catch {
        return null;
      }
      const verified = this.parseMirrorRelease(payload);
      if (!verified || verified.version !== release.version) return null;
      if (release.assetName && verified.assetName !== release.assetName) return null;
      if (release.assetSize !== undefined && verified.assetSize !== release.assetSize) return null;
      if (release.assetSha256 !== undefined && verified.assetSha256 !== release.assetSha256) {
        return null;
      }
      return verified;
    }
    return null;
  }

  private async verifyMirrorFallbackDownload(
    release: AppRelease,
    fallbackDownloadUrl: string
  ): Promise<boolean> {
    if (
      !release.assetName ||
      !this.isMirrorUrl(fallbackDownloadUrl, release.version, release.assetName)
    ) {
      return false;
    }
    const verified = await this.fetchVerifiedMirrorManifest(release);
    if (!verified || verified.downloadUrl !== fallbackDownloadUrl) return false;
    const probe = await this.probeUrl(
      fallbackDownloadUrl,
      (res) => this.isTrustedMirrorResponse(res, release.version, release.assetName),
      {
        expectedSize: verified.assetSize,
        expectedSha256: verified.assetSha256,
      },
      false
    );
    return probe === 'ok';
  }

  private async verifyMirrorFallbackNotes(
    release: AppRelease,
    fallbackNotesUrl: string
  ): Promise<boolean> {
    if (!this.isMirrorUrl(fallbackNotesUrl, release.version)) return false;
    const verified = await this.fetchVerifiedMirrorManifest(release);
    if (!verified || verified.url !== fallbackNotesUrl) return false;
    const fileName = new URL(fallbackNotesUrl).pathname.split('/').pop() ?? '';
    const probe = await this.probeUrl(
      fallbackNotesUrl,
      (res) => this.isTrustedMirrorResponse(res, release.version, fileName),
      undefined,
      false
    );
    return probe === 'ok';
  }

  async resolveOpenReleaseUrl(url: unknown): Promise<string | null> {
    const { release } = this.getState();
    if (!release || !this.isReleaseUrl(url)) return null;
    if (release.manualOnly) return url === release.url ? url : null;
    // IPC strictly accepts only the current release's primary links; callers cannot
    // supply fallback URLs directly to bypass integrity and reachability verification.
    const isPrimaryDownload = typeof release.downloadUrl === 'string' && url === release.downloadUrl;
    // Managed downloads must stay on the verified path, including after a failed signature.
    if (isPrimaryDownload && release.transfer) return null;
    const isPrimaryNotes = url === release.url;
    if (!isPrimaryDownload && !isPrimaryNotes) return null;

    const fallbacks = this.computeFallbackLinks(release);

    if (isPrimaryDownload) {
      const isMirrorPrimary = this.isMirrorUrl(url, release.version, release.assetName);
      const primaryProbe = await this.probeUrl(
        url,
        (res) =>
          isMirrorPrimary
            ? this.isTrustedMirrorResponse(res, release.version, release.assetName)
            : this.isTrustedGithubAssetResponse(res),
        {
          expectedSize: release.assetSize,
          expectedSha256: release.assetSha256,
        },
        !isMirrorPrimary
      );
      if (primaryProbe === 'ok') return url;

      if (fallbacks.downloadUrl) {
        if (this.isMirrorUrl(fallbacks.downloadUrl, release.version, release.assetName)) {
          if (await this.verifyMirrorFallbackDownload(release, fallbacks.downloadUrl)) {
            return fallbacks.downloadUrl;
          }
        } else {
          const githubProbe = await this.probeUrl(
            fallbacks.downloadUrl,
            (res) => this.isTrustedGithubAssetResponse(res),
            {
              expectedSize: release.assetSize,
              expectedSha256: release.assetSha256,
            }
          );
          if (githubProbe === 'ok') return fallbacks.downloadUrl;
        }
      }
      return primaryProbe === 'untrusted' ? null : url;
    }

    const isMirrorPrimaryNotes = this.isMirrorUrl(url, release.version);
    const notesFileName = isMirrorPrimaryNotes ? (new URL(url).pathname.split('/').pop() ?? '') : '';
    const primaryProbe = await this.probeUrl(
      url,
      (res) =>
        isMirrorPrimaryNotes
          ? this.isTrustedMirrorResponse(res, release.version, notesFileName)
          : this.isTrustedGithubPageResponse(res),
      undefined,
      !isMirrorPrimaryNotes
    );
    if (primaryProbe === 'ok') return url;

    if (fallbacks.url) {
      if (this.isMirrorUrl(fallbacks.url, release.version)) {
        if (await this.verifyMirrorFallbackNotes(release, fallbacks.url)) {
          return fallbacks.url;
        }
      } else {
        const githubProbe = await this.probeUrl(fallbacks.url, (res) =>
          this.isTrustedGithubPageResponse(res)
        );
        if (githubProbe === 'ok') return fallbacks.url;
      }
    }
    return primaryProbe === 'untrusted' ? null : url;
  }
}

export const githubUpdateService = new GithubUpdateService();
