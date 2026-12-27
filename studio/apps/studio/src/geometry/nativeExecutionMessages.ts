import { defineMessages } from '../i18n';

export const nativeExecutionMessages = defineMessages({
  label: { id: 'native.execution.label', defaultMessage: 'Execution' },
  reason: { id: 'native.execution.reason', defaultMessage: 'Reason' },
  worker: { id: 'native.execution.worker', defaultMessage: 'Separate CAD process (worker)' },
  inline: { id: 'native.execution.inline', defaultMessage: 'View process (inline)' },
  gui_required: {
    id: 'native.execution.gui_required',
    defaultMessage: 'This script uses native view APIs.',
  },
  user_inline: {
    id: 'native.execution.user_inline',
    defaultMessage: 'The view process was selected in settings.',
  },
  insufficient_memory: {
    id: 'native.execution.insufficient_memory',
    defaultMessage: 'Available memory is insufficient for another CAD process.',
  },
  worker_available: {
    id: 'native.execution.worker_available',
    defaultMessage: 'A separate CAD process is available within the memory budget.',
  },
  worker_low_memory_on_demand: {
    id: 'native.execution.worker_low_memory_on_demand',
    defaultMessage: 'A CAD process starts on demand and exits after this task to save memory.',
  },
  worker_start_failed: {
    id: 'native.execution.worker_start_failed',
    defaultMessage: 'The separate CAD process could not start; this task uses the view process.',
  },
  memoryLimit: {
    id: 'native.execution.memory_limit',
    defaultMessage:
      'The CAD task exceeded its memory limit. Lower the requested precision or close other applications, then retry.',
  },
  crash: {
    id: 'native.execution.crash',
    defaultMessage: 'The separate CAD process stopped unexpectedly.',
  },
  conflict: {
    id: 'native.execution.conflict',
    defaultMessage:
      'The model changed during execution. The task result was saved as a conflict copy without replacing your edits.',
  },
  cancelled: {
    id: 'native.execution.cancelled',
    defaultMessage: 'The CAD task was cancelled.',
  },
  cancelledAfterCommit: {
    id: 'native.execution.cancelled_after_commit',
    defaultMessage: 'The model files were saved before cancellation.',
  },
  scriptFailed: {
    id: 'native.execution.script_failed',
    defaultMessage:
      'The CAD script could not finish. Check the diagnostic and any saved progress in technical details.',
  },
  startFailed: {
    id: 'native.execution.start_failed',
    defaultMessage: 'The separate CAD process could not start.',
  },
  unresponsive: {
    id: 'native.execution.unresponsive',
    defaultMessage: 'The native view process is not responding.',
  },
  unsavedWarning: {
    id: 'native.execution.unsaved_changes_warning',
    defaultMessage: 'Terminating the native view process may discard unsaved changes.',
  },
  unknownReason: {
    id: 'native.execution.unknown_reason',
    defaultMessage: 'See technical details for the routing reason.',
  },
});

export function nativeExecutionReason(reason: unknown) {
  switch (reason) {
    case 'gui_required':
      return nativeExecutionMessages.gui_required;
    case 'user_inline':
      return nativeExecutionMessages.user_inline;
    case 'insufficient_memory':
      return nativeExecutionMessages.insufficient_memory;
    case 'worker_available':
      return nativeExecutionMessages.worker_available;
    case 'worker_low_memory_on_demand':
      return nativeExecutionMessages.worker_low_memory_on_demand;
    case 'worker_start_failed':
      return nativeExecutionMessages.worker_start_failed;
    default:
      return nativeExecutionMessages.unknownReason;
  }
}

export function nativeExecutionDiagnostic(code: unknown) {
  switch (code) {
    case 'NATIVE_WORKER_MEMORY_LIMIT':
      return nativeExecutionMessages.memoryLimit;
    case 'NATIVE_WORKER_CRASH':
      return nativeExecutionMessages.crash;
    case 'NATIVE_WORKER_CONFLICT':
      return nativeExecutionMessages.conflict;
    case 'NATIVE_WORKER_CANCELLED':
      return nativeExecutionMessages.cancelled;
    case 'NATIVE_WORKER_CANCELLED_AFTER_COMMIT':
      return nativeExecutionMessages.cancelledAfterCommit;
    case 'NATIVE_WORKER_SCRIPT_FAILED':
      return nativeExecutionMessages.scriptFailed;
    case 'NATIVE_WORKER_START_FAILED':
      return nativeExecutionMessages.startFailed;
    case 'NATIVE_INLINE_UNRESPONSIVE':
      return nativeExecutionMessages.unresponsive;
    default:
      return undefined;
  }
}
