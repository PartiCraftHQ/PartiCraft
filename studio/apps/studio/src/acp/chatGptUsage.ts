import type { Message } from '../types/message';

export const CHATGPT_USAGE_URL = 'https://chatgpt.com/settings/usage';

export function summarizeChatGptTokens(messages: readonly Message[]) {
  let input = 0;
  let output = 0;
  let reports = 0;
  for (const message of messages) {
    const { inference, usage } = message.metadata;
    if (
      message.role !== 'assistant' ||
      inference?.provider !== 'chatgpt_codex' ||
      usage?.inputTokens == null ||
      usage.outputTokens == null ||
      !Number.isSafeInteger(usage.inputTokens) ||
      !Number.isSafeInteger(usage.outputTokens) ||
      usage.inputTokens < 0 ||
      usage.outputTokens < 0
    )
      continue;
    input += usage.inputTokens;
    output += usage.outputTokens;
    reports++;
  }
  return reports ? { input, output } : null;
}

export function isChatGptUsageNotice(data: unknown): boolean {
  return (
    typeof data === 'object' &&
    data !== null &&
    'top_up_url' in data &&
    data.top_up_url === CHATGPT_USAGE_URL
  );
}
