import { createContext } from 'react';
import type {
  Message,
  ToolRequestMessageContent,
  ToolResponseMessageContent,
} from '../types/message';
import { getToolBaseName } from '../components/toolActivityLabels';
import { parseJobLink } from './types';

export const JobReceiptContext = createContext<readonly string[]>([]);

const SUBMISSION_TOOL_BASES = new Set(['submit_job', 'submit_solver_job', 'run_simulation']);

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function tryParseJsonRecord(text: string): Record<string, unknown> | null {
  const trimmed = text.trim();
  if (!trimmed.startsWith('{') || !trimmed.endsWith('}')) return null;
  try {
    const parsed: unknown = JSON.parse(trimmed);
    return isRecord(parsed) ? parsed : null;
  } catch {
    return null;
  }
}

function extractValidJobLink(record: Record<string, unknown>): string | null {
  if (record.ok === false || record.isError === true) return null;
  if (typeof record.job_link === 'string' && parseJobLink(record.job_link)) {
    return record.job_link;
  }
  if (typeof record.job_id === 'string' && record.job_id.trim()) {
    const jobId = record.job_id.trim();
    const backend =
      record.backend === 'compute' || jobId.startsWith('run-') ? 'compute' : 'mpm';
    const candidate = `tianix-job:${backend}:${jobId}`;
    if (parseJobLink(candidate)) return candidate;
  }
  return null;
}

export function isSubmissionRequest(request: ToolRequestMessageContent): boolean {
  const toolCall = request.toolCall as { value?: { name?: string }; name?: string } | undefined;
  const rawName = toolCall?.value?.name ?? toolCall?.name;
  if (typeof rawName !== 'string' || !rawName.trim()) return false;
  return SUBMISSION_TOOL_BASES.has(getToolBaseName(rawName));
}

export function submissionReceipt(response: ToolResponseMessageContent | undefined): string | null {
  const result = response?.toolResult;
  if (result?.status !== 'success') return null;
  const output = result.value as
    | {
        isError?: boolean;
        content?: Array<{ type?: string; text?: string }>;
        structuredContent?: unknown;
      }
    | undefined;
  if (!output || output.isError === true) return null;

  // ACP keeps machine output separate from user-visible summary text, and MCP may nest structuredContent.
  const structuredCandidates: Record<string, unknown>[] = [];
  const textBlocks: Array<{ type?: string; text?: string }> = [];

  if (typeof output.structuredContent === 'string') {
    const parsed = tryParseJsonRecord(output.structuredContent);
    if (parsed) structuredCandidates.push(parsed);
  } else if (isRecord(output.structuredContent)) {
    if (output.structuredContent.isError === true) return null;
    structuredCandidates.push(output.structuredContent);
    if (isRecord(output.structuredContent.structuredContent)) {
      if (output.structuredContent.structuredContent.isError === true) return null;
      structuredCandidates.push(output.structuredContent.structuredContent);
    }
    if (Array.isArray(output.structuredContent.content)) {
      textBlocks.push(...(output.structuredContent.content as Array<{ type?: string; text?: string }>));
    }
  }

  for (const candidate of structuredCandidates) {
    const found = extractValidJobLink(candidate);
    if (found) return found;
  }

  if (Array.isArray(output.content)) {
    textBlocks.push(...output.content);
  }

  for (const block of textBlocks) {
    if (!isRecord(block) || block.type !== 'text' || typeof block.text !== 'string') continue;
    const parsed = tryParseJsonRecord(block.text);
    if (!parsed) continue;
    const found = extractValidJobLink(parsed);
    if (found) return found;
  }

  return null;
}
function pairedReceipt(content: Message['content'][number], submissions: Set<string>) {
  if (content.type === 'toolRequest') {
    if (isSubmissionRequest(content)) submissions.add(content.id);
    else submissions.delete(content.id);
  }
  return content.type === 'toolResponse' && submissions.has(content.id)
    ? submissionReceipt(content)
    : null;
}

export function extractSessionJobLinks(messages: readonly Message[]): string[] {
  const submissions = new Set<string>();
  const links = new Set<string>();
  for (const message of messages) {
    for (const content of message.content) {
      const link = pairedReceipt(content, submissions);
      if (!link) continue;
      links.delete(link);
      links.add(link);
    }
  }
  return [...links];
}

export function deriveJobReceipts(messages: Message[]): readonly string[][] {
  const submissions = new Set<string>();
  let receipts: string[] = [];
  return messages.map((message) => {
    if (
      message.role === 'user' &&
      message.content.some((c) => c.type === 'text' || c.type === 'image')
    )
      receipts = [];
    for (const content of message.content) {
      const receipt = pairedReceipt(content, submissions);
      if (receipt && !receipts.includes(receipt)) receipts = [...receipts, receipt];
    }
    return receipts;
  });
}
/** A submission link in a single-submission turn refers to that authoritative receipt.
 * Never fuzzy-match IDs or look up the latest task in a different conversation. */
export function receiptLink(href: string, receipts: readonly string[]): string {
  if (!href.startsWith('tianix-job:') || receipts.includes(href) || receipts.length !== 1)
    return href;
  return receipts[0];
}
