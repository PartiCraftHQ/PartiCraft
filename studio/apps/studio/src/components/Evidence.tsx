import { verifiedImage, previewLimit, envelopeLimit } from './evidenceImage';
import { useCallback, useId, useLayoutEffect, useRef, useState, useSyncExternalStore } from 'react';
import { receiptRefs } from '../acp/adapter/displayTool';
import { available, evidenceVersion, readEvidence, subscribeEvidence } from '../acp/evidence';
import { defineMessages, useIntl } from '../i18n';

const labels = defineMessages({
  script_source: { id: 'chat.evidence.script_source', defaultMessage: 'Script' },
  task_log: { id: 'chat.evidence.task_log', defaultMessage: 'Task log' },
  logs: { id: 'toolCallWithResponse.logs', defaultMessage: 'Logs' },
  image: { id: 'chat.evidence.image', defaultMessage: 'Image' },
  collapse: { id: 'chat.evidence.collapse', defaultMessage: 'Collapse' },
  expand: { id: 'chat.evidence.expand', defaultMessage: 'View' },
  original: { id: 'chat.evidence.original', defaultMessage: 'View original' },
  cancel: { id: 'chat.evidence.cancel', defaultMessage: 'Cancel' },
  preview: { id: 'chat.evidence.preview', defaultMessage: 'Preview' },
  loading: { id: 'chat.evidence.loading', defaultMessage: 'Loading…' },
  failed: { id: 'chat.evidence.failed', defaultMessage: 'Unable to read this reference' },
  previous: { id: 'chat.evidence.previous', defaultMessage: 'Previous page' },
  next: { id: 'chat.evidence.next', defaultMessage: 'Next page' },
});

type Ref = { handle: string; kind: 'script_source' | 'task_log' | 'image'; byte_length: number };
export function Evidence({ id, value }: { id?: string; value: unknown }) {
  const version = useSyncExternalStore(subscribeEvidence, evidenceVersion);
  const refs = receiptRefs(value);
  if (!id || !available(id) || !refs.length) return null;
  return (
    <div className="pc-work-evidence">
      {refs.map((ref, index) => (
        <Reader
          key={[version, id, ref.handle, ref.kind, ref.byte_length, index].join(':')}
          id={id}
          item={ref}
        />
      ))}
    </div>
  );
}

// At most one expanded payload per renderer, including hidden tool groups.
let collapseCurrent: (() => void) | undefined;
function Reader({ id, item }: { id: string; item: Ref }) {
  const intl = useIntl();
  const panelId = useId();
  const label = (key: keyof typeof labels) => intl.formatMessage(labels[key]);
  const [page, setPage] = useState<{ text: string; next: number | null; starts: number[] }>();
  const [state, setState] = useState<'closed' | 'loading' | 'open' | 'failed'>('closed');
  const sequence = useRef(0);
  const [original, setOriginal] = useState(false);
  const url = useRef<string | undefined>(undefined);
  const release = useCallback(() => {
    sequence.current++;
    if (url.current) URL.revokeObjectURL(url.current);
    url.current = undefined;
  }, []);
  const image = item.kind === 'image';
  const close = useCallback(
    function collapse() {
      if (collapseCurrent === collapse) collapseCurrent = undefined;
      release();
      setState('closed');
      setPage(undefined);
    },
    [release]
  );
  useLayoutEffect(
    () => () => {
      if (collapseCurrent === close) collapseCurrent = undefined;
      release();
    },
    [close, release]
  );
  async function show(starts: number[]) {
    if (collapseCurrent !== close) collapseCurrent?.();
    collapseCurrent = close;
    release();
    const ticket = sequence.current;
    const generation = evidenceVersion();
    setOriginal(item.byte_length > previewLimit);
    const current = () =>
      sequence.current === ticket && generation === evidenceVersion() && available(id);
    setState('loading');
    setPage(undefined);
    try {
      let start = starts[starts.length - 1];
      if (image && item.byte_length > envelopeLimit) throw new Error();
      const parts: string[] = [];
      let length = 0;
      while (true) {
        const result = await readEvidence(id, item.handle, item.kind, start, current);
        if (!current()) return;
        if (!result) throw new Error();
        if (!image) {
          setPage({ text: result.text, next: result.next, starts });
          break;
        }
        length += result.text.length;
        if (
          !result.text ||
          length > item.byte_length ||
          (result.next !== null && result.next !== start + Array.from(result.text).length)
        )
          throw new Error();
        parts.push(result.text);
        if (result.next === null) {
          const blob = await verifiedImage(parts.join(''), item, current);
          if (!current()) return;
          url.current = URL.createObjectURL(blob);
          setPage({ text: url.current, next: null, starts });
          break;
        }
        start = result.next;
      }
      setState('open');
    } catch {
      if (current()) setState('failed');
    }
  }
  const expanded = state !== 'closed';
  const content = expanded && (
    <div id={panelId} className="pc-work-payload min-w-0 text-xs text-text-secondary">
      {state === 'loading' && <span role="status"> {label('loading')}</span>}
      {state === 'failed' && <span role="alert"> {label('failed')}</span>}
      {page &&
        (image ? (
          <>
            {!original && (
              <button
                type="button"
                className="ml-3 hover:underline"
                onClick={() => setOriginal(true)}
              >
                {label('original')}
              </button>
            )}
            <div className="max-h-80 overflow-auto">
              <img
                className={original ? 'max-w-none' : 'max-h-80 max-w-full'}
                src={page.text}
                alt={label('image')}
                onError={() => {
                  if (url.current === page.text) {
                    release();
                    setPage(undefined);
                    setState('failed');
                  }
                }}
              />
            </div>
          </>
        ) : (
          <>
            <pre className="my-2 max-h-80 overflow-auto whitespace-pre-wrap break-all select-text">
              {page.text}
            </pre>
            {page.starts.length > 1 && (
              <button
                type="button"
                className="mr-3 hover:underline"
                onClick={() => void show(page.starts.slice(0, -1))}
              >
                {label('previous')}
              </button>
            )}
            {page.next !== null && (
              <button
                type="button"
                className="hover:underline"
                onClick={() => void show([...page.starts.slice(-127), page.next!])}
              >
                {label('next')}
              </button>
            )}
          </>
        ))}
    </div>
  );
  const action = state === 'loading' ? 'cancel' : 'collapse';
  const noun = label(item.kind === 'task_log' ? 'logs' : item.kind);
  return (
    <>
      <button
        type="button"
        aria-expanded={expanded}
        aria-controls={expanded ? panelId : undefined}
        onClick={(event) => {
          event.stopPropagation();
          if (expanded) close();
          else void show([0]);
        }}
      >
        {expanded ? [label(action), noun].join(intl.locale.startsWith('zh') ? '' : ' ') : label(item.kind)}
        {!expanded && image && (
          <span className="sr-only"> {label(item.byte_length > previewLimit ? 'original' : 'preview')}</span>
        )}
      </button>
      {content}
    </>
  );
}
