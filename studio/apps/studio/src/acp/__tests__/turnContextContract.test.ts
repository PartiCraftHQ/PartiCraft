import { expect, it } from 'vitest';
import { zSetSessionSystemPromptRequest_unstable as zSetSessionSystemPromptRequest } from '@tianix/agent-client';

it('preserves operational context and its explicit clear operation through the real client validator', () => {
  const value = {
    sessionId: 'current',
    mode: 'context',
    key: 'native-status',
    text: '{"state":"cancelled"}',
  };
  expect(zSetSessionSystemPromptRequest.parse(value)).toEqual(value);
  expect(zSetSessionSystemPromptRequest.parse({ ...value, text: '' })).toEqual({
    ...value,
    text: '',
  });
  expect(
    zSetSessionSystemPromptRequest.parse({ sessionId: 'current', text: 'Existing instruction' })
      .mode
  ).toBe('append');
});
