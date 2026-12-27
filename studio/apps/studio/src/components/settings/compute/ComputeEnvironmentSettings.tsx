import { useCallback, useEffect, useState } from 'react';
import type {
  EnvironmentReport,
  GpuRenderPreferences,
  GpuRenderState,
  GraphicsBackend,
  RenderQualityPreset,
} from '../../../compute/types';
import { useCudaSetup } from '../../../compute/useCudaSetup';
import { defineMessages, useIntl } from '../../../i18n';
import { Button } from '../../ui/button';
import { Switch } from '../../ui/switch';
import { AppSelect } from '../../ui/AppSelect';
import { PartiCraftLogo } from '../../PartiCraftLogo';
import { CudaSetupProgress } from './CudaSetupProgress';
import { BACKEND_OPTIONS, PRESET_OPTIONS, gpuRenderMessages } from './gpuRenderMessages';

const messages = defineMessages({
  title: { id: 'computeEnvironment.cuda', defaultMessage: 'CUDA runtime' },
  check: { id: 'computeEnvironment.check', defaultMessage: 'Check versions' },
  checking: { id: 'computeEnvironment.checking', defaultMessage: 'Checking CUDA…' },
  ready: { id: 'computeEnvironment.ready', defaultMessage: 'Ready' },
  missing: {
    id: 'computeEnvironment.missing',
    defaultMessage:
      'Local CUDA 12 runtime (~1.57 GB) is not downloaded. Auto-selects the fastest mirror and is shared across versions.',
  },
  unsupported: {
    id: 'computeEnvironment.unsupported',
    defaultMessage: 'A compatible NVIDIA GPU is required for CUDA.',
  },
  driver: { id: 'computeEnvironment.driver', defaultMessage: 'The NVIDIA driver is unavailable.' },
  failedCheck: {
    id: 'computeEnvironment.failedCheck',
    defaultMessage: 'CUDA availability could not be verified.',
  },
  failedSetup: {
    id: 'computeEnvironment.failedSetup',
    defaultMessage: 'CUDA setup failed. You can retry.',
  },
  setup: { id: 'computeEnvironment.setup', defaultMessage: 'Set up CUDA' },
  reconfigure: { id: 'computeEnvironment.reconfigure', defaultMessage: 'Reconfigure CUDA' },
  pause: { id: 'computeEnvironment.pause', defaultMessage: 'Pause setup' },
  resume: { id: 'computeEnvironment.resume', defaultMessage: 'Resume setup' },
  driverCuda: {
    id: 'computeEnvironment.driverCuda',
    defaultMessage: 'CUDA supported by the driver',
  },
  runtime: { id: 'computeEnvironment.runtime', defaultMessage: 'CUDA runtime' },
  compiler: { id: 'computeEnvironment.compiler', defaultMessage: 'CUDA compiler (NVRTC)' },
  driverOutdated: {
    id: 'computeEnvironment.driverOutdated',
    defaultMessage:
      'NVIDIA driver is too old for CUDA 12.x. Please update the NVIDIA driver (R525+) and recheck.',
  },
});

const statusMessages = {
  ready: messages.ready,
  missing: messages.missing,
  unsupported: messages.unsupported,
  'driver-unavailable': messages.driver,
  'driver-outdated': messages.driverOutdated,
  'runtime-error': messages.failedCheck,
  'check-failed': messages.failedCheck,
};

const DEFAULT_GPU_STATE: GpuRenderState = {
  graphicsBackend: 'auto',
  renderQualityPreset: 'auto',
  preferHighPerformanceGpu: true,
  activeGraphicsBackend: 'auto',
  restartRequired: false,
};

