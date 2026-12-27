import { useEffect, useRef, useState } from 'react';
import { Gauge, Square } from 'lucide-react';
import { defineMessages, useIntl } from '../../i18n';
import type { NativeGeometryState, ResourceHealthState } from '../../geometry/types';
import { resourceSeverity } from '../../geometry/resourceSeverity';
import { Button } from '../ui/button';
import { Tooltip, TooltipContent, TooltipTrigger, HintTooltip } from '../ui/Tooltip';
import * as Popover from '@radix-ui/react-popover';
import { toastError } from '../../toasts';
import { SubscriptionQuota } from './SubscriptionQuota';
import { TokenUsageChart } from './TokenUsageChart';

const i18n = defineMessages({
  title: { id: 'resources.title', defaultMessage: 'Resources' },
  available: { id: 'resources.available', defaultMessage: 'Available RAM' },
  gpu: { id: 'resources.gpu', defaultMessage: 'GPU' },
  gpuFree: { id: 'resources.gpuFree', defaultMessage: '{free} free · {load}' },
  gpuFreeOnly: { id: 'resources.gpuFreeOnly', defaultMessage: '{free} free' },
  gpuFreeTotal: { id: 'resources.gpuFreeTotal', defaultMessage: '{free} / {total} GiB free' },
  gpuPressure: { id: 'resources.gpuPressure', defaultMessage: 'GPU {index} low VRAM · {free} free' },
  used: { id: 'resources.used', defaultMessage: 'Used capacity' },
  remaining: { id: 'resources.remaining', defaultMessage: 'Remaining capacity' },
  disk: { id: 'resources.disk', defaultMessage: 'Storage available / total' },
  normal: { id: 'resources.normal', defaultMessage: 'Resources available' },
  warning: { id: 'resources.warning', defaultMessage: 'Resources running low' },
  critical: { id: 'resources.critical', defaultMessage: 'Resources critically low' },
  unknown: { id: 'resources.unknown', defaultMessage: 'Unknown' },
  unavailable: {
    id: 'resources.unavailable',
    defaultMessage: 'Resource status is currently unavailable.',
  },
  stop: { id: 'resources.stop', defaultMessage: 'Stop modeling task' },
  stopping: {
    id: 'resources.stopping',
    defaultMessage: 'Stop requested; waiting for the task to finish.',
  },
  stopFailed: {
    id: 'resources.stopFailed',
    defaultMessage: 'The stop request was not confirmed. Retry after checking the task.',
  },
});

// Share the navigation indicator's samples. The job and validation views
// never start their own polling timers or infer which GPU runs the job.
type Cards = ReturnType<typeof resourceSeverity>['gpus'];
const observers = new Set<(sample: ResourceHealthState | null) => void>();
// Cached reads must not extend the lifetime of the original board sample.
function sampleLifetime(sample: ResourceHealthState) {
  const timestamp = sample.gpu_observed_at ?? sample.observed_at;
  const age = Date.now() - Math.round(timestamp * 1000);
  return Number.isFinite(age) && age >= 0 ? Math.max(0, 15_000 - age) : 0;
}

export function GpuPressureNotice() {
  const intl = useIntl();
  const [cards, setCards] = useState<Cards>([]);
  useEffect(() => {
    let initial = true;
    let expiry: ReturnType<typeof setTimeout> | undefined;
    const update = (sample: ResourceHealthState | null) => {
      initial = false;
      clearTimeout(expiry);
      const remaining = sample && sampleLifetime(sample);
      setCards(remaining ? resourceSeverity(sample).gpus : []);
      if (remaining) expiry = setTimeout(() => setCards([]), remaining);
    };
    observers.add(update);
    const health = window.electron?.geometry?.resourceHealth?.();
    void health?.then(value => {
      if (initial) update(value);
    }).catch(() => undefined);
    return () => {
      initial = false;
      clearTimeout(expiry);
      observers.delete(update);
    };
  }, []);
  return <>{cards.map(card => {
    const pressure = card.level === 'warning' || card.level === 'critical';
    if (!pressure) return null;
    const gib = card.available_bytes! / 2 ** 30;
    return (
      <p key={card.index} role="status" className="mx-2 my-1 text-xs tabular-nums text-text-warning">
        {intl.formatMessage(i18n.gpuPressure, {
          index: card.index,
          free: intl.formatNumber(gib, {
            minimumFractionDigits: 1,
            maximumFractionDigits: gib > 0 && gib < 1 ? 2 : 1,
          }) + ' GiB',
        })}
      </p>
    );
  })}</>;
}

