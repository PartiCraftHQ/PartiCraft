import { useId } from 'react';
import { Activity, ChartNoAxesColumn, TrendingDown } from 'lucide-react';
import { progressLabel } from '../../jobs/lifecycle';
import { useIntl } from '../../i18n';
import { jobMessages as m } from '../../jobs/messages';
import type { ManagedJob } from '../../jobs/types';
import type { SampledJob } from '../../jobs/jobHistory';
import {
  duration,
  equilibriumTimeQuantity,
  equilibriumTotalTimeQuantity,
  isEquilibrating,
  progressPercent,
  quantity,
} from '../../jobs/progress';

function remaining(seconds: number | null | undefined, zh: boolean) {
  if (seconds == null || !Number.isFinite(seconds) || seconds <= 0) return '—';
  const total = Math.ceil(seconds);
  const values = [Math.floor(total / 3600), Math.floor(total / 60) % 60, total % 60];
  const units = zh ? ['小时', '分', '秒'] : ['h', 'min', 's'];
  return (
    (zh ? '约 ' : '~') +
    values
      .map((n, i) => (n ? `${n} ${units[i]}` : ''))
      .filter(Boolean)
      .slice(0, 2)
      .join(' ')
  );
}

export default function JobProgress({ job, elapsedTime }: { job: ManagedJob; elapsedTime?: string }) {
  const intl = useIntl();
  const zh = intl.locale.startsWith('zh');
  const t = (key: keyof typeof m) => intl.formatMessage(m[key]);
  const d = job.progress_diagnostics;
  const finalizing = job.status === 'finalizing' || job.progress_phase === 'finalizing';
  const equilibrating = !finalizing && isEquilibrating(job);
  const stages: Record<string, keyof typeof m> = {
    flushing_results: 'savingFrames',
    generating_outputs: 'generatingOutputs',
    writing_summary: 'writingSummary',
    registering_results: 'registeringResults',
  };
  const waiting = job.status === 'queued' || job.status === 'preparing';
  const percent = waiting ? 0 : progressPercent(job);
  const label =
    percent != null
      ? percent === 0
        ? '0%'
        : progressLabel(percent)
      : finalizing
        ? t(stages[d?.native_stage ?? ''] ?? 'finalizing')
        : equilibrating
          ? t('equilibratingShort')
          : '—';
  const time = equilibrating ? equilibriumTimeQuantity(d) : d?.physical_time;
  const total = equilibrating ? equilibriumTotalTimeQuantity(d) : d?.total_time;
  const elapsed = elapsedTime ?? duration(d?.elapsed_seconds);
  const eta = job.status === 'running' && !finalizing && !equilibrating ? d?.eta_seconds : null;

  return (
    <div className="space-y-3.5 text-text-secondary tabular-nums" data-testid="job-progress">
      <div className="flex min-h-[46px] items-baseline justify-between gap-2">
        {percent == null ? (
          <span className="self-center text-sm font-medium">{label}</span>
        ) : (
          <strong
            className={`text-[40px] leading-[46px] font-semibold tracking-[-1.8px] ${waiting ? 'dark:text-[#c2c7d1]' : 'text-text-primary'}`}
          >
            {label.slice(0, -1)}
            <span className="ml-0.5 text-[26px] font-medium tracking-tight">%</span>
          </strong>
        )}
        <span className="truncate text-[15px]">
          <b className="font-medium text-text-primary">{quantity(time)}</b>
          <span className="mx-2 opacity-60">/</span>
          {quantity(total)}
        </span>
      </div>
      <div
        role="progressbar"
        aria-label={job.title}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={percent}
        aria-valuetext={label}
        className="h-[7px] w-full overflow-hidden rounded-full bg-background-tertiary dark:bg-[#32353c]"
      >
        <div
          className={`h-full rounded-full bg-linear-to-r from-[#388ff8] to-[#68c2ff] shadow-[inset_0_1px_#ffffff26] ${percent ? 'motion-safe:transition-[width] duration-500' : ''}`}
          style={{ width: `${percent ?? 0}%` }}
        />
      </div>
      <div className="flex flex-wrap justify-between gap-1 text-[13.5px] [&_b]:ml-2 [&_b]:text-sm [&_b]:font-medium [&_b]:text-text-primary">
        <span>
          {zh ? '已用' : 'Elapsed'}
          <b>{elapsed.replace(/^00:/, '')}</b>
        </span>
        <span>
          {zh ? '预计剩余' : 'Remaining'}
          <b>{remaining(eta, zh)}</b>
        </span>
      </div>
    </div>
  );
}

