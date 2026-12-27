/** A temporarily unavailable viewport can recover without replaying CAD work. */
export function canRetryNativeHost(code?: string): boolean {
  return Boolean(
    code &&
    [
      'host_timeout',
      'owner_hidden',
      'owner_minimized',
      'window_not_ready',
      'context_switching',
      'background_conversation',
      'task_running',
      'native_not_visible',
    ].includes(code)
  );
}
