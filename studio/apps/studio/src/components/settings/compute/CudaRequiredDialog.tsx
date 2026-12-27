import { useEffect, useRef } from 'react';
import type { EnvironmentReport } from '../../../compute/types';
import { useCudaSetup } from '../../../compute/useCudaSetup';
import { defineMessages, useIntl } from '../../../i18n';
import { Button } from '../../ui/button';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '../../ui/dialog';
import { CudaSetupProgress } from './CudaSetupProgress';

const messages = defineMessages({
  title: {
    id: 'cudaRequiredDialog.title',
    defaultMessage: 'Local CUDA 12 runtime required',
  },
  description: {
    id: 'cudaRequiredDialog.description',
    defaultMessage:
      'Running physics simulations on this machine requires the CUDA 12 runtime (~{sizeGb} GB). Downloads automatically pick the fastest mirror and are shared across versions.',
  },
  specLabel: {
    id: 'cudaRequiredDialog.specLabel',
    defaultMessage: 'CUDA 12.9 · 4-mirror auto-speed · shared across versions',
  },
  downloadNow: {
    id: 'cudaRequiredDialog.downloadNow',
    defaultMessage: 'Download & activate CUDA 12',
  },
  pauseDownload: {
    id: 'cudaRequiredDialog.pauseDownload',
    defaultMessage: 'Pause download',
  },
  resumeDownload: {
    id: 'cudaRequiredDialog.resumeDownload',
    defaultMessage: 'Resume download',
  },
  configureRemote: {
    id: 'cudaRequiredDialog.configureRemote',
    defaultMessage: 'Configure remote solver',
  },
  submitNow: {
    id: 'cudaRequiredDialog.submitNow',
    defaultMessage: 'Submit job now',
  },
  readyNotice: {
    id: 'cudaRequiredDialog.readyNotice',
    defaultMessage: 'CUDA 12 runtime activated. Ready to run local simulations.',
  },
  failedNotice: {
    id: 'cudaRequiredDialog.failedNotice',
    defaultMessage: 'CUDA 12 setup failed. Check network or disk space and retry.',
  },
  close: {
    id: 'cudaRequiredDialog.close',
    defaultMessage: 'Close',
  },
});

const CUDA_MISSING_CODE_RE =
  /\b(?:cuda_setup_required|CUDA_RUNTIME_MISSING|dependency-missing)\b/i;

export function isLocalCudaMissingReport(report?: EnvironmentReport | null): boolean {
  if (!report) return false;
  if (report.computeSummary?.remoteConfigured || report.solver === 'remote-ready') {
    return false;
  }
  return (
    report.cuda === 'missing' ||
    report.cuda === 'runtime-error' ||
    report.solver === 'dependency-missing'
  );
}

export function isLocalCudaMissingError(value: unknown): boolean {
  if (!value) return false;
  if (typeof value === 'string') {
    return CUDA_MISSING_CODE_RE.test(value);
  }
  if (typeof value === 'object') {
    const record = value as Record<string, unknown>;
    const nested =
      record.structuredContent && typeof record.structuredContent === 'object'
        ? (record.structuredContent as Record<string, unknown>)
        : null;
    if (
      record.nvidia_gpu_detected === false ||
      record.code === 'REMOTE_SOLVER_DEPENDENCY_MISSING' ||
      nested?.nvidia_gpu_detected === false ||
      nested?.code === 'REMOTE_SOLVER_DEPENDENCY_MISSING'
    ) {
      return false;
    }
    if (
      record.status === 'cuda_setup_required' ||
      record.code === 'CUDA_RUNTIME_MISSING' ||
      record.error_code === 'cuda_runtime_missing' ||
      record.cuda_status === 'missing' ||
      record.solver === 'dependency-missing'
    ) {
      return true;
    }
    if (typeof record.message === 'string' && CUDA_MISSING_CODE_RE.test(record.message)) {
      return true;
    }
    if (typeof record.error === 'string' && CUDA_MISSING_CODE_RE.test(record.error)) {
      return true;
    }
    if (nested && isLocalCudaMissingError(nested)) {
      return true;
    }
  }
  return false;
}

export interface CudaRequiredDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onReady?: () => void | Promise<void>;
  onConfigureRemote?: () => void;
  downloadSizeMb?: number;
  reason?: string;
}