export function ProjectResources({
  directory,
  state,
  showIndicator = true,
  triggerLabel,
  triggerTestId,
  className,
  popoverSide = 'top',
  popoverAlign = 'end',
  compact = false,
  onTriggerPointerEnter,
}: {
  directory?: string;
  state?: NativeGeometryState | null;
  showIndicator?: boolean;
  triggerLabel?: string;
  triggerTestId?: string;
  className?: string;
  popoverSide?: 'top' | 'right';
  popoverAlign?: 'start' | 'center' | 'end';
  compact?: boolean;
  onTriggerPointerEnter?: () => void;
}) {
  const intl = useIntl();
  const [open, setOpen] = useState(false);
  const [pinned, setPinned] = useState(false);
  const selectOpenRef = useRef(false);
  const closeTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const cancelClose = () => clearTimeout(closeTimer.current);
  const isWithinAppSelect = (target: EventTarget | null): boolean =>
    target instanceof Element && Boolean(target.closest('[data-slot="app-select-content"]'));
  const leave = () => {
    cancelClose();
    if (!pinned && !selectOpenRef.current) {
      closeTimer.current = setTimeout(() => {
        if (!selectOpenRef.current) setOpen(false);
      }, 220);
    }
  };
  useEffect(() => () => clearTimeout(closeTimer.current), []);
  const [stopping, setStopping] = useState<string | null>(null);
  const [healthSnapshot, setHealthSnapshot] = useState<{
    directory?: string;
    value: ResourceHealthState;
  } | null>(null);
  const health = healthSnapshot?.directory === directory ? (healthSnapshot?.value ?? null) : null;
  const severity = resourceSeverity(health);
  const task = state?.task;
  const active = task && ['queued', 'running'].includes(task.status);
  useEffect(() => {
    setStopping(null);
  }, [directory, task?.task_id]);
  useEffect(() => {
    if (!showIndicator) return;
    let disposed = false,
      pending = false;
    setHealthSnapshot(null);
    let expiry: ReturnType<typeof setTimeout> | undefined;
    const refresh = async () => {
      if (pending || document.hidden) return;
      pending = true;
      try {
        const value = await window.electron.geometry.resourceHealth(directory);
        if (!disposed) {
          clearTimeout(expiry);
          const remaining = sampleLifetime(value);
          const expire = () => setHealthSnapshot({ directory, value: { ...value, gpus: null, gpu: null } });
          if (remaining) {
            setHealthSnapshot({ directory, value });
            expiry = setTimeout(expire, remaining);
          } else expire();
          observers.forEach(update => update(value));
        }
      } catch {
        if (!disposed) {
          clearTimeout(expiry);
          setHealthSnapshot(null);
          observers.forEach(update => update(null));
        }
      } finally {
        pending = false;
      }
    };
    void refresh();
    const timer = setInterval(() => void refresh(), 5000);
    document.addEventListener('visibilitychange', refresh);
    return () => {
      disposed = true;
      clearInterval(timer);
      clearTimeout(expiry);
      document.removeEventListener('visibilitychange', refresh);
    };
  }, [directory, showIndicator]);
  const unknown = intl.formatMessage(i18n.unknown);
  const bytes = (value: number | null | undefined) =>
    value == null || !Number.isFinite(value)
      ? unknown
      : `${intl.formatNumber(value / 1024 ** 3, { maximumFractionDigits: 2 })} GiB`;
  const gpuGiBNumber = (value: number | null | undefined) => {
    if (value == null || !Number.isFinite(value)) return null;
    const gib = value / 1024 ** 3;
    const digits = gib > 0 && gib < 1 ? 2 : 1;
    return intl.formatNumber(gib, { minimumFractionDigits: 1, maximumFractionDigits: digits });
  };
  const gpuGiB = (value: number | null | undefined) => {
    const formatted = gpuGiBNumber(value);
    return formatted == null ? unknown : `${formatted} GiB`;
  };
  const gpuMeterValue = (card: Cards[number]) => {
    const usedNum = gpuGiBNumber(card.used_bytes);
    const totalNum = gpuGiBNumber(card.total_bytes);
    const freeNum = gpuGiBNumber(card.available_bytes);
    if (usedNum != null && totalNum != null) return `${usedNum} / ${totalNum} GiB`;
    if (freeNum != null && totalNum != null) {
      return intl.formatMessage(i18n.gpuFreeTotal, { free: freeNum, total: totalNum });
    }
    if (freeNum != null) {
      return intl.formatMessage(i18n.gpuFreeOnly, { free: `${freeNum} GiB` });
    }
    return unknown;
  };
  const remainingRatio = (
    available: number | null | undefined,
    total: number | null | undefined
  ) =>
    available != null &&
    total != null &&
    Number.isFinite(available) &&
    Number.isFinite(total) &&
    total > 0 &&
    available >= 0 &&
    available <= total
      ? available / total
      : null;
  const availableMemory = health?.memory?.available_bytes;
  const totalMemory = health?.memory?.total_bytes;
  const memoryRatio = remainingRatio(availableMemory, totalMemory);
  const diskRatio = remainingRatio(health?.disk?.available_bytes, health?.disk?.total_bytes);
  const cards = severity.gpus;
  const stop = async () => {
    if (!task || !active || !directory) return;
    const identity = task.task_id;
    setStopping(identity);
    try {
      const result = await window.electron.geometry.cancelTasks(directory, {
        mode: 'tasks',
        task_ids: [identity],
      });
      if (!result.ok) throw new Error('Stop was not confirmed');
    } catch {
      setStopping(null);
      toastError({
        title: intl.formatMessage(i18n.title),
        msg: intl.formatMessage(i18n.stopFailed),
      });
    }
  };
  const rows = [
    [
      i18n.available,
      `${bytes(availableMemory)} / ${bytes(totalMemory)}`,
      memoryRatio,
      severity.memory.level,
    ],
    [
      i18n.disk,
      `${bytes(health?.disk?.available_bytes)} / ${bytes(health?.disk?.total_bytes)}`,
      diskRatio,
      severity.disk.level,
    ],
    ...(cards.length ? cards.map(card => [
      i18n.gpu,
      gpuMeterValue(card),
      remainingRatio(card.used_bytes, card.total_bytes),
      card.level,
      card,
    ] as const) : [[
      i18n.gpu,
      unknown,
      null,
      'unknown',
    ] as const]),
  ] as const;
  const statusMessage = !health
    ? i18n.unavailable
    : severity.level === 'normal'
      ? i18n.normal
      : severity.level === 'warning'
        ? i18n.warning
        : severity.level === 'critical'
          ? i18n.critical
          : i18n.unknown;
  const statusColor =
    severity.level === 'normal'
      ? 'border-emerald-600/40 text-emerald-700 dark:border-emerald-400/40 dark:text-emerald-400'
      : severity.level === 'warning'
        ? 'border-amber-600/40 text-amber-700 dark:border-amber-400/40 dark:text-amber-400'
        : severity.level === 'critical'
          ? 'border-red-600/40 text-red-600 dark:border-red-400/40 dark:text-red-400'
          : 'border-border-secondary text-text-secondary';
  const resolvedTriggerLabel = triggerLabel ?? intl.formatMessage(i18n.title);
  return (
    <div className={`${className ?? 'ml-auto'} flex shrink-0 items-center gap-0.5`}>
      {active && (
        <HintTooltip
          content={intl.formatMessage(stopping === task.task_id ? i18n.stopping : i18n.stop)}
          side="top"
        >
          <Button
            variant="ghost"
            size="sm"
            shape="round"
            className="h-8 w-8 rounded-lg"
            aria-label={intl.formatMessage(i18n.stop)}
            disabled={stopping === task.task_id}
            onClick={() => void stop()}
          >
            <Square className="h-3.5 w-3.5" />
          </Button>
        </HintTooltip>
      )}
      {showIndicator && (
        <Popover.Root
          open={open}
          onOpenChange={(value) => {
            if (!value && selectOpenRef.current) return;
            setOpen(value);
            if (!value) {
              setPinned(false);
              selectOpenRef.current = false;
            }
          }}
        >
          <Popover.Anchor asChild>
            <span className="inline-flex">
              <Tooltip>
                <TooltipTrigger asChild>
                  <Button
                    variant="ghost"
                    size="sm"
                    data-testid={triggerTestId}
                    className={`no-drag ${
                      compact
                        ? 'relative h-7 w-7 shrink-0 rounded-lg'
                        : 'relative h-9 w-9 shrink-0 rounded-xl'
                    } p-0 transition-colors ${
                      severity.level === 'critical'
                        ? 'text-red-600 hover:bg-background-tertiary/70 dark:text-red-400'
                        : severity.level === 'warning'
                          ? 'text-amber-600 hover:bg-background-tertiary/70 dark:text-amber-400'
                          : 'text-text-tertiary hover:bg-background-tertiary/70 hover:text-text-primary'
                    }`}
                    data-resource-severity={severity.level}
                    data-tooltip={resolvedTriggerLabel}
                    aria-label={resolvedTriggerLabel}
                    aria-expanded={open}
                    onPointerEnter={() => {
                      onTriggerPointerEnter?.();
                      cancelClose();
                      setOpen(true);
                    }}
                    onPointerLeave={leave}
                    onFocus={() => setOpen(true)}
                    onBlur={leave}
                    onClick={() => {
                      setPinned(!pinned);
                      setOpen(!pinned);
                    }}
                  >
                    <Gauge
                      className={compact ? 'h-4 w-4' : 'h-[18px] w-[18px]'}
                      strokeWidth={compact ? 1.75 : 1.8}
                      aria-hidden="true"
                    />
                    {severity.level === 'critical' && (
                      <span
                        data-resource-alert
                        aria-hidden="true"
                        className="absolute right-1 top-1 h-1.5 w-1.5 rounded-full bg-red-500"
                      />
                    )}
                  </Button>
                </TooltipTrigger>
                {!open && <TooltipContent side={popoverSide}>{resolvedTriggerLabel}</TooltipContent>}
              </Tooltip>
            </span>
          </Popover.Anchor>
          <Popover.Portal>
            <Popover.Content
              role="dialog"
              aria-label={intl.formatMessage(i18n.title)}
              data-popover-side={popoverSide}
              onPointerEnter={cancelClose}
              onPointerLeave={(event) => {
                if (!isWithinAppSelect(event.relatedTarget)) leave();
              }}
              onFocusCapture={cancelClose}
              onBlurCapture={(event) => {
                if (
                  event.currentTarget.contains(event.relatedTarget) ||
                  isWithinAppSelect(event.relatedTarget)
                ) {
                  cancelClose();
                  return;
                }
                leave();
              }}
              onPointerDownOutside={(event) => {
                if (selectOpenRef.current || isWithinAppSelect(event.target)) {
                  event.preventDefault();
                }
              }}
              onInteractOutside={(event) => {
                if (selectOpenRef.current || isWithinAppSelect(event.target)) {
                  event.preventDefault();
                }
              }}
              onFocusOutside={(event) => {
                if (selectOpenRef.current || isWithinAppSelect(event.target)) {
                  event.preventDefault();
                }
              }}
              onOpenAutoFocus={(event) => event.preventDefault()}
              onCloseAutoFocus={(event) => event.preventDefault()}
              side={popoverSide}
              align={popoverAlign}
              sideOffset={8}
              className="z-[200] w-[26rem] max-w-[calc(100vw-16px)] max-h-[var(--radix-popover-content-available-height)] overflow-y-auto rounded-xl border border-border-primary bg-surface-raised px-4 py-3.5 text-text-primary shadow-lg"
            >
              <div className="mb-3 flex min-h-6 items-center justify-between gap-3">
                <p className="font-medium">{intl.formatMessage(i18n.title)}</p>
                <span
                  data-resource-status={severity.level}
                  className={`border-b pb-0.5 text-xs ${statusColor}`}
                >
                  {intl.formatMessage(statusMessage)}
                </span>
              </div>
              <dl className="grid grid-cols-[minmax(0,1fr)_11.5rem] items-center gap-x-3 gap-y-2 text-xs">
                {rows.map(([message, value, ratio, level, card]) => {
                  const label = card ? `GPU ${card.index}` : intl.formatMessage(message);
                  const isUsedMetric = message.id === i18n.gpu.id;
                  const clamped = ratio != null ? Math.min(1, Math.max(0, ratio)) : null;
                  const splitPct = clamped != null ? clamped * 100 : null;
                  const showDivider = clamped != null && clamped > 0.005 && clamped < 0.995;
                  return (
                    <div key={label} className="contents">
                      <dt className="text-text-secondary tabular-nums">
                        {label}
                        {card && (card.available_bytes != null || card.utilization != null) && (
                          <div className={level === 'critical' ? 'text-text-danger' : level === 'warning' ? 'text-text-warning' : ''}>
                            {card.available_bytes != null && card.utilization != null
                              ? intl.formatMessage(i18n.gpuFree, {
                                  free: gpuGiB(card.available_bytes),
                                  load: `${card.utilization}%`,
                                })
                              : card.available_bytes != null
                                ? intl.formatMessage(i18n.gpuFreeOnly, {
                                    free: gpuGiB(card.available_bytes),
                                  })
                                : `${card.utilization}%`}
                          </div>
                        )}
                      </dt>
                      <dd
                        data-resource-value={message.id}
                        className="relative flex h-5 min-w-0 items-center justify-center overflow-hidden rounded-none border border-border-secondary bg-background-secondary px-1 text-xs tabular-nums"
                      >
                        {clamped != null && splitPct != null && (
                          <>
                            <span
                              role="meter"
                              aria-label={`${label} · ${intl.formatMessage(isUsedMetric ? i18n.used : i18n.remaining)}`}
                              aria-valuemin={0}
                              aria-valuemax={100}
                              aria-valuenow={Math.round(clamped * 1000) / 10}
                              data-resource-used-stripe={isUsedMetric ? 'true' : undefined}
                              className={`absolute inset-y-0 left-0 ${
                                isUsedMetric
                                  ? 'pc-resource-used-stripe'
                                  : 'bg-slate-400/12 dark:bg-slate-400/10'
                              }`}
                              style={{ width: `${splitPct}%` }}
                            />
                            {!isUsedMetric && (
                              <span
                                aria-hidden="true"
                                data-resource-used-stripe="true"
                                className="pc-resource-used-stripe absolute inset-y-0 right-0"
                                style={{ left: `${splitPct}%` }}
                              />
                            )}
                            {showDivider && (
                              <span
                                aria-hidden="true"
                                className="pointer-events-none absolute inset-y-0.5 z-[1] w-[1.5px] -translate-x-1/2 rounded-full bg-slate-700/75 dark:bg-slate-200/75"
                                style={{ left: `${splitPct}%` }}
                              />
                            )}
                          </>
                        )}
                        <span className="relative z-[2] whitespace-nowrap font-medium text-text-primary">
                          {value}
                        </span>
                      </dd>
                    </div>
                  );
                })}
              </dl>
              <TokenUsageChart
                onProviderMenuOpenChange={(menuOpen) => {
                  selectOpenRef.current = menuOpen;
                  if (menuOpen) {
                    cancelClose();
                  }
                }}
              />
              <SubscriptionQuota />
              {stopping && active && (
                <p className="mt-2 text-text-secondary">{intl.formatMessage(i18n.stopping)}</p>
              )}
            </Popover.Content>
          </Popover.Portal>
        </Popover.Root>
      )}
    </div>
  );
}

