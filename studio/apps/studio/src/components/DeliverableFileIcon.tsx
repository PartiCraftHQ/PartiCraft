import type { SVGProps } from 'react';

export type DeliverableKind =
  | 'geometry'
  | 'spreadsheet'
  | 'pdf'
  | 'document'
  | 'image'
  | 'gif'
  | 'video'
  | 'archive'
  | 'data';

export type CustomIconProps = SVGProps<SVGSVGElement> & {
  size?: number | string;
};

/** Engineering manifest / receipt card mark (Option H3) for deliverables header. */
export function DeliverableStackIcon({ size, width, height, ...props }: CustomIconProps) {
  return (
    <svg
      viewBox="0 0 16 16"
      width={width ?? size}
      height={height ?? size}
      fill="none"
      aria-hidden="true"
      {...props}
    >
      <rect
        x="2.6"
        y="2.2"
        width="10.8"
        height="11.6"
        rx="1.8"
        fill="currentColor"
        fillOpacity="0.1"
        stroke="currentColor"
        strokeWidth="1.2"
      />
      <path
        d="M5.1 6.2L6.3 7.4L8.6 5.0"
        stroke="currentColor"
        strokeWidth="1.2"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
      <path
        d="M9.9 6.3H11.1M5.1 10.2H11.1"
        stroke="currentColor"
        strokeWidth="1.2"
        strokeLinecap="round"
      />
    </svg>
  );
}

/** Machined L-stepped CAD solid part icon (Option A) replacing generic box cubes. */
export function CadPartIcon({ size, width, height, ...props }: CustomIconProps) {
  return (
    <svg
      viewBox="0 0 16 16"
      width={width ?? size}
      height={height ?? size}
      fill="none"
      aria-hidden="true"
      {...props}
    >
      <path
        d="M2.6 5.1L7.4 2.4L10.5 4.15L5.7 6.85Z"
        fill="currentColor"
        fillOpacity="0.22"
      />
      <path
        d="M5.7 9.65L10.5 6.95L13.4 8.6L8.6 11.3Z"
        fill="currentColor"
        fillOpacity="0.16"
      />
      <path
        d="M2.6 5.1L7.4 2.4L10.5 4.15V6.95L13.4 8.6V11.0L8.6 13.7L2.6 10.3V5.1Z"
        stroke="currentColor"
        strokeWidth="1.2"
        strokeLinejoin="round"
      />
      <path
        d="M2.6 5.1L5.7 6.85V9.65L8.6 11.3V13.7M5.7 6.85L10.5 4.15M5.7 9.65L10.5 6.95M8.6 11.3L13.4 8.6"
        stroke="currentColor"
        strokeWidth="1.1"
        strokeLinejoin="round"
      />
    </svg>
  );
}

/** Physical particle cluster glyph replacing generic AI sparkle icons in simulation views. */
export function ParticleDotsIcon({ size, width, height, ...props }: CustomIconProps) {
  return (
    <svg
      viewBox="0 0 16 16"
      width={width ?? size}
      height={height ?? size}
      fill="none"
      aria-hidden="true"
      {...props}
    >
      <circle cx="4.5" cy="5.0" r="1.45" fill="currentColor" />
      <circle cx="9.6" cy="3.8" r="1.25" fill="currentColor" fillOpacity="0.82" />
      <circle cx="12.2" cy="7.5" r="1.45" fill="currentColor" />
      <circle cx="7.4" cy="8.2" r="1.55" fill="currentColor" />
      <circle cx="4.1" cy="11.4" r="1.3" fill="currentColor" fillOpacity="0.82" />
      <circle cx="10.2" cy="12.0" r="1.45" fill="currentColor" />
    </svg>
  );
}

/**
 * Custom 16x16 engineering file-type glyphs calibrated for warm-paper light
 * and obsidian dark surfaces. Restrained muted-ink tints keep visual clarity
 * without loud badges or boxed icon tiles.
 */
