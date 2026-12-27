import { createContext } from 'react';
import type { ContentBlock, Message } from '../types/message';
import { projectFilePath } from '../projects/projectFileLinks';

export const FinalImageSourcesContext = createContext<ReadonlySet<string>>(new Set());

/** Display identity only. File access always remains a main-process decision. */
export function imageSourceKey(source: string): string | null {
  let value = projectFilePath(source)?.replace(/\\/g, '/');
  if (!value) return null;
  const folders = /(?:^|\/)(?:reports|models|inputs|results|scripts|runs)\//gi;
  let match: RegExpExecArray | null;
  let start: number | undefined;
  while ((match = folders.exec(value))) start = match.index + (match[0].startsWith('/') ? 1 : 0);
  if (start !== undefined) value = value.slice(start);
  return value.replace(/^\.\//, '').toLowerCase();
}

function structuredImageValue(value: unknown, key: string): unknown {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)[key]
    : undefined;
}

export function imageSourcePath(image: ContentBlock, structured?: unknown): string | undefined {
  const value =
    (image.type === 'image' ? image._meta?.['particraft/source_path'] : undefined) ??
    structuredImageValue(structured, 'image_source_path');
  return typeof value === 'string' && value ? value : undefined;
}

export function isDeliverableImage(image: ContentBlock, structured?: unknown): boolean {
  // Current ACP transport can strip per-image metadata. The explicit public
  // structured receipt preserves the same intent without guessing tool names.
  return (
    image.type === 'image' &&
    (image._meta?.['particraft/presentation'] ??
      structuredImageValue(structured, 'image_presentation') ??
      structuredImageValue(structured, 'artifact_class')) === 'deliverable'
  );
}

function imageDestination(text: string, start: number) {
  let cursor = start;
  let src: string;
  if (text[cursor] === '<') {
    const end = text.indexOf('>', start + 1);
    if (end < 0) return;
    src = text.slice(start + 1, end);
    cursor = end + 1;
  } else {
    let depth = 0;
    while (cursor < text.length) {
      const char = text[cursor];
      if (char === '\\' && /[()]/.test(text[cursor + 1])) {
        cursor += 2;
        continue;
      }
      if (char === '(') depth++;
      if (char === ')') {
        if (!depth) break;
        depth--;
      }
      if (/\s/.test(char)) break;
      cursor++;
    }
    if (depth) return;
    src = text.slice(start, cursor).replace(/\\([()])/g, '$1');
  }
  const suffix = /(?:\s+(?:"[^"\n]*"|'[^'\n]*'))?\s*\)/y;
  suffix.lastIndex = cursor;
  return src && suffix.test(text) ? { src, end: suffix.lastIndex } : undefined;
}

/** Recognize Markdown image destinations, including angle paths and parentheses. */
export function finalImageSources(messages: readonly Message[]): ReadonlySet<string> {
  const result = new Set<string>();
  for (const message of messages) {
    if (
      message.role !== 'assistant' ||
      message.metadata.userVisible === false ||
      message.content.some((content) => content.type === 'toolRequest')
    )
      continue;
    for (const content of message.content) {
      if (content.type !== 'text') continue;
      const pattern = /!\[[^\]]*\]\(\s*/g;
      while (pattern.exec(content.text)) {
        const destination = imageDestination(content.text, pattern.lastIndex);
        if (!destination) continue;
        pattern.lastIndex = destination.end;
        const key = imageSourceKey(destination.src);
        if (key) result.add(key);
      }
    }
  }
  return result;
}

/** One image in a reply gallery; plain data so memoized rows compare cheaply. */
export interface GalleryImage {
  key: string;
  src: string;
  alt?: string;
  sourcePath?: string;
}

/**
 * Move standalone Markdown images out of reply text so they join the reply's
 * gallery instead of each occupying a full row. Images inside code are kept.
 */
export function splitMarkdownImages(text: string): { text: string; images: GalleryImage[] } {
  const images: GalleryImage[] = [];
  let fenced = false;
  const lines = text.split('\n').map((line) => {
    if (/^\s*(```|~~~)/.test(line)) fenced = !fenced;
    if (fenced || line.includes('`')) return line;
    const pattern = /!\[([^\]]*)\]\(\s*/g;
    let match: RegExpExecArray | null;
    let output = '';
    let from = 0;
    while ((match = pattern.exec(line))) {
      const destination = imageDestination(line, pattern.lastIndex);
      if (!destination) continue;
      const { src, end } = destination;
      images.push({ key: `markdown:${images.length}:${src}`, src, alt: match[1] || undefined });
      output += line.slice(from, match.index);
      from = pattern.lastIndex = end;
    }
    return output + line.slice(from);
  });
  if (!images.length) return { text, images };
  return { text: lines.join('\n').replace(/\n{3,}/g, '\n\n'), images };
}

/** Keep the first occurrence of each displayed source; callers order by importance. */
export function uniqueGalleryImages(images: readonly GalleryImage[]): GalleryImage[] {
  const seen = new Set<string>();
  return images.filter((image) => {
    const identity = imageSourceKey(image.sourcePath ?? image.src) ?? image.src;
    if (seen.has(identity)) return false;
    seen.add(identity);
    return true;
  });
}
