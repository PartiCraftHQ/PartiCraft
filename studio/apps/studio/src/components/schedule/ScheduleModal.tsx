import React, { useEffect, useState, type FormEvent } from 'react';
import type { RecipeDto, ScheduledJobDto } from '@tianix/agent-client';
import { Clock3 } from 'lucide-react';
import { Button } from '../ui/button';
import { Input } from '../ui/input';
import { AppSelect } from '../ui/AppSelect';
import { Dialog, DialogContent, DialogTitle } from '../ui/dialog';
import { defineMessages, useIntl } from '../../i18n';
import { buildCronForPeriod, parseCron, type Period } from '../../utils/cronSchedule';
import {
  dateTimeInputValue,
  describeTaskSchedule,
  onceScheduleDate,
  oneTimeSchedule,
} from '../../utils/taskSchedule';

const i18n = defineMessages({
  title: { id: 'scheduleTask.create', defaultMessage: 'New scheduled task' },
  edit: { id: 'scheduleTask.edit', defaultMessage: 'Edit scheduled task' },
  name: { id: 'scheduleTask.name', defaultMessage: 'Name (optional)' },
  namePlaceholder: { id: 'scheduleTask.namePlaceholder', defaultMessage: 'Leave blank to use the task description' },
  prompt: { id: 'scheduleTask.prompt', defaultMessage: 'Task requirements' },
  promptPlaceholder: {
    id: 'scheduleTask.promptPlaceholder',
    defaultMessage: 'Describe what you want done, such as preparing a geometry and mesh quality report.',
  },
  mode: { id: 'scheduleTask.mode', defaultMessage: 'Execution' },
  once: { id: 'scheduleTask.once', defaultMessage: 'Run once' },
  repeat: { id: 'scheduleTask.repeat', defaultMessage: 'Repeat' },
  date: { id: 'scheduleTask.date', defaultMessage: 'Scheduled time' },
  frequency: { id: 'scheduleTask.frequency', defaultMessage: 'Frequency' },
  minute: { id: 'scheduleTask.minute', defaultMessage: 'Every minute' },
  hour: { id: 'scheduleTask.hour', defaultMessage: 'Every hour' },
  day: { id: 'scheduleTask.day', defaultMessage: 'Every day' },
  week: { id: 'scheduleTask.week', defaultMessage: 'Every week' },
  month: { id: 'scheduleTask.month', defaultMessage: 'Every month' },
  quarter: { id: 'scheduleTask.quarter', defaultMessage: 'Every quarter' },
  year: { id: 'scheduleTask.year', defaultMessage: 'Every year' },
  existing: { id: 'scheduleTask.existing', defaultMessage: 'Keep existing schedule' },
  time: { id: 'scheduleTask.time', defaultMessage: 'Time' },
  minuteOfHour: { id: 'scheduleTask.minuteOfHour', defaultMessage: 'Minute of the hour' },
  weekday: { id: 'scheduleTask.weekday', defaultMessage: 'Day of the week' },
  monthDay: { id: 'scheduleTask.monthDay', defaultMessage: 'Day of the month' },
  monthNumber: { id: 'scheduleTask.monthNumber', defaultMessage: 'Month' },
  quarterMonth: { id: 'scheduleTask.quarterMonth', defaultMessage: 'Quarter starting month (1–3)' },
  zone: {
    id: 'scheduleTask.zone',
    defaultMessage: 'Uses this computer’s timezone ({zone}). Keep the app running. Missed one-time tasks will not run automatically later.',
  },
  missingPrompt: { id: 'scheduleTask.missingPrompt', defaultMessage: 'Enter the task requirements.' },
  invalidTime: { id: 'scheduleTask.invalidTime', defaultMessage: 'Choose a valid future time.' },
  invalidRepeat: {
    id: 'scheduleTask.invalidRepeat',
    defaultMessage: 'Check the recurring date and time.',
  },
  cancel: { id: 'scheduleTask.cancel', defaultMessage: 'Cancel' },
  create: { id: 'scheduleTask.submit', defaultMessage: 'Create task' },
  save: { id: 'scheduleTask.save', defaultMessage: 'Save changes' },
  saving: { id: 'scheduleTask.saving', defaultMessage: 'Saving…' },
  inheritedContent: { id: 'scheduleTask.inheritedContent', defaultMessage: 'Task content keeps its previous settings' },
});

