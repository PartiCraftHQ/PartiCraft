import type { ToolCall, ToolCallUpdate } from '@agentclientprotocol/sdk';
import { sanitizeClientErrorText } from '../errors';

const record = (v: unknown): v is Record<string, unknown> =>
  !!v && typeof v === 'object' && !Array.isArray(v);
const privateKey =
  /^(?:api[-_]?key|x-(?:goog-)?api-key|(?:access_|refresh_|id_)?token|authorization|password|secret|client_secret|code_verifier)$/i;

// Display-only snapshot. Never write this projection to the authoritative session.
function snapshot(value: unknown) {
  let remaining = 32768;
  function visit(v: unknown, depth: number): unknown {
    if (remaining-- <= 0 || depth > 16) return '[…]';
    if (typeof v === 'string') {
      if (v.length > remaining || v.length > 8192) return { archivedCharacters: v.length };
      remaining -= v.length;
      if (/^\s*[{[]/.test(v)) {
        try {
          return JSON.stringify(visit(JSON.parse(v), depth + 1));
        } catch {
          /* plain text */
        }
      }
      return sanitizeClientErrorText(v).replace(
        /\b(Bearer\s+|(?:api[-_]?key|password|authorization|access_token|secret)\s*[:=]\s*(?:Bearer\s+)?)[^\s,;]+/gi,
        '$1[redacted]'
      );
    }
    if (Array.isArray(v))
      return v.length > 256 ? { items: v.length } : v.map((x) => visit(x, depth + 1));
    if (!record(v)) return v;
    const out: Record<string, unknown> = {};
    for (const key of Object.keys(v)) {
      if (key === '__proto__') continue;
      if ((remaining -= key.length) < 0) {
        out.archived = true;
        break;
      }
      out[key] = privateKey.test(key)
        ? '[redacted]'
        : /^(mesh|vertices|triangles|normals|indices|original)$/i.test(key) &&
            typeof v[key] === 'object'
          ? { archived: true }
          : visit(v[key], depth + 1);
    }
    return out;
  }
  return visit(value, 0);
}

// Only the validated desktop receipt projection can create clickable references.
const receipts = new WeakSet<object>();
export function receiptRefs(value: unknown) {
  return record(value) && receipts.has(value) && Array.isArray(value.refs) ? value.refs : [];
}

const MAX_INLINE_DELIVERABLE_IMAGES = 8;
const MAX_INLINE_DELIVERABLE_IMAGE_CHARS = 8 * 1024 * 1024;

export function displayTool<T extends ToolCall | ToolCallUpdate>(update: T): T {
  const result = { ...update };
  if (update.rawInput !== undefined) result.rawInput = snapshot(update.rawInput);
  const raw = update.rawOutput;
  if (record(raw) && raw.schema_version === 1 && record(raw.ui_view) && Array.isArray(raw.refs)) {
    const refs = raw.refs.slice(0, 64).flatMap((ref) => {
      if (!record(ref) || typeof ref.handle !== 'string') return [];
      const match =
        /^artifact:\/\/history\/\d{1,12}\/(result|image-\d+|\d+-(?:script|source|code))\/([a-f0-9]{64})\/([a-f0-9]{64})$/.exec(
          ref.handle
        );
      if (
        !match ||
        match[2] !== ref.workspace_scope ||
        match[3] !== ref.revision ||
        !Number.isSafeInteger(ref.byte_length) ||
        Number(ref.byte_length) < 0 ||
        !['image', 'task_log', 'script_source'].includes(String(ref.kind))
      )
        return [];
      return [{ handle: ref.handle, kind: String(ref.kind), byte_length: ref.byte_length }];
    });
    const isDeliverable =
      raw.artifact_class === 'deliverable' ||
      raw.ui_view.artifact_class === 'deliverable' ||
      raw.ui_view.image_presentation === 'deliverable';
    result.rawOutput = {
      ...(snapshot(raw.ui_view) as object),
      ...(isDeliverable ? { artifact_class: 'deliverable' } : {}),
      refs,
      evidenceStatus:
        refs.length !== raw.refs.length ? 'Invalid or incomplete references' : undefined,
    };
    receipts.add(result.rawOutput as object);
    result.content = [];
    if (isDeliverable && Array.isArray(update.content)) {
      let keptImages = 0;
      for (const item of update.content.slice(0, 64)) {
        if (item.type !== 'content') continue;
        const block = item.content;
        if (
          block.type === 'image' &&
          typeof block.mimeType === 'string' &&
          block.mimeType.startsWith('image/') &&
          typeof block.data === 'string' &&
          block.data.length > 0 &&
          block.data.length <= MAX_INLINE_DELIVERABLE_IMAGE_CHARS &&
          keptImages < MAX_INLINE_DELIVERABLE_IMAGES
        ) {
          keptImages += 1;
          result.content.push(item);
        }
      }
    }
    if (update.status === 'failed') {
      const detail = raw.ui_view.message ?? raw.ui_view.error ?? raw.ui_view.text;
      if (typeof detail === 'string') {
        const text = snapshot(detail);
        if (typeof text === 'string')
          result.content.push({ type: 'content', content: { type: 'text', text } });
      }
    }
  } else {
    if (raw !== undefined) result.rawOutput = snapshot(raw);
    if (update.content)
      result.content = update.content
        .slice(0, 64)
        .flatMap<NonNullable<ToolCallUpdate['content']>[number]>((item) => {
          if (item.type !== 'content') return [item];
          const block = item.content;
          if (block.type === 'text') {
            const text = snapshot(block.text);
            return [
              {
                ...item,
                content: { ...block, text: typeof text === 'string' ? text : JSON.stringify(text) },
              },
            ];
          }
          return 'data' in block && block.data.length > 8192 ? [] : [item];
        });
  }
  return result;
}
