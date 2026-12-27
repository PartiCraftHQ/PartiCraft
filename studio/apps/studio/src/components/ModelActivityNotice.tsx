import { useEffect, useState } from 'react';
import { Clock } from 'lucide-react';
import { defineMessages, useIntl } from '../i18n';
import type { PromptActivity } from '../types/chatActivity';

export const MODEL_ACTIVITY_IDLE_MS = 60_000;
const i18n = defineMessages({
  quiet: {
    id: 'workActivity.modelQuiet',
    defaultMessage: 'The model has not returned a new update yet. You can keep waiting or stop.',
  },
});

/** A quiet connection is not a completed operation or a reason to cancel it. */
export function ModelActivityNotice({ activity }: { activity: PromptActivity }) {
  const intl = useIntl();
  const [expiredFor, setExpiredFor] = useState<PromptActivity | null>(null);
  const expired = Date.now() - activity.lastEventAt >= MODEL_ACTIVITY_IDLE_MS;
  useEffect(() => {
    const timer = setTimeout(
      () => setExpiredFor(activity),
      Math.max(0, MODEL_ACTIVITY_IDLE_MS - (Date.now() - activity.lastEventAt))
    );
    return () => clearTimeout(timer);
  }, [activity]);
  if (!expired && expiredFor !== activity) return null;
  return (
    <div
      role="status"
      data-testid="model-activity-quiet"
      className="flex items-center gap-2 border-l-2 border-border-secondary py-0.5 pl-2.5 text-xs leading-5 text-text-secondary"
    >
      <Clock className="h-3.5 w-3.5 shrink-0 text-text-tertiary" aria-hidden="true" />
      <span>{intl.formatMessage(i18n.quiet)}</span>
    </div>
  );
}
