import { render } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { IntlTestWrapper } from '../i18n/test-utils';
import type { JobContinuation, JobUpdate } from './types';

const mocks = vi.hoisted(() => ({
  update: { active_count: 0, connected: true, completed: [], continuations: [] } as JobUpdate,
  toastFn: vi.fn(),
  isActive: vi.fn(() => false),
  navigate: vi.fn(),
  action: vi.fn(async () => ({})),
}));

vi.mock('react-router', () => ({
  useNavigate: () => mocks.navigate,
  useLocation: () => ({ pathname: '/jobs', search: '' }),
}));

vi.mock('react-toastify', () => {
  const toast = Object.assign(mocks.toastFn, { isActive: mocks.isActive });
  return { toast };
});

vi.mock('./useJobUpdates', () => ({
  useJobUpdates: () => mocks.update,
}));

vi.mock('../acp/jobContinuation', () => ({
  consumeJobContinuations: vi.fn(),
}));

import {
  DISMISSED_CONTINUATION_STORAGE_KEY,
  resetJobNotificationMemoryForTests,
  useJobNotifications,
} from './useJobNotifications';

function Harness() {
  useJobNotifications();
  return null;
}

function makeInterruptedIntent(overrides: Partial<JobContinuation> = {}): JobContinuation {
  return {
    id: 'cont-001',
    backend: 'mpm',
    job_id: 'job-aaa1',
    projectId: 'proj-1',
    sessionId: 'sess-1',
    directory: 'C:/proj/chat',
    validation_id: 'val-1',
    intentRevision: 1,
    instructions: 'postprocess',
    constraints: {},
    state: 'interrupted',
    created_at: new Date().toISOString(),
    updated_at: new Date().toISOString(),
    ...overrides,
  };
}

beforeEach(() => {
  vi.clearAllMocks();
  localStorage.clear();
  resetJobNotificationMemoryForTests();
  mocks.isActive.mockReturnValue(false);
  mocks.update = { active_count: 0, connected: true, completed: [], continuations: [] };
  Object.assign(window.electron, {
    jobs: {
      onNavigate: vi.fn(() => () => {}),
      action: mocks.action,
    },
  });
});

describe('useJobNotifications continuation deduplication', () => {
  it('toasts at most once across repeated polls and stays permanently silent after dismiss/reload', () => {
    const intent = makeInterruptedIntent();
    mocks.update = {
      active_count: 0,
      connected: true,
      completed: [],
      continuations: [{ intent }],
    };

    const { rerender, unmount } = render(<Harness />, { wrapper: IntlTestWrapper });
    expect(mocks.toastFn).toHaveBeenCalledTimes(1);
    const toastOptions = mocks.toastFn.mock.calls[0][1] as {
      toastId: string;
      closeButton: boolean;
      onClose?: () => void;
    };
    expect(toastOptions.closeButton).toBe(true);
    expect(mocks.action).toHaveBeenCalledWith(intent, 'metadata', {
      continuation: { id: intent.id, state: 'notified' },
    });

    // Simulate repeated 2-second monitor polls carrying the same un-notified record
    for (let i = 0; i < 4; i += 1) {
      mocks.update = {
        active_count: 0,
        connected: true,
        completed: [],
        continuations: [{ intent: { ...intent } }],
      };
      rerender(<Harness />);
    }
    expect(mocks.toastFn).toHaveBeenCalledTimes(1);

    // Simulate user clicking close, then renderer reloading (in-memory Set cleared)
    toastOptions.onClose?.();
    unmount();
    resetJobNotificationMemoryForTests();

    const stored = JSON.parse(localStorage.getItem(DISMISSED_CONTINUATION_STORAGE_KEY) ?? '[]');
    expect(stored).toContain(`job:${intent.job_id}:${intent.state}`);

    mocks.update = {
      active_count: 0,
      connected: true,
      completed: [],
      continuations: [{ intent: makeInterruptedIntent({ id: 'cont-recreated' }) }],
    };
    render(<Harness />, { wrapper: IntlTestWrapper });
    expect(mocks.toastFn).toHaveBeenCalledTimes(1);
  });

  it('coalesces multiple interrupted continuations in the same poll into a single toast', () => {
    const first = makeInterruptedIntent({ id: 'cont-1', job_id: 'job-0001' });
    const second = makeInterruptedIntent({ id: 'cont-2', job_id: 'job-0002' });
    mocks.update = {
      active_count: 0,
      connected: true,
      completed: [],
      continuations: [{ intent: first }, { intent: second }],
    };

    render(<Harness />, { wrapper: IntlTestWrapper });
    expect(mocks.toastFn).toHaveBeenCalledTimes(1);
    expect(mocks.action).toHaveBeenCalledTimes(2);
  });
});
