import { useCallback, useEffect, useState } from 'react';
import { Button } from '../ui/button';
import { AppSelect } from '../ui/AppSelect';
import PrivacyInfoModal from './PrivacyInfoModal';
import { PartiCraftLogo } from '../PartiCraftLogo';
import { getRendererAppVersionTag } from '../../utils/appVersion';
import { defineMessages, useIntl } from '../../i18n';
import type {
  EnvironmentReport,
  GpuRenderPreferences,
  GpuRenderState,
  GraphicsBackend,
  RenderQualityPreset,
} from '../../compute/types';
import { useCudaSetup } from '../../compute/useCudaSetup';
import { CudaSetupProgress } from '../settings/compute/CudaSetupProgress';
import { BACKEND_OPTIONS, PRESET_OPTIONS, gpuRenderMessages } from '../settings/compute/gpuRenderMessages';

const LOCAL_PROVIDER = 'local';

const i18n = defineMessages({
  localModelReady: {
    id: 'onboardingSuccess.localModelReady',
    defaultMessage: 'Local model ready',
  },
  connectedTo: {
    id: 'onboardingSuccess.connectedTo',
    defaultMessage: 'Connected to {providerName}',
  },
  aiSkippedChecking: {
    id: 'onboardingSuccess.aiSkippedChecking',
    defaultMessage: 'AI setup skipped — checking computing environment',
  },
  privacyTitle: {
    id: 'onboardingSuccess.privacyTitle',
    defaultMessage: 'Privacy',
  },
  privacyDescription: {
    id: 'onboardingSuccess.privacyDescription',
    defaultMessage: 'Share anonymous feature counts and timing metrics to help improve PartiCraft.',
  },
  learnMore: {
    id: 'onboardingSuccess.learnMore',
    defaultMessage: 'Learn more',
  },
  shareUsageData: {
    id: 'onboardingSuccess.shareUsageData',
    defaultMessage: 'Share anonymous usage data',
  },
  getStarted: {
    id: 'onboardingSuccess.getStarted',
    defaultMessage: 'Get Started',
  },
  continue: { id: 'onboardingSuccess.continue', defaultMessage: 'Continue' },
  environmentReady: {
    id: 'onboardingSuccess.environmentReady',
    defaultMessage: 'Computing environment is ready',
  },
  environmentLimited: {
    id: 'onboardingSuccess.environmentLimited',
    defaultMessage: 'Computing environment has limited functionality',
  },
  environmentUnavailable: {
    id: 'onboardingSuccess.environmentUnavailable',
    defaultMessage: 'Computing environment is unavailable',
  },
  checking: {
    id: 'onboardingSuccess.checking',
    defaultMessage: 'Checking the computing environment…',
  },
  checkFailed: {
    id: 'onboardingSuccess.checkFailed',
    defaultMessage: 'Could not finish the environment check.',
  },
  environmentBlocked: {
    id: 'onboardingSuccess.environmentBlocked',
    defaultMessage: 'Check the 3D viewport, result reader, and available storage, then try again.',
  },
  recheck: { id: 'onboardingSuccess.recheck', defaultMessage: 'Check again' },
  cudaMissing: {
    id: 'onboardingSuccess.cudaMissing',
    defaultMessage:
      'Local GPU simulation uses the shared CUDA 12 runtime (~1.6 GB). Download now or install on demand later.',
  },
  cudaUnsupported: {
    id: 'onboardingSuccess.cudaUnsupported',
    defaultMessage: 'CUDA requires a compatible NVIDIA GPU. You can continue using other features.',
  },
  cudaDriver: {
    id: 'onboardingSuccess.cudaDriver',
    defaultMessage:
      'The NVIDIA driver is missing or unavailable. You can continue using other features.',
  },
  cudaDriverOutdated: {
    id: 'onboardingSuccess.cudaDriverOutdated',
    defaultMessage:
      'The NVIDIA driver is too old for CUDA 12.x. Update the driver to enable local CUDA, or continue with CPU/remote compute.',
  },
  lowDiskWarning: {
    id: 'onboardingSuccess.lowDiskWarning',
    defaultMessage:
      'Available disk space is below 2 GiB. Free up disk space before running large simulations or CUDA setup.',
  },
  cudaCheckFailed: {
    id: 'onboardingSuccess.cudaCheckFailed',
    defaultMessage: 'CUDA availability could not be verified.',
  },
  cudaSetup: {
    id: 'onboardingSuccess.cudaSetup',
    defaultMessage: 'Download local CUDA runtime (auto-select mirror)',
  },
  skipCudaAndEnter: {
    id: 'onboardingSuccess.skipCudaAndEnter',
    defaultMessage: 'Skip for now, enter workspace',
  },
  cudaBackground: {
    id: 'onboardingSuccess.cudaBackground',
    defaultMessage:
      'You can continue to the workspace. Follow setup in Settings → Computing environment.',
  },
  cudaSetupFailed: {
    id: 'onboardingSuccess.cudaSetupFailed',
    defaultMessage: 'CUDA setup failed. Retry or continue using other features.',
  },
});

