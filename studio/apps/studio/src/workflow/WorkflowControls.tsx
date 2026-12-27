import { useEffect, useId, useRef, useState, type SVGProps } from 'react';
import { Check, ChevronDown, Sparkles, X, MousePointer2 } from 'lucide-react';
import * as Popover from '@radix-ui/react-popover';
import { defineMessages, useIntl } from '../i18n';
import type { AutomationMode, Checkpoint, WorkflowState } from './types';
import { useNativeGeometryState } from '../components/Geometry/NativeGeometryPanel';
import MarkdownContent from '../components/MarkdownContent';
import { ProjectFileSessionContext } from '../projects/ProjectFileContext';
import {
  CudaRequiredDialog,
  isLocalCudaMissingReport,
} from '../components/settings/compute/CudaRequiredDialog';

/** Star + checkpoint checkmark icon distinguishing Guided (semi-auto) from Full Auto Sparkles. */
function GuidedSparkleIcon(props: SVGProps<SVGSVGElement>) {
  return (
    <svg
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={2}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      {...props}
    >
      <path d="M9.35 3.15a.7.7 0 0 1 1.3 0l.85 4.25a1.5 1.5 0 0 0 1.1 1.1l4.25.85a.7.7 0 0 1 0 1.3l-4.25.85a1.5 1.5 0 0 0-1.1 1.1l-.85 4.25a.7.7 0 0 1-1.3 0l-.85-4.25a1.5 1.5 0 0 0-1.1-1.1l-4.25-.85a.7.7 0 0 1 0-1.3l4.25-.85a1.5 1.5 0 0 0 1.1-1.1z" />
      <path d="m14.8 18.4 2.1 2.1 4.4-4.6" />
    </svg>
  );
}

// Older solver decisions put supporting text immediately after the parameter rows.
function decisionMarkdown(description: string, stage: Checkpoint): string {
  const legacyDetails = description.indexOf('离散预览（实际初始化规模以求解器为准）：');
  if (stage === 'physics' && description.startsWith('| 参数 |') && legacyDetails >= 0) {
    const details = description.slice(0, legacyDetails).trimEnd();
    const lastLine = details.lastIndexOf('\n');
    const table = details.slice(lastLine + 1).startsWith('{') ? details.slice(0, lastLine) : details;
    return table.trimEnd() + '\n\n确认后开始计算。需要调整时，请选择修改并说明要求。';
  }
  return description.replace(
    /^(\|[^\r\n]+\|\r?\n\|(?:[ \t]*:?-{3,}:?[ \t]*\|)+\r?\n(?:\|[^\r\n]+\|\r?\n)*)(?=[^\s|])/,
    '$1\n'
  );
}

const messages = defineMessages({
  mode: { id: 'mpm.workflow.mode', defaultMessage: 'Automation mode' },
  guided: { id: 'mpm.workflow.guided', defaultMessage: 'Semi-automatic' },
  automatic: { id: 'mpm.workflow.automatic', defaultMessage: 'Automatic' },
  guidedDescription: {
    id: 'mpm.workflow.guidedDescription',
    defaultMessage: 'Confirm key conditions by priority',
  },
  automaticDescription: {
    id: 'mpm.workflow.automaticDescription',
    defaultMessage: 'Prepare autonomously and verify intent before submission',
  },
  recommended: { id: 'mpm.workflow.recommended', defaultMessage: 'Recommended' },
  custom: { id: 'mpm.workflow.custom', defaultMessage: 'Or enter custom instructions' },
  confirm: { id: 'mpm.workflow.confirm', defaultMessage: 'Confirm & continue' },
  waiting: { id: 'mpm.workflow.waiting', defaultMessage: 'Waiting for your choice' },
  collapse: { id: 'mpm.workflow.collapseDecision', defaultMessage: 'Collapse recommendations' },
  expand: { id: 'mpm.workflow.expandDecision', defaultMessage: 'Expand recommendations' },
  preparing: { id: 'mpm.workflow.preparingDecision', defaultMessage: 'Preparing recommendations…' },
  remove: { id: 'mpm.workflow.removeReference', defaultMessage: 'Remove surface reference' },
});
export const MODE_DEFAULT_KEY = 'mpm-studio.default-automation-mode';

