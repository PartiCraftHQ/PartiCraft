import { isEqual } from 'lodash';
import type { ToolRequestMessageContent, ToolResponseMessageContent } from '../types/message';

export type ToolActivityStatus = 'loading' | 'success' | 'error' | 'pending';
const record = (value: unknown): Record<string, unknown> =>
  typeof value === 'object' && value !== null ? (value as Record<string, unknown>) : {};

export function isInterruptedToolResult(toolResult: unknown): boolean {
  const result = record(toolResult);
  const value = record(result.value);
  const structured = record(value.structuredContent);
  // The state-machine runtime and older saved histories use this exact
  // interruption receipt. It confirms neither success nor execution failure.
  if (
    result.status === 'success' &&
    value.isError === true &&
    Array.isArray(value.content) &&
    value.content.length === 1 &&
    record(value.content[0]).type === 'text' &&
    record(value.content[0]).text === 'Tool call was interrupted before completing'
  )
    return true;
  return (
    structured.status === 'interrupted' &&
    structured.execution_status === 'unconfirmed' &&
    structured.reason === 'prompt_cancelled'
  );
}

export function toolActivityStatus(
  response?: ToolResponseMessageContent,
  running = false,
  cancelled = false,
  approval = false
): ToolActivityStatus {
  if (!response) return running && !cancelled && !approval ? 'loading' : 'pending';
  if (isInterruptedToolResult(response.toolResult)) return 'pending';
  const result = record(response.toolResult);
  const value = record(result.value);
  const structured = record(value.structuredContent);
  if (
    result.status === 'error' ||
    value.isError === true ||
    structured.ok === false ||
    record(structured.task).status === 'failed'
  )
    return 'error';
  if (
    ['queued', 'running', 'pending', 'starting', 'cancelled'].includes(
      String(record(structured.task).status)
    ) ||
    ['awaiting_confirmation', 'monitoring', 'checking', 'resume_requested'].includes(
      String(record(structured.resource_wait).state)
    )
  )
    return 'pending';
  return result.status === 'success' && Array.isArray(value.content) ? 'success' : 'pending';
}

export function combinedToolActivityStatus(statuses: ToolActivityStatus[]): ToolActivityStatus {
  if (statuses.includes('loading')) return 'loading';
  if (statuses.includes('error')) return 'error';
  return statuses.length > 0 && statuses.every((status) => status === 'success')
    ? 'success'
    : 'pending';
}

type WorkToolCall = {
  toolRequest: ToolRequestMessageContent;
  toolResponse?: ToolResponseMessageContent;
  isStreamingMessage?: boolean;
  isCancelledMessage: boolean;
  isPendingApproval: boolean;
};

export function workToolOutcomes(calls: readonly WorkToolCall[]) {
  const statuses = calls.map((call) =>
    call.toolRequest.toolCall.status === 'error'
      ? 'error' as const
      : toolActivityStatus(
          call.toolResponse, call.isStreamingMessage, call.isCancelledMessage, call.isPendingApproval
        )
  );
  const operations = calls.map(({ toolRequest }) => {
    if (toolRequest.toolCall.status !== 'success') return null;
    const { name, arguments: toolArguments } = record(toolRequest.toolCall.value);
    if (typeof name !== 'string') return null;
    const args = record(toolArguments);
    if (name.split('__').at(-1) !== 'run_native_geometry') return { name, args };
    const title = typeof args?.title === 'string' ? args.title.trim() : '';
    if (!title && !args?.source_path) return { name, args };
    return { name, title, sourcePath: args?.source_path, provider: args?.provider || 'native' };
  });
  return statuses.map((status, index) => {
    if (status !== 'error' || !operations[index]) return { status, recovered: false };
    const recovered = operations.some((operation, attempt) =>
      attempt > index && statuses[attempt] === 'success' && isEqual(operation, operations[index])
    );
    return { status: recovered ? 'success' as const : status, recovered };
  });
}
