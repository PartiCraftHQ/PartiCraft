import { compareVersions, validate, validateStrict } from 'compare-versions';

export interface ReleaseNoteItem {
  lead?: string;
  detail: string;
}

interface ReleaseGroups {
  features: ReleaseNoteItem[];
  fixes: ReleaseNoteItem[];
  solver: ReleaseNoteItem[];
}

export interface ReleaseNotes extends Partial<ReleaseGroups> {
  items: ReleaseNoteItem[];
  omittedCount: number;
  intro?: string;
  footer?: string;
}

export type AppReleaseSource = 'github' | 'mirror';

export interface UpdateTransfer {
  layer?: 'L1' | 'L2' | 'L1+L2' | 'full';
  size?: number;
  percent?: number;
  missingManifest?: boolean;
  phase: 'available' | 'downloading' | 'ready' | 'busy' | 'applying' | 'failed' | 'invalid';
}

export interface AppRelease {
  transfer?: UpdateTransfer;
  manualOnly?: boolean;
  version: string;
  url: string;
  downloadUrl?: string;
  source?: AppReleaseSource;
  assetName?: string;
  assetSize?: number;
  assetSha256?: string;
  publishedAt?: string;
  notes: ReleaseNotes;
}

export interface AppUpdateState {
  currentVersion: string;
  autoCheckUpdates: boolean;
  checking: boolean;
  checkedAt: number | null;
  manualCheckError: 'failed' | null;
  updateAvailable: boolean;
  release: AppRelease | null;
}

export interface AppUpdatesAPI {
  getState(): Promise<AppUpdateState>;
  check(): Promise<AppUpdateState>;
  setAutoCheck(enabled: boolean): Promise<AppUpdateState>;
  prepare(version: string): Promise<void>;
  apply(version: string): Promise<void>;
  openRelease(url: string): Promise<boolean>;
  subscribe(listener: (state: AppUpdateState) => void): () => void;
}

export function releaseVersion(tag: unknown): string | null {
  if (typeof tag !== 'string') return null;
  const version = tag.trim().replace(/^[vV]/, '');
  // validate alone accepts ranges such as 1.x. Only stable releases can notify.
  if (!validate(version) || !validateStrict(version) || version.split('+')[0].includes('-')) {
    return null;
  }
  return version;
}

export function isNewerRelease(tag: string, current: string): boolean {
  const remote = releaseVersion(tag);
  const local = current.trim().replace(/^[vV]/, '');
  return !!remote && validateStrict(local) && compareVersions(remote, local) > 0;
}

