import { parseViewLink } from './discreteViewLinks';
import { AppEvents } from '../constants/events';
import { parseJobLink } from '../jobs/types';
import { JobReceiptContext, receiptLink } from '../jobs/jobReceipts';
import React, { useState, useEffect, useRef, memo, useMemo, useCallback, useContext } from 'react';
import ReactMarkdown from 'react-markdown';
import ImagePreview from './ImagePreview';
import remarkGfm from 'remark-gfm';
import remarkBreaks from 'remark-breaks';
import remarkMath from 'remark-math';
import { remarkCompatibleTables } from './remarkCompatibleTables';
import { remarkProgressTerminology } from './remarkProgressTerminology';
import rehypeKatex from 'rehype-katex';
import 'katex/dist/katex.min.css';
import { Prism as SyntaxHighlighter } from 'react-syntax-highlighter';
import { oneDark } from 'react-syntax-highlighter/dist/esm/styles/prism';
// Improved oneDark theme for better comment contrast and readability
const customOneDarkTheme = {
  ...oneDark,
  'code[class*="language-"]': {
    ...oneDark['code[class*="language-"]'],
    color: '#e6e6e6',
    fontSize: 'inherit',
    lineHeight: 1.62,
  },
  'pre[class*="language-"]': {
    ...oneDark['pre[class*="language-"]'],
    color: '#e6e6e6',
    fontSize: 'inherit',
    lineHeight: 1.62,
  },
  comment: { ...oneDark.comment, color: '#a8b0bc', fontStyle: 'italic' },
  prolog: { ...oneDark.prolog, color: '#a8b0bc' },
  doctype: { ...oneDark.doctype, color: '#a8b0bc' },
  cdata: { ...oneDark.cdata, color: '#a8b0bc' },
};

import { Check, Copy } from './icons';
import { MessageLinkIcon } from './MessageLinkIcon';
import { cn } from '../utils';
import { BLOCKED_PROTOCOLS } from '../utils/urlSecurity';
import { getTextDirection } from '../utils/textDirection';
import { defineMessages, useIntl } from '../i18n';
import { ProjectFileSessionContext, ProjectFileSessionVisibleContext } from '../projects/ProjectFileContext';
import { isGeometryCapturePath, projectFileName, projectFilePath, remarkProjectFiles } from '../projects/projectFileLinks';
import { acpGetSessionListItem } from '../acp/sessions';
import { Dialog, DialogContent, DialogTitle } from './ui/dialog';
import { HintTooltip } from './ui/Tooltip';
import { Z_INDEX } from './Layout/constants';
import { useUiPreferences } from '../utils/uiPreferences';

const CODE_FOLD_THRESHOLD_LINES = 28;
const CODE_FOLD_PREVIEW_LINES = 18;

const i18n = defineMessages({
  showInFolder: { id: 'markdownContent.showInFolder', defaultMessage: 'Show in folder' },
  fileUnavailable: {
    id: 'markdownContent.fileUnavailable',
    defaultMessage: 'This file is missing or does not belong to this conversation.',
  },
  copyCode: {
    id: 'markdownContent.copyCode',
    defaultMessage: 'Copy code',
  },
  wrapLines: {
    id: 'markdownContent.wrapLines',
    defaultMessage: 'Wrap',
  },
  toggleWrap: {
    id: 'markdownContent.toggleWrap',
    defaultMessage: 'Toggle line wrap',
  },
  expandCode: {
    id: 'markdownContent.expandCode',
    defaultMessage: 'Expand all {count} lines',
  },
  collapseCode: {
    id: 'markdownContent.collapseCode',
    defaultMessage: 'Collapse code',
  },
  lineCount: {
    id: 'markdownContent.lineCount',
    defaultMessage: '{count} lines',
  },
  copyLatex: {
    id: 'markdownContent.copyLatex',
    defaultMessage: 'Copy LaTeX',
  },
  copiedLatex: {
    id: 'markdownContent.copiedLatex',
    defaultMessage: 'Copied',
  },
  failedToOpenLink: {
    id: 'markdownContent.failedToOpenLink',
    defaultMessage: 'Failed to Open Link',
  },
  noApplicationFound: {
    id: 'markdownContent.noApplicationFound',
    defaultMessage: 'No application found to open this link.',
  },
});

interface CodeProps extends React.ClassAttributes<HTMLElement>, React.HTMLAttributes<HTMLElement> {
  inline?: boolean;
}

interface MarkdownContentProps {
  content: string;
  className?: string;
  showImages?: boolean;
  progressTerminology?: boolean;
  assistantTerminology?: boolean;
}

// Minimal hast node shape; avoids importing @types/hast just for this plugin.
interface HastNode {
  type?: string;
  tagName?: string;
  value?: string;
  properties?: Record<string, unknown> | null;
  children?: HastNode[];
}

interface MarkdownHtmlNode {
  type: string;
  value?: string;
  url?: string;
  alt?: string;
  title?: string | null;
  lang?: string;
  children?: MarkdownHtmlNode[];
}

/** A blank/incomplete fence has no readable content or copy action. */
function remarkEmptyCode() {
  return function visit(node: MarkdownHtmlNode) {
    if (!node.children) return;
    node.children = node.children.filter((child) => child.type !== 'code' || !!child.value?.trim());
    node.children.forEach(visit);
  };
}

function decodeImageAttribute(value: string): string {
  const named: Record<string, string> = { amp: '&', quot: '"', apos: "'", lt: '<', gt: '>' };
  return value.replace(/&(#x[\da-f]+|#\d+|amp|quot|apos|lt|gt);/gi, (entity, name: string) => {
    if (!name.startsWith('#')) return named[name.toLowerCase()] ?? entity;
    const point =
      name[1].toLowerCase() === 'x' ? parseInt(name.slice(2), 16) : Number(name.slice(1));
    return point > 0 && point <= 0x10ffff && !(point >= 0xd800 && point <= 0xdfff)
      ? String.fromCodePoint(point)
      : '\ufffd';
  });
}

/** Only a complete single image or video tag can enter the existing media pipeline. */
function htmlImage(value: string): MarkdownHtmlNode | null {
  const trimmed = value.trim();
  const tag =
    /^<img\b([\s\S]*?)\s*\/?>$/i.exec(trimmed) ??
    /^<video\b([\s\S]*?)(?:\s*\/>|><\/video>)$/i.exec(trimmed);
  if (!tag) return null;
  const attributes = new Map<string, string>();
  const attribute = /\s+([a-z][\w-]*)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'))?/giy;
  let cursor = 0;
  while (tag[1].slice(cursor).trim()) {
    attribute.lastIndex = cursor;
    const match = attribute.exec(tag[1]);
    if (!match) return null;
    const key = match[1].toLowerCase();
    if (
      !['src', 'alt', 'title', 'width', 'height', 'controls', 'loop', 'muted', 'playsinline'].includes(key) ||
      attributes.has(key)
    )
      return null;
    const rawVal = match[2] ?? match[3] ?? '';
    attributes.set(key, decodeImageAttribute(rawVal));
    cursor = attribute.lastIndex;
  }
  const src = attributes.get('src');
  if (!src || !customUrlTransform(src)) return null;
  return {
    type: 'image',
    url: src,
    alt: attributes.get('alt') ?? attributes.get('title') ?? '',
    title: attributes.get('title'),
  };
}

function remarkHtmlPresentation() {
  return (tree: MarkdownHtmlNode) => {
    const visit = (node: MarkdownHtmlNode) => {
      if (!node.children) return;
      node.children = node.children.map((child) => {
        if (child.type === 'html' && child.value) {
          return (
            htmlImage(child.value) ?? {
              type: node.type === 'paragraph' ? 'inlineCode' : 'code',
              lang: 'html',
              value: child.value,
            }
          );
        }
        if (child.type !== 'code' && child.type !== 'inlineCode') visit(child);
        return child;
      });
    };
    visit(tree);
  };
}

