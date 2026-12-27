import type { NativeGeometryReference } from '../geometry/types';
import type { GeometryReference } from '../workflow/types';

export type ReferenceKind = '模型引用' | '工程引用' | '结果引用' | '表面引用' | '文本引用';
export interface LegacyReferencePresentation {
  label: string;
  kind: ReferenceKind;
  prefix?: string;
}

/** Display exact native subelements without changing the saved reference identity. */
export function nativeReferenceLabel(reference: NativeGeometryReference): string {
  if (reference.kind === 'result') {
    // The public display-face index is zero based and is not a native BREP FaceN.
    return `${reference.result_selection.label || reference.label} · 显示面${reference.result_selection.display_face + 1}`;
  }
  const parts = reference.kind === 'engineering' ? [] : (reference.subelements ?? []);
  const label = reference.label || ('object' in reference ? reference.object : '') || reference.id;
  const missing = parts.filter((part) => {
    const escaped = part.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    return !new RegExp(`(?:^|[^A-Za-z0-9_])${escaped}(?:$|[^A-Za-z0-9_])`).test(label);
  });
  return missing.length ? `${label} · ${missing.join(', ')}` : label;
}

/** Pair each instruction with its actual immutable attachment, including duplicate labels. */
export function formatReferenceInstructions(
  files: ReadonlyArray<{
    name: string;
    path: string;
    instruction?: string;
    error?: string;
    isLoading?: boolean;
  }>,
  heading: string
) {
  const instructions = files.filter(
    (file) => file.instruction?.trim() && file.path && !file.error && !file.isLoading
  );
  const text = instructions.length ? [
    heading,
    ...instructions.map(
      (file, index) =>
        `${index + 1}. ${referenceFilePresentation(file.name)?.label ?? file.name}\n${file.instruction!.trim()}\n${JSON.stringify(file.path)}`
    ),
  ].join('\n\n') : '';
  return { text, paths: new Set(instructions.map((file) => file.path)) };
}

const safeLabel = (label: string) => {
  const filename =
    Array.from(label.trim().replace(/[<>:"/\\|?*\u0000-\u001f]/g, '_'))
      .slice(0, 80)
      .join('') || '引用';
  // Windows device basenames remain reserved when followed by an extension.
  return /^(con|prn|aux|nul|com[\d¹²³]|lpt[\d¹²³])(\.|$)/i.test(filename)
    ? `_${filename}`
    : filename;
};

export function nativeReferenceAttachment(directory: string, reference: NativeGeometryReference) {
  const kind: ReferenceKind =
    reference.kind === 'result'
      ? '结果引用'
      : reference.kind === 'engineering'
        ? '工程引用'
        : '模型引用';
  const displayLabel = nativeReferenceLabel(reference);
  let filenameLabel = safeLabel(displayLabel);
  const suffix = displayLabel.includes(' · ') ? safeLabel(displayLabel.split(' · ').at(-1)!) : '';
  if (suffix && !filenameLabel.endsWith(suffix)) {
    // Keep the face identity visible even when a long component name is bounded.
    filenameLabel = `${Array.from(filenameLabel)
      .slice(0, Math.max(1, 77 - Array.from(suffix).length))
      .join('')} · ${suffix}`;
  }
  return {
    name: `${filenameLabel}.${kind}.json`,
    content: JSON.stringify(
      { schema: 'particraft.conversation-reference/1', directory, kind: 'native', reference },
      null,
      2
    ),
  };
}

export function surfaceReferenceAttachment(directory: string, reference: GeometryReference) {
  return {
    name: `${safeLabel(reference.label)}.表面引用.json`,
    content: JSON.stringify(
      { schema: 'particraft.conversation-reference/1', directory, kind: 'surface', reference },
      null,
      2
    ),
  };
}

export function textReferenceAttachment(directory: string, text: string) {
  return {
    name: `${safeLabel(text.replace(/\s+/g, ' ').slice(0, 40))}.文本引用.json`,
    content: JSON.stringify(
      {
        schema: 'particraft.conversation-reference/1',
        directory,
        kind: 'conversation-selection',
        text,
      },
      null,
      2
    ),
  };
}

export function referenceFilePresentation(
  name: string
): { label: string; kind: ReferenceKind } | null {
  const match = /^(.*)\.(模型引用|工程引用|结果引用|表面引用|文本引用)\.json$/.exec(name);
  return match ? { label: match[1], kind: match[2] as ReferenceKind } : null;
}

/** Presentation only: old stored message bytes, copying and editing stay intact. */
export function legacyReferencePresentation(text: string) {
  const references: LegacyReferencePresentation[] = [];
  let fence: string | undefined;
  const body = text
    .split('\n')
    .map((line) => {
      const marker = /^ {0,3}(`{3,}|~{3,})(.*)$/.exec(line);
      if (marker) {
        if (!fence) fence = marker[1];
        else if (marker[1][0] === fence[0] && marker[1].length >= fence.length && !marker[2].trim())
          fence = undefined;
        return line;
      }
      if (fence) return line;
      const match = /^引用(模型|工程|结果)中的 (.+?)：(.*)$/.exec(line);
      if (!match) return line;
      references.push({
        label: match[2],
        kind: `${match[1]}引用` as ReferenceKind,
        prefix: line.slice(0, line.length - match[3].length),
      });
      return match[3];
    })
    .filter((line, index, lines) => line || (index > 0 && index < lines.length - 1))
    .join('\n');
  return { body: references.length ? body : text, references };
}

export function restoreMessageAttachments(
  body: string,
  files: Array<{ path: string }>,
  references: LegacyReferencePresentation[] = []
) {
  const legacy = references.map(
    (reference) =>
      reference.prefix ?? `引用${reference.kind.replace('引用', '')}中的 ${reference.label}：`
  );
  const text = [body, ...legacy].filter(Boolean).join('\n');
  const paths = files.map((file) => `"${file.path.replaceAll('"', '\\"')}"`).join(' ');
  return paths ? (text ? `${text} ${paths}` : paths) : text;
}
