/* global ClipboardItem */

import React, { useEffect, useRef, useState } from 'react';
import { Check } from 'lucide-react';
import { Copy } from './icons';
import { defineMessages, useIntl } from '../i18n';
import { HintTooltip } from './ui/Tooltip';

const i18n = defineMessages({
  copied: {
    id: 'messageCopyLink.copied',
    defaultMessage: 'Copied!',
  },
  copy: {
    id: 'messageCopyLink.copy',
    defaultMessage: 'Copy',
  },
});

interface MessageCopyLinkProps {
  text: string;
  contentRef: React.RefObject<HTMLDivElement | null>;
  iconOnly?: boolean;
}

export default function MessageCopyLink({
  text,
  contentRef,
  iconOnly = false,
}: MessageCopyLinkProps) {
  const intl = useIntl();
  const [copied, setCopied] = useState(false);
  const resetTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    return () => {
      if (resetTimerRef.current !== null) {
        clearTimeout(resetTimerRef.current);
      }
    };
  }, []);

  const markCopied = () => {
    setCopied(true);
    if (resetTimerRef.current !== null) {
      clearTimeout(resetTimerRef.current);
    }
    resetTimerRef.current = setTimeout(() => {
      setCopied(false);
      resetTimerRef.current = null;
    }, 2000);
  };

  const handleCopy = async () => {
    try {
      if (contentRef?.current) {
        // Create a temporary container to handle HTML content
        const container = document.createElement('div');
        container.innerHTML = contentRef.current.innerHTML;

        // Clean up any copy buttons from the content
        const copyButtons = container.querySelectorAll('button');
        copyButtons.forEach((button) => button.remove());

        // Create the clipboard data
        const clipboardData = new ClipboardItem({
          'text/plain': new Blob([text], { type: 'text/plain' }),
          'text/html': new Blob([container.innerHTML], { type: 'text/html' }),
        });

        await navigator.clipboard.write([clipboardData]);
      } else {
        await navigator.clipboard.writeText(text);
      }

      markCopied();
    } catch (err) {
      console.error('Failed to copy text: ', err);
      // Fallback to plain text if HTML copy fails
      try {
        await navigator.clipboard.writeText(text);
        markCopied();
      } catch (fallbackErr) {
        console.error('Failed to copy text (fallback): ', fallbackErr);
      }
    }
  };

  const copyLabel = copied ? intl.formatMessage(i18n.copied) : intl.formatMessage(i18n.copy);

  return (
    <HintTooltip content={copyLabel} side="top">
      <button
        onClick={handleCopy}
        type="button"
        aria-label={copyLabel}
        data-copied={copied ? 'true' : 'false'}
        className={`flex items-center gap-1 text-xs text-text-secondary hover:cursor-pointer hover:text-text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-border-primary ${iconOnly ? 'h-7 w-7 justify-center rounded-md hover:bg-background-secondary' : ''}`}
      >
        {copied ? (
          <Check className="h-3 w-3" aria-hidden="true" />
        ) : (
          <Copy className="h-3 w-3" />
        )}
        {!iconOnly && <span>{copyLabel}</span>}
      </button>
    </HintTooltip>
  );
}
