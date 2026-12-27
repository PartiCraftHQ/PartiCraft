import { createIntl } from 'react-intl';
import zhCN from './i18n/messages/zh-CN.json';

export type QuitIntent = 'quit' | 'restart' | 'update';
export type NativeQuitChoice = 'save' | 'discard' | 'cancel';

/** Keep the actionable explanation separate from the exact process diagnostics. */
export function quitFailureDetail(
  error: unknown,
  locale = process.env.PARTICRAFT_LOCALE || 'zh-CN'
) {
  const intl = createIntl({
    locale,
    messages: locale.toLowerCase().startsWith('zh')
      ? { 'quit.cleanupFailedDetail': zhCN['quit.cleanupFailedDetail'].defaultMessage }
      : {},
  });
  const explanation = intl.formatMessage({
    id: 'quit.cleanupFailedDetail',
    defaultMessage:
      'Some background processes or model saves are still pending. Return to the app to retry or quit without saving.',
  });
  return explanation + '\n\n' + String(error);
}

/** One awaited close path for the title-bar X, menu quit and app restart. */
export function createQuitCoordinator(dependencies: {
  chooseNative: () => Promise<NativeQuitChoice>;
  allowQuit: (intent: QuitIntent) => Promise<boolean>;
  stopNative: (save: boolean) => Promise<void>;
  stopAgents: () => Promise<void>;
  stopServices: () => Promise<void>;
  finish: (intent: QuitIntent) => void;
  aborted: () => void;
  failed: (error: unknown, intent: QuitIntent) => Promise<void>;
}) {
  let approved = false;
  let pending: Promise<boolean> | undefined;
  return {
    isApproved: () => approved,
    isQuitting: () => approved || pending !== undefined,
    request(intent: QuitIntent = 'quit', handoff?: () => Promise<void>): Promise<boolean> {
      if (intent === 'update' && (!handoff || approved || pending)) return Promise.resolve(false);
      if (approved) return Promise.resolve(true);
      if (pending) return pending;
      pending = (async () => {
        try {
          const choice = await dependencies.chooseNative();
          if (choice === 'cancel') return false;
          if (!(await dependencies.allowQuit(intent))) return false;
          // Native save/discard must be confirmed before an Agent child tree
          // is released: the owned tree can also contain native workers.
          await dependencies.stopNative(choice === 'save');
          const results = await Promise.allSettled([
            dependencies.stopAgents(),
            dependencies.stopServices(),
          ]);
          const failures = results.filter(
            (result): result is PromiseRejectedResult => result.status === 'rejected'
          );
          if (failures.length)
            throw new AggregateError(
              failures.map((result) => result.reason),
              failures.map((result) => String(result.reason)).join('\n')
            );
          await handoff?.();
          approved = true;
          dependencies.finish(intent);
          return true;
        } catch (error) {
          dependencies.aborted();
          if (intent === 'update') return false;
          try {
            await dependencies.failed(error, intent);
          } catch {
            /* Keep exit refused if the error dialog also fails. */
          }
          return false;
        } finally {
          pending = undefined;
        }
      })();
      return pending;
    },
  };
}