const CJK_EMPHASIS_SENTINEL = '\uE000';
const UNICODE_PUNCT_RE = /[\p{P}\p{S}]/u;
const ENV_VAR_PREFIX_RE = /^[A-Z_][A-Z0-9_]{1,}(?=[^A-Za-z0-9_]|$)/;
const BARE_URL_PREFIX_RE = /^https?:\/\//i;
const BARE_URL_STOP_CHAR_RE = /[\s<>"`，。、；：！？“”‘’（）【】《》〈〉「」『』]/;

function skipOptionalLinkWhitespace(source: string, from: number): number {
  let k = from;
  let newlines = 0;
  while (k < source.length) {
    const c = source[k];
    if (c === ' ' || c === '\t') {
      k++;
    } else if (c === '\r' && source[k + 1] === '\n' && newlines === 0) {
      newlines++;
      k += 2;
    } else if (c === '\n' && newlines === 0) {
      newlines++;
      k++;
    } else {
      break;
    }
  }
  return k;
}

/**
 * Finds the closing `)` of a CommonMark inline link/image destination `(url "optional title")`
 * starting at `openParenIdx` (immediately following `]`). Returns `-1` if not a valid destination.
 */
function findMarkdownLinkDestEnd(source: string, openParenIdx: number): number {
  let k = skipOptionalLinkWhitespace(source, openParenIdx + 1);
  if (k >= source.length) return -1;
  if (source[k] === ')') return k;

  if (source[k] === '<') {
    k++;
    let closedAngle = false;
    while (k < source.length) {
      const c = source[k];
      if (c === '\n' || c === '\r' || c === '<') return -1;
      if (c === '\\' && k + 1 < source.length) {
        k += 2;
        continue;
      }
      if (c === '>') {
        k++;
        closedAngle = true;
        break;
      }
      k++;
    }
    if (!closedAngle) return -1;
  } else {
    let parenDepth = 0;
    const destStart = k;
    while (k < source.length) {
      const c = source[k];
      if (c === '\\' && k + 1 < source.length) {
        k += 2;
        continue;
      }
      if (c === '(') {
        parenDepth++;
        k++;
        continue;
      }
      if (c === ')') {
        if (parenDepth === 0) break;
        parenDepth--;
        k++;
        continue;
      }
      if (/\s/.test(c)) break;
      k++;
    }
    if (parenDepth !== 0 || k === destStart) return -1;
  }

  const hadWhitespace = k < source.length && /\s/.test(source[k]);
  k = skipOptionalLinkWhitespace(source, k);
  if (k < source.length && source[k] === ')') return k;

  if (hadWhitespace && k < source.length && (source[k] === '"' || source[k] === "'" || source[k] === '(')) {
    const closeQuote = source[k] === '(' ? ')' : source[k];
    k++;
    let closedTitle = false;
    while (k < source.length) {
      const c = source[k];
      if (c === '\\' && k + 1 < source.length) {
        k += 2;
        continue;
      }
      if (c === '\n' && (source[k + 1] === '\n' || (source[k + 1] === '\r' && source[k + 2] === '\n'))) {
        return -1;
      }
      if (closeQuote === ')' && c === '(') return -1;
      if (c === closeQuote) {
        k++;
        closedTitle = true;
        break;
      }
      k++;
    }
    if (!closedTitle) return -1;
    k = skipOptionalLinkWhitespace(source, k);
    if (k < source.length && source[k] === ')') return k;
  }

  return -1;
}

/**
 * Guards `**...**` strong spans whose inner boundary touches punctuation (such as CJK quotes
 * `“前开后闭”` or parentheses `（求解门面）`) so CommonMark's flanking-delimiter rules never
 * mispair delimiters across adjacent bold spans. The temporary sentinel is stripped from text
 * and link/image/definition nodes by `remarkStripCjkEmphasisSentinel` immediately after parsing.
 */
export function normalizeCjkEmphasis(markdown: string): string {
  if (!markdown || !markdown.includes('**') || markdown.includes(CJK_EMPHASIS_SENTINEL)) {
    return markdown;
  }

  let out = '';
  let i = 0;
  let atLineStart = true;
  let fenceChar: '`' | '~' | null = null;
  let fenceLen = 0;

  while (i < markdown.length) {
    if (atLineStart) {
      let lineEnd = markdown.indexOf('\n', i);
      if (lineEnd === -1) lineEnd = markdown.length;
      const line = markdown.slice(i, lineEnd);
      const newline = lineEnd < markdown.length ? '\n' : '';

      if (fenceChar) {
        out += line + newline;
        const closeMatch = new RegExp(`^ {0,3}${fenceChar}{${fenceLen},}[ \\t]*\\r?$`).exec(line);
        if (closeMatch) {
          fenceChar = null;
          fenceLen = 0;
        }
        i = lineEnd + newline.length;
        atLineStart = true;
        continue;
      }

      const openFence = /^ {0,3}(`{3,}|~{3,})/.exec(line);
      if (openFence) {
        fenceChar = openFence[1][0] as '`' | '~';
        fenceLen = openFence[1].length;
        out += line + newline;
        i = lineEnd + newline.length;
        atLineStart = true;
        continue;
      }

      // Preserve Markdown reference link/image definitions `[label]: url "title"` verbatim.
      if (/^ {0,3}\[[^\]\r\n]+\]:[ \t]+\S/.test(line)) {
        out += line + newline;
        i = lineEnd + newline.length;
        atLineStart = true;
        continue;
      }
    }

    const ch = markdown[i];

    // Preserve inline code spans verbatim
    if (ch === '`') {
      let tickLen = 0;
      while (i + tickLen < markdown.length && markdown[i + tickLen] === '`') tickLen++;
      const ticks = '`'.repeat(tickLen);
      const closeTick = markdown.indexOf(ticks, i + tickLen);
      if (closeTick !== -1) {
        let endIdx = closeTick + tickLen;
        while (endIdx < markdown.length && markdown[endIdx] === '`') endIdx++;
        if (endIdx - closeTick === tickLen) {
          const span = markdown.slice(i, endIdx);
          out += span;
          atLineStart = span.endsWith('\n');
          i = endIdx;
          continue;
        }
      }
      out += ticks;
      atLineStart = false;
      i += tickLen;
      continue;
    }

    // Preserve LaTeX `\[ ... \]` and `\( ... \)` math spans and escaped characters verbatim
    if (ch === '\\' && i + 1 < markdown.length && !isEscaped(markdown, i)) {
      const next = markdown[i + 1];
      if (next === '[') {
        const closeIdx = findUnescapedDelimiter(markdown, i + 2, '\\]', false);
        if (closeIdx !== -1) {
          const block = markdown.slice(i, closeIdx + 2);
          out += block;
          atLineStart = block.endsWith('\n');
          i = closeIdx + 2;
          continue;
        }
      }
      if (next === '(') {
        const closeIdx = findUnescapedDelimiter(markdown, i + 2, '\\)', true);
        if (closeIdx !== -1) {
          out += markdown.slice(i, closeIdx + 2);
          atLineStart = false;
          i = closeIdx + 2;
          continue;
        }
      }
      out += ch + next;
      atLineStart = next === '\n';
      i += 2;
      continue;
    }

    // Preserve display math `$$...$$` and inline math `$...$` verbatim
    if (ch === '$' && !isEscaped(markdown, i)) {
      if (markdown[i + 1] === '$') {
        const closeDouble = findUnescapedDelimiter(markdown, i + 2, '$$', false);
        if (closeDouble !== -1) {
          const block = markdown.slice(i, closeDouble + 2);
          out += block;
          atLineStart = block.endsWith('\n');
          i = closeDouble + 2;
          continue;
        }
      } else {
        const closeSingle = findValidSingleDollarClose(markdown, i);
        if (closeSingle !== -1) {
          out += markdown.slice(i, closeSingle + 1);
          atLineStart = false;
          i = closeSingle + 1;
          continue;
        }
      }
    }

    // Preserve Markdown inline link/image destination `](...)` verbatim
    if (ch === ']' && markdown[i + 1] === '(' && !isEscaped(markdown, i)) {
      const destEnd = findMarkdownLinkDestEnd(markdown, i + 1);
      if (destEnd !== -1) {
        const dest = markdown.slice(i, destEnd + 1);
        out += dest;
        atLineStart = dest.endsWith('\n');
        i = destEnd + 1;
        continue;
      }
    }

    // Preserve angle-bracket autolinks `<https://...>` verbatim
    if (ch === '<' && BARE_URL_PREFIX_RE.test(markdown.slice(i + 1, i + 10))) {
      const closeAngle = markdown.indexOf('>', i + 1);
      if (closeAngle !== -1 && !/[\s<>]/.test(markdown.slice(i + 1, closeAngle))) {
        out += markdown.slice(i, closeAngle + 1);
        atLineStart = false;
        i = closeAngle + 1;
        continue;
      }
    }

    // Preserve bare `http(s)://...` URLs verbatim
    if ((ch === 'h' || ch === 'H') && BARE_URL_PREFIX_RE.test(markdown.slice(i, i + 9))) {
      let urlEnd = i + (markdown[i + 4] === 's' || markdown[i + 4] === 'S' ? 8 : 7);
      while (urlEnd < markdown.length) {
        if (BARE_URL_STOP_CHAR_RE.test(markdown[urlEnd])) break;
        if (markdown[urlEnd] === ']' && markdown[urlEnd + 1] === '(') break;
        urlEnd++;
      }
      if (urlEnd > i + 8) {
        out += markdown.slice(i, urlEnd);
        atLineStart = false;
        i = urlEnd;
        continue;
      }
    }

    // Match `**...**` on the same line (skipping inline code spans inside the bold span).
    if (ch === '*' && markdown[i + 1] === '*' && markdown[i + 2] !== '*' && !isEscaped(markdown, i)) {
      const afterOpen = markdown[i + 2];
      if (afterOpen && !/\s/.test(afterOpen) && afterOpen !== '\n') {
        let j = i + 2;
        let closeIdx = -1;
        while (j < markdown.length) {
          if (markdown[j] === '\n') break;
          if (markdown[j] === '`') {
            let tickLen = 0;
            while (j + tickLen < markdown.length && markdown[j + tickLen] === '`') tickLen++;
            const ticks = '`'.repeat(tickLen);
            const closeTick = markdown.indexOf(ticks, j + tickLen);
            if (closeTick !== -1) {
              j = closeTick + tickLen;
              continue;
            }
            j += tickLen;
            continue;
          }
          if (
            markdown[j] === '*' &&
            markdown[j + 1] === '*' &&
            markdown[j + 2] !== '*' &&
            !isEscaped(markdown, j)
          ) {
            const beforeClose = markdown[j - 1];
            if (beforeClose && !/\s/.test(beforeClose) && beforeClose !== '*' && j > i + 2) {
              closeIdx = j;
              break;
            }
          }
          j += 1;
        }

        if (closeIdx !== -1) {
          const inner = markdown.slice(i + 2, closeIdx);
          const beforeOpen = i > 0 ? markdown[i - 1] : '';
          const afterClose = closeIdx + 2 < markdown.length ? markdown[closeIdx + 2] : '';
          const firstInner = inner[0];
          const lastInner = inner[inner.length - 1];
          const needsOpenGuard =
            Boolean(beforeOpen) &&
            !/\s/.test(beforeOpen) &&
            UNICODE_PUNCT_RE.test(firstInner);
          const needsCloseGuard =
            Boolean(afterClose) &&
            !/\s/.test(afterClose) &&
            UNICODE_PUNCT_RE.test(lastInner);

          if (needsOpenGuard || needsCloseGuard) {
            out +=
              '**' +
              (needsOpenGuard ? CJK_EMPHASIS_SENTINEL : '') +
              inner +
              (needsCloseGuard ? CJK_EMPHASIS_SENTINEL : '') +
              '**';
          } else {
            out += markdown.slice(i, closeIdx + 2);
          }
          i = closeIdx + 2;
          atLineStart = false;
          continue;
        }
      }
    }

    out += ch;
    atLineStart = ch === '\n';
    i += 1;
  }

  return out;
}

