import { useState } from 'react';
import * as Popover from '@radix-ui/react-popover';
import { HintTooltip } from '../ui/Tooltip';
import { Camera, Download } from 'lucide-react';
import { useIntl } from '../../i18n';
import {
  SCREENSHOT_FORMAT_OPTIONS,
  SCREENSHOT_SCALE_OPTIONS,
  computeSafeCapturePixelRatio,
  readViewportCapturePreferences,
  writeViewportCapturePreferences,
  type ScreenshotFormat,
  type ScreenshotScale,
  type SvgExportMode,
  type ViewportCapturePreferences,
} from '../../utils/screenshotSettings';

export interface ViewportCapturePopoverProps {
  onCapture: (prefs: ViewportCapturePreferences) => void | Promise<void>;
  disabled?: boolean;
  supportsSvg?: boolean;
  canvasSize?: { width: number; height: number } | null;
  triggerClassName?: string;
  ariaLabel?: string;
  testId?: string;
}

export function ViewportCapturePopover({
  onCapture,
  disabled = false,
  supportsSvg = true,
  canvasSize,
  triggerClassName,
  ariaLabel,
  testId,
}: ViewportCapturePopoverProps) {
  const intl = useIntl();
  const isZh = (intl.locale ?? '').toLowerCase().startsWith('zh');
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [prefs, setPrefs] = useState<ViewportCapturePreferences>(() =>
    readViewportCapturePreferences()
  );

  const effectiveFormat: ScreenshotFormat =
    !supportsSvg && prefs.format === 'svg' ? 'png' : prefs.format;
  const showScaleControls = effectiveFormat !== 'svg' || prefs.svgMode === 'hybrid';

  const updatePrefs = (patch: Partial<ViewportCapturePreferences>) => {
    const next = writeViewportCapturePreferences({ ...prefs, ...patch });
    setPrefs(next);
  };

  const estimatedPixels = (() => {
    if (!canvasSize || canvasSize.width <= 0 || canvasSize.height <= 0) return null;
    const ratio = computeSafeCapturePixelRatio(canvasSize.width, canvasSize.height, prefs.scale);
    return {
      width: Math.round(canvasSize.width * ratio),
      height: Math.round(canvasSize.height * ratio),
    };
  })();

  const handleExport = async () => {
    if (disabled || busy) return;
    const chosen: ViewportCapturePreferences = {
      format: effectiveFormat,
      scale: prefs.scale,
      svgMode: prefs.svgMode,
    };
    writeViewportCapturePreferences(chosen);
    setBusy(true);
    setOpen(false);
    try {
      await onCapture(chosen);
    } finally {
      setBusy(false);
    }
  };

  const buttonLabel = ariaLabel ?? (isZh ? '导出视口图像' : 'Export viewport image');

  return (
    <Popover.Root open={open} onOpenChange={setOpen}>
      <HintTooltip content={open ? undefined : buttonLabel} side="bottom">
        <Popover.Trigger asChild>
          <button
            type="button"
            disabled={disabled || busy}
            aria-label={buttonLabel}
            data-testid={testId ?? 'viewport-capture-trigger'}
            className={
              triggerClassName ??
              'viewport-panel viewport-button viewport-border pointer-events-auto no-drag flex h-8 w-8 items-center justify-center rounded-full border shadow-sm backdrop-blur-md transition-opacity disabled:pointer-events-none disabled:opacity-40'
            }
          >
            <Camera className="pointer-events-none h-4 w-4" aria-hidden="true" />
          </button>
        </Popover.Trigger>
      </HintTooltip>
      <Popover.Portal>
        <Popover.Content
          align="end"
          side="bottom"
          sideOffset={6}
          data-testid="viewport-capture-popover"
          className="no-drag z-[120] w-[248px] rounded-xl border border-border-primary bg-background-primary p-3 text-text-primary shadow-xl outline-none data-[state=open]:animate-in data-[state=closed]:animate-out data-[state=closed]:fade-out-0 data-[state=open]:fade-in-0 data-[state=closed]:zoom-out-95 data-[state=open]:zoom-in-95"
        >
          <div className="space-y-3">
            <div className="flex items-center justify-between">
              <span className="text-xs font-semibold text-text-primary">
                {isZh ? '导出视口图像' : 'Export Viewport'}
              </span>
              {estimatedPixels && showScaleControls && (
                <span className="font-mono text-xs leading-[1.45] text-text-secondary tabular-nums">
                  {estimatedPixels.width} × {estimatedPixels.height}
                </span>
              )}
            </div>

            <div className="space-y-1.5">
              <div className="text-xs leading-[1.45] font-medium text-text-secondary">
                {isZh ? '导出格式' : 'Format'}
              </div>
              <div
                className="grid grid-cols-4 gap-1 rounded-lg border border-border-primary bg-background-secondary p-0.5"
                role="group"
                aria-label={isZh ? '导出格式' : 'Format'}
              >
                {SCREENSHOT_FORMAT_OPTIONS.filter((opt) => supportsSvg || opt.value !== 'svg').map(
                  (opt) => {
                    const active = effectiveFormat === opt.value;
                    return (
                      <HintTooltip key={opt.value} content={isZh ? opt.zhLabel : opt.enLabel} side="top">
                        <button
                          type="button"
                          aria-pressed={active}
                          aria-label={isZh ? opt.zhLabel : opt.enLabel}
                          data-testid={`capture-format-${opt.value}`}
                          onClick={() => updatePrefs({ format: opt.value })}
                          className={`flex h-7 items-center justify-center rounded-md text-xs leading-[1.45] font-medium transition-colors ${
                            active
                              ? 'bg-accent text-accent-contrast shadow-sm'
                              : 'text-text-secondary hover:bg-background-primary hover:text-text-primary'
                          }`}
                        >
                          {opt.shortLabel}
                        </button>
                      </HintTooltip>
                    );
                  }
                )}
              </div>
            </div>

            {effectiveFormat === 'svg' && (
              <div className="space-y-1.5">
                <div className="text-xs leading-[1.45] font-medium text-text-secondary">
                  {isZh ? '矢量模式' : 'Vector mode'}
                </div>
                <div
                  className="grid grid-cols-2 gap-1 rounded-lg border border-border-primary bg-background-secondary p-0.5"
                  role="group"
                  aria-label={isZh ? '矢量模式' : 'Vector mode'}
                >
                  {(
                    [
                      {
                        value: 'vector' as SvgExportMode,
                        zh: '纯矢量',
                        en: 'Pure Vector',
                      },
                      {
                        value: 'hybrid' as SvgExportMode,
                        zh: '混合矢量',
                        en: 'Hybrid Vector',
                      },
                    ] as const
                  ).map((modeOpt) => {
                    const active = prefs.svgMode === modeOpt.value;
                    return (
                      <button
                        key={modeOpt.value}
                        type="button"
                        aria-pressed={active}
                        data-testid={`capture-svg-mode-${modeOpt.value}`}
                        onClick={() => updatePrefs({ svgMode: modeOpt.value })}
                        className={`flex h-7 items-center justify-center rounded-md text-xs leading-[1.45] font-medium transition-colors ${
                          active
                            ? 'bg-accent text-accent-contrast shadow-sm'
                            : 'text-text-secondary hover:bg-background-primary hover:text-text-primary'
                        }`}
                      >
                        {isZh ? modeOpt.zh : modeOpt.en}
                      </button>
                    );
                  })}
                </div>
                <p className="text-xs leading-[1.45] text-text-secondary">
                  {prefs.svgMode === 'vector'
                    ? isZh
                      ? '网格、实体边线、粒子与色标全路径输出，可导入 AI / Inkscape 编辑。'
                      : 'Exports grid, edges, particles, and legends as editable vector paths.'
                    : isZh
                      ? '高清着色底图叠加真矢量八叉树网格、特征边、端口与图例。'
                      : 'High-DPI shaded backdrop layered with crisp vector grid, edges, and legends.'}
                </p>
              </div>
            )}

            {showScaleControls && (
              <div className="space-y-1.5">
                <div className="text-xs leading-[1.45] font-medium text-text-secondary">
                  {isZh ? '清晰度倍率' : 'Resolution scale'}
                </div>
                <div
                  className="grid grid-cols-4 gap-1 rounded-lg border border-border-primary bg-background-secondary p-0.5"
                  role="group"
                  aria-label={isZh ? '清晰度倍率' : 'Resolution scale'}
                >
                  {SCREENSHOT_SCALE_OPTIONS.map((opt) => {
                    const active = prefs.scale === opt.value;
                    return (
                      <HintTooltip key={opt.value} content={isZh ? opt.zhLabel : opt.enLabel} side="top">
                        <button
                          type="button"
                          aria-pressed={active}
                          aria-label={isZh ? opt.zhLabel : opt.enLabel}
                          data-testid={`capture-scale-${opt.value}`}
                          onClick={() => updatePrefs({ scale: opt.value as ScreenshotScale })}
                          className={`flex h-7 items-center justify-center rounded-md font-mono text-xs leading-[1.45] font-medium tabular-nums transition-colors ${
                            active
                              ? 'bg-accent text-accent-contrast shadow-sm'
                              : 'text-text-secondary hover:bg-background-primary hover:text-text-primary'
                          }`}
                        >
                          {opt.shortLabel}
                        </button>
                      </HintTooltip>
                    );
                  })}
                </div>
              </div>
            )}

            <button
              type="button"
              disabled={disabled || busy}
              data-testid="capture-export-confirm"
              onClick={() => void handleExport()}
              className="flex h-8 w-full items-center justify-center gap-1.5 rounded-lg bg-accent px-3 text-xs font-medium text-accent-contrast transition-opacity hover:opacity-90 disabled:opacity-50"
            >
              <Download className="h-3.5 w-3.5" aria-hidden="true" />
              <span>{isZh ? '立即导出' : 'Export'}</span>
            </button>
          </div>
        </Popover.Content>
      </Popover.Portal>
    </Popover.Root>
  );
}

export default ViewportCapturePopover;
