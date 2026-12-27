import { beforeEach, expect, it, vi } from 'vitest';
import { acpLoadSession, acpNewSession, sessionInfoToSession } from '../sessions';
import { setWindowRoutingPolicy } from '../windowRoutingPolicy';
import { getNewChatModel, setNewChatModel } from '../newChatModel';
vi.mock('../../types/prismVisibility', () => ({ prismVisible: true }));
const mocks = vi.hoisted(() => ({
  apply: vi.fn(),
  policy: vi.fn(),
  usable: vi.fn(),
  request: vi.fn(),
}));
vi.mock('../providers', () => ({
  acpSetSessionProviderModel: mocks.apply,
  assertProviderUsable: mocks.usable,
}));
vi.mock('../smartRouting', () => ({ acpSetRoutingPolicy: mocks.policy }));
vi.mock('../acpConnection', () => ({
  getAcpClient: async () => ({
    connection: { agent: { request: mocks.request } },
    particraft: {
      sessionInfo_unstable: async ({ sessionId }: { sessionId: string }) => ({
        session: {
          sessionId,
          cwd: '/test',
          _meta: { providerId: 'custom_deepseek', modelId: 'deepseek-flash' },
        },
      }),
    },
  }),
}));
beforeEach(() => {
  vi.clearAllMocks();
  mocks.request.mockResolvedValue({ sessionId: 'smart-inherited-new-session' });
  mocks.apply.mockResolvedValue({});
  mocks.policy.mockResolvedValue({});
  setNewChatModel({
    provider: 'manual-provider',
    name: 'manual-model',
    request_params: { thinking_effort: 'high' },
  });
  setWindowRoutingPolicy({ policy: 'smart', providerId: 'custom_deepseek' });
});
it('inherits window Smart only for a newly created conversation and keeps manual preferences intact', async () => {
  await acpNewSession('/test', []);
  expect(mocks.usable).toHaveBeenCalledWith('custom_deepseek', 'deepseek-flash');
  expect(mocks.apply).toHaveBeenCalledExactlyOnceWith(
    'smart-inherited-new-session',
    'custom_deepseek',
    'deepseek-flash'
  );
  expect(mocks.policy).toHaveBeenCalledExactlyOnceWith('smart-inherited-new-session', 'smart');
  expect(mocks.apply.mock.invocationCallOrder[0]).toBeLessThan(
    mocks.policy.mock.invocationCallOrder[0]
  );
  expect(getNewChatModel()).toEqual({
    provider: 'manual-provider',
    name: 'manual-model',
    request_params: { thinking_effort: 'high' },
  });
});
it('does not migrate an existing conversation silently when the window prefers Smart', async () => {
  const result = await acpLoadSession('existing-stays-manual');
  expect(sessionInfoToSession(result.sessionInfo).smart_routing).toBeUndefined();
  expect(mocks.apply).not.toHaveBeenCalled();
  expect(mocks.policy).not.toHaveBeenCalled();
});