export function ComputeEnvironmentSettings() {
  const intl = useIntl();
  const setup = useCudaSetup();
  const [report, setReport] = useState<EnvironmentReport>();
  const [gpuState, setGpuState] = useState<GpuRenderState>(DEFAULT_GPU_STATE);
  const [savingGpu, setSavingGpu] = useState(false);
  const [checking, setChecking] = useState(true);
  const [attempt, setAttempt] = useState(0);
  const task = setup.task;
  const active = task?.state === 'running' || task?.state === 'pausing';
  const paused = task?.state === 'paused';
  const endOfTask = task?.state === 'completed' || task?.state === 'failed' ? task.id : undefined;

  useEffect(() => {
    let alive = true;
    setChecking(true);
    void (async () => {
      const [next, initialGpu] = await Promise.all([
        window.electron?.compute?.checkEnvironment?.().catch(() => undefined),
        window.electron?.compute?.getGpuRenderState?.().catch(() => undefined),
      ]);
      if (!alive) return;
      setReport(next);
      if (initialGpu) {
        setGpuState(initialGpu);
      } else if (next?.gpuRenderState) {
        setGpuState(next.gpuRenderState);
      }
      setChecking(false);
    })();
    return () => {
      alive = false;
    };
  }, [attempt, endOfTask]);

  useEffect(() => {
    const unsubscribe = window.electron?.compute?.onGpuRenderSettingsChanged?.((nextState) => {
      setGpuState(nextState);
    });
    return () => unsubscribe?.();
  }, []);

  const updateGpuConfig = useCallback(async (patch: Partial<GpuRenderPreferences>) => {
    setGpuState((prev) => {
      const merged = { ...prev, ...patch };
      return {
        ...merged,
        restartRequired: merged.graphicsBackend !== prev.activeGraphicsBackend,
      };
    });
    const configure = window.electron?.compute?.configureGpuRendering;
    if (!configure) return;
    setSavingGpu(true);
    try {
      const next = await configure(patch);
      if (next) setGpuState(next);
    } finally {
      setSavingGpu(false);
    }
  }, []);

  const status = checking
    ? messages.checking
    : report
      ? statusMessages[report.cuda]
      : messages.failedCheck;
  const canConfigure =
    report?.cuda === 'ready' || report?.cuda === 'missing' || report?.cuda === 'runtime-error';
  const ready = !checking && report?.cuda === 'ready';
  const versions = [
    {
      key: 'driver',
      label: intl.formatMessage(messages.driverCuda),
      value: report?.cudaVersions?.driverCuda,
    },
    {
      key: 'runtime',
      label: intl.formatMessage(messages.runtime),
      value: report?.cudaVersions?.runtime,
    },
    {
      key: 'compiler',
      label: intl.formatMessage(messages.compiler),
      value: report?.cudaVersions?.compiler,
    },
    { key: 'cupy', label: 'CuPy', value: report?.cudaVersions?.cupy },
  ].filter(({ value }) => value);

  const adapters = report?.gpuAdapters ?? [];
  const webglSummary = report?.graphicsDetails?.webgl2 ?? report?.graphics ?? 'unchecked';
  const viewportHealthy = report?.graphics === 'hardware' || report?.graphics === 'software';

  return (
    <div className="max-w-2xl space-y-6">
      <section className="overflow-hidden rounded-2xl border border-border-primary bg-background-primary">
        <header className="flex flex-wrap items-center justify-between gap-x-6 gap-y-5 border-b border-border-primary bg-background-secondary px-6 py-5">
          <PartiCraftLogo className="h-6 w-auto object-contain" />
          <Button
            size="sm"
            variant="secondary"
            disabled={checking}
            onClick={() => setAttempt((value) => value + 1)}
          >
            {intl.formatMessage(messages.check)}
          </Button>
        </header>

        <div className="space-y-5 p-6">
          <div>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h2 className="text-base font-semibold">
                {intl.formatMessage(gpuRenderMessages.gpuSectionTitle)}
              </h2>
              {gpuState.restartRequired && (
                <span className="rounded-full border border-border-primary bg-background-secondary px-2.5 py-0.5 text-xs font-medium text-text-primary">
                  {intl.formatMessage(gpuRenderMessages.restartRequiredBadge)}
                </span>
              )}
            </div>
          </div>

          <div className="space-y-2 rounded-xl border border-border-primary bg-background-secondary/60 p-4">
            <div className="flex items-center justify-between text-xs font-medium text-text-secondary">
              <span>{intl.formatMessage(gpuRenderMessages.detectedGpus)}</span>
              <span className="flex items-center gap-1.5 tabular-nums">
                <span
                  aria-hidden="true"
                  className={`size-1.5 rounded-full ${viewportHealthy ? 'bg-background-success' : 'bg-text-tertiary'}`}
                />
                {intl.formatMessage(gpuRenderMessages.webglStatus)}: {webglSummary}
              </span>
            </div>
            {adapters.length > 0 ? (
              <ul className="space-y-1.5 text-sm">
                {adapters.map((adapter) => (
                  <li
                    key={`${adapter.vendorName}-${adapter.name}`}
                    className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-border-primary bg-background-primary px-3 py-2"
                  >
                    <div className="min-w-0">
                      <div className="truncate font-medium text-text-primary">{adapter.name}</div>
                      {(adapter.driverVersion || adapter.memoryMB) && (
                        <div className="text-xs text-text-tertiary tabular-nums">
                          {adapter.driverVersion ? `Driver ${adapter.driverVersion}` : ''}
                          {adapter.driverVersion && adapter.memoryMB ? ' · ' : ''}
                          {adapter.memoryMB ? `${Math.round(adapter.memoryMB)} MB` : ''}
                        </div>
                      )}
                    </div>
                    <div className="flex items-center gap-1.5 text-xs">
                      <span className="rounded-md border border-border-primary bg-background-secondary px-2 py-0.5 font-medium text-text-secondary">
                        {adapter.isSoftware
                          ? intl.formatMessage(gpuRenderMessages.gpuSoftware)
                          : adapter.vendorName}
                      </span>
                      {adapter.active && (
                        <span className="rounded-md bg-background-success/15 px-2 py-0.5 font-medium text-text-primary">
                          {intl.formatMessage(gpuRenderMessages.gpuActive)}
                        </span>
                      )}
                    </div>
                  </li>
                ))}
              </ul>
            ) : (
              <p className="text-xs text-text-secondary">
                {intl.formatMessage(gpuRenderMessages.noGpuDetected)}
              </p>
            )}
          </div>

          <div className="space-y-4">
            <div className="grid gap-1.5 sm:grid-cols-[minmax(0,1fr)_240px] sm:items-center">
              <div>
                <label
                  htmlFor="pc-settings-graphics-backend"
                  className="text-sm font-medium text-text-primary"
                >
                  {intl.formatMessage(gpuRenderMessages.graphicsBackendLabel)}
                </label>
                <p className="text-xs text-text-secondary">
                  {intl.formatMessage(gpuRenderMessages.graphicsBackendHint, {
                    active: gpuState.activeGraphicsBackend,
                  })}
                </p>
              </div>
              <AppSelect
                id="pc-settings-graphics-backend"
                size="md"
                value={gpuState.graphicsBackend}
                disabled={savingGpu}
                onValueChange={(value) =>
                  void updateGpuConfig({ graphicsBackend: value as GraphicsBackend })
                }
                options={BACKEND_OPTIONS.map((option) => ({
                  value: option.value,
                  label: intl.formatMessage(option.message),
                }))}
              />
            </div>

            {gpuState.restartRequired && window.electron?.compute?.relaunchApp && (
              <div className="flex flex-wrap items-center justify-end gap-2">
                <Button
                  size="sm"
                  variant="secondary"
                  onClick={() => void window.electron?.compute?.relaunchApp?.()}
                >
                  {intl.formatMessage(gpuRenderMessages.restartNow)}
                </Button>
              </div>
            )}

            <div className="grid gap-1.5 sm:grid-cols-[minmax(0,1fr)_240px] sm:items-center">
              <div>
                <label
                  htmlFor="pc-settings-render-preset"
                  className="text-sm font-medium text-text-primary"
                >
                  {intl.formatMessage(gpuRenderMessages.renderQualityLabel)}
                </label>
                <p className="text-xs text-text-secondary">
                  {intl.formatMessage(gpuRenderMessages.renderQualityHint)}
                </p>
              </div>
              <AppSelect
                id="pc-settings-render-preset"
                size="md"
                value={gpuState.renderQualityPreset}
                disabled={savingGpu}
                onValueChange={(value) =>
                  void updateGpuConfig({
                    renderQualityPreset: value as RenderQualityPreset,
                  })
                }
                options={PRESET_OPTIONS.map((option) => ({
                  value: option.value,
                  label: intl.formatMessage(option.message),
                }))}
              />
            </div>

            <div className="flex items-center justify-between gap-4 border-t border-border-primary pt-3">
              <div>
                <label
                  htmlFor="pc-settings-prefer-high-perf-gpu"
                  className="text-sm font-medium text-text-primary"
                >
                  {intl.formatMessage(gpuRenderMessages.preferHighPerfLabel)}
                </label>
                <p className="text-xs text-text-secondary">
                  {intl.formatMessage(gpuRenderMessages.preferHighPerfHint)}
                </p>
              </div>
              <Switch
                id="pc-settings-prefer-high-perf-gpu"
                variant="mono"
                checked={gpuState.preferHighPerformanceGpu}
                disabled={savingGpu}
                onCheckedChange={(checked) =>
                  void updateGpuConfig({ preferHighPerformanceGpu: checked })
                }
              />
            </div>
          </div>
        </div>
      </section>

      <section className="overflow-hidden rounded-2xl border border-border-primary bg-background-primary">
        <div className="space-y-5 p-6">
          <div>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h2 className="text-base font-semibold">{intl.formatMessage(messages.title)}</h2>
              {report?.solver && (
                <span className="text-xs text-text-secondary">
                  {intl.formatMessage(gpuRenderMessages.solverStatusLabel)}: {report.solver}
                </span>
              )}
            </div>
            <p className="mt-2 flex items-start gap-2 text-sm text-text-secondary" role="status">
              <span
                aria-hidden="true"
                className={`mt-1.5 size-1.5 shrink-0 rounded-full ${ready ? 'bg-background-success' : 'bg-text-tertiary'}`}
              />
              {intl.formatMessage(status)}
            </p>
            {report?.cuda === 'unsupported' && (
              <p className="mt-2 rounded-lg border border-border-primary bg-background-secondary px-3 py-2 text-xs text-text-secondary">
                {intl.formatMessage(gpuRenderMessages.nonNvidiaComputeNote)}
              </p>
            )}
          </div>
          {task && (active || paused) && (
            <div className="rounded-xl border border-border-primary bg-background-secondary p-4">
              <CudaSetupProgress task={task} />
            </div>
          )}
          {versions.length > 0 && (
            <dl className="grid divide-y divide-border-primary border-y border-border-primary text-sm">
              {versions.map(({ key, label, value }) => (
                <div key={key} className="grid grid-cols-[minmax(0,1fr)_auto] gap-x-4 py-2.5">
                  <dt className="text-text-secondary">{label}</dt>
                  <dd className="text-right font-medium tabular-nums">{value}</dd>
                </div>
              ))}
            </dl>
          )}
          {(setup.actionError || task?.state === 'failed') && (
            <p role="status" className="text-sm text-text-danger">
              {intl.formatMessage(messages.failedSetup)}
            </p>
          )}
          {active && (
            <Button
              size="sm"
              variant="secondary"
              disabled={setup.sending || task.state === 'pausing'}
              onClick={setup.pause}
            >
              {intl.formatMessage(messages.pause)}
            </Button>
          )}
          {!active && setup.canStart && canConfigure && (
            <Button size="sm" disabled={setup.sending} onClick={setup.start}>
              {intl.formatMessage(
                paused
                  ? messages.resume
                  : report?.cuda === 'ready'
                    ? messages.reconfigure
                    : messages.setup
              )}
            </Button>
          )}
        </div>
      </section>
    </div>
  );
}
