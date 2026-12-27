import { useEffect, useId, useState } from 'react';
import { ChevronLeft, ChevronRight } from 'lucide-react';
import { AppSelect } from '../ui/AppSelect';
import { acpListProviderDetails } from '../../acp/providers';
import { isProviderUsable, useProviderConfigurationRevision } from '../../acp/providerAvailability';
import { defineMessages, useIntl } from '../../i18n';
import type { TokenUsageSeries } from '../../tokenUsage';
import { tokenUsagePaths } from './tokenUsagePaths';
import { subscriptionName, supportedProviderName } from '../settings/providers/providerNames';
import { tokenUsageBoundaries, type TokenUsagePeriod } from './tokenUsagePeriods';

const messages = defineMessages({
  title: { id: 'tokenUsage.title', defaultMessage: 'Token usage' },
  period: { id: 'tokenUsage.period', defaultMessage: 'Group by' },
  hour: { id: 'tokenUsage.hour', defaultMessage: 'Hour' },
  day: { id: 'tokenUsage.day', defaultMessage: 'Day' },
  month: { id: 'tokenUsage.month', defaultMessage: 'Month' },
  provider: { id: 'tokenUsage.provider', defaultMessage: 'Provider' },
  all: { id: 'tokenUsage.all', defaultMessage: 'All providers' },
  unknownProvider: { id: 'tokenUsage.unknownProvider', defaultMessage: 'Unknown provider' },
  earlier: { id: 'tokenUsage.earlier', defaultMessage: 'Earlier period' },
  later: { id: 'tokenUsage.later', defaultMessage: 'Later period' },
  loading: { id: 'tokenUsage.loading', defaultMessage: 'Reading token usage…' },
  empty: { id: 'tokenUsage.empty', defaultMessage: 'No recorded usage in this period' },
  unavailable: { id: 'tokenUsage.unavailable', defaultMessage: 'Token usage is unavailable' },
  total: { id: 'tokenUsage.total', defaultMessage: '{count} tokens' },
  point: { id: 'tokenUsage.point', defaultMessage: 'Inspect a time interval' },
  noRecord: { id: 'tokenUsage.noRecord', defaultMessage: 'No recorded usage' },
});

const periods = ['hour', 'day', 'month'] as const;
const preferencesKey = 'particraft.tokenUsage.preferences';
const unknownProvider = '__unknown_provider__';

