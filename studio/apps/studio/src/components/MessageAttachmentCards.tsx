import { Link2 } from 'lucide-react';
import { MessageLinkIcon } from './MessageLinkIcon';
import { HintTooltip } from './ui/Tooltip';
import { referenceFilePresentation, type ReferenceKind } from '../utils/referenceAttachments';

/** Presentation only. The message and real attachment paths are never rewritten. */
export function MessageAttachmentCards({
  files,
  references = [],
}: {
  files: Array<{ path: string; name: string }>;
  references?: Array<{ label: string; kind: ReferenceKind }>;
}) {
  if (!files.length && !references.length) return null;
  return (
    <div className="mt-2 flex flex-wrap gap-2" data-testid="message-attachment-cards">
      {files.map((file, index) => {
        const reference = referenceFilePresentation(file.name);
        return (
          <HintTooltip key={`${file.path}-${index}`} content={file.path} side="top">
            <span className="inline-flex min-w-0 max-w-full items-center gap-2 rounded-lg border border-current/20 px-2.5 py-2 text-xs">
              {reference ? (
                <Link2 className="h-4 w-4 shrink-0" aria-hidden="true" />
              ) : (
                <MessageLinkIcon
                  target={file.path}
                  label={file.name}
                  size={16}
                  className="shrink-0"
                />
              )}
              <span className="min-w-0">
                <span className="block truncate">{reference?.label ?? file.name}</span>
                {reference && <span className="block text-xs leading-[1.45] opacity-80">{reference.kind}</span>}
              </span>
            </span>
          </HintTooltip>
        );
      })}
      {references.map((reference, index) => (
        <span
          key={`legacy-${index}`}
          className="inline-flex min-w-0 max-w-full items-center gap-2 rounded-lg border border-current/20 px-2.5 py-2 text-xs"
        >
          <Link2 className="h-4 w-4 shrink-0" aria-hidden="true" />
          <span className="min-w-0">
            <span className="block truncate">{reference.label}</span>
            <span className="block text-xs leading-[1.45] opacity-80">{reference.kind}</span>
          </span>
        </span>
      ))}
    </div>
  );
}
