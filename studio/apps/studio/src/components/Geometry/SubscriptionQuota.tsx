import { useEffect, useState } from 'react';
import { readSubscriptionUsage, type SubscriptionUsage } from '../../acp/providerAccounts';
import { useProviderConfigurationRevision } from '../../acp/providerAvailability';
import { defineMessages, useIntl } from '../../i18n';

const messages = defineMessages({
  fiveHours: { id: 'tokenUsage.fiveHours', defaultMessage: '5-hour quota' },
  week: { id: 'tokenUsage.week', defaultMessage: 'Weekly quota' },
  reset: { id: 'tokenUsage.reset', defaultMessage: 'Resets {time}' },
});

export function SubscriptionQuota() {
  const intl = useIntl();
  const revision = useProviderConfigurationRevision();
  const [usage, setUsage] = useState<SubscriptionUsage>({ windows: [] });
  const zh = intl.locale.startsWith('zh');
  useEffect(() => {
    let active = true;
    let timer: number | undefined;
    setUsage({ windows: [] });
    async function refresh() {
      const next = await readSubscriptionUsage().catch(() => ({ windows: [] }));
      if (!active) return;
      setUsage(next);
      timer = window.setTimeout(refresh, 60_000);
    }
    void refresh();
    return () => {
      active = false;
      window.clearTimeout(timer);
    };
  }, [revision]);
  const { windows, configured, localWindows } = usage;
  const local = !windows.length && configured ? localWindows : undefined;
  if (!windows.length && !local?.length) return null;
  return (
    <div
      className="mt-3 space-y-2 border-t border-border-primary pt-3 text-xs tabular-nums"
      data-testid="subscription-quota"
    >
      {local?.map(({ seconds, totalTokens, requests }) => (
        <div key={seconds} className="flex flex-wrap items-center justify-between gap-x-2">
          <span>
            {seconds === 18000
              ? zh ? '5 小时窗口' : '5-hour window'
              : zh ? '7 天窗口' : '7-day window'}
          </span>
          <span className="font-mono">
            {intl.formatNumber(totalTokens)} tokens
            {requests != null && ` · ${intl.formatNumber(requests)} ${zh ? '次请求' : requests === 1 ? 'request' : 'requests'}`}
          </span>
        </div>
      ))}
      {windows.map(({ seconds, usedPercent, resetAt }) => {
        const label = intl.formatMessage(seconds === 18000 ? messages.fiveHours : messages.week);
        const remaining = 100 - usedPercent;
        return (
          <div key={seconds}>
            <div className="mb-1 flex items-center gap-2 text-text-primary">
              <span>{label}</span>
              {resetAt && (
                <time
                  dateTime={new Date(resetAt * 1000).toISOString()}
                  className="truncate text-text-secondary"
                >
                  {intl.formatMessage(messages.reset, {
                    time: intl.formatDate(resetAt * 1000, {
                      ...(seconds === 604800 ? { month: 'short', day: 'numeric' } : {}),
                      hour: '2-digit',
                      minute: '2-digit',
                    }),
                  })}
                </time>
              )}
              <span className="ml-auto">
                {intl.formatNumber(remaining / 100, { style: 'percent', maximumFractionDigits: 1 })}
              </span>
            </div>
            <div
              role="progressbar"
              aria-label={label}
              aria-valuenow={remaining}
              aria-valuemin={0}
              aria-valuemax={100}
              className="h-1 overflow-hidden rounded-full bg-background-tertiary"
            >
              <div className="h-full rounded-full bg-accent" style={{ width: `${remaining}%` }} />
            </div>
          </div>
        );
      })}
    </div>
  );
}
