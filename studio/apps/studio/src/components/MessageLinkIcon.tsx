import { parseViewLink } from './discreteViewLinks';
import type { SVGProps } from 'react';
import { parseJobLink } from '../jobs/types';
import { projectFilePath } from '../projects/projectFileLinks';
import { BLOCKED_PROTOCOLS } from '../utils/urlSecurity';

export type LinkVisualKind =
  | 'discrete-grid'
  | 'discrete-particles'
  | 'job'
  | 'python'
  | 'rust'
  | 'typescript'
  | 'javascript'
  | 'react'
  | 'cpp'
  | 'shell'
  | 'web'
  | 'database'
  | 'cad'
  | 'simulation'
  | 'config'
  | 'spreadsheet'
  | 'markdown'
  | 'pdf'
  | 'document'
  | 'image'
  | 'video'
  | 'archive'
  | 'folder'
  | 'file'
  | 'external';

const EXTENSION_KIND: Record<string, LinkVisualKind> = {
  py: 'python',
  pyw: 'python',
  pyi: 'python',
  rs: 'rust',
  ts: 'typescript',
  mts: 'typescript',
  cts: 'typescript',
  tsx: 'react',
  jsx: 'react',
  js: 'javascript',
  mjs: 'javascript',
  cjs: 'javascript',
  c: 'cpp',
  cc: 'cpp',
  cpp: 'cpp',
  cxx: 'cpp',
  h: 'cpp',
  hh: 'cpp',
  hpp: 'cpp',
  hxx: 'cpp',
  cu: 'cpp',
  cuh: 'cpp',
  f: 'cpp',
  for: 'cpp',
  f90: 'cpp',
  sh: 'shell',
  bash: 'shell',
  zsh: 'shell',
  ps1: 'shell',
  psm1: 'shell',
  bat: 'shell',
  cmd: 'shell',
  html: 'web',
  htm: 'web',
  css: 'web',
  scss: 'web',
  less: 'web',
  vue: 'web',
  svelte: 'web',
  sql: 'database',
  db: 'database',
  sqlite: 'database',
  sqlite3: 'database',
  step: 'cad',
  stp: 'cad',
  iges: 'cad',
  igs: 'cad',
  brep: 'cad',
  stl: 'cad',
  obj: 'cad',
  ply: 'cad',
  '3mf': 'cad',
  glb: 'cad',
  gltf: 'cad',
  vtu: 'simulation',
  vtk: 'simulation',
  vtp: 'simulation',
  vti: 'simulation',
  pvd: 'simulation',
  odb: 'simulation',
  frd: 'simulation',
  inp: 'simulation',
  npy: 'simulation',
  npz: 'simulation',
  h5: 'simulation',
  hdf5: 'simulation',
  mat: 'simulation',
  json: 'config',
  jsonc: 'config',
  jsonl: 'config',
  yaml: 'config',
  yml: 'config',
  toml: 'config',
  ini: 'config',
  cfg: 'config',
  conf: 'config',
  xml: 'config',
  env: 'config',
  csv: 'spreadsheet',
  tsv: 'spreadsheet',
  xlsx: 'spreadsheet',
  xls: 'spreadsheet',
  parquet: 'spreadsheet',
  md: 'markdown',
  mdx: 'markdown',
  pdf: 'pdf',
  txt: 'document',
  log: 'document',
  rst: 'document',
  doc: 'document',
  docx: 'document',
  png: 'image',
  jpg: 'image',
  jpeg: 'image',
  gif: 'image',
  webp: 'image',
  svg: 'image',
  bmp: 'image',
  tif: 'image',
  tiff: 'image',
  mp4: 'video',
  webm: 'video',
  mov: 'video',
  avi: 'video',
  mkv: 'video',
  zip: 'archive',
  tar: 'archive',
  gz: 'archive',
  tgz: 'archive',
  '7z': 'archive',
  rar: 'archive',
};

