import { RevealCachedHistory } from './revealCachedHistory';
import { useContext, useState } from 'react';
import type { ToolRequestMessageContent, ToolResponseMessageContent } from '../types/message';
import { defineMessages, useIntl } from '../i18n';
import { loadHistoryThroughMessage } from '../acp/historyPagination';
import ToolCallWithResponse from './ToolCallWithResponse';
import MarkdownContent from './MarkdownContent';
import { submissionReceipt } from '../jobs/jobReceipts';
import { jobMessages } from '../jobs/messages';

const i18n = defineMessages({
  request: { id: 'chat.history.toolRequest', defaultMessage: 'Load the earlier tool input' },
  failed: { id: 'chat.history.failed', defaultMessage: 'Could not load earlier messages. Retry' },
});

/** A page can start with a result whose input is on an older page. Never hide
 * that result or invent the missing input for an interactive application. */
export function HistoricalToolResult({
  response,
  request,
  sessionId,
}: {
  response: ToolResponseMessageContent;
  request?: ToolRequestMessageContent;
  sessionId: string;
}) {
  const intl = useIntl();
  const revealCached = useContext(RevealCachedHistory);
  const [loading, setLoading] = useState(false);
  const [failed, setFailed] = useState(false);
  const receipt = submissionReceipt(response);
  return (
    <div>
      <ToolCallWithResponse
        sessionId={sessionId}
        requestUnavailable={!request}
        toolRequest={
          request ?? {
            type: 'toolRequest',
            id: response.id,
            toolCall: { status: 'success', value: { name: 'history_result', arguments: {} } },
          }
        }
        toolResponse={response}
        isCancelledMessage={false}
        isPendingApproval={false}
      />
      {receipt && (
        <MarkdownContent content={`[${intl.formatMessage(jobMessages.details)}](${receipt})`} />
      )}
      {!request && (
        <button
          type="button"
          className="text-xs text-text-secondary"
          disabled={loading}
          onClick={async () => {
            setLoading(true);
            setFailed(false);
            try {
              revealCached();
              await loadHistoryThroughMessage(sessionId, undefined, response.id);
            } catch {
              setFailed(true);
            } finally {
              setLoading(false);
            }
          }}
        >
          {intl.formatMessage(failed ? i18n.failed : i18n.request)}
        </button>
      )}
    </div>
  );
}
