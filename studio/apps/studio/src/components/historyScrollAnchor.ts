export interface HistoryScrollAnchor {
  restore(): number;
}

/** Capture immediately before committing a prepend, after any network wait. */
export function captureHistoryScrollAnchor(viewport: HTMLDivElement): HistoryScrollAnchor {
  const viewportTop = viewport.getBoundingClientRect().top;
  const anchor = [
    ...viewport.querySelectorAll<HTMLElement>('[data-message-id], [data-history-anchor]'),
  ].find((element) => {
    const rect = element.getBoundingClientRect();
    return (
      rect.height > 0 && rect.bottom > viewportTop && rect.top < viewportTop + viewport.clientHeight
    );
  });
  const id = anchor?.dataset.messageId ?? anchor?.dataset.historyAnchor;
  const top = anchor?.getBoundingClientRect().top ?? 0;
  const height = viewport.scrollHeight;
  const scrollTop = viewport.scrollTop;
  const overflowAnchor = viewport.style.overflowAnchor;
  viewport.style.overflowAnchor = 'none';
  return {
    restore() {
      const current =
        id &&
        [
          ...viewport.querySelectorAll<HTMLElement>('[data-message-id], [data-history-anchor]'),
        ].find((element) => (element.dataset.messageId ?? element.dataset.historyAnchor) === id);
      const target = current
        ? viewport.scrollTop + current.getBoundingClientRect().top - top
        : scrollTop + viewport.scrollHeight - height;
      viewport.scrollTop = target;
      viewport.style.overflowAnchor = overflowAnchor;
      // Short pages can clamp the requested position. Track the actual top
      // so the resulting scroll event cannot look like another upward gesture.
      return viewport.scrollTop;
    },
  };
}