const LANGUAGE_KIND: Record<string, LinkVisualKind> = {
  py: 'python',
  python: 'python',
  rs: 'rust',
  rust: 'rust',
  ts: 'typescript',
  typescript: 'typescript',
  tsx: 'react',
  jsx: 'react',
  react: 'react',
  js: 'javascript',
  javascript: 'javascript',
  c: 'cpp',
  cpp: 'cpp',
  cuda: 'cpp',
  fortran: 'cpp',
  sh: 'shell',
  bash: 'shell',
  zsh: 'shell',
  shell: 'shell',
  powershell: 'shell',
  ps1: 'shell',
  bat: 'shell',
  cmd: 'shell',
  html: 'web',
  css: 'web',
  scss: 'web',
  sql: 'database',
  json: 'config',
  jsonc: 'config',
  yaml: 'config',
  yml: 'config',
  toml: 'config',
  xml: 'config',
  ini: 'config',
  md: 'markdown',
  markdown: 'markdown',
  csv: 'spreadsheet',
  diff: 'document',
  text: 'document',
  txt: 'document',
};

const SPECIAL_FILENAME_KIND: Record<string, LinkVisualKind> = {
  makefile: 'shell',
  dockerfile: 'config',
  'cmakelists.txt': 'config',
  'cargo.toml': 'rust',
  'cargo.lock': 'rust',
  'package.json': 'config',
  'tsconfig.json': 'typescript',
  'pyproject.toml': 'python',
  'requirements.txt': 'python',
};

function stripLocationLineSuffix(value: string): string {
  // Support symbol/line hints in labels such as `common.rs · L56–177` or `app.ts:42`.
  return value
    .trim()
    .replace(/\s*[·•]\s*L?\d+(?:[–—-]\d+)?$/i, '')
    .replace(/:\d+(?:-\d+)?$/, '');
}