function remarkStripCjkEmphasisSentinel() {
  return (tree: MarkdownHtmlNode) => {
    const visit = (node: MarkdownHtmlNode) => {
      if (node.type === 'code' || node.type === 'inlineCode' || node.type === 'math' || node.type === 'inlineMath') {
        return;
      }
      if (node.type === 'text' && node.value && node.value.includes(CJK_EMPHASIS_SENTINEL)) {
        node.value = node.value.replaceAll(CJK_EMPHASIS_SENTINEL, '');
      }
      if (node.type === 'link' || node.type === 'image' || node.type === 'definition') {
        if (typeof node.url === 'string' && (node.url.includes(CJK_EMPHASIS_SENTINEL) || /%EE%80%80/i.test(node.url))) {
          node.url = node.url.replace(/\uE000/g, '').replace(/%EE%80%80/gi, '');
        }
        if (typeof node.title === 'string' && node.title.includes(CJK_EMPHASIS_SENTINEL)) {
          node.title = node.title.replace(/\uE000/g, '');
        }
      }
      if (node.children) {
        for (const child of node.children) visit(child);
      }
    };
    visit(tree);
  };
}

// Block-level elements that get their own computed dir so mixed-direction
// markdown (e.g. an English paragraph inside an Arabic message) resolves
// punctuation placement per block instead of inheriting the message direction.
const DIRECTIONAL_BLOCK_TAGS = new Set([
  'p',
  'h1',
  'h2',
  'h3',
  'h4',
  'h5',
  'h6',
  'li',
  'blockquote',
  'dd',
  'dt',
  'td',
  'th',
  'figcaption',
  'caption',
  'summary',
]);

function collectText(node: HastNode): string {
  // Code and KaTeX output are language-neutral (both render LTR internally),
  // so they don't vote on the direction of the prose block containing them.
  if (node.type === 'element') {
    if (node.tagName === 'code' || node.tagName === 'pre') return '';
    const classNames = node.properties?.className;
    if (Array.isArray(classNames) && classNames.includes('katex')) return '';
  }
  let text = node.type === 'text' ? (node.value ?? '') : '';
  for (const child of node.children ?? []) {
    // Nested blocks other than paragraphs compute their own direction and
    // don't vote on the parent, so a long sublist can't flip the list item
    // containing it. Prose <p> children still count: loose list items and
    // blockquotes hold their own text in direct <p> children, and their
    // marker/indent side follows the parent's own direction.
    if (
      child.type === 'element' &&
      child.tagName &&
      child.tagName !== 'p' &&
      DIRECTIONAL_BLOCK_TAGS.has(child.tagName)
    ) {
      continue;
    }
    text += collectText(child);
  }
  return text;
}

function applyPerBlockDirection(node: HastNode): void {
  if (node.type === 'element' && node.tagName && DIRECTIONAL_BLOCK_TAGS.has(node.tagName)) {
    const direction = getTextDirection(collectText(node));
    if (direction) {
      node.properties = { ...node.properties, dir: direction };
    }
  }
  for (const child of node.children ?? []) {
    applyPerBlockDirection(child);
  }
}

function rehypePerBlockDirection(): (tree: HastNode) => void {
  return (tree) => {
    if (tree) applyPerBlockDirection(tree);
  };
}