export function AutomationSelector({
  directory,
  state,
}: {
  directory: string;
  state: WorkflowState | null;
}) {
  const intl = useIntl();
  const [draft, setDraft] = useState<AutomationMode>(() =>
    localStorage.getItem(MODE_DEFAULT_KEY) === 'guided' ? 'guided' : 'automatic'
  );
  const [error, setError] = useState('');
  const [menuOpen, setMenuOpen] = useState(false);
  const mode = state?.mode ?? draft;

  const chooseMode = async (next: AutomationMode) => {
    setDraft(next);
    localStorage.setItem(MODE_DEFAULT_KEY, next);
    setMenuOpen(false);
    if (!state) return;
    try {
      await window.electron.workflow.setMode(directory, next);
      setError('');
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  };

  const modeLabel =
    mode === 'guided'
      ? intl.formatMessage(messages.guided)
      : intl.formatMessage(messages.automatic);
  const ModeIcon = mode === 'guided' ? GuidedSparkleIcon : Sparkles;
  return (
    <Popover.Root open={menuOpen} onOpenChange={setMenuOpen} modal={false}>
      <Popover.Trigger asChild>
        <button
          type="button"
          aria-label={intl.formatMessage(messages.mode)}
          title={error || undefined}
          disabled={!!state?.toolLease}
          className="group flex min-w-0 max-w-48 items-center gap-1.5 rounded-full px-2.5 py-1 text-xs text-text-secondary transition-colors hover:bg-background-tertiary/70 hover:text-text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-text-secondary/30 disabled:cursor-not-allowed disabled:opacity-50"
        >
          <ModeIcon className="h-3.5 w-3.5 shrink-0" />
          <span className="min-w-0 flex-1 truncate">{modeLabel}</span>
        </button>
      </Popover.Trigger>
      <Popover.Portal>
        <Popover.Content
          side="top"
          align="end"
          sideOffset={6}
          collisionPadding={8}
          aria-label={intl.formatMessage(messages.mode)}
          className="composer-tray z-50 w-56 max-w-[calc(100vw-16px)] rounded-[10px] border border-border-primary bg-background-primary p-1.5 shadow-lg"
        >
          <div role="listbox" aria-label={intl.formatMessage(messages.mode)}>
            {(['guided', 'automatic'] as AutomationMode[]).map((option) => {
              const selected = option === mode;
              const Icon = option === 'guided' ? GuidedSparkleIcon : Sparkles;
              return (
                <button
                  key={option}
                  type="button"
                  role="option"
                  aria-selected={selected}
                  className="flex w-full items-start gap-2.5 rounded-lg px-2.5 py-2 text-left transition-colors hover:bg-background-secondary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-text-secondary/30"
                  onClick={() => void chooseMode(option)}
                >
                  <Icon className="mt-0.5 h-4 w-4 shrink-0 text-text-secondary" />
                  <span className="min-w-0 flex-1">
                    <span className="block text-sm font-medium text-text-primary">
                      {option === 'guided'
                        ? intl.formatMessage(messages.guided)
                        : intl.formatMessage(messages.automatic)}
                    </span>
                    <span className="mt-0.5 block text-xs leading-relaxed text-text-secondary">
                      {intl.formatMessage(
                        option === 'guided'
                          ? messages.guidedDescription
                          : messages.automaticDescription
                      )}
                    </span>
                  </span>
                  {selected && <Check className="mt-0.5 h-4 w-4 shrink-0 text-text-primary" />}
                </button>
              );
            })}
          </div>
        </Popover.Content>
      </Popover.Portal>
    </Popover.Root>
  );
}

export function WorkflowDecisionCard({
  directory,
  sessionId,
  state,
  busy,
  onContinue,
}: {
  directory: string;
  sessionId?: string | null;
  state: WorkflowState | null;
  busy: boolean;
  onContinue: (message: string) => void;
}) {
  const intl = useIntl();
  const pending = state?.pending;
  const [choice, setChoice] = useState<number | null>(null);
  const [custom, setCustom] = useState('');
  const [sending, setSending] = useState(false);
  const [error, setError] = useState('');
  const [parameterOnly, setParameterOnly] = useState(false);
  const [retrying, setRetrying] = useState(false);
  const [collapsed, setCollapsed] = useState(false);
  const [cudaDialogOpen, setCudaDialogOpen] = useState(false);
  const contentId = useId();
  const native = useNativeGeometryState(pending?.stage === 'geometry' ? directory : null);
  const engineFailed = pending?.stage === 'geometry' && native?.engine?.status === 'error';
  const identity = `${directory}\n${pending?.id}`;
  const currentIdentity = useRef(identity);
  currentIdentity.current = identity;
  useEffect(() => {
    setChoice(null);
    setCustom('');
    setError('');
    setParameterOnly(false);
    setRetrying(false);
    setSending(false);
    setCollapsed(false);
    setCudaDialogOpen(false);
  }, [identity]);
  if (!pending) return null;

  const submitAnswer = async () => {
    setSending(true);
    setError('');
    try {
      const answer = await window.electron.workflow.answer(
        directory,
        pending.id,
        choice,
        custom,
        Boolean(
          engineFailed &&
            parameterOnly &&
            !custom.trim() &&
            choice !== null &&
            pending.options[choice]?.action === 'continue'
        )
      );
      if (currentIdentity.current === identity) onContinue(answer);
    } catch (e) {
      if (currentIdentity.current === identity)
        setError(e instanceof Error ? e.message : String(e));
    } finally {
      if (currentIdentity.current === identity) setSending(false);
    }
  };

  const handleConfirmClick = async () => {
    const isPhysicsContinue =
      pending.stage === 'physics' &&
      !custom.trim() &&
      choice !== null &&
      pending.options[choice]?.action === 'continue' &&
      (!state?.solver || state.solver.id === 'mpm');
    if (isPhysicsContinue) {
      const envReport = await window.electron?.compute
        ?.checkEnvironment?.()
        .catch(() => undefined);
      if (isLocalCudaMissingReport(envReport)) {
        setCudaDialogOpen(true);
        return;
      }
    }
    await submitAnswer();
  };

  return (
    <section
      className="mx-3 my-3 flex max-h-[48vh] min-h-0 flex-col rounded-xl border border-border-primary bg-background-primary p-4 shadow-sm"
      aria-label={intl.formatMessage(messages.waiting)}
      data-testid="workflow-decision"
    >
      <div className="flex items-center gap-2 border-b border-border-primary pb-3">
        <div className="min-w-0 flex-1">
          <p className="mb-1 text-xs font-medium text-text-secondary">
            {intl.formatMessage(messages.waiting)}
          </p>
          <h3 className="text-base font-semibold leading-snug text-text-primary">
            {pending.title}
          </h3>
        </div>
        <button
          type="button"
          aria-label={intl.formatMessage(collapsed ? messages.expand : messages.collapse)}
          aria-expanded={!collapsed}
          aria-controls={contentId}
          onClick={() => setCollapsed((value) => !value)}
          className="shrink-0 rounded-md p-1 text-text-secondary hover:bg-background-secondary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-border-primary"
        >
          <ChevronDown
            className={`h-4 w-4 transition-transform ${collapsed ? '-rotate-90' : ''}`}
          />
        </button>
      </div>
      {busy && !collapsed && (
        <p role="status" className="mt-2 text-sm text-text-secondary">
          {intl.formatMessage(messages.preparing)}
        </p>
      )}
      <div
        id={contentId}
        hidden={collapsed || busy}
        className={collapsed || busy ? '' : 'flex min-h-0 flex-col'}
      >
        <div className="min-h-0 min-w-0 overflow-y-auto pr-1">
          <ProjectFileSessionContext.Provider value={sessionId ?? null}>
            <MarkdownContent
              content={decisionMarkdown(pending.description, pending.stage)}
              showImages={false}
              className="mt-1 !text-text-secondary prose-table:my-2 prose-table:table-fixed prose-th:break-words prose-td:break-words"
            />
          </ProjectFileSessionContext.Provider>
          <div role="radiogroup" aria-label={pending.title} className="mt-3 space-y-2">
            {pending.options.map((option, index) => (
              <label
                key={index}
                className={`flex cursor-pointer items-start gap-3 rounded-lg border px-3 py-2.5 transition-colors ${choice === index && !custom.trim() ? 'border-slate-500 bg-background-secondary' : 'border-border-primary hover:bg-background-secondary'}`}
              >
                <input
                  type="radio"
                  name={pending.id}
                  checked={choice === index && !custom.trim()}
                  className="mt-1 accent-slate-700"
                  onChange={() => {
                    setChoice(index);
                    setCustom('');
                  }}
                />
                <span className="min-w-0 flex-1 text-sm text-text-primary">
                  {option.label}
                  {index === 0 && (
                    <span className="ml-2 text-xs text-text-secondary">
                      {intl.formatMessage(messages.recommended)}
                    </span>
                  )}
                  {option.description && (
                    <span className="mt-1 block text-sm leading-relaxed text-text-secondary">
                      {option.description}
                    </span>
                  )}
                </span>
              </label>
            ))}
          </div>
          <textarea
            value={custom}
            onChange={(e) => setCustom(e.target.value)}
            rows={2}
            aria-label={intl.formatMessage(messages.custom)}
            placeholder={intl.formatMessage(messages.custom)}
            className="mt-3 w-full resize-y rounded-lg border border-border-primary bg-transparent p-3 text-sm outline-none focus:border-slate-500"
          />
          {engineFailed && (
            <div className="mt-3 space-y-2 rounded-lg border border-border-primary bg-background-secondary p-3 text-sm">
              <p role="alert" className="whitespace-pre-wrap break-words">
                {native?.engine?.error || native?.summary}
              </p>
              <button
                type="button"
                disabled={retrying || sending}
                className="rounded-lg border border-border-primary px-3 py-2 disabled:opacity-40"
                onClick={async () => {
                  setRetrying(true);
                  setParameterOnly(false);
                  setError('');
                  try {
                    const result = await window.electron.geometry.open(
                      directory,
                      native?.engine?.provider,
                      { restartFailed: true }
                    );
                    if (currentIdentity.current === identity && !result.ok)
                      setError(result.summary || result.error || native?.engine?.error || '');
                  } catch (failure) {
                    if (currentIdentity.current === identity)
                      setError(failure instanceof Error ? failure.message : String(failure));
                  } finally {
                    if (currentIdentity.current === identity) setRetrying(false);
                  }
                }}
              >
                {intl.formatMessage({
                  id: 'nativeGeometry.retryView',
                  defaultMessage: 'Retry native view',
                })}
              </button>
              <label className="flex cursor-pointer items-start gap-2">
                <input
                  type="checkbox"
                  checked={parameterOnly}
                  disabled={sending || retrying}
                  onChange={(event) => setParameterOnly(event.target.checked)}
                />
                <span>
                  {intl.formatMessage({
                    id: 'nativeGeometry.parametersOnly',
                    defaultMessage: 'Continue using the parameter table without the 3D view',
                  })}
                </span>
              </label>
            </div>
          )}
          {error && (
            <p role="alert" className="my-2 text-xs text-red-600">
              {error}
            </p>
          )}
        </div>
        <div className="mt-3 flex shrink-0 justify-end">
          <button
            type="button"
            disabled={
              busy ||
              sending ||
              retrying ||
              (choice === null && !custom.trim()) ||
              (engineFailed &&
                !custom.trim() &&
                choice !== null &&
                pending.options[choice]?.action === 'continue' &&
                !parameterOnly)
            }
            className="rounded-lg bg-text-primary px-4 py-2 text-xs font-medium text-background-primary disabled:opacity-40"
            onClick={() => void handleConfirmClick()}
          >
            {intl.formatMessage(messages.confirm)}
          </button>
        </div>
      </div>
      <CudaRequiredDialog
        open={cudaDialogOpen}
        onOpenChange={setCudaDialogOpen}
        onReady={() => submitAnswer()}
        onConfigureRemote={() => {
          window.location.hash = '#/settings?section=compute';
        }}
      />
    </section>
  );
}

export function ReferenceChips({
  directory,
  state,
}: {
  directory: string;
  state: WorkflowState | null;
}) {
  const intl = useIntl();
  if (!state?.references.length) return null;
  return (
    <div className="flex flex-wrap gap-2 px-3 pt-3" data-testid="surface-references">
      {state.references.map((ref) => (
        <span
          key={ref.id}
          className="inline-flex max-w-full items-center gap-2 rounded-lg border border-border-primary bg-background-secondary px-2.5 py-1.5 text-xs"
        >
          <MousePointer2 className="h-3.5 w-3.5 shrink-0" />
          <span className="truncate">{ref.label}</span>
          <button
            type="button"
            aria-label={intl.formatMessage(messages.remove)}
            className="p-1"
            onClick={() => void window.electron.workflow.removeReference(directory, ref.id)}
          >
            <X className="h-3 w-3" />
          </button>
        </span>
      ))}
    </div>
  );
}