export function CudaRequiredDialog({
  open,
  onOpenChange,
  onReady,
  onConfigureRemote,
  downloadSizeMb = 1571,
  reason,
}: CudaRequiredDialogProps) {
  const intl = useIntl();
  const setup = useCudaSetup();
  const task = setup.task;
  const active = task?.state === 'running' || task?.state === 'pausing';
  const paused = task?.state === 'paused';
  const completed = task?.state === 'completed';
  const failed = setup.actionError || task?.state === 'failed';
  const sizeGb = (downloadSizeMb / 1000).toFixed(2);
  const autoNotifiedId = useRef<string | null>(null);

  useEffect(() => {
    if (!open) {
      autoNotifiedId.current = null;
      return;
    }
    if (completed && task?.id && autoNotifiedId.current !== task.id) {
      autoNotifiedId.current = task.id;
      void window.electron?.compute?.checkEnvironment?.().catch(() => undefined);
    }
  }, [open, completed, task?.id]);

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        data-testid="cuda-required-dialog"
        className="max-w-md rounded-[2px] border border-border-primary bg-background-primary p-0 shadow-none"
      >
        <DialogHeader className="border-b border-border-primary px-5 py-4 text-left">
          <div className="font-mono text-xs leading-[1.45] uppercase tracking-wider text-text-secondary tabular-nums">
            [ CUDA 12 · {sizeGb} GB ]
          </div>
          <DialogTitle className="mt-1 text-base font-semibold text-text-primary">
            {intl.formatMessage(messages.title)}
          </DialogTitle>
          <DialogDescription className="mt-1.5 text-xs leading-relaxed text-text-secondary">
            {reason?.trim() || intl.formatMessage(messages.description, { sizeGb })}
          </DialogDescription>
        </DialogHeader>

        <div className="space-y-3 px-5 py-4">
          <div className="border-y border-border-primary py-2 font-mono text-xs leading-[1.45] tabular-nums text-text-secondary">
            {intl.formatMessage(messages.specLabel)}
          </div>

          {task && (active || paused) && <CudaSetupProgress task={task} />}

          {completed && (
            <p
              role="status"
              data-testid="cuda-required-ready"
              className="border-l-2 border-accent pl-3 text-xs font-medium text-text-primary"
            >
              {intl.formatMessage(messages.readyNotice)}
            </p>
          )}

          {failed && (
            <p role="alert" className="text-xs text-text-danger">
              {intl.formatMessage(messages.failedNotice)}
            </p>
          )}
        </div>

        <DialogFooter className="flex flex-wrap items-center justify-between gap-2 border-t border-border-primary px-5 py-3">
          {onConfigureRemote ? (
            <Button
              type="button"
              size="sm"
              variant="outline"
              data-testid="cuda-required-remote-btn"
              className="rounded-[2px]"
              onClick={() => {
                onOpenChange(false);
                onConfigureRemote();
              }}
            >
              {intl.formatMessage(messages.configureRemote)}
            </Button>
          ) : (
            <Button
              type="button"
              size="sm"
              variant="outline"
              className="rounded-[2px]"
              onClick={() => onOpenChange(false)}
            >
              {intl.formatMessage(messages.close)}
            </Button>
          )}

          <div className="flex items-center gap-2">
            {active && (
              <Button
                type="button"
                size="sm"
                variant="secondary"
                className="rounded-[2px]"
                disabled={setup.sending || task?.state === 'pausing'}
                onClick={setup.pause}
              >
                {intl.formatMessage(messages.pauseDownload)}
              </Button>
            )}

            {completed && onReady ? (
              <Button
                type="button"
                size="sm"
                data-testid="cuda-required-submit-btn"
                className="rounded-[2px]"
                onClick={async () => {
                  onOpenChange(false);
                  await onReady();
                }}
              >
                {intl.formatMessage(messages.submitNow)}
              </Button>
            ) : !active && setup.canStart ? (
              <Button
                type="button"
                size="sm"
                data-testid="cuda-required-download-btn"
                className="rounded-[2px]"
                disabled={setup.sending}
                onClick={setup.start}
              >
                {intl.formatMessage(paused ? messages.resumeDownload : messages.downloadNow)}
              </Button>
            ) : null}
          </div>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
