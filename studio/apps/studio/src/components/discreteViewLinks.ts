import type { CadRenderMode, CadViewTarget } from '../geometry/precisionCad';
import type { ToolResponseMessageContent } from '../types/message';

type ViewLink =
  | { identity: string; layer: 'grid' | 'particles' }
  | { cad: CadViewTarget & { mode: CadRenderMode } };

// CAD links can address the current model, a document, or an exact revision.
// Keep the validation/task grammar separate so a CAD link cannot select a dataset.
export function parseViewLink(target: string): ViewLink | null {
  const discrete =
    /^particraft-view:((?:validation|task)-[a-zA-Z0-9_-]{1,125}):(grid|particles)$/.exec(target);
  if (discrete) return { identity: discrete[1], layer: discrete[2] as 'grid' | 'particles' };
  const cad =
    /^particraft-view:cad(?:[:-]([a-zA-Z0-9_-]{1,128})(?::r?([1-9]\d{0,14}))?)?:(solid|wireframe|section)$/.exec(
      target
    );
  if (!cad) return null;
  return {
    cad: {
      ...(cad[1] ? { documentId: cad[1] } : {}),
      ...(cad[2] ? { revision: Number(cad[2]) } : {}),
      mode: cad[3] as CadRenderMode,
    },
  };
}

const linkPattern = /\[([^[\]\n]{1,64})\]\((particraft-view:[a-zA-Z0-9_:-]{1,180})\)/g;

function linkKind(label: string, target: string) {
  const link = parseViewLink(target);
  if (!link) return null;
  if ('cad' in link) return link.cad.mode;
  return /^(?:查看网格|查看粒子)$/.test(label) ? link.layer : null;
}

export function consolidateDiscreteLinks(reply: string, receipts: string[]) {
  const links = new Map<string, string>();
  const collect = (source: string) => {
    for (const match of source.matchAll(linkPattern)) {
      const kind = linkKind(match[1], match[2]);
      if (kind) links.set(kind, match[0]);
    }
  };
  collect(reply);
  // Real receipts take precedence over alternative links drafted by the model.
  receipts.forEach(collect);
  if (!links.size) return { reply, links: [] };
  const cleaned = reply
    .replace(linkPattern, (raw, label, target) => (linkKind(label, target) ? '\u0001' : raw))
    .split('\n')
    .flatMap((line) => {
      if (!line.includes('\u0001')) return [line];
      const content = line.replace(/\u0001(?:\s*[·、，,|]\s*\u0001)*/g, '').trimEnd();
      return /^\s*(?:[-*>]\s*)?(?:(?:可点击|点击|预览入口|查看入口|离散预览)\s*[：:]\s*)?[·、，,|。]*\s*$/.test(
        content
      )
        ? []
        : [content];
    })
    .join('\n')
    .trimEnd();
  return {
    reply: cleaned,
    links: ['grid', 'particles', 'solid', 'wireframe', 'section'].flatMap(
      (kind) => links.get(kind) ?? []
    ),
  };
}

export function discreteViewLinks(response: ToolResponseMessageContent | undefined): string[] {
  const result = response?.toolResult;
  if (result?.status !== 'success') return [];
  const value = result.value as {
    isError?: boolean;
    structuredContent?: {
      ok?: boolean;
      view_links?: unknown;
      input_preview?: { view_links?: unknown };
    };
  };
  const content = value?.structuredContent;
  if (value?.isError || content?.ok !== true) return [];
  const links = [content.view_links, content.input_preview?.view_links].flatMap((values) =>
    values && typeof values === 'object' ? Object.values(values) : []
  );
  return links.filter((value): value is string => {
    if (typeof value !== 'string') return false;
    const match = value.matchAll(linkPattern).next().value;
    return !!match && match[0] === value && !!linkKind(match[1], match[2]);
  });
}
