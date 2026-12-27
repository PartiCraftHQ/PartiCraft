import { useEffect, useRef, useState } from 'react';
import { AlertCircle, AlertTriangle, Check, Info, LoaderCircle, X } from 'lucide-react';
import { toast, type CloseButtonProps, type IconProps, type ToastOptions } from 'react-toastify';
import { Button } from './components/ui/button';
import { Tooltip, TooltipContent, TooltipTrigger } from './components/ui/Tooltip';
import Copy from './components/icons/Copy';
import { startNewSession } from './sessions';
import { useNavigation } from './hooks/useNavigation';
import {
  GroupedExtensionLoadingToast,
  ExtensionLoadingStatus,
} from './components/GroupedExtensionLoadingToast';
import { getInitialWorkingDir } from './utils/workingDir';
import { getToastPreferences } from './utils/uiPreferences';
import { useIntl } from './i18n';

export function ToastTypeIcon({ type, isLoading }: IconProps) {
  if (isLoading) {
    return (
      <span
        data-testid="pc-toast-icon"
        data-toast-icon-type="loading"
        className="pc-toast-icon-badge pc-toast-icon-badge--info"
        aria-hidden="true"
      >
        <LoaderCircle className="h-3.5 w-3.5 animate-spin" strokeWidth={2} />
      </span>
    );
  }
  switch (type) {
    case 'success':
      return (
        <span
          data-testid="pc-toast-icon"
          data-toast-icon-type="success"
          className="pc-toast-icon-badge pc-toast-icon-badge--success"
          aria-hidden="true"
        >
          <Check className="h-3.5 w-3.5" strokeWidth={2.2} />
        </span>
      );
    case 'error':
      return (
        <span
          data-testid="pc-toast-icon"
          data-toast-icon-type="error"
          className="pc-toast-icon-badge pc-toast-icon-badge--error"
          aria-hidden="true"
        >
          <AlertCircle className="h-3.5 w-3.5" strokeWidth={2} />
        </span>
      );
    case 'warning':
      return (
        <span
          data-testid="pc-toast-icon"
          data-toast-icon-type="warning"
          className="pc-toast-icon-badge pc-toast-icon-badge--warning"
          aria-hidden="true"
        >
          <AlertTriangle className="h-3.5 w-3.5" strokeWidth={2} />
        </span>
      );
    case 'info':
    case 'default':
    default:
      return (
        <span
          data-testid="pc-toast-icon"
          data-toast-icon-type="info"
          className="pc-toast-icon-badge pc-toast-icon-badge--info"
          aria-hidden="true"
        >
          <Info className="h-3.5 w-3.5" strokeWidth={2} />
        </span>
      );
  }
}

export function ToastCloseButton({ closeToast, ariaLabel }: CloseButtonProps) {
  return (
    <button
      type="button"
      className="Toastify__close-button pc-toast-close"
      aria-label={ariaLabel || 'Close notification'}
      onClick={(event) => {
        event.stopPropagation();
        closeToast(event);
      }}
    >
      <X className="h-3.5 w-3.5" strokeWidth={1.75} aria-hidden="true" />
    </button>
  );
}

export interface ToastServiceOptions {
  silent?: boolean;
  shouldThrow?: boolean;
}

class ToastService {
  private silent: boolean = false;
  private shouldThrow: boolean = false;

  // Create a singleton instance
  private static instance: ToastService;

  public static getInstance(): ToastService {
    if (!ToastService.instance) {
      ToastService.instance = new ToastService();
    }
    return ToastService.instance;
  }

  configure(options: ToastServiceOptions = {}): void {
    if (options.silent !== undefined) {
      this.silent = options.silent;
    }

    if (options.shouldThrow !== undefined) {
      this.shouldThrow = options.shouldThrow;
    }
  }

  error(props: ToastErrorProps): void {
    if (!this.silent) {
      toastError(props);
    }

    if (this.shouldThrow) {
      throw new Error(props.msg);
    }
  }

  loading({ title, msg }: { title: string; msg: string }): string | number | undefined {
    if (this.silent) {
      return undefined;
    }

    const toastId = toastLoading({ title, msg });

    return toastId;
  }

  success({ title, msg }: { title: string; msg: string }): void {
    if (this.silent) {
      return;
    }
    toastSuccess({ title, msg });
  }

  dismiss(toastId?: string | number): void {
    if (toastId) toast.dismiss(toastId);
  }

  /**
   * Create a grouped extension loading toast that can be updated as extensions load
   */
  extensionLoading(
    extensions: ExtensionLoadingStatus[],
    totalCount: number,
    isComplete: boolean = false
  ): string | number {
    if (this.silent) {
      return 'silent';
    }

    const toastId = 'extension-loading';
    const hasErrors = extensions.some((ext) => ext.status === 'error');
    const autoClose = isComplete && !hasErrors ? 5000 : false;

    // Check if toast already exists
    if (toast.isActive(toastId)) {
      // Update existing toast
      toast.update(toastId, {
        render: (
          <GroupedExtensionLoadingToast
            extensions={extensions}
            totalCount={totalCount}
            isComplete={isComplete}
          />
        ),
        autoClose,
        closeButton: ToastCloseButton,
        closeOnClick: false,
      });
    } else {
      // Create new toast
      toast(
        <GroupedExtensionLoadingToast
          extensions={extensions}
          totalCount={totalCount}
          isComplete={isComplete}
        />,
        {
          ...commonToastOptions,
          toastId,
          autoClose,
          closeButton: ToastCloseButton,
          closeOnClick: false, // Prevent closing when clicking to expand/collapse
        }
      );
    }

    return toastId;
  }

