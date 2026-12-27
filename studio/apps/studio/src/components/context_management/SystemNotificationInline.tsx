import React from 'react';
import type { Message, SystemNotificationContent } from '../../types/message';
import { defineMessages, useIntl } from '../../i18n';

const i18n = defineMessages({
  updated: { id: 'workActivity.contextUpdated', defaultMessage: 'Conversation context updated' },
  stopCap: {
    id: 'workActivity.stopHookCapOverride',
    defaultMessage: 'This turn ended at the retry limit. View the diagnostic.',
  },
  diagnostic: { id: 'assistantError.details', defaultMessage: 'View diagnostic' },
});

export function contextCompactionPhase(
  notification?: SystemNotificationContent
): 'started' | 'completed' | undefined {
  const data = notification?.data;
  if (
    !data ||
    typeof data !== 'object' ||
    !('operation' in data) ||
    data.operation !== 'context_compaction'
  )
    return undefined;
  return 'phase' in data && data.phase === 'completed' ? 'completed' : 'started';
}

export function isSmartRoutingNotification(notification?: SystemNotificationContent): boolean {
  const data = notification?.data;
  return Boolean(data && typeof data === 'object' && 'operation' in data && data.operation === 'smart_routing');
}

interface SystemNotificationInlineProps {
  notification: SystemNotificationContent;
}

export const SystemNotificationInline: React.FC<SystemNotificationInlineProps> = ({
  notification,
}) => {
  const intl = useIntl();
  const phase = contextCompactionPhase(notification);
  const data = notification.data;
  if (isSmartRoutingNotification(notification) || phase === 'started') return null;
  if (
    data &&
    typeof data === 'object' &&
    'operation' in data &&
    data.operation === 'stop_hook_block_cap'
  ) {
    return (
      <div role="alert" className="space-y-1 text-sm text-amber-700 dark:text-amber-400">
        <p>{intl.formatMessage(i18n.stopCap)}</p>
        <details>
          <summary className="cursor-pointer text-xs underline">
            {intl.formatMessage(i18n.diagnostic)}
          </summary>
          <pre className="max-h-96 overflow-auto whitespace-pre-wrap break-words text-xs">
            {notification.msg}
          </pre>
        </details>
      </div>
    );
  }
  return (
    <div className="py-1 text-left text-sm leading-6 text-text-secondary">
      {phase === 'completed' ? intl.formatMessage(i18n.updated) : notification.msg}
    </div>
  );
};

export function getInlineSystemNotification(
  message: Message
): SystemNotificationContent | undefined {
  return message.content.find(
    (content): content is SystemNotificationContent & { type: 'systemNotification' } =>
      content.type === 'systemNotification' && content.notificationType === 'inlineMessage'
  );
}
