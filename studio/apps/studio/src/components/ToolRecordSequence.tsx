import { toolCallName } from './workTimeline';
import { memo, useId, useState, type ComponentProps } from 'react';
import { isEqual } from 'lodash';
import { defineMessages, useIntl } from '../i18n';
import ToolCallWithResponse, { toolActivityDescription } from './ToolCallWithResponse';
import { ToolActivityMarker } from './ToolActivityMarker';
import { combinedToolActivityStatus, type workToolOutcomes } from './toolActivityStatus';

const ToolRecord = memo(ToolCallWithResponse, isEqual);
type RecordProps = ComponentProps<typeof ToolCallWithResponse>;
const statuses = defineMessages({
  error: { id: 'workActivity.stepFailed', defaultMessage: 'Failed' },
  loading: { id: 'workActivity.stepRunning', defaultMessage: 'Running' },
  pending: { id: 'workActivity.stepUnconfirmed', defaultMessage: 'No confirmed result' },
});

export function ToolRecordSequence({
  calls,
  outcomes,
  messageIds,
}: {
  messageIds?: (string | null | undefined)[];
  calls: RecordProps[];
  outcomes: ReturnType<typeof workToolOutcomes>;
}) {
  const intl = useIntl();
  const [expanded, setExpanded] = useState(false);
  const detailsId = useId();
  const first = calls[0];
  const tool = first.toolRequest.toolCall;
  const grouped = calls.length > 1;
  const status = combinedToolActivityStatus(outcomes.map((outcome) => outcome.status));
  const title = toolActivityDescription(
    tool.status === 'success' ? tool.value : undefined,
    intl
  );
  const toolName = tool.status === 'success' ? (toolCallName(tool.value) ?? '') : '';
  const toolArgs =
    tool.status === 'success' &&
    typeof tool.value === 'object' &&
    tool.value !== null &&
    'arguments' in tool.value
      ? (tool.value as { arguments?: unknown }).arguments
      : undefined;
  return (
    <div
      data-testid="work-tool-sequence"
      data-work-messages={JSON.stringify(messageIds)}
      data-tool-call-ids={JSON.stringify(calls.map((call) => call.toolRequest.id))}
    >
      {grouped && (
        <button
          type="button"
          aria-expanded={expanded}
          aria-label={`${title} ×${calls.length}`}
          aria-description={status === 'success' ? undefined : intl.formatMessage(statuses[status])}
          aria-controls={detailsId}
          onClick={() => setExpanded((value) => !value)}
          className="pc-work-tool-trigger flex min-h-7 w-full min-w-0 items-center gap-2 rounded-md text-left transition-colors hover:bg-background-secondary/80"
        >
          <span className="pc-work-columns flex flex-1 min-w-0 items-center gap-2">
            <ToolActivityMarker status={status} name={toolName} args={toolArgs} />
            <span className="flex flex-1 min-w-0 items-center gap-1 overflow-hidden">
              <span className="min-w-0 truncate whitespace-nowrap">
                {status === 'loading' ? (
                  <span className="pc-text-shimmer max-w-full truncate align-bottom">{title}</span>
                ) : (
                  title
                )}
              </span>
              <span className="shrink-0 font-mono text-xs tabular-nums text-text-secondary">
                ×{calls.length}
              </span>
            </span>
          </span>
        </button>
      )}
      {/* Keep existing call/diagnostic state when a second adjacent call arrives. */}
      <div id={detailsId} hidden={grouped && !expanded} className={grouped ? 'pc-work-calls' : undefined}>
        {calls.map((call, index) => (
          <ToolRecord
            key={call.toolRequest.id}
            {...call}
            recoveredFailure={outcomes[index].recovered}
          />
        ))}
      </div>
    </div>
  );
}