// Memoized CodeBlock component to prevent re-rendering when props haven't changed
const CodeBlock = memo(function CodeBlock({
  language,
  children,
}: {
  language: string;
  children: string;
}) {
  const intl = useIntl();
  const prefs = useUiPreferences();
  const [copied, setCopied] = useState(false);
  const [wrapOverride, setWrapOverride] = useState<boolean | null>(null);
  const [isExpanded, setIsExpanded] = useState(false);
  const timeoutRef = useRef<number | null>(null);

  useEffect(() => {
    setWrapOverride(null);
  }, [prefs.codeWordWrap]);

  const wordWrap = wrapOverride ?? prefs.codeWordWrap;
  const showLineNumbers = prefs.codeShowLineNumbers;

  const { lineCount, isFoldable, displayedCode } = useMemo(() => {
    const lines = children.split('\n');
    const count = lines.length;
    const foldable = count > CODE_FOLD_THRESHOLD_LINES;
    const displayed =
      foldable && !isExpanded ? lines.slice(0, CODE_FOLD_PREVIEW_LINES).join('\n') : children;
    return { lineCount: count, isFoldable: foldable, displayedCode: displayed };
  }, [children, isExpanded]);

  const handleCopy = async () => {
    try {
      // Always copy raw source code without line numbers or fold truncation.
      await navigator.clipboard.writeText(children);
      setCopied(true);

      if (timeoutRef.current) {
        window.clearTimeout(timeoutRef.current);
      }

      timeoutRef.current = window.setTimeout(() => setCopied(false), 2000);
    } catch (err) {
      console.error('Failed to copy text: ', err);
    }
  };

  useEffect(() => {
    return () => {
      if (timeoutRef.current) {
        window.clearTimeout(timeoutRef.current);
      }
    };
  }, []);

  const memoizedSyntaxHighlighter = useMemo(() => {
    return (
      <SyntaxHighlighter
        style={customOneDarkTheme}
        language={language}
        PreTag="div"
        customStyle={{
          background: 'var(--code-block-background, #282c34)',
          margin: 0,
          padding: '0.85rem 1rem',
          borderRadius: 0,
          width: '100%',
          maxWidth: '100%',
        }}
        codeTagProps={{
          style: {
            whiteSpace: wordWrap ? 'pre-wrap' : 'pre',
            wordBreak: wordWrap ? 'break-word' : 'normal',
            overflowWrap: wordWrap ? 'anywhere' : 'normal',
            fontFamily: 'var(--font-mono)',
            fontSize: '0.92em',
            lineHeight: 1.62,
          },
        }}
        showLineNumbers={showLineNumbers}
        lineNumberStyle={
          showLineNumbers
            ? {
                userSelect: 'none',
                WebkitUserSelect: 'none',
                pointerEvents: 'none',
                minWidth: '2.25em',
                paddingRight: '1em',
                textAlign: 'right',
                color: 'rgba(160, 160, 160, 0.55)',
              }
            : undefined
        }
        wrapLines={wordWrap || showLineNumbers}
        wrapLongLines={wordWrap}
      >
        {displayedCode}
      </SyntaxHighlighter>
    );
  }, [language, displayedCode, wordWrap, showLineNumbers]);

  return (
    <div
      className="relative group my-2.5 w-full overflow-hidden rounded-[4px] border border-border-primary/80 dark:border-white/10"
      style={{ background: 'var(--code-block-background, #282c34)' }}
      data-testid="markdown-code-block"
      data-word-wrap={wordWrap ? 'true' : 'false'}
      data-line-numbers={showLineNumbers ? 'true' : 'false'}
      dir="ltr"
    >
      <div className="flex items-center justify-between border-b border-white/10 bg-black/20 px-3 py-1.5 text-[max(12px,0.84em)] leading-[1.45] text-neutral-200">
        <span className="inline-flex items-center gap-2 font-mono tracking-wide text-neutral-200 select-none">
          <MessageLinkIcon language={language} size={13} />
          <span>{language}</span>
          {isFoldable && (
            <span className="tabular-nums text-neutral-300">
              {intl.formatMessage(i18n.lineCount, { count: lineCount })}
            </span>
          )}
        </span>
        <div className="flex items-center gap-1">
          <HintTooltip content={intl.formatMessage(i18n.toggleWrap)} side="top">
            <button
              type="button"
              onClick={() => setWrapOverride(!wordWrap)}
              aria-pressed={wordWrap}
              data-testid="code-wrap-toggle"
              className={cn(
                'inline-flex items-center justify-center rounded-[2px] border px-1.5 py-0.5 font-mono text-[max(12px,0.84em)] leading-[1.45] transition-colors',
                wordWrap
                  ? 'border-white/30 bg-white/15 text-neutral-100'
                  : 'border-transparent text-neutral-300 hover:bg-white/10 hover:text-neutral-100'
              )}
              aria-label={intl.formatMessage(i18n.toggleWrap)}
            >
              {intl.formatMessage(i18n.wrapLines)}
            </button>
          </HintTooltip>
          <HintTooltip content={intl.formatMessage(i18n.copyCode)} side="top">
            <button
              type="button"
              onClick={handleCopy}
              className="inline-flex items-center justify-center rounded-[2px] p-1 text-neutral-300 transition-colors hover:bg-white/10 hover:text-neutral-100"
              aria-label={intl.formatMessage(i18n.copyCode)}
            >
              {copied ? <Check className="h-3.5 w-3.5" /> : <Copy className="h-3.5 w-3.5" />}
            </button>
          </HintTooltip>
        </div>
      </div>
      <div className={cn('w-full', wordWrap ? 'overflow-x-hidden' : 'overflow-x-auto')}>
        {memoizedSyntaxHighlighter}
      </div>
      {isFoldable && (
        <div className="border-t border-white/10 bg-black/25 px-3 py-1 text-center">
          <button
            type="button"
            data-testid="code-fold-toggle"
            onClick={() => setIsExpanded((value) => !value)}
            className="font-mono text-[max(12px,0.84em)] leading-[1.45] tabular-nums text-neutral-200 transition-colors hover:text-white"
          >
            {isExpanded
              ? intl.formatMessage(i18n.collapseCode)
              : intl.formatMessage(i18n.expandCode, { count: lineCount })}
          </button>
        </div>
      )}
    </div>
  );
});

const KatexDisplaySpan = memo(function KatexDisplaySpan({
  className,
  children,
  ...props
}: React.HTMLAttributes<HTMLSpanElement>) {
  const intl = useIntl();
  const spanRef = useRef<HTMLSpanElement | null>(null);
  const [copied, setCopied] = useState(false);
  const timerRef = useRef<number | null>(null);

  useEffect(() => {
    return () => {
      if (timerRef.current !== null) {
        window.clearTimeout(timerRef.current);
      }
    };
  }, []);

  const handleCopyLatex = async (event: React.MouseEvent<HTMLButtonElement>) => {
    event.preventDefault();
    event.stopPropagation();
    const root = spanRef.current;
    if (!root) return;
    const annotation = root
      .querySelector('annotation[encoding="application/x-tex"]')
      ?.textContent?.trim();
    const fallback = root.querySelector('.katex-mathml')?.textContent?.trim() || root.textContent?.trim() || '';
    const latex = annotation || fallback;
    if (!latex) return;
    try {
      await navigator.clipboard.writeText(latex);
      setCopied(true);
      if (timerRef.current !== null) window.clearTimeout(timerRef.current);
      timerRef.current = window.setTimeout(() => setCopied(false), 1800);
    } catch (err) {
      console.error('Failed to copy LaTeX:', err);
    }
  };

  return (
    <span ref={spanRef} className={cn('pc-katex-display-wrap', className)} {...props}>
      {children}
      <button
        type="button"
        data-testid="katex-copy-latex-btn"
        onClick={(e) => void handleCopyLatex(e)}
        className="pc-katex-copy-btn"
        aria-label={intl.formatMessage(copied ? i18n.copiedLatex : i18n.copyLatex)}
      >
        {intl.formatMessage(copied ? i18n.copiedLatex : i18n.copyLatex)}
      </button>
    </span>
  );
});

