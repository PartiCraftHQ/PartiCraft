import { expect, it } from 'vitest';
import type { Message } from '../../types/message';
import { summarizeChatGptTokens } from '../chatGptUsage';

function message(provider: string, inputTokens?: number, outputTokens?: number): Message {
  return {
    role: 'assistant',
    created: 0,
    content: [],
    metadata: {
      agentVisible: true,
      userVisible: true,
      inference: { provider, requestedModel: 'model' },
      usage: { inputTokens, outputTokens },
    },
  };
}

it('counts only reported ChatGPT subscription tokens, even after switching models', () => {
  expect(
    summarizeChatGptTokens([
      message('chatgpt_codex', 120, 15),
      message('openai', 1000, 1000),
      message('chatgpt_codex', 80, 0),
      message('chatgpt_codex', 900),
    ])
  ).toEqual({ input: 200, output: 15 });
  expect(summarizeChatGptTokens([message('openai', 10, 5)])).toBeNull();
});
