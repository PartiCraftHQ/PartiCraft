import { expect, it } from 'vitest';
import {
  zCanonicalModelInfoRequest_unstable,
  zCanonicalModelInfoResponse_unstable,
} from '@tianix/agent-client';

it('retains session-scoped, provider-native thinking capabilities through real ACP validators', () => {
  const request = { provider: 'native-agent', model: 'actual-model', sessionId: 'chat-a' };
  expect(zCanonicalModelInfoRequest_unstable.parse(request)).toEqual(request);
  expect(
    zCanonicalModelInfoRequest_unstable.parse({ provider: 'native-agent', model: 'actual-model' })
  ).toEqual({ provider: 'native-agent', model: 'actual-model' });
  const response = {
    modelInfo: null,
    thinkingEffort: {
      currentValue: 'deep',
      options: [
        { value: 'balanced', label: 'Balanced' },
        { value: 'deep', label: 'Deep' },
      ],
    },
  };
  expect(zCanonicalModelInfoResponse_unstable.parse(response)).toEqual(response);
  expect(
    zCanonicalModelInfoResponse_unstable.parse({ modelInfo: null }).thinkingEffort.options
  ).toEqual([]);
});
