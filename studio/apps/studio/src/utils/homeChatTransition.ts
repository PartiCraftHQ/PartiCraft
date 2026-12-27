import { flushSync } from 'react-dom';

/** Snapshot only the conversation surface; never delay or repeat message dispatch. */
export function transitionFromHome(navigate: () => void): void {
  if (
    !document.startViewTransition ||
    window.matchMedia('(prefers-reduced-motion: reduce)').matches
  ) {
    navigate();
    return;
  }
  const root = document.documentElement;
  root.dataset.pcChatTransition = 'active';
  let navigated = false;
  const update = () => {
    if (navigated) return;
    navigated = true;
    flushSync(navigate);
  };
  try {
    const transition = document.startViewTransition(async () => {
      update();
      // The session is already registered, but its composer may mount after
      // the route commit. Capture the destination as soon as it is present.
      await new Promise<void>((resolve) => {
        const ready = () =>
          [...document.querySelectorAll<HTMLElement>('.pc-composer')].some(
            (element) => element.getClientRects().length > 0 && !element.closest('.pc-home')
          );
        if (ready()) {
          resolve();
          return;
        }
        const observer = new MutationObserver(() => {
          if (ready()) finish();
        });
        const finish = () => {
          observer.disconnect();
          clearTimeout(timer);
          resolve();
        };
        const timer = window.setTimeout(finish, 300);
        observer.observe(document.body, {
          childList: true,
          subtree: true,
          attributes: true,
          attributeFilter: ['class', 'style'],
        });
      });
    });
    // A skipped visual transition must not retry navigation or create a second session.
    void transition.ready.catch(() => {});
    void transition.finished
      .catch(() => {})
      .finally(() => {
        delete root.dataset.pcChatTransition;
      });
  } catch {
    delete root.dataset.pcChatTransition;
    update();
  }
}
