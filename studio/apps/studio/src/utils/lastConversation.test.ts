import { beforeEach, expect, it } from 'vitest';
import { finalizeSessionDeletion } from '../acp/sessionDeletion';
import { lastConversationUrl, rememberConversation } from './lastConversation';

beforeEach(() => window.sessionStorage.clear());

it('returns to the last viewed conversation through multiple non-chat pages', () => {
  expect(lastConversationUrl()).toBe('/');
  rememberConversation('/pair', '?resumeSessionId=viewed-one');
  rememberConversation('/settings', '?resumeSessionId=not-a-viewed-chat');
  rememberConversation('/sessions', '');
  rememberConversation('/schedules', '');
  expect(lastConversationUrl()).toBe('/pair?resumeSessionId=viewed-one');
  rememberConversation('/pair', '?resumeSessionId=viewed-two');
  expect(lastConversationUrl()).toBe('/pair?resumeSessionId=viewed-two');
});

it('does not reopen a deleted conversation or execute route state that creates/replays a task', () => {
  rememberConversation('/pair', '?resumeSessionId=deleted-route&initialMessage=replay&other=unsafe');
  expect(lastConversationUrl()).toBe('/pair?resumeSessionId=deleted-route');
  finalizeSessionDeletion('deleted-route');
  expect(lastConversationUrl()).toBe('/');
});
