import { getTextAndImageContent, getToolRequests, type Message } from '../types/message';
import { toolActivityGroupKey } from './toolActivityLabels';

export function toolCallName(value: unknown): string | undefined {
  return typeof value === 'object' &&
    value !== null &&
    'name' in value &&
    typeof value.name === 'string'
    ? value.name
    : undefined;
}

export type WorkTimelineEntry =
  | { kind: 'progress' | 'notice'; index: number; key: string }
  | {
      kind: 'tools';
      key: string;
      name?: string;
      calls: { index: number; toolIndex: number }[];
    };

/** Responses don't interrupt a run; public text and decisions always do. */
export function buildWorkTimeline(
  messages: Message[],
  toolIndices: number[],
  progressIndices: number[],
  noticeIndices: number[]
): WorkTimelineEntry[] {
  const tools = new Set(toolIndices);
  const latest = new Map<string, { index: number; toolIndex: number }>();
  for (const index of toolIndices) {
    getToolRequests(messages[index]).forEach((request, toolIndex) => {
      if (messages[index].metadata.userVisible) latest.set(request.id, { index, toolIndex });
    });
  }
  const progress = new Set(progressIndices);
  const notices = new Set(noticeIndices);
  const entries: WorkTimelineEntry[] = [];
  let adjacent: Extract<WorkTimelineEntry, { kind: 'tools' }> | undefined;
  messages.forEach((message, index) => {
    if (!message.metadata.userVisible) return;
    const visible = getTextAndImageContent(message);
    if (
      visible.textContent.trim() ||
      visible.imagePaths.length ||
      message.content.some(
        (item) => item.type === 'actionRequired' || item.type === 'systemNotification'
      )
    )
      adjacent = undefined;
    if (notices.has(index))
      entries.push({ kind: 'notice', index, key: `notice-${message.id ?? index}` });
    if (progress.has(index))
      entries.push({ kind: 'progress', index, key: `progress-${message.id ?? index}` });
    if (!tools.has(index)) return;
    getToolRequests(message).forEach((request, toolIndex) => {
      const position = latest.get(request.id);
      if (position?.index !== index || position.toolIndex !== toolIndex) return;
      const name =
        request.toolCall.status === 'success'
          ? toolActivityGroupKey(request.toolCall.value)
          : undefined;
      if (!adjacent || !name || adjacent.name !== name) {
        adjacent = { kind: 'tools', name, key: `tools-${request.id}`, calls: [] };
        entries.push(adjacent);
      }
      adjacent.calls.push({ index, toolIndex });
    });
  });
  return entries;
}