const MarkdownSpan = memo(function MarkdownSpan(props: React.HTMLAttributes<HTMLSpanElement>) {
  const className = typeof props.className === 'string' ? props.className : '';
  if (className.split(/\s+/).includes('katex-display')) {
    return <KatexDisplaySpan {...props} />;
  }
  return <span {...props} />;
});

const MarkdownCode = memo(
  React.forwardRef(function MarkdownCode(
    { inline, className, children, ...props }: CodeProps,
    ref: React.Ref<HTMLElement>
  ) {
    const match = /language-(\w+)/.exec(className || '');
    const codeContent = String(children ?? '');

    // react-markdown gives untagged fenced blocks no language-xxx className,
    // so they look like inline code here. Block-level content always ends with
    // a trailing newline, which inline code spans can never contain.
    const isBlockLevelCode = !inline && codeContent.endsWith('\n');

    return isBlockLevelCode ? (
      <CodeBlock language={match ? match[1] : 'text'}>{codeContent.replace(/\n$/, '')}</CodeBlock>
    ) : (
      <code
        ref={ref}
        {...props}
        dir="ltr"
        className="break-all bg-inline-code whitespace-pre-wrap font-mono"
      >
        {children}
      </code>
    );
  })
);

// Custom URL transform to preserve deep link URLs (spotify:, vscode:, slack:, etc.)
// React-markdown's default only allows http/https/mailto and strips all other protocols
// We allow all protocols except dangerous ones (javascript:, data:, file:, etc.)
const customUrlTransform = (url: string): string => {
  const filePath = projectFilePath(url);
  if (filePath) return `project-file:${encodeURIComponent(filePath)}`;
  try {
    const protocol = new URL(url).protocol;
    if (BLOCKED_PROTOCOLS.includes(protocol)) {
      return '';
    }
  } catch {
    // Not a valid URL, allow it (could be relative path)
  }
  return url;
};

function linkChildrenText(children: React.ReactNode): string {
  if (typeof children === 'string' || typeof children === 'number') return String(children);
  if (Array.isArray(children)) return children.map(linkChildrenText).join('');
  if (React.isValidElement<{ children?: React.ReactNode }>(children)) {
    return linkChildrenText(children.props.children);
  }
  return '';
}

function hasVisualMediaChild(children: React.ReactNode): boolean {
  return React.Children.toArray(children).some((child) => {
    if (!React.isValidElement<{ src?: unknown; children?: React.ReactNode }>(child)) return false;
    if (child.type === 'img' || child.type === ImagePreview || typeof child.props.src === 'string') {
      return true;
    }
    return child.props.children ? hasVisualMediaChild(child.props.children) : false;
  });
}

export interface MarkdownLinkProps extends React.ComponentPropsWithoutRef<'a'> {
  showIcon?: boolean;
}

function GeometryCaptureLink({ href, children, className, ...props }: MarkdownLinkProps & { href: string }) {
  const visible = useContext(ProjectFileSessionVisibleContext);
  const [open, setOpen] = useState(false);
  useEffect(() => {
    if (!visible) setOpen(false);
  }, [visible]);
  const title = linkChildrenText(children) || projectFileName(projectFilePath(href) ?? href);
  return (
    <>
      <a
        {...props}
        href={href}
        className={cn('pc-inline-link !text-accent underline underline-offset-[3px]', className)}
        onClick={(event) => {
          event.preventDefault();
          event.stopPropagation();
          setOpen(true);
        }}
      >
        {children}
      </a>
      <Dialog open={visible && open} onOpenChange={setOpen}>
        <DialogContent
          className="w-fit max-w-[96vw] p-3 sm:max-w-[96vw]"
          overlayProps={{ style: { zIndex: Z_INDEX.OVERLAY } }}
          style={{ zIndex: Z_INDEX.OVERLAY + 1 }}
          aria-describedby={undefined}
        >
          <DialogTitle className="sr-only">{title}</DialogTitle>
          <ImagePreview src={href} alt={title} variant="lightbox" />
        </DialogContent>
      </Dialog>
    </>
  );
}

/** Share the same file ownership and external-link handling with tool resources. */
export function MarkdownLink({
  href,
  children,
  className,
  showIcon = true,
  ...props
}: MarkdownLinkProps) {
  const intl = useIntl();
  const sessionId = useContext(ProjectFileSessionContext);
  const receipts = useContext(JobReceiptContext);
  const target = href ? customUrlTransform(href) : '';
  const hasMediaChild = hasVisualMediaChild(children);

  const handleOpenExternal = useCallback(
    async (href: string) => {
      try {
        await window.electron.openExternal(href);
      } catch {
        await window.electron.showMessageBox({
          type: 'error',
          buttons: ['OK'],
          title: intl.formatMessage(i18n.failedToOpenLink),
          message: intl.formatMessage(i18n.noApplicationFound),
          detail: href,
        });
      }
    },
    [intl]
  );

  const handleRevealFile = useCallback(
    async (filePath: string) => {
      try {
        if (!sessionId) throw new Error('No conversation');
        const session = await acpGetSessionListItem(sessionId);
        await window.electron.projects.revealFile(session.workingDir, sessionId, filePath);
      } catch {
        await window.electron.showMessageBox({
          type: 'error',
          buttons: ['OK'],
          title: intl.formatMessage(i18n.failedToOpenLink),
          message: intl.formatMessage(i18n.fileUnavailable),
        });
      }
    },
    [sessionId, intl]
  );

  const resolvedLink = target ? receiptLink(target, receipts) : '';
  const viewActionClass = 'inline-flex items-center gap-1.5 align-baseline font-medium !text-[var(--pc-accent)] !no-underline underline-offset-4 hover:!underline focus-visible:!underline';
  const discreteView = parseViewLink(target);
  if (discreteView)
    return sessionId ? (
      <a
        href={target}
        className={cn(
          viewActionClass,
          className
        )}
        onClick={(event) => {
          event.preventDefault();
          event.stopPropagation();
          if ('cad' in discreteView) {
            window.dispatchEvent(new CustomEvent(AppEvents.OPEN_SIMULATION_WORKSPACE, {
              detail: { sessionId, tab: 'model', cad: discreteView.cad },
            }));
          } else {
            window.dispatchEvent(new CustomEvent('particraft:discrete-view', {
              detail: { sessionId, ...discreteView },
            }));
          }
        }}
      >
        {showIcon && !hasMediaChild && <MessageLinkIcon target={target} size={13} />}
        {children}
      </a>
    ) : (
      <span className="inline-flex items-center gap-1.5 align-baseline">
        {showIcon && !hasMediaChild && <MessageLinkIcon target={target} size={13} />}
        {children}
      </span>
    );
  if (target.startsWith('particraft-view:')) return <span>{children}</span>;
  const jobRef = parseJobLink(resolvedLink);
  if (jobRef)
    return (
      <a
        href={resolvedLink}
        className={cn(
          viewActionClass,
          className
        )}
        onClick={(event) => {
          event.preventDefault();
          event.stopPropagation();
          window.sessionStorage.setItem('tianix.jobs.return', window.location.hash.slice(1) || '/');
          window.location.hash = `/jobs?backend=${jobRef.backend}&job=${jobRef.job_id}`;
        }}
      >
        {showIcon && !hasMediaChild && <MessageLinkIcon target={resolvedLink} size={13} />}
        {children}
      </a>
    );
  const localPath = target ? projectFilePath(target) : null;
  if (localPath && isGeometryCapturePath(localPath)) {
    return sessionId ? (
      <GeometryCaptureLink {...props} href={target} className={className}>
        {children}
      </GeometryCaptureLink>
    ) : <span>{children}</span>;
  }
  if (localPath) {
    const label =
      typeof children === 'string' && projectFilePath(children)
        ? projectFileName(localPath)
        : children;
    const labelText = typeof label === 'string' ? label : linkChildrenText(label);
    const renderIcon = showIcon && !hasMediaChild;
    return sessionId ? (
      <HintTooltip content={intl.formatMessage(i18n.showInFolder)} side="top">
        <a
          href={target}
          className={cn(
            'pc-inline-link !text-text-primary font-medium underline decoration-border-tertiary decoration-1 underline-offset-[3px] transition-colors hover:decoration-text-primary',
            className
          )}
          onClick={(event) => {
            event.preventDefault();
            event.stopPropagation();
            void handleRevealFile(localPath);
          }}
        >
          {renderIcon && (
            <MessageLinkIcon
              target={target}
              label={labelText}
              size={14}
              className="mr-1 inline-block align-[-0.18em]"
            />
          )}
          {label}
        </a>
      </HintTooltip>
    ) : (
      <span>
        {renderIcon && (
          <MessageLinkIcon
            target={target}
            label={labelText}
            size={14}
            className="mr-1 inline-block align-[-0.18em]"
          />
        )}
        {label}
      </span>
    );
  }
  const labelText = linkChildrenText(children);
  const renderIcon = showIcon && Boolean(target) && !hasMediaChild;
  return (
    <a
      {...props}
      href={target}
      className={cn(
        'pc-inline-link !text-accent hover:!text-accent-hover underline decoration-current/35 underline-offset-[3px] hover:decoration-current transition-colors',
        className
      )}
      target="_blank"
      rel="noopener noreferrer"
      onClick={(event) => {
        event.preventDefault();
        event.stopPropagation();
        if (target) void handleOpenExternal(target);
      }}
    >
      {renderIcon && (
        <MessageLinkIcon
          target={target}
          label={labelText}
          size={13}
          className="mr-1 inline-block align-[-0.16em]"
        />
      )}
      {children}
    </a>
  );
}

