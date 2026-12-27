import * as React from 'react';
import * as Popover from '@radix-ui/react-popover';
import { Calendar as CalendarIcon, ChevronLeft, ChevronRight, X } from 'lucide-react';
import { defineMessages, useIntl } from '../../i18n';
import { cn } from '../../utils';

const i18n = defineMessages({
  previousMonth: { id: 'softDatePicker.previousMonth', defaultMessage: 'Previous month' },
  nextMonth: { id: 'softDatePicker.nextMonth', defaultMessage: 'Next month' },
  today: { id: 'softDatePicker.today', defaultMessage: 'Today' },
  last7Days: { id: 'softDatePicker.last7Days', defaultMessage: '7 days ago' },
  clear: { id: 'softDatePicker.clear', defaultMessage: 'Clear' },
  clearDate: { id: 'softDatePicker.clearDate', defaultMessage: 'Clear date' },
});

function parseIsoDate(value: string): Date | null {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value)) return null;
  const [y, m, d] = value.split('-').map(Number);
  const date = new Date(y, m - 1, d);
  if (date.getFullYear() !== y || date.getMonth() !== m - 1 || date.getDate() !== d) return null;
  return date;
}

function toIsoDate(date: Date): string {
  const y = date.getFullYear();
  const m = String(date.getMonth() + 1).padStart(2, '0');
  const d = String(date.getDate()).padStart(2, '0');
  return `${y}-${m}-${d}`;
}

function buildCalendarGrid(year: number, month: number): Array<{ date: Date; inMonth: boolean }> {
  const firstDay = new Date(year, month, 1);
  // Start week on Monday (0 = Mon ... 6 = Sun)
  const startOffset = (firstDay.getDay() + 6) % 7;
  const startDate = new Date(year, month, 1 - startOffset);
  const cells: Array<{ date: Date; inMonth: boolean }> = [];
  for (let i = 0; i < 42; i += 1) {
    const cellDate = new Date(startDate.getFullYear(), startDate.getMonth(), startDate.getDate() + i);
    cells.push({
      date: cellDate,
      inMonth: cellDate.getMonth() === month,
    });
  }
  return cells;
}

export interface SoftDatePickerProps {
  value: string;
  onChange: (value: string) => void;
  ariaLabel: string;
  placeholder?: string;
  minDate?: string;
  maxDate?: string;
  className?: string;
  testId?: string;
}

