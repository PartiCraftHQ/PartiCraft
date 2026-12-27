import type { CudaSetupTask } from '../../../compute/types';
import { defineMessages, useIntl } from '../../../i18n';
import { hasRunningEllipsis } from '../../../utils';

const messages = defineMessages({
  checking: { id: 'cudaSetup.checking', defaultMessage: 'Benchmarking mirrors & checking GPU…' },
  downloading: { id: 'cudaSetup.downloading', defaultMessage: 'Downloading CUDA 12 runtime…' },
  installing: { id: 'cudaSetup.installing', defaultMessage: 'Unpacking CUDA 12 libraries…' },
  verifying: {
    id: 'cudaSetup.verifying',
    defaultMessage: 'Running 6-operator GPU self-check (NVRTC / cuBLAS / cuSPARSE / cuSOLVER / cuFFT / Thrust)…',
  },
  pausing: { id: 'cudaSetup.pausing', defaultMessage: 'Pausing CUDA setup…' },
  paused: { id: 'cudaSetup.paused', defaultMessage: 'CUDA setup paused' },
  downloaded: { id: 'cudaSetup.downloaded', defaultMessage: '{downloaded} / {total} MB' },
  progress: { id: 'cudaSetup.progress', defaultMessage: 'CUDA setup progress' },
  activeMirror: { id: 'cudaSetup.activeMirror', defaultMessage: 'Mirror: {mirror}' },
  mirrorAliyun: { id: 'cudaSetup.mirrorAliyun', defaultMessage: 'Aliyun mirror' },
  mirrorTencent: { id: 'cudaSetup.mirrorTencent', defaultMessage: 'Tencent Cloud mirror' },
  mirrorTsinghua: { id: 'cudaSetup.mirrorTsinghua', defaultMessage: 'Tsinghua TUNA mirror' },
  mirrorPypi: { id: 'cudaSetup.mirrorPypi', defaultMessage: 'PyPI Global' },
  mirrorOffline: { id: 'cudaSetup.mirrorOffline', defaultMessage: 'Local offline cache' },
  verifyChecklist: {
    id: 'cudaSetup.verifyChecklist',
    defaultMessage: '6-op GPU check: NVRTC · cuBLAS · cuSPARSE · cuSOLVER · cuFFT · Thrust',
  },
});

const MIRROR_MESSAGES: Record<string, (typeof messages)[keyof typeof messages]> = {
  'aliyun-cn': messages.mirrorAliyun,
  'tencent-cn': messages.mirrorTencent,
  'tsinghua-cn': messages.mirrorTsinghua,
  'pypi-global': messages.mirrorPypi,
  offline: messages.mirrorOffline,
};

export function resolveCudaMirrorLabel(
  mirrorId: string | null | undefined,
  intl: ReturnType<typeof useIntl>,
  mirrorUrl?: string | null
): string | null {
  const key = mirrorId?.trim();
  if (!key) return mirrorUrl?.trim() || null;
  const known = MIRROR_MESSAGES[key];
  if (known) return intl.formatMessage(known);
  return mirrorUrl?.trim() ? `${key} (${mirrorUrl.trim()})` : key;
}

export function CudaSetupProgress({ task }: { task: CudaSetupTask }) {
  const intl = useIntl();
  const label =
    task.state === 'paused' || task.state === 'pausing'
      ? messages[task.state]
      : messages[task.phase];
  const labelText = intl.formatMessage(label);
  const showBytes =
    task.total > 0 &&
    (task.phase === 'downloading' || task.state === 'paused' || task.state === 'pausing');
  const rawPercent =
    typeof task.percent === 'number' && Number.isFinite(task.percent)
      ? Math.min(100, Math.max(0, task.percent))
      : showBytes
        ? Math.min(100, Math.floor((task.downloaded / task.total) * 100))
        : undefined;
  const displayPercent = rawPercent !== undefined ? Math.round(rawPercent) : undefined;
  const sizeMb = (bytes: number) => intl.formatNumber(bytes / 2 ** 20, { maximumFractionDigits: 1 });
  const mirrorLabel = resolveCudaMirrorLabel(task.activeMirror, intl, task.mirrorUrl);

  return (
    <div className="space-y-2" data-testid="cuda-setup-progress">
      <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1 text-sm text-text-secondary">
        <span role="status" className={hasRunningEllipsis(labelText) ? 'pc-text-shimmer' : undefined}>
          {labelText}
        </span>
        {showBytes && (
          <span className="font-mono text-xs tabular-nums">
            {intl.formatMessage(messages.downloaded, {
              downloaded: sizeMb(task.downloaded),
              total: sizeMb(task.total),
            })}
            {displayPercent !== undefined && (
              <>
                {' '}
                · <span className="font-medium text-text-primary">{displayPercent}%</span>
              </>
            )}
          </span>
        )}
      </div>
      <div
        role="progressbar"
        aria-label={intl.formatMessage(messages.progress)}
        aria-valuenow={displayPercent}
        className="h-1.5 overflow-hidden rounded-[2px] bg-background-tertiary"
      >
        <div
          className={`h-full rounded-[2px] bg-accent transition-all duration-200 ${displayPercent === undefined ? 'motion-safe:animate-pulse' : ''}`}
          style={{ width: displayPercent === undefined ? '35%' : `${displayPercent}%` }}
        />
      </div>
      {(mirrorLabel || task.phase === 'verifying') && (
        <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-text-tertiary">
          {mirrorLabel && (
            <span
              data-testid="cuda-active-mirror"
              className="inline-flex items-center border border-border-primary bg-background-primary px-1.5 py-0.5 font-mono text-xs leading-[1.45] tabular-nums text-text-secondary rounded-[2px]"
            >
              {intl.formatMessage(messages.activeMirror, { mirror: mirrorLabel })}
            </span>
          )}
          {task.phase === 'verifying' && (
            <span
              data-testid="cuda-verify-stage"
              className="font-mono text-xs leading-[1.45] tabular-nums text-text-secondary"
            >
              {intl.formatMessage(messages.verifyChecklist)}
            </span>
          )}
        </div>
      )}
    </div>
  );
}
