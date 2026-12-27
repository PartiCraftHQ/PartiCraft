import * as React from 'react';
import * as ScrollAreaPrimitive from '@radix-ui/react-scroll-area';

type ScrollBehavior = 'auto' | 'smooth';

import { cn } from '../../utils';

export interface ScrollAreaHandle {
  scrollToBottom: () => void;
  scrollToPosition: (options: { top: number; behavior?: ScrollBehavior }) => void;
  isAtBottom: () => boolean;
  isFollowing: boolean;
  viewportRef: React.RefObject<HTMLDivElement | null>;
}

interface ScrollAreaProps extends React.ComponentPropsWithoutRef<typeof ScrollAreaPrimitive.Root> {
  autoScroll?: boolean;
  onScrollChange?: (isAtBottom: boolean) => void;
  /* padding needs to be passed into the container inside ScrollArea to avoid pushing the scrollbar out */
  paddingX?: number;
  paddingY?: number;
  handleScroll?: (viewport: HTMLDivElement, upward: boolean) => void;
}

const ScrollArea = React.forwardRef<ScrollAreaHandle, ScrollAreaProps>(
  (
    {
      className,
      children,
      autoScroll = false,
      onScrollChange,
      paddingX,
      paddingY,
      handleScroll: handleScrollProp,
      ...props
    },
    ref
  ) => {
    const rootRef = React.useRef<React.ElementRef<typeof ScrollAreaPrimitive.Root>>(null);
    const viewportRef = React.useRef<HTMLDivElement>(null);
    const viewportEndRef = React.useRef<HTMLDivElement>(null);
    const contentRef = React.useRef<HTMLDivElement>(null);
    const [isFollowing, setIsFollowing] = React.useState(true);
    const [isScrolled, setIsScrolled] = React.useState(false);
    const followingRef = React.useRef(true);
    const lastScrollTopRef = React.useRef(0);
    const lastSizeRef = React.useRef({ height: 0, viewportHeight: 0 });
    const pendingFrameRef = React.useRef<number | null>(null);

    const isAtBottom = React.useCallback(() => {
      const viewport = viewportRef.current;
      return !!viewport && viewport.scrollHeight - viewport.scrollTop - viewport.clientHeight <= 72;
    }, []);

    const cancelPendingFollow = React.useCallback(() => {
      if (pendingFrameRef.current !== null) {
        cancelAnimationFrame(pendingFrameRef.current);
        pendingFrameRef.current = null;
      }
    }, []);

    const updateFollowing = React.useCallback(
      (value: boolean) => {
        if (followingRef.current === value) return;
        followingRef.current = value;
        setIsFollowing(value);
        if (!value) cancelPendingFollow();
        onScrollChange?.(value);
      },
      [cancelPendingFollow, onScrollChange]
    );

    const pinToBottom = React.useCallback(() => {
      const viewport = viewportRef.current;
      if (!viewport) return;
      const top = Math.max(0, viewport.scrollHeight - viewport.clientHeight);
      // Ignore our own scroll event rather than treating it as user activity.
      lastScrollTopRef.current = top;
      if (Math.abs(viewport.scrollTop - top) > 1) {
        viewport.scrollTo({ top, behavior: 'auto' });
      }
    }, []);

    const scrollToBottom = React.useCallback(() => {
      cancelPendingFollow();
      updateFollowing(true);
      pinToBottom();
    }, [cancelPendingFollow, pinToBottom, updateFollowing]);

    const scrollToPosition = React.useCallback(
      ({ top, behavior = 'smooth' }: { top: number; behavior?: ScrollBehavior }) => {
        cancelPendingFollow();
        updateFollowing(false);
        lastScrollTopRef.current = top;
        viewportRef.current?.scrollTo({ top, behavior });
      },
      [cancelPendingFollow, updateFollowing]
    );

    React.useImperativeHandle(
      ref,
      () => ({
        scrollToBottom,
        scrollToPosition,
        isAtBottom,
        isFollowing,
        viewportRef,
      }),
      [scrollToBottom, scrollToPosition, isAtBottom, isFollowing]
    );

    const scheduleFollow = React.useCallback(() => {
      if (!autoScroll || pendingFrameRef.current !== null) return;
      pendingFrameRef.current = requestAnimationFrame(() => {
        pendingFrameRef.current = null;
        const viewport = viewportRef.current;
        if (!viewport) return;
        const size = { height: viewport.scrollHeight, viewportHeight: viewport.clientHeight };
        const previous = lastSizeRef.current;
        lastSizeRef.current = size;
        // Shrinking a collapsed card is not a new message. Repeatedly pinning
        // on both growth and shrink creates visible up/down jumps.
        if (
          followingRef.current &&
          (size.height > previous.height || size.viewportHeight !== previous.viewportHeight)
        ) {
          pinToBottom();
        }
      });
    }, [autoScroll, pinToBottom]);

    React.useLayoutEffect(() => {
      scheduleFollow();
    }, [children, scheduleFollow]);

    React.useEffect(() => {
      if (!autoScroll) return;
      const viewport = viewportRef.current;
      const content = contentRef.current;
      if (!viewport || !content || typeof ResizeObserver === 'undefined') return;
      // One shared frame for React updates, media decode and viewport resize.
      const observer = new ResizeObserver(scheduleFollow);
      observer.observe(content);
      observer.observe(viewport);
      return () => observer.disconnect();
    }, [autoScroll, scheduleFollow]);

    React.useEffect(() => {
      const viewport = viewportRef.current;
      if (!viewport) return;
      const handleWheel = (event: Event) => {
        // Cancel a queued follow before the browser has performed the scroll.
        if ('deltaY' in event && typeof event.deltaY === 'number' && event.deltaY < 0)
          updateFollowing(false);
      };
      const handleScroll = () => {
        const top = viewport.scrollTop;
        const previousTop = lastScrollTopRef.current;
        const maxTop = Math.max(0, viewport.scrollHeight - viewport.clientHeight);
        const clampedByShrink = previousTop > maxTop + 1;
        if (top < previousTop - 1 && !clampedByShrink) {
          updateFollowing(false);
        } else if (top > previousTop && isAtBottom()) {
          updateFollowing(true);
        }
        lastScrollTopRef.current = top;
        setIsScrolled(top > 0);
        if (Math.abs(top - previousTop) > 1)
          handleScrollProp?.(viewport, top < previousTop && !clampedByShrink);
      };
      viewport.addEventListener('wheel', handleWheel, { passive: true });
      viewport.addEventListener('scroll', handleScroll, { passive: true });
      return () => {
        viewport.removeEventListener('wheel', handleWheel);
        viewport.removeEventListener('scroll', handleScroll);
      };
    }, [handleScrollProp, isAtBottom, updateFollowing]);

    React.useEffect(() => cancelPendingFollow, [cancelPendingFollow]);

    return (
      <ScrollAreaPrimitive.Root
        ref={rootRef}
        className={cn('relative overflow-hidden', className)}
        data-scrolled={isScrolled}
        data-scroll-following={isFollowing}
        {...props}
      >
        <div className={cn('absolute top-0 left-0 right-0 z-10 transition-all duration-200')} />
        <ScrollAreaPrimitive.Viewport
          ref={viewportRef}
          data-chat-scroll-viewport={autoScroll || undefined}
          style={{ overflowAnchor: autoScroll && isFollowing ? 'none' : undefined }}
          className="h-full w-full rounded-[inherit] [&>div]:!block"
        >
          <div
            ref={contentRef}
            className={cn(paddingX ? `px-${paddingX}` : '', paddingY ? `py-${paddingY}` : '')}
          >
            {children}
            {autoScroll && <div ref={viewportEndRef} style={{ height: '1px' }} />}
          </div>
        </ScrollAreaPrimitive.Viewport>
        <ScrollBar />
        <ScrollAreaPrimitive.Corner />
      </ScrollAreaPrimitive.Root>
    );
  }
);
ScrollArea.displayName = ScrollAreaPrimitive.Root.displayName;

const ScrollBar = React.forwardRef<
  React.ElementRef<typeof ScrollAreaPrimitive.ScrollAreaScrollbar>,
  React.ComponentPropsWithoutRef<typeof ScrollAreaPrimitive.ScrollAreaScrollbar>
>(({ className, orientation = 'vertical', ...props }, ref) => (
  <ScrollAreaPrimitive.ScrollAreaScrollbar
    ref={ref}
    orientation={orientation}
    className={cn(
      'flex touch-none select-none transition-colors',
      orientation === 'vertical' && 'h-full w-[4px]',
      orientation === 'horizontal' && 'h-[4px] flex-col',
      className
    )}
    {...props}
  >
    <ScrollAreaPrimitive.ScrollAreaThumb className="relative flex-1 rounded-full bg-text-primary/20 transition-colors hover:bg-text-primary/40" />
  </ScrollAreaPrimitive.ScrollAreaScrollbar>
));
ScrollBar.displayName = ScrollAreaPrimitive.ScrollAreaScrollbar.displayName;

export { ScrollArea, ScrollBar };