const MarkdownTable = memo(function MarkdownTable({
  className,
  children,
  ...props
}: React.TableHTMLAttributes<HTMLTableElement>) {
  return (
    <div className="pc-markdown-table-wrap my-3 w-full overflow-x-auto">
      <table className={cn('pc-editorial-table w-full', className)} {...props}>
        {children}
      </table>
    </div>
  );
});

// Decorative status/icon emojis commonly injected by LLMs (colored circles/squares,
// checkmarks, sparkles, rockets, tools, charts, pointers, etc.) with optional variation
// selector, skin-tone modifier, ZWJ joiner, and trailing horizontal whitespace.
// Mathematical operators, Greek letters, arrows, CJK punctuation, and typographic glyphs
// are intentionally excluded.
const DECORATIVE_EMOJI_ATOM =
  '(?:' +
  '[\\u{1F300}-\\u{1FAFF}]' +
  '|[\\u231A\\u231B\\u23F0-\\u23F3\\u25AA\\u25AB\\u25FD\\u25FE\\u2611\\u261D\\u2692\\u2699\\u26A0\\u26A1\\u26AA\\u26AB\\u26D4\\u2705\\u2714\\u2728\\u274C\\u274E\\u2753-\\u2755\\u2757\\u2B50\\u2B55\\u203C\\u2049]' +
  ')(?:\\uFE0F|[\\u{1F3FB}-\\u{1F3FF}])?';

const DECORATIVE_EMOJI_TEST_RE = new RegExp(DECORATIVE_EMOJI_ATOM, 'u');
const DECORATIVE_EMOJI_STRIP_RE = new RegExp(
  `(?:${DECORATIVE_EMOJI_ATOM}(?:\\u200D${DECORATIVE_EMOJI_ATOM})*)+[ \\t]*`,
  'gu'
);

/**
 * Strips decorative status/icon emojis from Markdown prose (headings, lists, paragraphs,
 * table cells) while leaving fenced code blocks, inline code spans, and math expressions intact.
 */
export function stripDecorativeEmojis(markdown: string): string {
  if (!markdown || !DECORATIVE_EMOJI_TEST_RE.test(markdown)) {
    return markdown;
  }

  let out = '';
  let proseStart = 0;
  let i = 0;
  let atLineStart = true;
  let fenceChar: '`' | '~' | null = null;
  let fenceLen = 0;

  const flushProse = (end: number) => {
    if (end > proseStart) {
      out += markdown.slice(proseStart, end).replace(DECORATIVE_EMOJI_STRIP_RE, '');
    }
    proseStart = end;
  };

  while (i < markdown.length) {
    if (atLineStart) {
      let lineEnd = markdown.indexOf('\n', i);
      if (lineEnd === -1) lineEnd = markdown.length;
      const line = markdown.slice(i, lineEnd);
      const newlineLen = lineEnd < markdown.length ? 1 : 0;

      if (fenceChar) {
        const closeMatch = new RegExp(`^ {0,3}${fenceChar}{${fenceLen},}[ \\t]*\\r?$`).exec(line);
        if (closeMatch) {
          fenceChar = null;
          fenceLen = 0;
        }
        out += markdown.slice(i, lineEnd + newlineLen);
        i = lineEnd + newlineLen;
        proseStart = i;
        atLineStart = true;
        continue;
      }

      const openFence = /^ {0,3}(`{3,}|~{3,})/.exec(line);
      if (openFence) {
        flushProse(i);
        fenceChar = openFence[1][0] as '`' | '~';
        fenceLen = openFence[1].length;
        out += markdown.slice(i, lineEnd + newlineLen);
        i = lineEnd + newlineLen;
        proseStart = i;
        atLineStart = true;
        continue;
      }
    }

    const ch = markdown[i];

    // Preserve inline code spans verbatim (`...`, ``...``, etc.)
    if (ch === '`') {
      let tickLen = 0;
      while (i + tickLen < markdown.length && markdown[i + tickLen] === '`') tickLen++;
      const ticks = '`'.repeat(tickLen);
      const closeTick = markdown.indexOf(ticks, i + tickLen);
      if (closeTick !== -1) {
        let endIdx = closeTick + tickLen;
        while (endIdx < markdown.length && markdown[endIdx] === '`') endIdx++;
        if (endIdx - closeTick === tickLen) {
          flushProse(i);
          const span = markdown.slice(i, endIdx);
          out += span;
          atLineStart = span.endsWith('\n');
          i = endIdx;
          proseStart = i;
          continue;
        }
      }
      atLineStart = false;
      i += tickLen;
      continue;
    }

    // Preserve display math $$...$$ verbatim
    if (ch === '$' && markdown[i + 1] === '$' && !isEscaped(markdown, i)) {
      const closeDouble = findUnescapedDelimiter(markdown, i + 2, '$$', false);
      if (closeDouble !== -1) {
        flushProse(i);
        const block = markdown.slice(i, closeDouble + 2);
        out += block;
        atLineStart = block.endsWith('\n');
        i = closeDouble + 2;
        proseStart = i;
        continue;
      }
    }

    atLineStart = ch === '\n';
    i += 1;
  }

  flushProse(markdown.length);
  return out;
}

function isEscaped(source: string, index: number): boolean {
  let backslashes = 0;
  for (let i = index - 1; i >= 0 && source[i] === '\\'; i--) backslashes++;
  return backslashes % 2 === 1;
}

function findUnescapedDelimiter(
  source: string,
  from: number,
  delimiter: string,
  stopAtBlankLine: boolean
): number {
  let i = from;
  while (i < source.length) {
    if (stopAtBlankLine && source[i] === '\n' && source[i + 1] === '\n') {
      return -1;
    }
    if (source.startsWith(delimiter, i) && !isEscaped(source, i)) {
      return i;
    }
    i++;
  }
  return -1;
}