const cudaDetails = {
  ready: undefined,
  missing: i18n.cudaMissing,
  unsupported: i18n.cudaUnsupported,
  'driver-unavailable': i18n.cudaDriver,
  'driver-outdated': i18n.cudaDriverOutdated,
  'runtime-error': i18n.cudaMissing,
  'check-failed': i18n.cudaCheckFailed,
};

const DEFAULT_GPU_STATE: GpuRenderState = {
  graphicsBackend: 'auto',
  renderQualityPreset: 'auto',
  preferHighPerformanceGpu: true,
  activeGraphicsBackend: 'auto',
  restartRequired: false,
};

interface OnboardingSuccessProps {
  providerName: string;
  subscription?: boolean;
  skippedAi?: boolean;
  onFinish: (telemetryEnabled: boolean) => Promise<void>;
}

export default function OnboardingSuccess({
  providerName,
  subscription,
  skippedAi = false,
  onFinish,
}: OnboardingSuccessProps) {
  const intl = useIntl();
  const [showPrivacyInfo, setShowPrivacyInfo] = useState(false);
  const [telemetryOptIn, setTelemetryOptIn] = useState(true);
  const [report, setReport] = useState<EnvironmentReport>();
  const [gpuState, setGpuState] = useState<GpuRenderState>(DEFAULT_GPU_STATE);
  const [savingGpu, setSavingGpu] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [checkFailed, setCheckFailed] = useState(false);
  const [finishing, setFinishing] = useState(false);
  const setup = useCudaSetup();
  const task = setup.task;
  const progress =
    task && (task.state === 'running' || task.state === 'pausing' || task.state === 'paused');
  const completedTask = task?.state === 'completed' ? task.id : undefined;
  const viewportReady = report?.graphics === 'hardware' || report?.graphics === 'software';
  const lowDiskWarning =
    report !== undefined &&
    Number.isFinite(report.freeDiskBytes) &&
    report.freeDiskBytes > 0 &&
    report.freeDiskBytes < 2 * 1024 ** 3;
  const baseReady =
    report?.results === 'ready' &&
    Number.isFinite(report.freeDiskBytes) &&
    report.freeDiskBytes > 0;
  const canContinue =
    baseReady &&
    (viewportReady ||
      report?.precisionCadReady ||
      report?.graphics === 'unavailable' ||
      report?.graphics === 'unchecked');
  const canSetUpCuda = report?.cuda === 'missing' || report?.cuda === 'runtime-error';
  const canRecheck =
    checkFailed ||
    (report &&
      (!canContinue ||
        report.cuda === 'driver-unavailable' ||
        report.cuda === 'driver-outdated' ||
        report.cuda === 'check-failed'));
  const environmentSummary = report
    ? canContinue
      ? viewportReady && report.cuda === 'ready' && !lowDiskWarning
        ? i18n.environmentReady
        : i18n.environmentLimited
      : i18n.environmentUnavailable
    : checkFailed
      ? i18n.checkFailed
      : i18n.checking;
  const detail = progress
    ? i18n.cudaBackground
    : setup.actionError || task?.state === 'failed'
      ? i18n.cudaSetupFailed
      : report && !canContinue
        ? i18n.environmentBlocked
        : lowDiskWarning
          ? i18n.lowDiskWarning
          : report && cudaDetails[report.cuda];

  const recheck = () => {
    setReport(undefined);
    setCheckFailed(false);
    setAttempt((value) => value + 1);
  };

  useEffect(() => {
    let current = true;
    async function check() {
      try {
        const [value, initialGpu] = await Promise.all([
          window.electron?.compute?.checkEnvironment?.(),
          window.electron?.compute?.getGpuRenderState?.().catch(() => undefined),
        ]);
        if (!current) return;
        if (value) {
          setCheckFailed(false);
          setReport(value);
          if (initialGpu) {
            setGpuState(initialGpu);
          } else if (value.gpuRenderState) {
            setGpuState(value.gpuRenderState);
          }
        } else {
          setCheckFailed(true);
        }
      } catch {
        if (current) setCheckFailed(true);
      }
    }
    void check();
    return () => {
      current = false;
    };
  }, [attempt, completedTask]);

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

  const adapters = report?.gpuAdapters ?? [];

  return (
    <div className="h-full w-full bg-background-default overflow-hidden">
      <div className="h-full overflow-y-auto">
        <div className="flex min-h-full flex-col items-center justify-center p-4">
          <div className="max-w-lg w-full mx-auto text-center">
            <div className="mb-6 flex flex-col items-center gap-5">
              <div className="flex items-center justify-center gap-2.5">
                <PartiCraftLogo className="h-9 w-auto object-contain" />
                <span
                  data-testid="onboarding-app-version"
                  className="select-none border-l border-border-primary pl-2.5 font-mono text-xs leading-none tabular-nums text-text-tertiary"
                >
                  {getRendererAppVersionTag()}
                </span>
              </div>
              {skippedAi ? (
                <h2 className="text-base text-text-muted">
                  {intl.formatMessage(i18n.aiSkippedChecking)}
                </h2>
              ) : (
                <h2 className="flex items-center justify-center gap-2 text-lg text-text-default">
                  <svg
                    aria-hidden="true"
                    className="size-4 shrink-0 text-green-500"
                    fill="none"
                    stroke="currentColor"
                    viewBox="0 0 24 24"
                  >
                    <path
                      strokeLinecap="round"
                      strokeLinejoin="round"
                      strokeWidth={2}
                      d="M5 13l4 4L19 7"
                    />
                  </svg>
                  {providerName === LOCAL_PROVIDER
                    ? intl.formatMessage(i18n.localModelReady)
                    : intl.formatMessage(i18n.connectedTo, { providerName })}
                </h2>
              )}
            </div>

            <section className="w-full p-4 border rounded-xl text-left mb-4 text-sm">
              <div className="flex items-center justify-between gap-2">
                <h3 className="font-medium text-text-default" aria-live="polite">
                  <span className={environmentSummary === i18n.checking ? 'pc-text-shimmer' : undefined}>
                    {intl.formatMessage(environmentSummary)}
                  </span>
                </h3>
                {!finishing && !progress && canRecheck && (
                  <Button size="sm" variant="ghost" onClick={recheck}>
                    {intl.formatMessage(i18n.recheck)}
                  </Button>
                )}
              </div>
              {progress && (
                <div className="mt-3">
                  <CudaSetupProgress task={task} />
                </div>
              )}
              {detail && (
                <p role="status" className="mt-2 text-text-muted">
                  {intl.formatMessage(detail)}
                </p>
              )}
              {canContinue && canSetUpCuda && setup.canStart && !progress && (
                <div className="mt-3 flex flex-wrap items-center gap-2">
                  <Button
                    size="sm"
                    variant="default"
                    data-testid="onboarding-cuda-download"
                    disabled={finishing || setup.sending}
                    onClick={setup.start}
                  >
                    {intl.formatMessage(i18n.cudaSetup)}
                  </Button>
                </div>
              )}

              {report && (
                <div className="mt-4 space-y-3 border-t border-border-primary pt-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="text-xs font-medium text-text-default">
                      {intl.formatMessage(gpuRenderMessages.gpuSectionTitle)}
                    </span>
                    {gpuState.restartRequired && (
                      <span className="rounded-[2px] border border-border-primary px-2 py-0.5 text-xs text-text-muted">
                        {intl.formatMessage(gpuRenderMessages.restartRequiredBadge)}
                      </span>
                    )}
                  </div>

                  {adapters.length > 0 && (
                    <div className="flex flex-wrap gap-1.5">
                      {adapters.map((adapter) => (
                        <span
                          key={`${adapter.vendorName}-${adapter.name}`}
                          className="inline-flex items-center gap-1 rounded-md border border-border-primary bg-background-secondary px-2 py-0.5 text-xs text-text-default"
                        >
                          <span className="font-medium">
                            {adapter.isSoftware
                              ? intl.formatMessage(gpuRenderMessages.gpuSoftware)
                              : adapter.vendorName}
                          </span>
                          <span className="text-text-muted truncate max-w-[200px]">
                            {adapter.name}
                          </span>
                        </span>
                      ))}
                    </div>
                  )}

                  <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
                    <div className="space-y-1">
                      <label
                        htmlFor="pc-onboarding-graphics-backend"
                        className="block text-xs text-text-muted"
                      >
                        {intl.formatMessage(gpuRenderMessages.graphicsBackendLabel)}
                      </label>
                      <AppSelect
                        id="pc-onboarding-graphics-backend"
                        size="sm"
                        value={gpuState.graphicsBackend}
                        disabled={finishing || savingGpu}
                        onValueChange={(value) =>
                          void updateGpuConfig({
                            graphicsBackend: value as GraphicsBackend,
                          })
                        }
                        options={BACKEND_OPTIONS.map((option) => ({
                          value: option.value,
                          label: intl.formatMessage(option.message),
                        }))}
                      />
                    </div>

                    <div className="space-y-1">
                      <label
                        htmlFor="pc-onboarding-render-preset"
                        className="block text-xs text-text-muted"
                      >
                        {intl.formatMessage(gpuRenderMessages.renderQualityLabel)}
                      </label>
                      <AppSelect
                        id="pc-onboarding-render-preset"
                        size="sm"
                        value={gpuState.renderQualityPreset}
                        disabled={finishing || savingGpu}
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
                  </div>

                  {gpuState.restartRequired && window.electron?.compute?.relaunchApp && (
                    <div className="flex justify-end">
                      <Button
                        size="sm"
                        variant="secondary"
                        disabled={finishing}
                        onClick={() => void window.electron?.compute?.relaunchApp?.()}
                      >
                        {intl.formatMessage(gpuRenderMessages.restartNow)}
                      </Button>
                    </div>
                  )}
                </div>
              )}
            </section>

            <div className="w-full p-4 bg-transparent border rounded-xl text-left mb-6">
              <h3 className="font-medium text-text-default text-sm mb-1">
                {intl.formatMessage(i18n.privacyTitle)}
              </h3>
              <p className="text-text-muted text-sm">
                {intl.formatMessage(i18n.privacyDescription)}{' '}
                <button
                  onClick={() => setShowPrivacyInfo(true)}
                  className="text-blue-600 dark:text-blue-400 hover:underline"
                >
                  {intl.formatMessage(i18n.learnMore)}
                </button>
              </p>
              <label className="mt-3 flex items-center gap-2 cursor-pointer">
                <input
                  type="checkbox"
                  checked={telemetryOptIn}
                  onChange={(e) => setTelemetryOptIn(e.target.checked)}
                  className="rounded"
                />
                <span className="text-text-muted text-sm">
                  {intl.formatMessage(i18n.shareUsageData)}
                </span>
              </label>
            </div>

            <Button
              variant={canContinue && canSetUpCuda && setup.canStart && !progress ? 'outline' : 'default'}
              disabled={!canContinue || finishing}
              data-testid="onboarding-enter-workspace"
              onClick={async () => {
                setFinishing(true);
                try {
                  await onFinish(telemetryOptIn);
                } finally {
                  setFinishing(false);
                }
              }}
              className="w-full"
            >
              {intl.formatMessage(
                canContinue && canSetUpCuda && setup.canStart && !progress
                  ? i18n.skipCudaAndEnter
                  : subscription
                    ? i18n.continue
                    : i18n.getStarted
              )}
            </Button>
          </div>
        </div>
      </div>

      <PrivacyInfoModal isOpen={showPrivacyInfo} onClose={() => setShowPrivacyInfo(false)} />
    </div>
  );
}