function plainText(value: string): string {
  return value
    .replace(/!?\[([^[\]]*)\]\([^)]*\)/g, '$1')
    .replace(/`+|\*\*/g, '')
    .trim();
}

const MAX_RELEASE_ITEMS = 200;
const fixPrefix = /^(?:修复|修正|解决|(?:fix(?:ed|es)?|bug(?:fix)?|hotfix|resolve[ds]?)\b)/i;
const fixLabel = /^(?:fix(?:ed|es)?|bug(?:fix)?|hotfix|resolve[ds]?)\s*[:：–—-]\s*/i;

function headingGroup(heading: string): keyof ReleaseGroups | undefined {
  if (/求解器|\bsolver\b/i.test(heading)) return 'solver';
  if (
    /\b(?:bug\s*fixes|fixes|stability|hotfixes)\b|(?:错误|问题|错误与稳定性|稳定性|bug)\s*修复/i.test(
      heading
    )
  ) {
    return 'fixes';
  }
  if (
    /\b(?:highlights|features|what['’]s new|enhancements|improvements)\b|客户端更新|主要更新|新特性|核心更新|功能改进|新增功能|新功能/i.test(
      heading
    )
  ) {
    return 'features';
  }
  return undefined;
}

// Older snapshots may contain only the ordered, ungrouped list.
export function groupReleaseNotes(
  notes: ReleaseNotes,
  layer?: UpdateTransfer['layer']
): ReleaseGroups {
  const { features, fixes, solver = [] } = notes;
  if (layer === 'L2') {
    return { features: [], fixes: [], solver: solver.length ? solver : notes.items };
  }
  if (features && fixes) return { features, fixes, solver };
  const groups: ReleaseGroups = { features: [], fixes: [], solver };
  for (const item of notes.items) {
    const group = fixPrefix.test(item.lead || item.detail) ? 'fixes' : 'features';
    groups[group].push(item);
  }
  return groups;
}

export function parseReleaseNotesMarkdown(body: string): ReleaseNotes & ReleaseGroups {
  const notes: ReleaseNotes & ReleaseGroups = {
    items: [],
    features: [],
    fixes: [],
    solver: [],
    omittedCount: 0,
  };
  const lines = body.replace(/<!--[\s\S]*?(?:-->|$)/g, '').split(/\r?\n/);
  const intro: string[] = [];
  let section: keyof ReleaseGroups | undefined;
  let group: keyof ReleaseGroups | undefined;
  let endOfIntro = false;
  let inCode = false;
  for (const raw of lines) {
    const line = raw.trim();
    if (!line && intro.length) endOfIntro = true;
    if (/^(?:```|~~~)/.test(line)) {
      inCode = !inCode;
      continue;
    }
    if (inCode || !line || /^(?:\||---+$)/.test(line)) continue;
    if (line.startsWith('#')) {
      const heading = /^(#{1,3})\s+(.+)$/.exec(line);
      if (heading) {
        const level = heading[1].length;
        const category = level === 1 ? undefined : headingGroup(plainText(heading[2]));
        if (level < 3) section = category;
        group = section === 'solver' ? section : category ?? section;
      }
      continue;
    }
    const bullet = /^(?:[-*+]|\d+[.)])\s+(.+)$/.exec(line);
    const value = bullet?.[1] ?? line;
    const text = plainText(value);
    if (!text || /^(?:full changelog\b|sha-?256\b)|\b[a-f0-9]{64}\b|\s\|\s/i.test(text)) {
      continue;
    }
    if (/^plus\s+[\d,]+\s+more\b/i.test(text)) {
      notes.footer = text;
    } else if (bullet) {
      if (notes.items.length === MAX_RELEASE_ITEMS) {
        notes.omittedCount++;
        continue;
      }
      const category = group ?? (fixPrefix.test(text) ? 'fixes' : 'features');
      // Strip a label such as "Fix:" or "**Fix**:" without dropping the verb in "Fix export".
      const content = value
        .replace(/^\*\*(\w+)\*\*(?=\s*[:：])/, (match, lead: string) =>
          fixLabel.test(lead + ':') ? lead : match
        )
        .replace(fixLabel, '');
      const bold = /^\*\*(.+?)\*\*\s*[:：]?\s*(.*)$/.exec(content);
      const lead = bold && plainText(bold[1]).replace(fixLabel, '');
      const detail = plainText(bold ? bold[2] : content);
      if (!lead && !detail) continue;
      const item = lead ? { lead, detail } : { detail };
      notes.items.push(item);
      notes[category].push(item);
    } else if (!endOfIntro && !notes.items.length) {
      intro.push(text);
    }
  }
  if (!notes.items.length && intro.length) notes.intro = intro.join(' ');
  return notes;
}

export function formatReleaseTime(
  publishedAt: string | undefined,
  locale: string,
  now = Date.now()
) {
  const elapsed = (Date.parse(publishedAt ?? '') - now) / 1000;
  if (!Number.isFinite(elapsed)) return '';
  const units = [
    ['year', 365 * 86400],
    ['month', 30 * 86400],
    ['day', 86400],
    ['hour', 3600],
    ['minute', 60],
    ['second', 1],
  ] as const;
  const [unit, seconds] = units.find(([, size]) => Math.abs(elapsed) >= size) ?? units[5];
  return new Intl.RelativeTimeFormat(locale, { numeric: 'auto' }).format(
    Math.trunc(elapsed / seconds),
    unit
  );
}