function Trend({ values, live }: { values: number[]; live: boolean }) {
  const id = useId();
  const low = Math.min(...values),
    high = Math.max(...values);
  const ys = values.map((v) => (high === low ? 57 : 105 - (95 * (v - low)) / (high - low)));
  const dx = 195 / Math.max(1, ys.length - 1);
  // Harmonic tangents flatten at extrema so the cubic cannot invent a peak between steps.
  const slopes = ys.slice(1).map((y, i) => y - ys[i]);
  const tangent = ys.map((_, i) => {
    const a = slopes[i - 1] ?? slopes[0],
      b = slopes[i] ?? a;
    return a * b > 0 ? (2 * a * b) / (a + b) : 0;
  });
  const line =
    ys.length > 1
      ? 'M5,' +
        ys[0] +
        slopes
          .map((_, i) => {
            const x = 5 + i * dx;
            return (
              'C' +
              [
                x + dx / 3,
                ys[i] + tangent[i] / 3,
                x + (2 * dx) / 3,
                ys[i + 1] - tangent[i + 1] / 3,
                x + dx,
                ys[i + 1],
              ].join(',')
            );
          })
          .join('')
      : '';
  return (
    <svg
      aria-hidden="true"
      viewBox="0 0 207 114"
      className="w-full max-h-[114px] overflow-visible"
      preserveAspectRatio="none"
    >
      {[19.5, 57.5, 95.5].map((y) => (
        <line
          key={y}
          x1="5"
          x2="200"
          y1={y}
          y2={y}
          stroke="currentColor"
          strokeOpacity=".079"
          strokeWidth=".85"
          className="text-text-primary"
        />
      ))}
      {line && (
        <>
          <defs>
            <linearGradient id={id} gradientUnits="userSpaceOnUse" x1="0" x2="0" y1={Math.min(...ys)} y2="114">
              <stop stopColor="currentColor" stopOpacity=".15" />
              <stop offset="1" stopColor="currentColor" stopOpacity="0" />
            </linearGradient>
          </defs>
          <path d={line + 'L200,114H5Z'} fill={`url(#${id})`} />
          <path
            d={line}
            fill="none"
            stroke="currentColor"
            strokeWidth="2.1"
            strokeLinecap="round"
            vectorEffect="non-scaling-stroke"
          />
        </>
      )}
      {ys.length > 0 && (live || !line) && (
        <g transform={`translate(200 ${ys.at(-1)})`} fill="currentColor">
          {live && <circle r="6.4" fillOpacity=".2" className="motion-safe:animate-pulse" />}
          <circle
            r="3.5"
            stroke="white"
            strokeOpacity=".55"
            className={live ? 'drop-shadow-[0_0_4px_currentColor]' : ''}
          />
        </g>
      )}
    </svg>
  );
}

export function JobCurves({ job }: { job: SampledJob }) {
  const zh = useIntl().locale.startsWith('zh');
  const samples = job.status === 'queued' || job.status === 'preparing' ? [] : (job.samples ?? []);
  const last = samples.at(-1);
  const [mantissa, exponent] = (last?.residual ?? 0).toExponential(1).split('e');
  // Plot zero one decade below the smallest positive value without flattening the other steps.
  const smallest = Math.min(...samples.map((s) => s.residual || Infinity));
  const floor = Number.isFinite(smallest) ? Math.log10(smallest) - 1 : 0;
  const metrics = [
    {
      title: zh ? '时间步长 Δt' : 'Time step Δt',
      Icon: Activity,
      color: 'text-[#168c79] dark:text-[#5ce1c4]',
      value: last && (
        <>
          {Number((last.dt * 1000).toPrecision(3))} <small>ms</small>
        </>
      ),
      values: samples.map((s) => s.dt),
    },
    {
      title: zh ? '求解迭代' : 'Iterations',
      Icon: ChartNoAxesColumn,
      color: 'text-[#bf691d] dark:text-[#ffb878]',
      value: last && (
        <>
          {last.iterations} {zh && <small>次</small>}
        </>
      ),
      values: samples.map((s) => s.iterations),
    },
    {
      title: zh ? '收敛残差' : 'Residual',
      Icon: TrendingDown,
      color: 'text-[#207ac7] dark:text-[#59b4ff]',
      value: last?.residual ? (
        <>
          {mantissa}×10<sup>{Number(exponent)}</sup>
        </>
      ) : (
        last?.residual
      ),
      values: samples.map((s) => (s.residual ? Math.log10(s.residual) : floor)),
    },
  ];
  return (
    <aside className="@container grid grid-cols-3 items-center gap-[5%] pr-2 tabular-nums @[840px]:pl-[15px]">
      {metrics.map(({ title, Icon, color, value, values }) => (
        <section
          key={title}
          className={`flex h-[clamp(140px,30cqi,206px)] min-w-0 flex-col justify-between ${last ? color : 'text-text-tertiary'}`}
        >
          <div>
            <span className="flex items-center gap-1.5 text-sm font-medium">
              <Icon size={17} strokeWidth={2.4} />
              <span className="text-text-secondary">{title}</span>
            </span>
            <b
              className={`mt-1 block text-[clamp(16px,4.7cqi,33px)] leading-[1.55] tracking-[-0.03em] [&_small]:text-[.62em] [&_small]:font-normal [&_small]:text-text-secondary [&_sup]:text-[.62em] ${last ? 'font-semibold text-text-primary' : 'font-normal'}`}
            >
              {value ?? '—'}
            </b>
          </div>
          <Trend values={values} live={job.status === 'running'} />
        </section>
      ))}
    </aside>
  );
}