function findValidSingleDollarClose(source: string, openIndex: number): number {
  const afterOpen = source[openIndex + 1];
  if (!afterOpen || /\s/.test(afterOpen) || afterOpen === '$') return -1;
  const openStartsWithEnvVar = ENV_VAR_PREFIX_RE.test(source.slice(openIndex + 1));

  let i = openIndex + 1;
  while (i < source.length) {
    const ch = source[i];
    if (ch === '\n' && source[i + 1] === '\n') return -1;
    // Do not cross inline code backticks when looking for a closing single dollar.
    if (ch === '`') return -1;
    if (ch === '$' && !isEscaped(source, i)) {
      if (source[i + 1] === '$') {
        i += 2;
        continue;
      }
      const beforeClose = source[i - 1];
      const afterClose = source[i + 1];
      // Valid Pandoc/KaTeX inline math: no trailing whitespace before closing `$`,
      // and closing `$` is not immediately followed by a digit (guards `$100 to $200`).
      if (beforeClose && !/\s/.test(beforeClose) && (!afterClose || !/\d/.test(afterClose))) {
        const inner = source.slice(openIndex + 1, i);
        // Guard paired shell environment variables like `$HOME/$USER` or `$FOO_BAR/$BAZ_QUX`.
        if (openStartsWithEnvVar && afterClose && ENV_VAR_PREFIX_RE.test(source.slice(i + 1))) {
          return -1;
        }
        // Guard currency + prose pairs like `$29.99, then $49.99` even if trimmed.
        if (/^\d[\d,]*(?:\.\d+)?$/.test(inner) && afterClose && /\d/.test(afterClose)) {
          return -1;
        }
        return i;
      }
      // If we hit another `$` preceded by whitespace (e.g. `$100 to $200` or `$FOO and $BAR`),
      // this first `$` is not an inline math opener.
      return -1;
    }
    i++;
  }
  return -1;
}

/**
 * Normalizes LaTeX math delimiters outside fenced/inline code blocks:
 * - `\[ ... \]` -> display block `$$\n...\n$$`
 * - `\( ... \)` -> inline `$...$`
 * - Standalone single-line `$$ ... $$` -> multi-line `$$\n...\n$$` for reliable `.katex-display`
 * - Escapes unmatched or non-math single `$` (shell vars `$FOO_BAR`, currency `$100` / `$29.99`)
 *   so `singleDollarTextMath: true` never mis-parses prose or shell snippets.
 */
export function normalizeMathDelimiters(markdown: string): string {
  if (!markdown || (!markdown.includes('$') && !markdown.includes('\\'))) {
    return markdown;
  }

  let out = '';
  let i = 0;
  let atLineStart = true;
  let fenceChar: '`' | '~' | null = null;
  let fenceLen = 0;

  while (i < markdown.length) {
    // 1. Line-start fenced code block detection (``` or ~~~)
    if (atLineStart) {
      let lineEnd = markdown.indexOf('\n', i);
      if (lineEnd === -1) lineEnd = markdown.length;
      const line = markdown.slice(i, lineEnd);
      const newline = lineEnd < markdown.length ? '\n' : '';

      if (fenceChar) {
        out += line + newline;
        const closeMatch = new RegExp(`^ {0,3}${fenceChar}{${fenceLen},}[ \\t]*\\r?$`).exec(line);
        if (closeMatch) {
          fenceChar = null;
          fenceLen = 0;
        }
        i = lineEnd + newline.length;
        atLineStart = true;
        continue;
      }

      const openFence = /^ {0,3}(`{3,}|~{3,})/.exec(line);
      if (openFence) {
        fenceChar = openFence[1][0] as '`' | '~';
        fenceLen = openFence[1].length;
        out += line + newline;
        i = lineEnd + newline.length;
        atLineStart = true;
        continue;
      }

      // Normalize standalone single-line `$$ ... $$` into multi-line block math for `.katex-display`.
      const standaloneDisplay = /^([ \t]*)\$\$[ \t]*([^\r\n]+?)[ \t]*\$\$[ \t]*\r?$/.exec(line);
      if (standaloneDisplay && !standaloneDisplay[2].includes('$$')) {
        const expr = standaloneDisplay[2].trim();
        if (expr) {
          const prefix = out.length > 0 && !out.endsWith('\n\n') ? (out.endsWith('\n') ? '\n' : '\n\n') : '';
          out += `${prefix}$$\n${expr}\n$$${newline || '\n'}`;
          i = lineEnd + newline.length;
          atLineStart = true;
          continue;
        }
      }
    }

    const ch = markdown[i];

    // 2. Inline code spans (`...`, ``...``, etc.)
    if (ch === '`') {
      let tickLen = 0;
      while (i + tickLen < markdown.length && markdown[i + tickLen] === '`') tickLen++;
      const ticks = '`'.repeat(tickLen);
      const closeTick = markdown.indexOf(ticks, i + tickLen);
      if (closeTick !== -1) {
        // Ensure exact tick run match
        let endIdx = closeTick + tickLen;
        while (endIdx < markdown.length && markdown[endIdx] === '`') endIdx++;
        if (endIdx - closeTick === tickLen) {
          const span = markdown.slice(i, endIdx);
          out += span;
          atLineStart = span.endsWith('\n');
          i = endIdx;
          continue;
        }
      }
      out += ticks;
      atLineStart = false;
      i += tickLen;
      continue;
    }

    // 3. Escaped characters (preserve `\$`, `\\`, etc.)
    if (ch === '\\' && i + 1 < markdown.length) {
      const next = markdown[i + 1];
      // LaTeX display math: \[ ... \]
      if (next === '[' && !isEscaped(markdown, i)) {
        const closeIdx = findUnescapedDelimiter(markdown, i + 2, '\\]', false);
        if (closeIdx !== -1) {
          const inner = markdown.slice(i + 2, closeIdx).trim();
          if (inner) {
            const prefix =
              out.length === 0
                ? ''
                : out.endsWith('\n\n')
                  ? ''
                  : out.endsWith('\n')
                    ? '\n'
                    : '\n\n';
            const after = markdown.slice(closeIdx + 2);
            const suffix = after.length === 0 ? '' : after.startsWith('\n\n') ? '' : after.startsWith('\n') ? '\n' : '\n\n';
            out += `${prefix}$$\n${inner}\n$$${suffix}`;
            i = closeIdx + 2;
            atLineStart = out.endsWith('\n');
            continue;
          }
        }
      }
      // LaTeX inline math: \( ... \)
      if (next === '(' && !isEscaped(markdown, i)) {
        const closeIdx = findUnescapedDelimiter(markdown, i + 2, '\\)', true);
        if (closeIdx !== -1) {
          const inner = markdown.slice(i + 2, closeIdx).trim().replace(/\r?\n/g, ' ');
          if (inner) {
            out += '$' + inner + '$';
            i = closeIdx + 2;
            atLineStart = false;
            continue;
          }
        }
      }
      out += ch + next;
      atLineStart = next === '\n';
      i += 2;
      continue;
    }

    // 4. Dollar math delimiters (`$$...$$` and `$...$`)
    if (ch === '$') {
      if (markdown[i + 1] === '$') {
        const closeDouble = findUnescapedDelimiter(markdown, i + 2, '$$', false);
        if (closeDouble !== -1) {
          const block = markdown.slice(i, closeDouble + 2);
          const isBlockMath = atLineStart || block.includes('\n');
          if (isBlockMath) {
            const prefix =
              out.length === 0
                ? ''
                : out.endsWith('\n\n')
                  ? ''
                  : out.endsWith('\n')
                    ? '\n'
                    : '\n\n';
            const after = markdown.slice(closeDouble + 2);
            const suffix =
              after.length === 0
                ? ''
                : after.startsWith('\n\n')
                  ? ''
                  : after.startsWith('\n')
                    ? '\n'
                    : '\n\n';
            out += `${prefix}${block}${suffix}`;
            atLineStart = out.endsWith('\n');
          } else {
            out += block;
            atLineStart = block.endsWith('\n');
          }
          i = closeDouble + 2;
          continue;
        }
        out += '$$';
        atLineStart = false;
        i += 2;
        continue;
      }

      const closeSingle = findValidSingleDollarClose(markdown, i);
      if (closeSingle !== -1) {
        const span = markdown.slice(i, closeSingle + 1);
        out += span;
        atLineStart = false;
        i = closeSingle + 1;
        continue;
      }

      // Guard non-math single `$` (shell variables, currency) from pairing with a later `$`.
      out += '\\$';
      atLineStart = false;
      i += 1;
      continue;
    }

    out += ch;
    atLineStart = ch === '\n';
    i += 1;
  }

  return out;
}