  /**
   * Handle errors with consistent logging and toast notifications
   * Consolidates the functionality of the original handleError function
   */
  handleError(title: string, message: string, options: ToastServiceOptions = {}): void {
    this.configure(options);
    this.error({
      title: title,
      msg: message,
      traceback: message,
    });
  }
}

// Export a singleton instance for use throughout the app
export const toastService = ToastService.getInstance();

// Re-export ExtensionLoadingStatus for convenience
export type { ExtensionLoadingStatus };

const commonToastOptions: ToastOptions = {
  position: 'top-right',
  closeButton: ToastCloseButton,
  icon: ToastTypeIcon,
  hideProgressBar: true,
  closeOnClick: true,
  pauseOnHover: true,
  draggable: true,
};

type ToastSuccessProps = {
  title?: string;
  msg?: string;
  toastOptions?: ToastOptions;
  /** Important completion notices bypass toastQuietMode. */
  priority?: 'normal' | 'important';
};

export function toastSuccess({
  title,
  msg,
  toastOptions = {},
  priority = 'normal',
}: ToastSuccessProps) {
  const { toastQuietMode, autoClose } = getToastPreferences();
  if (toastQuietMode && priority !== 'important') {
    return undefined;
  }
  return toast.success(
    <div className="pc-toast-content">
      {title ? <strong className="pc-toast-title">{title}</strong> : null}
      {msg ? <div className="pc-toast-message">{msg}</div> : null}
    </div>,
    { ...commonToastOptions, autoClose, ...toastOptions }
  );
}

type ToastErrorProps = {
  title?: string;
  msg: string;
  traceback?: string;
  recoverHints?: string;
};

function ToastErrorContent({
  title,
  msg,
  traceback,
  recoverHints,
}: Omit<ToastErrorProps, 'setView'>) {
  const intl = useIntl();
  const setView = useNavigation();
  const [copied, setCopied] = useState(false);
  const resetTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const showRecovery = Boolean(recoverHints && setView);
  const hasBoth = Boolean(traceback && showRecovery);

  useEffect(() => {
    return () => {
      if (resetTimerRef.current !== null) {
        clearTimeout(resetTimerRef.current);
      }
    };
  }, []);

  const handleCopyError = async () => {
    if (traceback) {
      try {
        await navigator.clipboard.writeText(traceback);
        setCopied(true);
        if (resetTimerRef.current !== null) {
          clearTimeout(resetTimerRef.current);
        }
        resetTimerRef.current = setTimeout(() => {
          setCopied(false);
          resetTimerRef.current = null;
        }, 2000);
      } catch (error) {
        console.error('Failed to copy error:', error);
      }
    }
  };

  return (
    <div className="pc-toast-content">
      {title ? <strong className="pc-toast-title">{title}</strong> : null}
      {msg ? (
        <div
          className={
            traceback
              ? 'pc-toast-message pc-toast-error-detail'
              : 'pc-toast-message'
          }
        >
          {msg}
        </div>
      ) : null}
      {(showRecovery || traceback) && (
        <div className="pc-toast-actions flex flex-wrap items-center gap-2 pt-1">
          {showRecovery && setView && (
            <Button
              size="sm"
              className="h-7 rounded-lg px-2.5 text-xs"
              onClick={(event) => {
                event.stopPropagation();
                startNewSession(recoverHints, setView, getInitialWorkingDir());
              }}
            >
              {intl.formatMessage({
                id: 'groupedExtensionLoadingToast.askAssistant',
                defaultMessage: 'Ask PartiCraft',
              })}
            </Button>
          )}
          {hasBoth && (
            <Tooltip>
              <TooltipTrigger asChild>
                <Button
                  size="sm"
                  className="h-7 rounded-lg px-2 text-xs"
                  onClick={(event) => {
                    event.stopPropagation();
                    void handleCopyError();
                  }}
                  aria-label={copied ? 'Copied' : 'Copy error'}
                >
                  {copied ? (
                    <Check className="h-3.5 w-3.5" />
                  ) : (
                    <Copy className="h-3.5 w-3.5" />
                  )}
                </Button>
              </TooltipTrigger>
              <TooltipContent side="bottom" className="z-[10000]">
                {copied ? 'Copied!' : 'Copy error'}
              </TooltipContent>
            </Tooltip>
          )}
          {traceback && !hasBoth && (
            <Button
              size="sm"
              onClick={(event) => {
                event.stopPropagation();
                void handleCopyError();
              }}
              className="inline-flex h-7 items-center gap-1.5 rounded-lg px-2.5 text-xs"
            >
              {copied ? (
                <>
                  <Check className="h-3.5 w-3.5" />
                  <span>已复制</span>
                </>
              ) : (
                '复制错误'
              )}
            </Button>
          )}
        </div>
      )}
    </div>
  );
}

export function toastError({ title, msg, traceback, recoverHints }: ToastErrorProps) {
  const { toastDurationMode } = getToastPreferences();
  const autoClose = traceback ? false : toastDurationMode === 'manual' ? false : 5000;
  return toast.error(
    <ToastErrorContent title={title} msg={msg} traceback={traceback} recoverHints={recoverHints} />,
    { ...commonToastOptions, autoClose }
  );
}

type ToastLoadingProps = {
  title?: string;
  msg?: string;
  toastOptions?: ToastOptions;
};

export function toastLoading({ title, msg, toastOptions }: ToastLoadingProps) {
  return toast.loading(
    <div className="pc-toast-content">
      {title ? <strong className="pc-toast-title">{title}</strong> : null}
      {msg ? <div className="pc-toast-message">{msg}</div> : null}
    </div>,
    { ...commonToastOptions, autoClose: false, ...toastOptions }
  );
}