function kindFromFileName(nameOrPath: string): LinkVisualKind | null {
  const cleaned = stripLocationLineSuffix(nameOrPath)
    .split(/[?#]/)[0]
    .replace(/\\/g, '/');
  if (!cleaned) return null;
  if (cleaned.endsWith('/')) return 'folder';
  const base = cleaned.split('/').pop() ?? '';
  if (!base) return null;
  const special = SPECIAL_FILENAME_KIND[base.toLowerCase()];
  if (special) return special;
  const dot = base.lastIndexOf('.');
  if (dot <= 0 || dot === base.length - 1) return null;
  const ext = base.slice(dot + 1).toLowerCase();
  return EXTENSION_KIND[ext] ?? null;
}

export function classifyLanguageVisual(language?: string): LinkVisualKind {
  if (!language) return 'file';
  return LANGUAGE_KIND[language.trim().toLowerCase()] ?? 'file';
}

export function classifyLinkVisual(target?: string, label?: string): LinkVisualKind | null {
  const normalizedTarget = target?.trim() ?? '';
  if (!normalizedTarget && !label?.trim()) return null;

  const view = parseViewLink(normalizedTarget);
  if (view) {
    if ('cad' in view) return 'cad';
    return view.layer === 'grid' ? 'discrete-grid' : 'discrete-particles';
  }
  if (normalizedTarget.startsWith('particraft-view:')) return null;

  if (normalizedTarget && parseJobLink(normalizedTarget)) {
    return 'job';
  }

  const localPath = normalizedTarget ? projectFilePath(normalizedTarget) : null;
  if (localPath) {
    const byTarget = kindFromFileName(localPath);
    if (byTarget) return byTarget;
    if (label) {
      const byLabel = kindFromFileName(label);
      if (byLabel) return byLabel;
    }
    return localPath.endsWith('/') ? 'folder' : 'file';
  }

  if (normalizedTarget) {
    try {
      const parsed = new URL(normalizedTarget);
      if (BLOCKED_PROTOCOLS.includes(parsed.protocol)) return null;
      if (parsed.protocol === 'http:' || parsed.protocol === 'https:') {
        const byPathname = kindFromFileName(parsed.pathname);
        if (byPathname) return byPathname;
      }
      return 'external';
    } catch {
      const byLabel = label ? kindFromFileName(label) : null;
      return byLabel ?? 'external';
    }
  }

  return label ? kindFromFileName(label) : null;
}

interface MessageLinkIconProps extends Omit<SVGProps<SVGSVGElement>, 'children'> {
  kind?: LinkVisualKind | null;
  target?: string;
  label?: string;
  language?: string;
  size?: number;
}

export function MessageLinkIcon({
  kind: explicitKind,
  target,
  label,
  language,
  size = 14,
  className = '',
  ...svgProps
}: MessageLinkIconProps) {
  const kind =
    explicitKind !== undefined
      ? explicitKind
      : language !== undefined
        ? classifyLanguageVisual(language)
        : classifyLinkVisual(target, label);

  if (!kind) return null;

  const shared: SVGProps<SVGSVGElement> & { 'data-link-kind'?: string } = {
    width: size,
    height: size,
    viewBox: '0 0 16 16',
    fill: 'none',
    'aria-hidden': true,
    'data-link-kind': kind,
    className: `shrink-0 ${className}`.trim(),
    ...svgProps,
  };

  switch (kind) {
    case 'discrete-grid':
      return (
        <svg {...shared}>
          <rect
            x="2"
            y="2"
            width="12"
            height="12"
            rx="2"
            stroke="currentColor"
            strokeWidth="1.35"
          />
          <path
            d="M6 2V14M10 2V14M2 6H14M2 10H14"
            stroke="currentColor"
            strokeWidth="1.1"
          />
        </svg>
      );

    case 'discrete-particles':
      return (
        <svg {...shared}>
          <circle cx="4.5" cy="5" r="1.45" fill="currentColor" />
          <circle cx="9.5" cy="3.8" r="1.25" fill="currentColor" opacity="0.85" />
          <circle cx="12.2" cy="7.5" r="1.45" fill="currentColor" />
          <circle cx="7.4" cy="8.2" r="1.6" fill="currentColor" />
          <circle cx="4" cy="11.4" r="1.3" fill="currentColor" opacity="0.85" />
          <circle cx="10.2" cy="12" r="1.5" fill="currentColor" />
        </svg>
      );

    case 'job':
      return (
        <svg {...shared}>
          <rect
            x="1.75"
            y="2.25"
            width="12.5"
            height="11.5"
            rx="2.5"
            stroke="currentColor"
            strokeWidth="1.35"
          />
          <path
            d="M3.75 8.2H5.6L7 5.3L8.9 10.7L10.3 8.2H12.25"
            stroke="currentColor"
            strokeWidth="1.35"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        </svg>
      );

    case 'python':
      return (
        <svg {...shared}>
          <path
            d="M7.9 1.6C5.6 1.6 5.8 2.6 5.8 2.6V4.1H8.1V4.6H4.4C4.4 4.6 2.1 4.4 2.1 7.2C2.1 10 3.7 9.9 3.7 9.9H5V8.3C5 8.3 4.9 6.6 6.7 6.6H9.6C9.6 6.6 11 6.6 11 5.1V2.9C11 2.9 11.2 1.6 7.9 1.6ZM6.6 2.6C6.95 2.6 7.22 2.87 7.22 3.22C7.22 3.57 6.95 3.84 6.6 3.84C6.25 3.84 5.98 3.57 5.98 3.22C5.98 2.87 6.25 2.6 6.6 2.6Z"
            fill="#3776AB"
          />
          <path
            d="M8.1 14.4C10.4 14.4 10.2 13.4 10.2 13.4V11.9H7.9V11.4H11.6C11.6 11.4 13.9 11.6 13.9 8.8C13.9 6 12.3 6.1 12.3 6.1H11V7.7C11 7.7 11.1 9.4 9.3 9.4H6.4C6.4 9.4 5 9.4 5 10.9V13.1C5 13.1 4.8 14.4 8.1 14.4ZM9.4 13.4C9.05 13.4 8.78 13.13 8.78 12.78C8.78 12.43 9.05 12.16 9.4 12.16C9.75 12.16 10.02 12.43 10.02 12.78C10.02 13.13 9.75 13.4 9.4 13.4Z"
            fill="#F4B400"
          />
        </svg>
      );

    case 'rust':
      return (
        <svg {...shared}>
          <circle cx="8" cy="8" r="5.3" stroke="#D95326" strokeWidth="1.6" strokeDasharray="1.8 1.2" />
          <circle cx="8" cy="8" r="4.1" fill="#D95326" />
          <path
            d="M6.2 10.5V5.5H8.3C9.2 5.5 9.8 6 9.8 6.85C9.8 7.6 9.25 8.05 8.5 8.15L9.95 10.5M6.2 8.2H8.2"
            stroke="#FFFFFF"
            strokeWidth="1.2"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        </svg>
      );

    case 'typescript':
      return (
        <svg {...shared}>
          <rect x="1.5" y="1.5" width="13" height="13" rx="2.2" fill="#3178C6" />
          <path
            d="M3.8 7H7.4M5.6 7V12.2M12.2 7.5C11.8 7.1 11.15 6.95 10.45 7C9.65 7.05 9.15 7.45 9.15 8.05C9.15 8.65 9.7 8.95 10.65 9.25C11.6 9.55 12.2 9.9 12.2 10.75C12.2 11.6 11.45 12.2 10.4 12.2C9.65 12.2 9 11.9 8.6 11.4"
            stroke="#FFFFFF"
            strokeWidth="1.25"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        </svg>
      );

    case 'javascript':
      return (
        <svg {...shared}>
          <rect x="1.5" y="1.5" width="13" height="13" rx="2.2" fill="#F0C808" />
          <path
            d="M6.9 6.9V10.8C6.9 11.65 6.35 12.2 5.45 12.2C4.9 12.2 4.45 11.95 4.2 11.55M12.2 7.5C11.8 7.1 11.15 6.95 10.45 7C9.65 7.05 9.15 7.45 9.15 8.05C9.15 8.65 9.7 8.95 10.65 9.25C11.6 9.55 12.2 9.9 12.2 10.75C12.2 11.6 11.45 12.2 10.4 12.2C9.65 12.2 9 11.9 8.6 11.4"
            stroke="#1F2328"
            strokeWidth="1.25"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        </svg>
      );

    case 'react':
      return (
        <svg {...shared}>
          <circle cx="8" cy="8" r="1.35" fill="#0EA5E9" />
          <ellipse cx="8" cy="8" rx="6.1" ry="2.4" stroke="#0EA5E9" strokeWidth="1.1" />
          <ellipse
            cx="8"
            cy="8"
            rx="6.1"
            ry="2.4"
            transform="rotate(60 8 8)"
            stroke="#0EA5E9"
            strokeWidth="1.1"
          />
          <ellipse
            cx="8"
            cy="8"
            rx="6.1"
            ry="2.4"
            transform="rotate(120 8 8)"
            stroke="#0EA5E9"
            strokeWidth="1.1"
          />
        </svg>
      );

    case 'cpp':
      return (
        <svg {...shared}>
          <path
            d="M8 1.6L13.5 4.8V11.2L8 14.4L2.5 11.2V4.8L8 1.6Z"
            fill="#2563EB"
          />
          <path
            d="M9.7 6.3C9.2 5.75 8.55 5.5 7.8 5.5C6.35 5.5 5.35 6.55 5.35 8C5.35 9.45 6.35 10.5 7.8 10.5C8.55 10.5 9.2 10.25 9.7 9.7M10.8 8H12.4M11.6 7.2V8.8"
            stroke="#FFFFFF"
            strokeWidth="1.2"
            strokeLinecap="round"
          />
        </svg>
      );

    case 'shell':
      return (
        <svg {...shared}>
          <rect x="1.5" y="2.2" width="13" height="11.6" rx="2.2" fill="#059669" />
          <path
            d="M4.3 5.7L6.7 8L4.3 10.3M7.8 10.3H11.4"
            stroke="#FFFFFF"
            strokeWidth="1.3"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        </svg>
      );

    case 'web':
      return (
        <svg {...shared}>
          <rect x="1.5" y="2" width="13" height="12" rx="2.2" fill="#E11D48" />
          <path
            d="M5.6 5.7L3.5 8L5.6 10.3M10.4 5.7L12.5 8L10.4 10.3M8.7 5.2L7.3 10.8"
            stroke="#FFFFFF"
            strokeWidth="1.25"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        </svg>
      );

    case 'database':
      return (
        <svg {...shared}>
          <ellipse cx="8" cy="4.2" rx="5" ry="2" fill="#0891B2" />
          <path
            d="M3 4.2V11.8C3 12.9 5.24 13.8 8 13.8C10.76 13.8 13 12.9 13 11.8V4.2"
            stroke="#0891B2"
            strokeWidth="1.3"
          />
          <path
            d="M3 8C3 9.1 5.24 10 8 10C10.76 10 13 9.1 13 8"
            stroke="#0891B2"
            strokeWidth="1.2"
          />
        </svg>
      );

    case 'cad':
      return (
        <svg
          {...shared}
          className={`${shared.className ?? ''} text-[#366596] dark:text-[#7db3e8]`.trim()}
        >
          <path
            d="M2.6 5.1L7.4 2.4L10.5 4.15L5.7 6.85Z"
            fill="currentColor"
            fillOpacity="0.22"
          />
          <path
            d="M5.7 9.65L10.5 6.95L13.4 8.6L8.6 11.3Z"
            fill="currentColor"
            fillOpacity="0.16"
          />
          <path
            d="M2.6 5.1L7.4 2.4L10.5 4.15V6.95L13.4 8.6V11.0L8.6 13.7L2.6 10.3V5.1Z"
            stroke="currentColor"
            strokeWidth="1.2"
            strokeLinejoin="round"
          />
          <path
            d="M2.6 5.1L5.7 6.85V9.65L8.6 11.3V13.7M5.7 6.85L10.5 4.15M5.7 9.65L10.5 6.95M8.6 11.3L13.4 8.6"
            stroke="currentColor"
            strokeWidth="1.1"
            strokeLinejoin="round"
          />
        </svg>
      );

    case 'simulation':
      return (
        <svg {...shared}>
          <path
            d="M4.2 11.6L8 3.6L12.4 10.4L4.2 11.6Z"
            fill="var(--pc-accent)"
            fillOpacity="0.14"
            stroke="var(--pc-accent)"
            strokeWidth="1.25"
            strokeLinejoin="round"
          />
          <circle cx="8" cy="3.6" r="1.45" fill="var(--pc-accent)" />
          <circle cx="4.2" cy="11.6" r="1.45" fill="var(--pc-accent)" />
          <circle cx="12.4" cy="10.4" r="1.45" fill="var(--pc-accent)" />
        </svg>
      );

    case 'config':
      return (
        <svg {...shared}>
          <path
            d="M5.6 2.8C4.4 2.8 4 3.4 4 4.3V6.3C4 7.1 3.5 7.7 2.7 8C3.5 8.3 4 8.9 4 9.7V11.7C4 12.6 4.4 13.2 5.6 13.2M10.4 2.8C11.6 2.8 12 3.4 12 4.3V6.3C12 7.1 12.5 7.7 13.3 8C12.5 8.3 12 8.9 12 9.7V11.7C12 12.6 11.6 13.2 10.4 13.2"
            stroke="#D97706"
            strokeWidth="1.4"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        </svg>
      );

    case 'spreadsheet':
      return (
        <svg {...shared}>
          <rect
            x="2"
            y="2.3"
            width="12"
            height="11.4"
            rx="1.8"
            fill="#16A34A"
            fillOpacity="0.14"
            stroke="#16A34A"
            strokeWidth="1.3"
          />
          <path
            d="M2.2 6.1H13.8M2.2 9.8H13.8M6.6 2.5V13.5"
            stroke="#16A34A"
            strokeWidth="1.15"
          />
        </svg>
      );

    case 'markdown':
      return (
        <svg {...shared}>
          <rect
            x="1.6"
            y="2.7"
            width="12.8"
            height="10.6"
            rx="1.9"
            fill="#0284C7"
            fillOpacity="0.14"
            stroke="#0284C7"
            strokeWidth="1.3"
          />
          <path
            d="M4 10.2V5.8L6 8.2L8 5.8V10.2M10.9 5.8V10.2M9.5 8.8L10.9 10.3L12.3 8.8"
            stroke="#0284C7"
            strokeWidth="1.2"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        </svg>
      );

    case 'pdf':
      return (
        <svg {...shared}>
          <path
            d="M3.4 2H9.6L12.6 5V13.4C12.6 13.95 12.15 14.4 11.6 14.4H3.4C2.85 14.4 2.4 13.95 2.4 13.4V3C2.4 2.45 2.85 2 3.4 2Z"
            fill="#DC2626"
            fillOpacity="0.14"
            stroke="#DC2626"
            strokeWidth="1.3"
            strokeLinejoin="round"
          />
          <path
            d="M9.4 2V5.2H12.5M4.8 9.2H10.2M4.8 11.6H8.6"
            stroke="#DC2626"
            strokeWidth="1.2"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        </svg>
      );

    case 'document':
      return (
        <svg {...shared}>
          <path
            d="M3.5 2H9.6L12.6 5V13.4C12.6 13.95 12.15 14.4 11.6 14.4H3.5C2.95 14.4 2.5 13.95 2.5 13.4V3C2.5 2.45 2.95 2 3.5 2Z"
            fill="#64748B"
            fillOpacity="0.12"
            stroke="#64748B"
            strokeWidth="1.25"
            strokeLinejoin="round"
          />
          <path
            d="M9.4 2V5.2H12.5M4.9 7.8H10.2M4.9 10.2H10.2M4.9 12.2H8"
            stroke="#64748B"
            strokeWidth="1.15"
            strokeLinecap="round"
          />
        </svg>
      );

    case 'image':
      return (
        <svg {...shared}>
          <rect
            x="2"
            y="2.4"
            width="12"
            height="11.2"
            rx="2"
            fill="#C026D3"
            fillOpacity="0.12"
            stroke="#C026D3"
            strokeWidth="1.3"
          />
          <circle cx="5.6" cy="6" r="1.1" fill="#C026D3" />
          <path
            d="M3.2 12L6.6 8.4L9 10.8L10.8 9.2L13 12"
            stroke="#C026D3"
            strokeWidth="1.25"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        </svg>
      );

    case 'video':
      return (
        <svg {...shared}>
          <rect
            x="1.8"
            y="2.6"
            width="12.4"
            height="10.8"
            rx="2.1"
            fill="var(--pc-accent)"
            fillOpacity="0.14"
            stroke="var(--pc-accent)"
            strokeWidth="1.3"
          />
          <path d="M6.4 5.7L10.8 8L6.4 10.3V5.7Z" fill="var(--pc-accent)" />
        </svg>
      );

    case 'archive':
      return (
        <svg {...shared}>
          <rect
            x="2.2"
            y="2.4"
            width="11.6"
            height="11.2"
            rx="2"
            fill="#B45309"
            fillOpacity="0.14"
            stroke="#B45309"
            strokeWidth="1.3"
          />
          <path
            d="M8 2.6V13.4M6.6 5H9.4M6.6 7.5H9.4M6.6 10H9.4"
            stroke="#B45309"
            strokeWidth="1.15"
            strokeLinecap="round"
          />
        </svg>
      );

    case 'folder':
      return (
        <svg {...shared}>
          <path
            d="M2 4.2C2 3.55 2.55 3 3.2 3H6.3L7.7 4.5H12.8C13.45 4.5 14 5.05 14 5.7V12.3C14 12.95 13.45 13.5 12.8 13.5H3.2C2.55 13.5 2 12.95 2 12.3V4.2Z"
            fill="#D97706"
            fillOpacity="0.16"
            stroke="#D97706"
            strokeWidth="1.3"
            strokeLinejoin="round"
          />
        </svg>
      );

    case 'file':
      return (
        <svg {...shared}>
          <path
            d="M3.6 2H9.6L12.6 5V13.4C12.6 13.95 12.15 14.4 11.6 14.4H3.6C3.05 14.4 2.6 13.95 2.6 13.4V3C2.6 2.45 3.05 2 3.6 2Z"
            fill="#64748B"
            fillOpacity="0.1"
            stroke="#64748B"
            strokeWidth="1.25"
            strokeLinejoin="round"
          />
          <path d="M9.4 2V5.2H12.5" stroke="#64748B" strokeWidth="1.15" strokeLinejoin="round" />
        </svg>
      );

    case 'external':
      return (
        <svg {...shared}>
          <circle cx="8" cy="8" r="5.6" stroke="currentColor" strokeOpacity="0.72" strokeWidth="1.25" />
          <path
            d="M2.7 8H13.3M8 2.4C9.5 4 10.2 5.9 10.2 8C10.2 10.1 9.5 12 8 13.6M8 2.4C6.5 4 5.8 5.9 5.8 8C5.8 10.1 6.5 12 8 13.6"
            stroke="currentColor"
            strokeOpacity="0.72"
            strokeWidth="1.1"
          />
        </svg>
      );
  }
}
