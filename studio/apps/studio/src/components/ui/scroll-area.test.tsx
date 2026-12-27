import { createRef } from 'react';
import { act, fireEvent, render } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ScrollArea, type ScrollAreaHandle } from './scroll-area';

type FrameCallback = Parameters<typeof requestAnimationFrame>[0];
type ResizeCallback = ConstructorParameters<typeof ResizeObserver>[0];

describe('ScrollArea live content following', () => {
  let frames: Map<number, FrameCallback>;
  let frameId: number;
  let resize: ResizeCallback;

  beforeEach(() => {
    frames = new Map();
    frameId = 0;
    vi.stubGlobal('requestAnimationFrame', (callback: FrameCallback) => {
      frames.set(++frameId, callback);
      return frameId;
    });
    vi.stubGlobal('cancelAnimationFrame', (id: number) => frames.delete(id));
    vi.stubGlobal(
      'ResizeObserver',
      class {
        constructor(callback: ResizeCallback) {
          resize = callback;
        }
        observe() {}
        unobserve() {}
        disconnect() {}
      }
    );
  });

  afterEach(() => vi.unstubAllGlobals());

  function flushFrames() {
    act(() => {
      const pending = [...frames.values()];
      frames.clear();
      pending.forEach((callback) => callback(0));
    });
  }

  function setup() {
    const ref = createRef<ScrollAreaHandle>();
    const { container, rerender } = render(
      <ScrollArea ref={ref} autoScroll>
        <div>Initial</div>
      </ScrollArea>
    );
    const viewport = container.querySelector('[data-chat-scroll-viewport]') as HTMLDivElement;
    let height = 1000;
    let viewportHeight = 300;
    Object.defineProperties(viewport, {
      scrollHeight: { get: () => height, configurable: true },
      clientHeight: { get: () => viewportHeight, configurable: true },
    });
    const scroll = vi.fn(({ top }: { top?: number }) => {
      viewport.scrollTop = top ?? 0;
      fireEvent.scroll(viewport);
    });
    viewport.scrollTo = scroll as typeof viewport.scrollTo;
    flushFrames();
    expect(viewport.scrollTop).toBe(700);
    scroll.mockClear();
    return {
      ref,
      viewport,
      scroll,
      resizeContent(nextHeight: number) {
        height = nextHeight;
        act(() => resize([], {} as ResizeObserver));
      },
      resizeViewport(nextHeight: number) {
        viewportHeight = nextHeight;
        act(() => resize([], {} as ResizeObserver));
      },
      rerender() {
        rerender(
          <ScrollArea ref={ref} autoScroll>
            <div>New React content</div>
          </ScrollArea>
        );
      },
    };
  }

  it('coalesces React and async media growth and does not treat its own scroll as user input', () => {
    const chat = setup();
    chat.resizeContent(1200);
    chat.rerender();
    chat.resizeContent(1250);
    expect(chat.scroll).not.toHaveBeenCalled();
    flushFrames();
    expect(chat.scroll).toHaveBeenCalledTimes(1);
    expect(chat.viewport.scrollTop).toBe(950);
    expect(chat.ref.current?.isFollowing).toBe(true);
    chat.resizeContent(1300);
    flushFrames();
    expect(chat.viewport.scrollTop).toBe(1000);
    expect(chat.scroll).toHaveBeenCalledTimes(2);
  });

  it('does not repin for an unchanged size or a shrinking process card', () => {
    const chat = setup();
    chat.rerender();
    chat.resizeContent(1000);
    flushFrames();
    chat.resizeContent(900);
    flushFrames();
    expect(chat.scroll).not.toHaveBeenCalled();
  });

  it('cancels a pending follow as soon as the user scrolls up and keeps reading position during later media loads', () => {
    const chat = setup();
    chat.resizeContent(1200);
    fireEvent.wheel(chat.viewport, { deltaY: -20 });
    chat.viewport.scrollTop = 680;
    fireEvent.scroll(chat.viewport);
    flushFrames();
    expect(chat.ref.current?.isFollowing).toBe(false);
    chat.resizeContent(1500);
    chat.rerender();
    flushFrames();
    expect(chat.scroll).not.toHaveBeenCalled();
    expect(chat.viewport.scrollTop).toBe(680);
  });

  it('lets a scrollbar scroll upward even close to the bottom and resumes when the user returns', () => {
    const chat = setup();
    chat.viewport.scrollTop = 680;
    fireEvent.scroll(chat.viewport);
    expect(chat.ref.current?.isFollowing).toBe(false);
    chat.viewport.scrollTop = 700;
    fireEvent.scroll(chat.viewport);
    expect(chat.ref.current?.isFollowing).toBe(true);
    chat.resizeContent(1100);
    flushFrames();
    expect(chat.viewport.scrollTop).toBe(800);
  });

  it('follows viewport resizing only while pinned and supports an explicit return to bottom', () => {
    const chat = setup();
    chat.resizeViewport(250);
    flushFrames();
    expect(chat.viewport.scrollTop).toBe(750);
    fireEvent.wheel(chat.viewport, { deltaY: -50 });
    chat.viewport.scrollTop = 600;
    fireEvent.scroll(chat.viewport);
    chat.resizeViewport(200);
    flushFrames();
    expect(chat.viewport.scrollTop).toBe(600);
    act(() => chat.ref.current?.scrollToBottom());
    expect(chat.viewport.scrollTop).toBe(800);
    expect(chat.ref.current?.isFollowing).toBe(true);
  });

  it('cancels a queued bottom follow before restoring a prepended history anchor', () => {
    const chat = setup();
    chat.resizeContent(1600);
    act(() => chat.ref.current?.scrollToPosition({ top: 120, behavior: 'auto' }));
    flushFrames();
    expect(chat.viewport.scrollTop).toBe(120);
    expect(chat.ref.current?.isFollowing).toBe(false);
    chat.resizeContent(1800);
    flushFrames();
    expect(chat.viewport.scrollTop).toBe(120);
  });
});