export function DeliverableFileIcon({
  kind,
  format,
  className = 'h-4 w-4 shrink-0',
}: {
  kind: DeliverableKind;
  format?: string;
  className?: string;
}) {
  const upper = (format ?? '').toUpperCase();

  switch (kind) {
    case 'geometry':
      return (
        <CadPartIcon className={`${className} text-[#366596] dark:text-[#7db3e8]`} />
      );

    case 'spreadsheet':
      return (
        <svg
          viewBox="0 0 16 16"
          fill="none"
          aria-hidden="true"
          className={`${className} text-[#287954] dark:text-[#66c295]`}
        >
          <rect
            x="2"
            y="2.5"
            width="12"
            height="3.1"
            rx="1.2"
            fill="currentColor"
            fillOpacity="0.18"
          />
          <rect
            x="2"
            y="2.5"
            width="12"
            height="11"
            rx="1.8"
            stroke="currentColor"
            strokeWidth="1.2"
          />
          <path
            d="M2 5.9H14M2 9.6H14M6.2 5.9V13.5M10.1 5.9V13.5"
            stroke="currentColor"
            strokeWidth="1.1"
          />
        </svg>
      );

    case 'pdf':
      return (
        <svg
          viewBox="0 0 16 16"
          fill="none"
          aria-hidden="true"
          className={`${className} text-[#b64035] dark:text-[#e87c71]`}
        >
          <path
            d="M3.25 2.1H9.55L12.75 5.3V13.9H3.25V2.1Z"
            stroke="currentColor"
            strokeWidth="1.2"
            strokeLinejoin="round"
          />
          <path
            d="M9.4 2.1V5.45H12.75"
            fill="currentColor"
            fillOpacity="0.16"
            stroke="currentColor"
            strokeWidth="1.1"
            strokeLinejoin="round"
          />
          <path
            d="M8 6.85C7.65 8.5 6.65 10.15 5.35 11.55C6.8 10.8 8.9 10.35 10.75 10.65C9.5 9.7 8.5 8.35 8 6.85Z"
            fill="currentColor"
            fillOpacity="0.18"
            stroke="currentColor"
            strokeWidth="1.1"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        </svg>
      );

    case 'document': {
      const isSlide = upper === 'PPT' || upper === 'PPTX';
      const isWord = upper === 'DOC' || upper === 'DOCX';
      const tone = isSlide
        ? 'text-[#b55a2a] dark:text-[#e59264]'
        : isWord
          ? 'text-[#3860a8] dark:text-[#7da4ec]'
          : 'text-text-secondary';
      return (
        <svg viewBox="0 0 16 16" fill="none" aria-hidden="true" className={`${className} ${tone}`}>
          <path
            d="M3.25 2.1H9.55L12.75 5.3V13.9H3.25V2.1Z"
            stroke="currentColor"
            strokeWidth="1.2"
            strokeLinejoin="round"
          />
          <path
            d="M9.4 2.1V5.45H12.75"
            fill="currentColor"
            fillOpacity="0.16"
            stroke="currentColor"
            strokeWidth="1.1"
            strokeLinejoin="round"
          />
          {isSlide ? (
            <rect
              x="5"
              y="7.3"
              width="6"
              height="4.2"
              rx="0.7"
              fill="currentColor"
              fillOpacity="0.16"
              stroke="currentColor"
              strokeWidth="1"
            />
          ) : (
            <path
              d="M5.2 7.6H10.8M5.2 9.8H10.8M5.2 12H8.6"
              stroke="currentColor"
              strokeWidth="1.15"
              strokeLinecap="round"
            />
          )}
        </svg>
      );
    }

    case 'image':
      return (
        <svg
          viewBox="0 0 16 16"
          fill="none"
          aria-hidden="true"
          className={`${className} text-[#257678] dark:text-[#64c0c2]`}
        >
          <rect
            x="1.9"
            y="2.65"
            width="12.2"
            height="10.7"
            rx="1.8"
            stroke="currentColor"
            strokeWidth="1.2"
          />
          <circle cx="5.4" cy="5.9" r="1.15" fill="currentColor" fillOpacity="0.65" />
          <path
            d="M2.2 11.4L5.6 8.3L8.2 10.4L10.6 7.9L13.8 11.1V11.6C13.8 12.45 13.1 13.1 12.25 13.1H3.75C2.9 13.1 2.2 12.45 2.2 11.6V11.4Z"
            fill="currentColor"
            fillOpacity="0.18"
          />
          <path
            d="M2.4 11.2L5.6 8.3L8.2 10.4L10.6 7.9L13.6 10.9"
            stroke="currentColor"
            strokeWidth="1.15"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        </svg>
      );

    case 'gif':
      return (
        <svg
          viewBox="0 0 16 16"
          fill="none"
          aria-hidden="true"
          className={`${className} text-[#a46c17] dark:text-[#e4b059]`}
        >
          <rect
            x="1.6"
            y="3.1"
            width="12.8"
            height="9.8"
            rx="1.9"
            fill="currentColor"
            fillOpacity="0.12"
            stroke="currentColor"
            strokeWidth="1.2"
          />
          <path
            d="M6.3 6.2H4.6C4.05 6.2 3.7 6.6 3.7 7.15V8.85C3.7 9.4 4.05 9.8 4.6 9.8H5.8C6.15 9.8 6.4 9.55 6.4 9.2V8.1H5.15"
            stroke="currentColor"
            strokeWidth="1.15"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
          <path
            d="M8.15 6.2V9.8"
            stroke="currentColor"
            strokeWidth="1.15"
            strokeLinecap="round"
          />
          <path
            d="M12.2 6.2H9.9V9.8M9.9 8H11.8"
            stroke="currentColor"
            strokeWidth="1.15"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        </svg>
      );

    case 'video':
      return (
        <svg
          viewBox="0 0 16 16"
          fill="none"
          aria-hidden="true"
          className={`${className} text-[#6153a3] dark:text-[#a79be6]`}
        >
          <rect
            x="1.8"
            y="2.9"
            width="12.4"
            height="10.2"
            rx="1.9"
            stroke="currentColor"
            strokeWidth="1.2"
          />
          <path
            d="M6.65 5.8L10.75 8L6.65 10.2V5.8Z"
            fill="currentColor"
            fillOpacity="0.22"
            stroke="currentColor"
            strokeWidth="1.15"
            strokeLinejoin="round"
          />
        </svg>
      );

    case 'archive':
      return (
        <svg
          viewBox="0 0 16 16"
          fill="none"
          aria-hidden="true"
          className={`${className} text-[#8a6a3f] dark:text-[#c9a875]`}
        >
          <rect
            x="2.4"
            y="2.4"
            width="11.2"
            height="11.2"
            rx="1.8"
            stroke="currentColor"
            strokeWidth="1.2"
          />
          <path
            d="M2.4 5.6H13.6"
            stroke="currentColor"
            strokeWidth="1.15"
          />
          <path
            d="M8 2.4V5.6M8 7.5V8.6M8 10.2V11.3"
            stroke="currentColor"
            strokeWidth="1.35"
            strokeLinecap="round"
          />
        </svg>
      );

    case 'data':
    default:
      return (
        <svg
          viewBox="0 0 16 16"
          fill="none"
          aria-hidden="true"
          className={`${className} text-text-secondary`}
        >
          <path
            d="M3.25 2.1H9.55L12.75 5.3V13.9H3.25V2.1Z"
            stroke="currentColor"
            strokeWidth="1.2"
            strokeLinejoin="round"
          />
          <path
            d="M9.4 2.1V5.45H12.75"
            fill="currentColor"
            fillOpacity="0.16"
            stroke="currentColor"
            strokeWidth="1.1"
            strokeLinejoin="round"
          />
          <path
            d="M6.3 8.1L4.9 9.5L6.3 10.9M9.7 8.1L11.1 9.5L9.7 10.9"
            stroke="currentColor"
            strokeWidth="1.15"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        </svg>
      );
  }
}