/**
 * Inserts a separating blank line when plain paragraph prose is immediately followed by
 * a top-level unordered (`-`, `*`, `+`) or ordered (`1.`, `2.`, `1)`) list item without
 * a blank line, while leaving fenced code blocks, math blocks, and existing lists untouched.
 */
export function normalizeListBoundaries(markdown: string): string {
  if (!markdown || !markdown.includes('\n')) return markdown;
  const normalizedLineEndings = markdown.includes('\r\n');
  const lines = markdown.split(/\r?\n/);
  const out: string[] = [];

  let fenceChar: '`' | '~' | null = null;
  let fenceLen = 0;
  let inDisplayMath = false;

  const isGfmTableDelimiterLine = (line: string) => {
    const trimmed = line.trim();
    if (!trimmed.includes('|')) return false;
    const rawCells = trimmed.replace(/^\|/, '').replace(/\|$/, '').split('|');
    return rawCells.length >= 1 && rawCells.every((cell) => /^:?-+:?$/.test(cell.trim()));
  };
  const isListStarter = (line: string) =>
    /^(?:[-*+]|\d+[.)])[ \t]+\S/.test(line) &&
    !/^([-*_])(?:[ \t]*\1){2,}[ \t]*$/.test(line) &&
    !isGfmTableDelimiterLine(line);
  const isIndentedOrStructural = (line: string) =>
    line.trim() === '' ||
    /^[ \t]{2,}/.test(line) ||
    /^ {0,3}(?:[-*+]|\d+[.)])[ \t]+/.test(line) ||
    /^ {0,3}(?:>|#)/.test(line) ||
    /^ {0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$/.test(line) ||
    /^ {0,3}\|/.test(line) ||
    isGfmTableDelimiterLine(line) ||
    line.trim() === '$$';

  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];

    if (fenceChar) {
      out.push(line);
      const closeMatch = new RegExp(`^ {0,3}${fenceChar}{${fenceLen},}[ \\t]*$`).exec(line);
      if (closeMatch) {
        fenceChar = null;
        fenceLen = 0;
      }
      continue;
    }

    const openFence = /^ {0,3}(`{3,}|~{3,})/.exec(line);
    if (openFence) {
      fenceChar = openFence[1][0] as '`' | '~';
      fenceLen = openFence[1].length;
      out.push(line);
      continue;
    }

    if (/^ {0,3}\$\$[ \t]*$/.test(line)) {
      inDisplayMath = !inDisplayMath;
      out.push(line);
      continue;
    }

    if (!inDisplayMath && out.length > 0 && isListStarter(line)) {
      const prev = out[out.length - 1];
      if (!isIndentedOrStructural(prev) && !(prev.includes('|') && line.includes('|'))) {
        out.push('');
      }
    }

    out.push(line);
  }

  return out.join(normalizedLineEndings ? '\r\n' : '\n');
}

/**
 * Widens outer-pipeless GFM table delimiter rows that begin with `- ` (e.g. `ColA | ColB\n- | -`)
 * to `---` so micromark's container list tokenizer does not preempt GFM table parsing.
 */
function normalizePipelessTableDelimiters(markdown: string): string {
  if (!markdown || !markdown.includes('|') || !markdown.includes('\n')) return markdown;
  const crlf = markdown.includes('\r\n');
  const lines = markdown.split(/\r?\n/);
  let fenceChar: '`' | '~' | null = null;
  let fenceLen = 0;
  let inDisplayMath = false;
  let changed = false;

  const countUnescapedPipes = (line: string) => {
    let count = 0;
    for (let k = 0; k < line.length; k++) {
      if (line[k] === '\\') {
        k++;
        continue;
      }
      if (line[k] === '|') count++;
    }
    return count;
  };

  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    if (fenceChar) {
      if (new RegExp(`^ {0,3}${fenceChar}{${fenceLen},}[ \\t]*$`).test(line)) {
        fenceChar = null;
        fenceLen = 0;
      }
      continue;
    }
    const openFence = /^ {0,3}(`{3,}|~{3,})/.exec(line);
    if (openFence) {
      fenceChar = openFence[1][0] as '`' | '~';
      fenceLen = openFence[1].length;
      continue;
    }
    if (/^ {0,3}\$\$[ \t]*$/.test(line)) {
      inDisplayMath = !inDisplayMath;
      continue;
    }
    if (!inDisplayMath && i > 0 && /^ {0,3}-[ \t]+\|/.test(line)) {
      const trimmed = line.trim();
      const cells = trimmed.replace(/\|$/, '').split('|');
      const prev = lines[i - 1];
      if (
        prev.trim() !== '' &&
        cells.length >= 2 &&
        cells.every((c) => /^:?-+:?$/.test(c.trim())) &&
        countUnescapedPipes(prev) === countUnescapedPipes(line)
      ) {
        lines[i] = line.replace(/^( {0,3})-([ \t]+\|)/, '$1---$2');
        changed = true;
      }
    }
  }

  return changed ? lines.join(crlf ? '\r\n' : '\n') : markdown;
}

const MarkdownContent = memo(function MarkdownContent({
  content,
  className = '',
  showImages = true,
  progressTerminology = false,
  assistantTerminology = false,
}: MarkdownContentProps) {
  const sessionId = useContext(ProjectFileSessionContext);
  const intl = useIntl();
  const normalizedContent = useMemo(
    () =>
      normalizeCjkEmphasis(
        normalizePipelessTableDelimiters(
          normalizeListBoundaries(normalizeMathDelimiters(stripDecorativeEmojis(content)))
        )
      ),
    [content]
  );

  return (
    <div
      className={`pc-markdown w-full overflow-x-hidden prose text-start text-text-primary dark:prose-invert max-w-full word-break font-sans
        prose-pre:p-0 prose-pre:m-0 !p-0
        prose-code:break-all prose-code:whitespace-pre-wrap prose-code:font-mono
        prose-a:break-all prose-a:overflow-wrap-anywhere
        prose-blockquote:text-inherit
        prose-headings:font-sans prose-p:font-sans prose-ol:font-sans prose-ul:font-sans prose-li:font-sans ${className}`}
    >
      <ReactMarkdown
        urlTransform={customUrlTransform}
        remarkPlugins={[
          // Engineering ranges use a single ~. Only explicit ~~text~~ is a
          // deletion; otherwise two unrelated ranges can strike out a paragraph.
          [remarkGfm, { singleTilde: false }],
          remarkBreaks,
          [remarkMath, { singleDollarTextMath: true }],
          remarkStripCjkEmphasisSentinel,
          remarkCompatibleTables,
          remarkHtmlPresentation,
          remarkEmptyCode,
          [remarkProgressTerminology, {
            enabled: progressTerminology, assistant: assistantTerminology, locale: intl.locale,
          }],
          [remarkProjectFiles, { enabled: !!sessionId }],
        ]}
        rehypePlugins={[
          [
            rehypeKatex,
            {
              throwOnError: false,
              errorColor: '#cc0000',
              strict: false,
            },
          ],
          rehypePerBlockDirection,
        ]}
        components={{
          a: MarkdownLink,
          img: ({ src, alt }) =>
            showImages && typeof src === 'string' && src ? (
              <ImagePreview src={src} alt={alt} variant="deliverable" />
            ) : null,
          code: MarkdownCode,
          span: MarkdownSpan,
          table: MarkdownTable,
        }}
      >
        {normalizedContent}
      </ReactMarkdown>
    </div>
  );
});

export default MarkdownContent;
