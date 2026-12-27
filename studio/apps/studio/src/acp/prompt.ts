import { methods, type ContentBlock, type PromptResponse } from '@agentclientprotocol/sdk';
import type {
  SteerSessionRequest_unstable,
  SteerSessionResponse_unstable,
} from '@tianix/agent-client';
import type { Message } from '../types/message';
import { getAcpClient } from './acpConnection';
import { resumeContinuationSession } from './evidence';
import { applyStudioContext } from './studioContext';
import { ensureAcpSessionActivated } from './sessions';
import { assertProviderUsable } from './providers';
import { getGlobalCustomInstructions } from '../utils/uiPreferences';
import { injectGlobalInstructionsIntoPrompt } from '../utils/stripMarkdown';

async function assertSessionProviderUsable(sessionId: string) {
  const client = await getAcpClient();
  const { session } = await client.particraft.sessionInfo_unstable({ sessionId });
  const meta = session._meta;
  if (typeof meta?.providerId === 'string') {
    await assertProviderUsable(
      meta.providerId,
      typeof meta.modelId === 'string' ? meta.modelId : null
    );
  }
}

export async function acpPromptSession(
  sessionId: string,
  message: Message,
  continuation = false,
  beforeDispatch?: () => Promise<boolean>,
  options?: { isFirstTurn?: boolean; authorizeDispatch?: () => Promise<boolean> }
): Promise<PromptResponse> {
  await ensureAcpSessionActivated(sessionId);
  const client = await getAcpClient();
  if (continuation) await resumeContinuationSession(client, sessionId);
  const useLegacyAgentLoop = await window.electron.getSetting('useLegacyAgentLoop');
  await applyStudioContext(sessionId, continuation);
  if (beforeDispatch && !(await beforeDispatch()))
    throw new Error('Prompt was withdrawn before dispatch');
  await assertSessionProviderUsable(sessionId);
  if (beforeDispatch && !(await beforeDispatch()))
    throw new Error('Prompt was withdrawn before dispatch');
  const promptMeta = {
    unrolledAgentLoop: !useLegacyAgentLoop,
    smartRoutingContinuation: continuation,
    created: message.created,
    ...(message.id ? { messageId: message.id } : {}),
  };
  let globalInstructions = getGlobalCustomInstructions();
  if (!globalInstructions && options?.isFirstTurn && !continuation) {
    try {
      const persisted = await window.electron?.getSetting?.('globalCustomInstructions');
      if (typeof persisted === 'string') {
        globalInstructions = persisted;
      }
    } catch {
      // ignore if setting lookup fails
    }
  }
  const promptContent = injectGlobalInstructionsIntoPrompt(
    messageToAcpPromptContent(message),
    globalInstructions,
    Boolean(options?.isFirstTurn && !continuation)
  );
  if (options?.authorizeDispatch && !(await options.authorizeDispatch()))
    throw new Error('Python continuation dispatch unconfirmed');
  return client.connection.agent.request(methods.agent.session.prompt, {
    sessionId,
    prompt: promptContent,
    _meta: {
      particraft: promptMeta,
    },
  });
}

export async function acpCancelPrompt(sessionId: string): Promise<void> {
  const client = await getAcpClient();
  await client.connection.agent.notify(methods.agent.session.cancel, { sessionId });
}

export async function acpSteerSession(
  sessionId: string,
  message: Message,
  expectedRunId: string
): Promise<SteerSessionResponse_unstable> {
  const client = await getAcpClient();
  await applyStudioContext(sessionId);
  await assertSessionProviderUsable(sessionId);
  return client.particraft.sessionSteer_unstable({
    sessionId,
    expectedRunId,
    prompt: messageToAcpPromptContent(message) as unknown as SteerSessionRequest_unstable['prompt'],
  });
}

export function messageToAcpPromptContent(message: Message): ContentBlock[] {
  const prompt: ContentBlock[] = [];

  for (const content of message.content) {
    switch (content.type) {
      case 'text':
        if (content.text.trim()) {
          prompt.push({
            type: 'text',
            text: content.text,
          });
        }
        break;
      case 'image':
        prompt.push({
          type: 'image',
          data: content.data,
          mimeType: content.mimeType,
          ...(content._meta ? { _meta: content._meta } : {}),
          ...(content.annotations ? { annotations: content.annotations } : {}),
        });
        break;
    }
  }

  return prompt;
}
