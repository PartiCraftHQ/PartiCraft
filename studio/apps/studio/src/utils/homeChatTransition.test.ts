/** @vitest-environment jsdom */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { transitionFromHome } from './homeChatTransition';

beforeEach(() => {
  vi.stubGlobal('matchMedia', vi.fn());
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  vi.useRealTimers();
  delete document.documentElement.dataset.pcChatTransition;
});
describe('home conversation transition', () => {
  it('navigates immediately when reduced motion is requested', () => {
    vi.spyOn(window, 'matchMedia').mockReturnValue({ matches: true } as MediaQueryList);
    const start = vi.fn();
    Object.defineProperty(document, 'startViewTransition', { configurable: true, value: start });
    const navigate = vi.fn();
    transitionFromHome(navigate);
    expect(navigate).toHaveBeenCalledTimes(1);
    expect(start).not.toHaveBeenCalled();
  });
  it('cleans up a skipped visual transition without repeating navigation', async () => {
    vi.useFakeTimers();
    vi.spyOn(window, 'matchMedia').mockReturnValue({ matches: false } as MediaQueryList);
    let finished: Promise<void>;
    Object.defineProperty(document, 'startViewTransition', {
      configurable: true,
      value: (update: () => Promise<void>) => {
        finished = update();
        return { ready: Promise.reject(new Error('snapshot skipped')), finished };
      },
    });
    const navigate = vi.fn();
    transitionFromHome(navigate);
    expect(navigate).toHaveBeenCalledTimes(1);
    expect(document.documentElement.dataset.pcChatTransition).toBe('active');
    await vi.advanceTimersByTimeAsync(301);
    expect(navigate).toHaveBeenCalledTimes(1);
    expect(document.documentElement.dataset.pcChatTransition).toBeUndefined();
  });
  it('falls back exactly once if the browser cannot start a transition', () => {
    vi.spyOn(window, 'matchMedia').mockReturnValue({ matches: false } as MediaQueryList);
    Object.defineProperty(document, 'startViewTransition', {
      configurable: true,
      value: () => {
        throw new Error('unsupported');
      },
    });
    const navigate = vi.fn();
    transitionFromHome(navigate);
    expect(navigate).toHaveBeenCalledTimes(1);
    expect(document.documentElement.dataset.pcChatTransition).toBeUndefined();
  });
});
