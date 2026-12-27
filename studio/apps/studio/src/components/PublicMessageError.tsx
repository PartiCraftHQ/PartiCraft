import { useState } from 'react';
import { AlertTriangle } from 'lucide-react';
import { defineMessages, useIntl } from '../i18n';

const i18n = defineMessages({
  title: { id: 'assistantError.title', defaultMessage: 'Response interrupted' },
  guidance: {
    id: 'assistantError.guidance',
    defaultMessage: 'Open the diagnostic, then adjust your request or continue.',
  },
  details: { id: 'assistantError.details', defaultMessage: 'View diagnostic' },
  process: { id: 'assistantError.process', defaultMessage: 'Process diagnostic' },
});

export function PublicMessageError({
  diagnostic,
  process = false,
  expanded,
  onExpandedChange,
}: {
  diagnostic: string;
  process?: boolean;
  expanded?: boolean;
  onExpandedChange?: (expanded: boolean) => void;
}) {
  const intl = useIntl();
  const [localExpanded, setLocalExpanded] = useState(false);
  const open = expanded ?? localExpanded;
  return (
    <div
      role={process ? 'status' : 'alert'}
      className={
        process
          ? 'space-y-1.5 rounded-lg border border-border-primary/80 bg-background-secondary/60 px-3 py-2 text-sm'
          : 'space-y-1.5 rounded-xl border border-red-500/25 bg-red-500/[0.05] px-3.5 py-2.5 text-sm dark:bg-red-500/[0.08]'
      }
      data-testid="public-message-error"
    >
      <div
        className={
          process
            ? 'flex items-center gap-1.5 font-medium text-text-secondary'
            : 'flex items-center gap-1.5 font-medium text-red-700 dark:text-red-400'
        }
      >
        {!process && <AlertTriangle className="h-4 w-4 shrink-0" aria-hidden="true" />}
        {intl.formatMessage(process ? i18n.process : i18n.title)}
      </div>
      {!process && <p className="text-text-secondary">{intl.formatMessage(i18n.guidance)}</p>}
      <button
        type="button"
        aria-expanded={open}
        onClick={() => {
          setLocalExpanded(!open);
          onExpandedChange?.(!open);
        }}
        className="text-xs underline underline-offset-2 text-text-secondary hover:text-text-primary"
      >
        {intl.formatMessage(i18n.details)}
      </button>
      {open && (
        <pre
          className="max-h-96 overflow-auto rounded-lg border border-border-primary/70 bg-background-primary/70 p-2.5 whitespace-pre-wrap break-words text-xs"
          data-testid="public-error-diagnostic"
        >
          {diagnostic}
        </pre>
      )}
    </div>
  );
}