export type NewSchedulePayload = { id: string; recipe?: RecipeDto; cron: string };

interface ScheduleModalProps {
  isOpen: boolean;
  onClose: () => void;
  onSubmit: (payload: NewSchedulePayload) => Promise<void>;
  schedule: ScheduledJobDto | null;
  isLoadingExternally: boolean;
  apiErrorExternally: string | null;
}

const fieldClass =
  'w-full rounded-lg border border-border-primary bg-background-primary px-3 py-2 text-sm text-text-primary outline-none focus:ring-2 focus:ring-border-primary';
const labelClass = 'mb-1.5 block text-sm font-medium text-text-primary';
const periods: Period[] = ['minute', 'hour', 'day', 'week', 'month', 'quarter', 'year'];

export const ScheduleModal: React.FC<ScheduleModalProps> = ({
  isOpen,
  onClose,
  onSubmit,
  schedule,
  isLoadingExternally,
  apiErrorExternally,
}) => {
  const intl = useIntl();
  const inheritedContent = !!schedule && schedule.prompt == null;
  const [name, setName] = useState('');
  const [prompt, setPrompt] = useState('');
  const [mode, setMode] = useState<'once' | 'repeat'>('once');
  const [date, setDate] = useState('');
  const [period, setPeriod] = useState<Period>('day');
  const [time, setTime] = useState('09:00');
  const [minute, setMinute] = useState('0');
  const [weekday, setWeekday] = useState('1');
  const [monthDay, setMonthDay] = useState('1');
  const [month, setMonth] = useState('1');
  const [quarterMonth, setQuarterMonth] = useState('1');
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!isOpen) return;
    const once = onceScheduleDate(schedule?.cron ?? '');
    const parsed = parseCron(once ? '0 0 9 * * *' : (schedule?.cron ?? '0 0 9 * * *'));
    const pad = (value: string) => String(Number(value) || 0).padStart(2, '0');
    setName(schedule?.title ?? '');
    setPrompt(schedule?.prompt ?? '');
    setMode(schedule && !once ? 'repeat' : 'once');
    setDate(
      dateTimeInputValue(once ?? new Date(Math.ceil((Date.now() + 3600000) / 60000) * 60000))
    );
    setPeriod(parsed.period);
    setTime(`${pad(parsed.hour)}:${pad(parsed.minute)}`);
    setMinute(parsed.minute === '*' ? '0' : parsed.minute);
    setWeekday(parsed.dayOfWeek === '*' ? '1' : parsed.dayOfWeek);
    setMonthDay(parsed.dayOfMonth === '*' ? '1' : parsed.dayOfMonth);
    setMonth(parsed.month === '*' ? '1' : parsed.month);
    setQuarterMonth(parsed.month.startsWith('2') ? '2' : parsed.month.startsWith('3') ? '3' : '1');
    setError(null);
  }, [isOpen, schedule]);

  const handleSubmit = async (event: FormEvent) => {
    event.preventDefault();
    setError(null);
    if (!inheritedContent && !prompt.trim()) {
      setError(intl.formatMessage(i18n.missingPrompt));
      return;
    }
    let cron: string | null;
    if (mode === 'once') {
      cron = oneTimeSchedule(date);
      const previous = onceScheduleDate(schedule?.cron ?? '');
      if (!cron && schedule && previous && date === dateTimeInputValue(previous))
        cron = schedule.cron;
      if (!cron) {
        setError(intl.formatMessage(i18n.invalidTime));
        return;
      }
    } else {
      const [hour, minutes] = time.split(':').map(Number);
      const inRange = (value: string, min: number, max: number) =>
        /^\d+$/.test(value) && Number(value) >= min && Number(value) <= max;
      const dayLimit =
        period === 'quarter'
          ? quarterMonth === '2'
            ? 28
            : 30
          : period === 'year'
            ? new Date(2000, Number(month), 0).getDate()
            : 31;
      const needsTime = !['minute', 'hour'].includes(period);
      if (
        period !== 'custom' &&
        ((needsTime &&
          (!Number.isFinite(hour) ||
            hour < 0 ||
            hour > 23 ||
            !Number.isFinite(minutes) ||
            minutes < 0 ||
            minutes > 59)) ||
          (period === 'hour' && !inRange(minute, 0, 59)) ||
          (period === 'week' && !inRange(weekday, 0, 6)) ||
          (['month', 'quarter', 'year'].includes(period) && !inRange(monthDay, 1, dayLimit)) ||
          (period === 'year' && !inRange(month, 1, 12)) ||
          (period === 'quarter' && !inRange(quarterMonth, 1, 3)))
      ) {
        setError(intl.formatMessage(i18n.invalidRepeat));
        return;
      }
      cron = buildCronForPeriod({
        period,
        second: schedule ? parseCron(schedule.cron).second : '0',
        minute: period === 'hour' ? minute : String(minutes),
        hour24: hour,
        dayOfWeek: weekday,
        dayOfMonth: monthDay,
        month,
        quarterStartMonth: quarterMonth,
        customCron: schedule?.cron ?? '',
      });
      if (!cron) {
        setError(intl.formatMessage(i18n.invalidRepeat));
        return;
      }
    }
    if (inheritedContent && schedule) {
      await onSubmit({ id: schedule.id, cron });
      return;
    }
    const title = name.trim() || prompt.trim().split(/\r?\n/)[0].slice(0, 48);
    await onSubmit({
      id: schedule?.id ?? `task-${window.crypto.randomUUID()}`,
      cron,
      recipe: {
        version: '1.0.0',
        title,
        description: title,
        prompt: prompt.trim(),
        author: { metadata: 'particraft.plain-scheduled-task/1' },
      },
    });
  };

  if (!isOpen) return null;
  const monthDayVisible = ['month', 'quarter', 'year'].includes(period);
  const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;

  return (
    <Dialog
      open={isOpen}
      onOpenChange={(open) => {
        if (!open && !isLoadingExternally) onClose();
      }}
    >
      <DialogContent
        className="max-h-[90vh] gap-0 overflow-hidden rounded-2xl border-border-primary p-0"
        aria-describedby={undefined}
        data-native-viewport-occluder="true"
      >
        <form onSubmit={handleSubmit} className="flex max-h-[90vh] w-full flex-col overflow-hidden">
          <div className="flex items-center gap-2.5 px-6 pb-3 pt-5">
            <Clock3 className="h-5 w-5 text-text-secondary" aria-hidden="true" />
            <DialogTitle
              id="schedule-task-title"
              className="text-base font-semibold text-text-primary"
            >
              {intl.formatMessage(schedule ? i18n.edit : i18n.title)}
            </DialogTitle>
          </div>
          <div className="space-y-4 overflow-y-auto px-6 py-3">
            {(error || apiErrorExternally) && (
              <p role="alert" className="text-sm text-text-danger">
                {error || apiErrorExternally}
              </p>
            )}
            {inheritedContent ? (
              <p className="text-sm text-text-secondary">
                {intl.formatMessage(i18n.inheritedContent)}
              </p>
            ) : (
              <>
                <div>
                  <label htmlFor="schedule-name" className={labelClass}>
                    {intl.formatMessage(i18n.name)}
                  </label>
                  <Input
                    id="schedule-name"
                    value={name}
                    onChange={(event) => setName(event.target.value)}
                    placeholder={intl.formatMessage(i18n.namePlaceholder)}
                    maxLength={120}
                  />
                </div>
                <div>
                  <label htmlFor="schedule-prompt" className={labelClass}>
                    {intl.formatMessage(i18n.prompt)}
                  </label>
                  <textarea
                    id="schedule-prompt"
                    value={prompt}
                    onChange={(event) => setPrompt(event.target.value)}
                    placeholder={intl.formatMessage(i18n.promptPlaceholder)}
                    rows={4}
                    className={`${fieldClass} resize-y`}
                    required
                  />
                </div>
              </>
            )}
            <div>
              <label htmlFor="schedule-mode" className={labelClass}>
                {intl.formatMessage(i18n.mode)}
              </label>
              <AppSelect
                id="schedule-mode"
                size="md"
                value={mode}
                onValueChange={(value) => setMode(value as 'once' | 'repeat')}
                options={[
                  { value: 'once', label: intl.formatMessage(i18n.once) },
                  { value: 'repeat', label: intl.formatMessage(i18n.repeat) },
                ]}
              />
            </div>
            {mode === 'once' ? (
              <div>
                <label htmlFor="schedule-date" className={labelClass}>
                  {intl.formatMessage(i18n.date)}
                </label>
                <input
                  id="schedule-date"
                  type="datetime-local"
                  value={date}
                  onChange={(event) => setDate(event.target.value)}
                  className={fieldClass}
                  required
                />
              </div>
            ) : (
              <>
                <div>
                  <label htmlFor="schedule-period" className={labelClass}>
                    {intl.formatMessage(i18n.frequency)}
                  </label>
                  <AppSelect
                    id="schedule-period"
                    size="md"
                    value={period}
                    onValueChange={(value) => setPeriod(value as Period)}
                    options={[
                      ...(period === 'custom'
                        ? [{ value: 'custom', label: intl.formatMessage(i18n.existing) }]
                        : []),
                      ...periods.map((value) => ({
                        value,
                        label: intl.formatMessage(i18n[value as keyof typeof i18n]),
                      })),
                    ]}
                  />
                </div>
                {period === 'custom' ? (
                  <p className="text-sm text-text-secondary">
                    {describeTaskSchedule(schedule?.cron ?? '', intl.locale)}
                  </p>
                ) : (
                  <div className="grid grid-cols-2 gap-3">
                    {period === 'hour' && (
                      <div>
                        <label htmlFor="schedule-minute" className={labelClass}>
                          {intl.formatMessage(i18n.minuteOfHour)}
                        </label>
                        <Input
                          id="schedule-minute"
                          type="number"
                          min={0}
                          max={59}
                          value={minute}
                          onChange={(event) => setMinute(event.target.value)}
                        />
                      </div>
                    )}
                    {!['minute', 'hour'].includes(period) && (
                      <div>
                        <label htmlFor="schedule-time" className={labelClass}>
                          {intl.formatMessage(i18n.time)}
                        </label>
                        <input
                          id="schedule-time"
                          type="time"
                          value={time}
                          onChange={(event) => setTime(event.target.value)}
                          className={fieldClass}
                          required
                        />
                      </div>
                    )}
                    {period === 'week' && (
                      <div>
                        <label htmlFor="schedule-weekday" className={labelClass}>
                          {intl.formatMessage(i18n.weekday)}
                        </label>
                        <AppSelect
                          id="schedule-weekday"
                          size="md"
                          value={weekday}
                          onValueChange={(value) => setWeekday(value)}
                          options={[1, 2, 3, 4, 5, 6, 0].map((value) => ({
                            value: String(value),
                            label: new Intl.DateTimeFormat(intl.locale, { weekday: 'long' }).format(
                              new Date(2026, 10, 1 + value)
                            ),
                          }))}
                        />
                      </div>
                    )}
                    {monthDayVisible && (
                      <div>
                        <label htmlFor="schedule-month-day" className={labelClass}>
                          {intl.formatMessage(i18n.monthDay)}
                        </label>
                        <Input
                          id="schedule-month-day"
                          type="number"
                          min={1}
                          max={31}
                          value={monthDay}
                          onChange={(event) => setMonthDay(event.target.value)}
                        />
                      </div>
                    )}
                    {period === 'year' && (
                      <div>
                        <label htmlFor="schedule-month" className={labelClass}>
                          {intl.formatMessage(i18n.monthNumber)}
                        </label>
                        <Input
                          id="schedule-month"
                          type="number"
                          min={1}
                          max={12}
                          value={month}
                          onChange={(event) => setMonth(event.target.value)}
                        />
                      </div>
                    )}
                    {period === 'quarter' && (
                      <div>
                        <label htmlFor="schedule-quarter" className={labelClass}>
                          {intl.formatMessage(i18n.quarterMonth)}
                        </label>
                        <Input
                          id="schedule-quarter"
                          type="number"
                          min={1}
                          max={3}
                          value={quarterMonth}
                          onChange={(event) => setQuarterMonth(event.target.value)}
                        />
                      </div>
                    )}
                  </div>
                )}
              </>
            )}
            <p className="text-xs leading-5 text-text-secondary">
              {intl.formatMessage(i18n.zone, { zone })}
            </p>
          </div>
          <div className="flex justify-end gap-2 px-6 pb-5 pt-4">
            <Button type="button" variant="ghost" onClick={onClose} disabled={isLoadingExternally}>
              {intl.formatMessage(i18n.cancel)}
            </Button>
            <Button type="submit" disabled={isLoadingExternally}>
              {intl.formatMessage(
                isLoadingExternally ? i18n.saving : schedule ? i18n.save : i18n.create
              )}
            </Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
};