function readPreferences(): { period: TokenUsagePeriod; page: number; provider: string } {
  const defaults = { period: 'day', page: 0, provider: '' } as const;
  try {
    const stored = JSON.parse(localStorage.getItem(preferencesKey) ?? 'null');
    if (!stored) return defaults;
    return {
      period: periods.includes(stored.period) ? stored.period : defaults.period,
      page: Number.isSafeInteger(stored.page) && stored.page >= 0 ? stored.page : defaults.page,
      provider: typeof stored.provider === 'string' ? stored.provider : defaults.provider,
    };
  } catch {
    return defaults;
  }
}
const dateFormats = {
  hour: { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit' },
  day: { month: 'short', day: 'numeric' },
  month: { year: 'numeric', month: 'short' },
} as const;
const labelFormats = {
  hour: { hour: '2-digit', minute: '2-digit' },
  day: { month: 'numeric', day: 'numeric' },
  month: { month: 'short' },
} as const;

type LoadResult = {
  key: string;
  boundaries: number[];
  series: TokenUsageSeries[] | null;
};

export function TokenUsageChart({
  onProviderMenuOpenChange,
}: {
  onProviderMenuOpenChange?: (open: boolean) => void;
} = {}) {
  const intl = useIntl();
  const fillId = useId();
  const revision = useProviderConfigurationRevision();
  const [{ period, page, provider }, setPreferences] = useState(readPreferences);
  const [configured, setConfigured] = useState<{ id: string; label: string; models: string[] }[]>([]);
  const [snapshot, setSnapshot] = useState<LoadResult>();
  const [point, setPoint] = useState<number | null>(null);
  const key = `${period}:${page}`;

  useEffect(() => {
    try {
      localStorage.setItem(preferencesKey, JSON.stringify({ period, page, provider }));
    } catch {
      // The current selection remains usable with storage disabled.
    }
  }, [period, page, provider]);

  useEffect(() => {
    let active = true;
    void acpListProviderDetails()
      .then((providers) => {
        if (!active) return;
        setConfigured(
          providers.filter(isProviderUsable).map(({ name, metadata, saved_model }) => ({
            id: name,
            label: metadata.display_name,
            models: [...metadata.known_models.map(({ name }) => name), metadata.default_model, saved_model ?? ''],
          }))
        );
      })
      .catch(() => {});
    return () => {
      active = false;
    };
  }, [revision]);

  useEffect(() => {
    let active = true;
    let pending = false;
    const refresh = async () => {
      if (pending || document.hidden) return;
      pending = true;
      const boundaries = tokenUsageBoundaries(period, page, new Date());
      try {
        const series = (await window.electron.tokenUsage?.series(boundaries)) ?? null;
        if (active) setSnapshot({ key, boundaries, series });
      } catch {
        if (active) setSnapshot({ key, boundaries, series: null });
      } finally {
        pending = false;
      }
    };
    void refresh();
    const timer = window.setInterval(refresh, 10_000);
    document.addEventListener('visibilitychange', refresh);
    return () => {
      active = false;
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange', refresh);
    };
  }, [key, page, period]);

  const data = snapshot;
  const loading = data?.key !== key;
  const displayedPeriod = (data?.key.split(':')[0] ?? period) as TokenUsagePeriod;
  const providerLabel = (id: string, label?: string) =>
    id === unknownProvider
      ? intl.formatMessage(messages.unknownProvider)
      : id === 'chatgpt_codex'
        ? intl.formatMessage(subscriptionName)
        : supportedProviderName(id) || label || id;
  const options = new Map(configured.map(({ id, label }) => [id, providerLabel(id, label)]));
  const assigned = (snapshot?.series ?? []).map((series) => {
    const { model } = series;
    const matches = model
      ? configured.filter((entry) => entry.models.includes(model)).map(({ id }) => id)
      : [];
    // When multiple configured providers publish the same model name, the
    // old ledger cannot reliably recover its provider from that name.
    const source =
      matches.length > 1 ? unknownProvider : series.provider ?? matches[0] ?? unknownProvider;
    if (!options.has(source)) options.set(source, providerLabel(source));
    return { ...series, source };
  });
  if (provider && !options.has(provider)) options.set(provider, providerLabel(provider));
  const values =
    data?.boundaries.slice(0, -1).map((_, index) => {
      let value: number | null = null;
      for (const series of assigned) {
        if (provider && series.source !== provider) continue;
        const total = series.totals[index];
        if (total != null) value = (value ?? 0) + total;
      }
      return value;
    }) ?? [];
  const lastValue = values.reduce<number>(
    (last, value, index) => (value == null ? last : index),
    -1
  );
  const selected = point ?? lastValue;
  const total = values.reduce<number>((sum, value) => sum + (value ?? 0), 0);
  const date = (index: number, format: 'axis' | 'detail') =>
    intl.formatDate(
      new Date((data?.boundaries[index] ?? 0) * 1000),
      (format === 'axis' ? labelFormats : dateFormats)[displayedPeriod]
    );
  const detail =
    selected >= 0 && data
      ? `${date(selected, 'detail')} · ${
          values[selected] == null
            ? intl.formatMessage(messages.noRecord)
            : intl.formatMessage(messages.total, { count: intl.formatNumber(values[selected]) })
        }`
      : '';

  function changePage(next: number) {
    setPreferences((current) => ({ ...current, page: next }));
    setPoint(null);
  }

  const scaleMax = Math.max(1, ...values.map((value) => value ?? 0));
  // Three rounded grid steps keep the labels compact as the range changes.
  const power = 10 ** Math.floor(Math.log10(scaleMax / 3));
  const step = Math.max(1, Math.ceil(scaleMax / 3 / power) * power);
  const chartWidth = 320;
  const chartHeight = 106;
  const plotHeight = 76;
  const baseline = 8 + plotHeight;
  const firstX = 36;
  const lastX = 312;
  const x = (index: number) => firstX + ((lastX - firstX) * index) / Math.max(1, values.length - 1);
  const y = (value: number) => 8 + plotHeight * (1 - value / (step * 3));
  const plotted = values.flatMap((value, index) =>
    value == null ? [] : [{ index, x: x(index), y: y(value) }]
  );
  const { line, area, gaps } = tokenUsagePaths(plotted, baseline);
  const pointX = x(selected);
  const pointValue = selected >= 0 ? values[selected] : null;
  const pointY = pointValue == null ? baseline : y(pointValue);
  const tooltipLeft = pointX <= chartWidth / 2;
  const tooltipAbove = pointY >= chartHeight / 2;
  const pointDate = selected >= 0 ? date(selected, 'detail') : '';
  const pointTotal =
    pointValue == null
      ? intl.formatMessage(messages.noRecord)
      : intl.formatMessage(messages.total, { count: intl.formatNumber(pointValue) });

  return (
    <section
      className="mt-4 border-t border-border-primary pt-3.5"
      aria-label={intl.formatMessage(messages.title)}
    >
      <div className="flex items-center justify-between gap-2">
        <h3 className="text-sm font-semibold tracking-tight">
          {intl.formatMessage(messages.title)}
        </h3>
        <div
          role="group"
          aria-label={intl.formatMessage(messages.period)}
          className="flex shrink-0 items-center rounded-lg bg-background-secondary p-0.5"
        >
          {periods.map((value) => (
            <button
              key={value}
              type="button"
              aria-pressed={value === period}
              onClick={() => {
                if (value === period) return;
                setPreferences((current) => ({ ...current, period: value, page: 0 }));
                setPoint(null);
              }}
              className="rounded-md px-2.5 py-1 text-xs text-text-secondary transition-colors hover:text-text-primary aria-pressed:bg-background-tertiary aria-pressed:text-accent-strong"
            >
              {intl.formatMessage(messages[value])}
            </button>
          ))}
        </div>
      </div>
      <div className="mt-2 flex items-end justify-between gap-3">
        <p className="min-w-0 min-h-7 truncate text-xl font-semibold leading-7 tracking-tight tabular-nums">
          {lastValue >= 0
            ? intl.formatMessage(messages.total, { count: intl.formatNumber(total) })
            : '—'}
        </p>
        <div className="min-w-0 shrink-0 max-w-[48%]">
          <AppSelect
            size="xs"
            aria-label={intl.formatMessage(messages.provider)}
            className="h-7 min-w-[116px] text-xs"
            value={provider}
            onOpenChange={onProviderMenuOpenChange}
            onValueChange={(next) => {
              setPreferences((current) => ({ ...current, provider: next }));
              setPoint(null);
            }}
            options={[
              { value: '', label: intl.formatMessage(messages.all) },
              ...[...options]
                .sort((a, b) => a[1].localeCompare(b[1], intl.locale))
                .map(([id, label]) => ({ value: id, label })),
            ]}
          />
        </div>
      </div>
      <div aria-busy={loading} className="mt-3 h-[174px]">
        <div key={`${data?.key ?? 'initial'}:${provider}`} className="token-chart-swap">
          {lastValue < 0 ? (
            <p
              role="status"
              className="grid h-[142px] place-items-center text-xs text-text-secondary"
            >
              <span className={!data ? 'pc-text-shimmer' : undefined}>
                {intl.formatMessage(
                  !data
                    ? messages.loading
                    : data.series == null
                      ? messages.unavailable
                      : messages.empty
                )}
              </span>
            </p>
          ) : (
            <>
              <div className="relative rounded focus-within:outline focus-within:outline-accent-strong">
                <svg
                  viewBox={`0 0 ${chartWidth} ${chartHeight}`}
                  preserveAspectRatio="none"
                  className="block h-[142px] w-full"
                  aria-hidden="true"
                  onPointerMove={(event) => {
                    const box = event.currentTarget.getBoundingClientRect();
                    const position = ((event.clientX - box.left) / box.width) * chartWidth;
                    const height = ((event.clientY - box.top) / box.height) * chartHeight;
                    if (
                      position < firstX - 3 ||
                      position > lastX + 3 ||
                      height < 5 ||
                      height > baseline + 4
                    ) {
                      setPoint(null);
                      return;
                    }
                    setPoint(
                      Math.min(
                        values.length - 1,
                        Math.max(
                          0,
                          Math.round(((position - firstX) / (lastX - firstX)) * (values.length - 1))
                        )
                      )
                    );
                  }}
                  onPointerLeave={() => setPoint(null)}
                >
                  <defs>
                    <linearGradient id={fillId} x2="0%" y2="100%" className="text-accent-strong">
                      <stop offset="0%" stopColor="currentColor" stopOpacity=".22" />
                      <stop offset="100%" stopColor="currentColor" stopOpacity=".025" />
                    </linearGradient>
                  </defs>
                  {[0, 1, 2, 3].map((tick) => (
                    <g key={tick}>
                      <line
                        x1={firstX}
                        x2={lastX}
                        y1={y(step * tick)}
                        y2={y(step * tick)}
                        className="stroke-border-secondary opacity-60"
                        vectorEffect="non-scaling-stroke"
                      />
                      <text
                        x={firstX - 6}
                        y={y(step * tick) + 3}
                        textAnchor="end"
                        className="fill-text-secondary text-[8px] tabular-nums"
                      >
                        {intl.formatNumber(step * tick, {
                          notation: 'compact',
                          maximumFractionDigits: 1,
                        })}
                      </text>
                    </g>
                  ))}
                  {[
                    0,
                    Math.floor((values.length - 1) / 3),
                    Math.floor(((values.length - 1) * 2) / 3),
                    values.length - 1,
                  ].map((tick, index) => (
                    <text
                      key={tick}
                      x={x(tick)}
                      y={101}
                      textAnchor={index === 3 ? 'end' : index === 0 ? 'start' : 'middle'}
                      className="fill-text-secondary text-[8px] tabular-nums"
                    >
                      {date(tick, 'axis')}
                    </text>
                  ))}
                  <path d={area} fill={`url(#${fillId})`} />
                  <path
                    d={gaps}
                    fill="none"
                    className="stroke-accent-strong opacity-45"
                    strokeDasharray="3 4"
                    vectorEffect="non-scaling-stroke"
                  />
                  <line
                    x1={pointX}
                    x2={pointX}
                    y1={8}
                    y2={baseline}
                    className="stroke-accent-strong opacity-40"
                    strokeDasharray="3 4"
                    vectorEffect="non-scaling-stroke"
                  />
                  <path
                    d={line}
                    fill="none"
                    className="stroke-accent-strong"
                    strokeWidth="1.8"
                    strokeLinejoin="round"
                    strokeLinecap="round"
                    vectorEffect="non-scaling-stroke"
                  />
                  {plotted
                    .filter(
                      ({ index }) =>
                        index === selected ||
                        (values[index - 1] == null && values[index + 1] == null)
                    )
                    .map(({ index, x, y }) => (
                      <circle
                        key={index}
                        cx={x}
                        cy={y}
                        r={index === selected ? 3.1 : 1.8}
                        className="fill-background-primary stroke-accent-strong"
                        strokeWidth="1.8"
                        vectorEffect="non-scaling-stroke"
                      />
                    ))}
                </svg>
                <input
                  type="range"
                  className="sr-only"
                  min={0}
                  max={values.length - 1}
                  value={selected}
                  aria-label={intl.formatMessage(messages.point)}
                  aria-valuetext={detail}
                  onChange={(event) => setPoint(event.currentTarget.valueAsNumber)}
                  onFocus={() => setPoint(lastValue)}
                  onBlur={() => setPoint(null)}
                />
                {point !== null && (
                  <div
                    aria-hidden="true"
                    className="pointer-events-none absolute z-10 w-max max-w-[46%] rounded-md border border-border-secondary bg-background-primary px-2.5 py-1.5 text-xs leading-[1.45] shadow-md tabular-nums"
                    style={{
                      left: `${(pointX / chartWidth) * 100}%`,
                      top: `${(pointY / chartHeight) * 100}%`,
                      transform: `translate(${tooltipLeft ? '9px' : 'calc(-100% - 9px)'}, ${tooltipAbove ? 'calc(-100% - 6px)' : '6px'})`,
                    }}
                  >
                    <div data-token-point-date className="text-text-secondary">
                      {pointDate}
                    </div>
                    <div className="font-semibold text-text-primary">{pointTotal}</div>
                  </div>
                )}
              </div>
            </>
          )}
        </div>
      </div>
      <div className="flex min-h-7 items-center justify-between gap-2 border-t border-border-primary pt-2 text-xs leading-[1.45] text-text-secondary">
        <span className="min-w-0 truncate tabular-nums">
          {data && `${date(0, 'detail')} – ${date(values.length - 1, 'detail')}`}
        </span>
        <div className="flex shrink-0 items-center gap-0.5">
          <button
            type="button"
            aria-label={intl.formatMessage(messages.earlier)}
            disabled={page >= 500}
            onClick={() => changePage(page + 1)}
            className="rounded p-1 transition-colors hover:bg-background-secondary hover:text-text-primary disabled:opacity-35"
          >
            <ChevronLeft aria-hidden="true" className="size-4" />
          </button>
          <button
            type="button"
            aria-label={intl.formatMessage(messages.later)}
            disabled={page === 0}
            onClick={() => changePage(page - 1)}
            className="rounded p-1 transition-colors hover:bg-background-secondary hover:text-text-primary disabled:opacity-35"
          >
            <ChevronRight aria-hidden="true" className="size-4" />
          </button>
        </div>
      </div>
    </section>
  );
}
