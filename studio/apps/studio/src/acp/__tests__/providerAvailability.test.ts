import { beforeEach, describe, expect, it, vi } from 'vitest';
import { methods } from '@agentclientprotocol/sdk';
import { getAcpClient } from '../acpConnection';
import {
  acpListSetupProviderDetails,
  acpSaveDefaults,
  acpSetSessionProviderModel,
  assertProviderUsable,
} from '../providers';
import { getDictationConfig, transcribeDictation } from '../dictation';
import { acpPromptSession, acpSteerSession } from '../prompt';
import { createUserMessage } from '../../types/message';

vi.mock('../acpConnection', () => ({ getAcpClient: vi.fn() }));
vi.mock('../studioContext', () => ({ applyStudioContext: vi.fn() }));
vi.mock('../sessions', () => ({ ensureAcpSessionActivated: vi.fn() }));

function fixture() {
  const entries = [
    {
      providerId: 'custom_gateway',
      providerName: 'Arbitrary label',
      configured: true,
      available: true,
      visibleInSetup: true,
      providerType: 'Custom',
      configKeys: [],
      models: [{ id: 'my-model', name: 'my-model' }],
    },
  ];
  const providers = {
    local: { configured: true },
    openai: { configured: false },
    model: { configured: false },
  };
  const client = {
    connection: {
      agent: { request: vi.fn().mockResolvedValue({ configOptions: [], stopReason: 'end_turn' }) },
    },
    particraft: {
      providersList_unstable: vi.fn(async () => ({ entries })),
      defaultsSave_unstable: vi.fn().mockResolvedValue({}),
      sessionInfo_unstable: vi.fn(async () => ({
        session: { _meta: { providerId: entries[0].providerId, modelId: 'my-model' } },
      })),
      sessionSteer_unstable: vi.fn().mockResolvedValue({}),
      dictationConfig_unstable: vi.fn(async () => ({ providers })),
      dictationTranscribe_unstable: vi.fn().mockResolvedValue({ text: '完整中文' }),
      localInferenceModelsList_unstable: vi.fn(async () => ({
        models: [{ id: 'downloaded', status: { state: 'Downloaded' } }],
      })),
    },
  };
  vi.mocked(getAcpClient).mockResolvedValue(
    client as unknown as Awaited<ReturnType<typeof getAcpClient>>
  );
  return { client, entries, providers };
}

describe('configured provider action boundaries', () => {
  beforeEach(() => vi.clearAllMocks());

  it('keeps the setup catalog but blocks a revoked/disabled provider before changing defaults or an active model', async () => {
    const { client, entries } = fixture();
    await acpSaveDefaults('custom_gateway', 'not-in-catalog');
    expect(client.particraft.defaultsSave_unstable).toHaveBeenCalledOnce();
    entries[0].configured = false;
    expect(await acpListSetupProviderDetails()).toHaveLength(1);
    await expect(acpSaveDefaults('custom_gateway', 'my-model')).rejects.toThrow(
      'no longer configured'
    );
    await expect(
      acpSetSessionProviderModel('session', 'custom_gateway', 'my-model')
    ).rejects.toThrow('no longer configured');
    expect(client.connection.agent.request).not.toHaveBeenCalled();
    expect(client.particraft.defaultsSave_unstable).toHaveBeenCalledOnce();
    entries[0].configured = true;
    entries[0].available = false;
    await expect(assertProviderUsable('custom_gateway')).rejects.toThrow('no longer configured');
  });

  it('rechecks a restored conversation before a prompt or steering, without calling the model after revocation', async () => {
    const { client, entries } = fixture();
    await acpPromptSession('session', createUserMessage('你好', []));
    expect(client.connection.agent.request).toHaveBeenCalledWith(
      methods.agent.session.prompt,
      expect.anything()
    );
    client.connection.agent.request.mockClear();
    entries[0].configured = false;
    await expect(acpPromptSession('session', createUserMessage('继续', []))).rejects.toThrow(
      'no longer configured'
    );
    await expect(acpSteerSession('session', createUserMessage('修改', []), 'run')).rejects.toThrow(
      'no longer configured'
    );
    expect(client.connection.agent.request).not.toHaveBeenCalled();
    expect(client.particraft.sessionSteer_unstable).not.toHaveBeenCalled();
  });

  it('accepts only downloaded local models without limiting custom remote model names', async () => {
    const { entries } = fixture();
    await expect(assertProviderUsable('custom_gateway', 'new-remote-name')).resolves.toBeTruthy();
    entries[0].providerId = 'local';
    await expect(assertProviderUsable('local', 'downloaded')).resolves.toBeTruthy();
    await expect(assertProviderUsable('local', 'removed-model')).rejects.toThrow(
      'no longer configured'
    );
  });

  it('rejects removed local voice and never sends audio to missing or revoked cloud/model-native configurations', async () => {
    const { client, providers } = fixture();
    expect((await getDictationConfig()).openai.configured).toBe(false);
    expect((await getDictationConfig()).local).toBeUndefined();
    await expect(transcribeDictation('audio', 'audio/wav', 'local')).rejects.toThrow(
      'no longer configured'
    );
    client.particraft.dictationTranscribe_unstable.mockClear();
    await expect(transcribeDictation('audio', 'audio/wav', 'openai')).rejects.toThrow(
      'no longer configured'
    );
    await expect(transcribeDictation('audio', 'audio/wav', 'model')).rejects.toThrow(
      'no longer configured'
    );
    providers.openai.configured = true;
    await expect(transcribeDictation('audio', 'audio/wav', 'openai')).resolves.toBe('完整中文');
    client.particraft.dictationTranscribe_unstable.mockClear();
    providers.openai.configured = false;
    await expect(transcribeDictation('audio', 'audio/wav', 'openai')).rejects.toThrow(
      'no longer configured'
    );
    expect(client.particraft.dictationTranscribe_unstable).not.toHaveBeenCalled();
  });
});
