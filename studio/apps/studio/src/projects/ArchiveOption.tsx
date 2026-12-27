import { CircleAlert } from 'lucide-react';
import { HintTooltip } from '../components/ui/Tooltip';

export function ArchiveOption({
  label,
  hint,
  checked,
  disabled,
  onChange,
}: {
  label: string;
  hint: string;
  checked: boolean;
  disabled: boolean;
  onChange: (checked: boolean) => void;
}) {
  return (
    <div className="flex items-center gap-1.5">
      <label className="flex cursor-pointer items-center gap-2 text-sm text-text-primary">
        <input
          type="checkbox"
          className="size-4 accent-[var(--pc-accent)]"
          checked={checked}
          disabled={disabled}
          onChange={(event) => onChange(event.target.checked)}
        />
        {label}
      </label>
      <HintTooltip content={hint} side="bottom" align="end" className="text-pretty">
        <button
          type="button"
          aria-label={hint}
          className="inline-flex size-5 cursor-help items-center justify-center"
        >
          <CircleAlert
            aria-hidden="true"
            className="size-3.5 shrink-0 text-text-tertiary transition-colors hover:text-text-secondary"
            strokeWidth={1.75}
          />
        </button>
      </HintTooltip>
    </div>
  );
}