export function SoftDatePicker({
  value,
  onChange,
  ariaLabel,
  placeholder,
  minDate,
  maxDate,
  className,
  testId,
}: SoftDatePickerProps) {
  const intl = useIntl();
  const [open, setOpen] = React.useState(false);

  const selectedDate = React.useMemo(() => parseIsoDate(value), [value]);
  const todayIso = React.useMemo(() => toIsoDate(new Date()), []);
  const minParsed = React.useMemo(() => (minDate ? parseIsoDate(minDate) : null), [minDate]);
  const maxParsed = React.useMemo(() => (maxDate ? parseIsoDate(maxDate) : null), [maxDate]);

  const initialCursor = selectedDate ?? new Date();
  const [viewYear, setViewYear] = React.useState(initialCursor.getFullYear());
  const [viewMonth, setViewMonth] = React.useState(initialCursor.getMonth());

  React.useEffect(() => {
    if (open) {
      const target = selectedDate ?? new Date();
      setViewYear(target.getFullYear());
      setViewMonth(target.getMonth());
    }
  }, [open, selectedDate]);

  const weekdays = React.useMemo(() => {
    // 2024-01-01 is a Monday
    return Array.from({ length: 7 }, (_, idx) =>
      intl.formatDate(new Date(2024, 0, 1 + idx), { weekday: 'narrow' })
    );
  }, [intl]);

  const monthLabel = React.useMemo(
    () => intl.formatDate(new Date(viewYear, viewMonth, 1), { year: 'numeric', month: 'long' }),
    [intl, viewYear, viewMonth]
  );

  const cells = React.useMemo(() => buildCalendarGrid(viewYear, viewMonth), [viewYear, viewMonth]);

  const isDisabledDay = (date: Date) => {
    const iso = toIsoDate(date);
    if (minParsed && iso < toIsoDate(minParsed)) return true;
    if (maxParsed && iso > toIsoDate(maxParsed)) return true;
    return false;
  };

  const handleSelectIso = (iso: string) => {
    onChange(iso);
    setOpen(false);
  };

  const handlePrevMonth = () => {
    if (viewMonth === 0) {
      setViewYear((y) => y - 1);
      setViewMonth(11);
    } else {
      setViewMonth((m) => m - 1);
    }
  };

  const handleNextMonth = () => {
    if (viewMonth === 11) {
      setViewYear((y) => y + 1);
      setViewMonth(0);
    } else {
      setViewMonth((m) => m + 1);
    }
  };

  const displayLabel = selectedDate
    ? intl.formatDate(selectedDate, { year: 'numeric', month: '2-digit', day: '2-digit' })
    : placeholder || ariaLabel;

  const sevenDaysAgoIso = React.useMemo(() => {
    const d = new Date();
    d.setDate(d.getDate() - 7);
    return toIsoDate(d);
  }, []);

  return (
    <Popover.Root open={open} onOpenChange={setOpen}>
      <div className={cn('relative inline-flex items-center', className)}>
        <Popover.Trigger asChild>
          <button
            type="button"
            data-testid={testId}
            aria-label={ariaLabel}
            aria-haspopup="dialog"
            aria-expanded={open}
            className={cn(
              'inline-flex h-9 w-full items-center justify-between gap-2 rounded-lg border border-border-primary bg-surface-raised px-3 py-1.5 text-sm transition-colors outline-none hover:border-border-tertiary focus-visible:ring-1 focus-visible:ring-ring-primary',
              selectedDate ? 'pr-7 text-text-primary' : 'text-text-secondary'
            )}
          >
            <span className="inline-flex min-w-0 items-center gap-2">
              <CalendarIcon className="h-3.5 w-3.5 shrink-0 text-text-tertiary" strokeWidth={1.8} aria-hidden="true" />
              <span className="truncate font-mono text-xs tabular-nums">{displayLabel}</span>
            </span>
          </button>
        </Popover.Trigger>
        {value && (
          <button
            type="button"
            aria-label={intl.formatMessage(i18n.clearDate)}
            data-testid={testId ? `${testId}-clear` : undefined}
            onClick={(event) => {
              event.stopPropagation();
              onChange('');
            }}
            className="absolute right-1.5 inline-flex h-5 w-5 items-center justify-center rounded-md text-text-tertiary transition-colors hover:bg-background-tertiary hover:text-text-primary"
          >
            <X className="h-3 w-3" strokeWidth={2} aria-hidden="true" />
          </button>
        )}
      </div>

      <Popover.Portal>
        <Popover.Content
          align="start"
          sideOffset={6}
          data-testid={testId ? `${testId}-popover` : 'soft-date-picker-popover'}
          className="no-drag z-[140] w-[276px] rounded-2xl border border-border-primary bg-[var(--pc-toast-bg)] p-3 text-text-primary shadow-xl backdrop-blur-xl outline-none data-[state=open]:animate-in data-[state=closed]:animate-out data-[state=closed]:fade-out-0 data-[state=open]:fade-in-0 data-[state=closed]:zoom-out-95 data-[state=open]:zoom-in-95"
        >
          {/* Month navigation header */}
          <div className="mb-2.5 flex items-center justify-between gap-2">
            <button
              type="button"
              onClick={handlePrevMonth}
              aria-label={intl.formatMessage(i18n.previousMonth)}
              className="inline-flex h-7 w-7 items-center justify-center rounded-lg text-text-secondary transition-colors hover:bg-background-tertiary hover:text-text-primary"
            >
              <ChevronLeft className="h-4 w-4" strokeWidth={1.8} />
            </button>
            <div className="text-xs font-semibold tracking-tight text-text-primary">
              {monthLabel}
            </div>
            <button
              type="button"
              onClick={handleNextMonth}
              aria-label={intl.formatMessage(i18n.nextMonth)}
              className="inline-flex h-7 w-7 items-center justify-center rounded-lg text-text-secondary transition-colors hover:bg-background-tertiary hover:text-text-primary"
            >
              <ChevronRight className="h-4 w-4" strokeWidth={1.8} />
            </button>
          </div>

          {/* Weekday row */}
          <div className="mb-1 grid grid-cols-7 text-center">
            {weekdays.map((day, idx) => (
              <span
                key={idx}
                className="py-1 text-xs leading-[1.45] font-medium text-text-secondary select-none"
              >
                {day}
              </span>
            ))}
          </div>

          {/* 6x7 day cells */}
          <div className="grid grid-cols-7 gap-0.5">
            {cells.map(({ date, inMonth }) => {
              const iso = toIsoDate(date);
              const isSelected = value === iso;
              const isToday = iso === todayIso;
              const disabled = isDisabledDay(date);
              return (
                <button
                  key={iso}
                  type="button"
                  disabled={disabled}
                  data-date={iso}
                  aria-pressed={isSelected}
                  onClick={() => handleSelectIso(iso)}
                  className={cn(
                    'flex h-8 w-full items-center justify-center rounded-lg font-mono text-xs tabular-nums transition-colors outline-none focus-visible:ring-1 focus-visible:ring-accent',
                    isSelected
                      ? 'bg-accent font-semibold text-accent-contrast shadow-xs'
                      : isToday
                        ? 'ring-1 ring-accent/60 font-medium text-accent-strong hover:bg-background-tertiary'
                        : inMonth
                          ? 'text-text-primary hover:bg-background-tertiary/80'
                          : 'text-text-tertiary hover:bg-background-tertiary/50',
                    disabled && 'pointer-events-none opacity-30'
                  )}
                >
                  {date.getDate()}
                </button>
              );
            })}
          </div>

          {/* Quick shortcut pills */}
          <div className="mt-2.5 flex items-center justify-between gap-1.5 border-t border-border-primary/70 pt-2.5">
            <div className="flex items-center gap-1.5">
              <button
                type="button"
                disabled={isDisabledDay(new Date())}
                onClick={() => handleSelectIso(todayIso)}
                className="rounded-full bg-background-tertiary/75 px-2.5 py-1 text-xs leading-[1.45] font-medium text-text-secondary transition-colors hover:bg-background-tertiary hover:text-text-primary disabled:opacity-40"
              >
                {intl.formatMessage(i18n.today)}
              </button>
              <button
                type="button"
                disabled={isDisabledDay(parseIsoDate(sevenDaysAgoIso) ?? new Date())}
                onClick={() => handleSelectIso(sevenDaysAgoIso)}
                className="rounded-full bg-background-tertiary/75 px-2.5 py-1 text-xs leading-[1.45] font-medium text-text-secondary transition-colors hover:bg-background-tertiary hover:text-text-primary disabled:opacity-40"
              >
                {intl.formatMessage(i18n.last7Days)}
              </button>
            </div>
            <button
              type="button"
              onClick={() => {
                onChange('');
                setOpen(false);
              }}
              className="rounded-full px-2 py-1 text-xs leading-[1.45] font-medium text-text-secondary transition-colors hover:bg-background-tertiary/70 hover:text-text-primary"
            >
              {intl.formatMessage(i18n.clear)}
            </button>
          </div>
        </Popover.Content>
      </Popover.Portal>
    </Popover.Root>
  );
}

export default SoftDatePicker;
