import * as React from 'react';
import * as SelectPrimitive from '@radix-ui/react-select';
import { ChevronDown, CircleIcon } from 'lucide-react';
import { cn } from '../../utils';
import { HintTooltip } from './Tooltip';

const EMPTY_VALUE_SENTINEL = '__EMPTY_OPTION__';

export interface AppSelectOption {
  value: string;
  label: React.ReactNode;
  disabled?: boolean;
  title?: string;
}

export interface AppSelectGroup {
  label: React.ReactNode;
  options: AppSelectOption[];
}

export interface AppSelectProps {
  value?: string;
  defaultValue?: string;
  onValueChange?: (value: string) => void;
  options?: AppSelectOption[];
  groups?: AppSelectGroup[];
  placeholder?: React.ReactNode;
  size?: 'md' | 'sm' | 'xs';
  tone?: 'default' | 'viewport';
  disabled?: boolean;
  id?: string;
  name?: string;
  title?: string;
  className?: string;
  contentClassName?: string;
  onOpenChange?: (open: boolean) => void;
  align?: 'start' | 'center' | 'end';
  side?: 'top' | 'right' | 'bottom' | 'left';
  'aria-label'?: string;
  'aria-labelledby'?: string;
  'data-testid'?: string;
}

function encodeValue(value: string | undefined): string | undefined {
  if (value === undefined) return undefined;
  return value === '' ? EMPTY_VALUE_SENTINEL : value;
}

function decodeValue(value: string): string {
  return value === EMPTY_VALUE_SENTINEL ? '' : value;
}

const triggerSizeClasses: Record<NonNullable<AppSelectProps['size']>, string> = {
  md: 'h-9 px-3 py-1.5 text-sm rounded-lg gap-2',
  sm: 'h-8 px-2.5 py-1 text-xs rounded-lg gap-1.5',
  xs: 'h-6 px-2 py-0.5 text-xs leading-[1.45] rounded gap-1',
};

const itemSizeClasses: Record<NonNullable<AppSelectProps['size']>, string> = {
  md: 'py-1.5 pr-2.5 pl-8 text-sm',
  sm: 'py-1.5 pr-2 pl-7 text-xs',
  xs: 'py-1 pr-2 pl-6 text-xs leading-[1.45]',
};

const indicatorSizeClasses: Record<NonNullable<AppSelectProps['size']>, string> = {
  md: 'left-2.5 size-3.5',
  sm: 'left-2 size-3',
  xs: 'left-1.5 size-2.5',
};

const iconSizeClasses: Record<NonNullable<AppSelectProps['size']>, string> = {
  md: 'size-4',
  sm: 'size-3.5',
  xs: 'size-3',
};

export function AppSelect({
  value,
  defaultValue,
  onValueChange,
  options,
  groups,
  placeholder,
  size = 'md',
  tone = 'default',
  disabled,
  id,
  name,
  title,
  className,
  contentClassName,
  onOpenChange,
  align = 'start',
  side = 'bottom',
  'aria-label': ariaLabel,
  'aria-labelledby': ariaLabelledBy,
  'data-testid': dataTestId,
}: AppSelectProps) {
  const isViewport = tone === 'viewport';

  const selectedLabel = React.useMemo(() => {
    if (value === undefined) return undefined;
    const flat = [
      ...(options ?? []),
      ...(groups ? groups.flatMap((group) => group.options) : []),
    ];
    return flat.find((opt) => opt.value === value)?.label;
  }, [value, options, groups]);

  const triggerToneClass = isViewport
    ? 'border-[var(--viewport-border,var(--color-border-primary))] bg-[var(--viewport-background,var(--color-background-primary))] text-[var(--viewport-text,var(--color-text-primary))] hover:border-[var(--viewport-accent,var(--color-border-tertiary))] focus-visible:ring-[var(--viewport-accent,var(--color-ring-primary))]'
    : 'border-border-primary bg-surface-raised text-text-primary hover:border-border-tertiary focus-visible:ring-ring-primary';

  // Portal mounts on document.body outside local .particle-viewport CSS variable scopes,
  // so portaled Content / Item / Group Label always use opaque global theme tokens.
  const contentToneClass = 'border-border-primary bg-background-primary text-text-primary';

  const itemToneClass =
    'focus:bg-background-secondary focus:text-text-primary data-[highlighted]:bg-background-secondary data-[highlighted]:text-text-primary';

  const renderItem = (opt: AppSelectOption) => (
    <SelectPrimitive.Item
      key={opt.value === '' ? EMPTY_VALUE_SENTINEL : opt.value}
      value={opt.value === '' ? EMPTY_VALUE_SENTINEL : opt.value}
      disabled={opt.disabled}
      className={cn(
        'relative flex w-full cursor-default select-none items-center rounded-sm outline-hidden transition-colors data-[disabled]:pointer-events-none data-[disabled]:opacity-50',
        itemSizeClasses[size],
        itemToneClass
      )}
    >
      <span
        className={cn(
          'pointer-events-none absolute flex items-center justify-center',
          indicatorSizeClasses[size]
        )}
      >
        <SelectPrimitive.ItemIndicator>
          <CircleIcon className={cn(size === 'xs' ? 'size-1.5' : 'size-2', 'fill-current')} />
        </SelectPrimitive.ItemIndicator>
      </span>
      <SelectPrimitive.ItemText>{opt.label}</SelectPrimitive.ItemText>
    </SelectPrimitive.Item>
  );

  return (
    <SelectPrimitive.Root
      value={encodeValue(value)}
      defaultValue={encodeValue(defaultValue)}
      onValueChange={(next) => {
        // Guard against Radix SelectBubbleInput inside a <form> dispatching ""
        // when a controlled value changes before the Portal mounts its items.
        // Real empty options are always encoded as EMPTY_VALUE_SENTINEL.
        if (next === '') return;
        onValueChange?.(decodeValue(next));
      }}
      onOpenChange={onOpenChange}
      disabled={disabled}
      name={name}
    >
      <HintTooltip content={title} side="top">
        <SelectPrimitive.Trigger
          id={id}
          aria-label={ariaLabel}
          aria-labelledby={ariaLabelledBy}
          data-testid={dataTestId}
          data-value={value}
          data-slot="app-select-trigger"
          className={cn(
            'inline-flex w-full items-center justify-between border transition-colors outline-none focus-visible:ring-1 disabled:cursor-not-allowed disabled:opacity-50 [&>span]:truncate [&>span]:text-left',
            triggerSizeClasses[size],
            triggerToneClass,
            className
          )}
        >
          <SelectPrimitive.Value placeholder={placeholder}>
            {selectedLabel}
          </SelectPrimitive.Value>
          <SelectPrimitive.Icon asChild>
            <ChevronDown
              className={cn(
                'shrink-0 opacity-75',
                iconSizeClasses[size],
                isViewport
                  ? 'text-[var(--viewport-muted,var(--color-text-secondary))]'
                  : 'text-text-secondary'
              )}
            />
          </SelectPrimitive.Icon>
        </SelectPrimitive.Trigger>
      </HintTooltip>
      <SelectPrimitive.Portal>
        <SelectPrimitive.Content
          position="popper"
          side={side}
          align={align}
          sideOffset={4}
          data-slot="app-select-content"
          className={cn(
            'no-drag z-[260] max-h-[var(--radix-select-content-available-height)] min-w-[var(--radix-select-trigger-width)] overflow-hidden rounded-xl border p-1 shadow-lg data-[state=open]:animate-in data-[state=closed]:animate-out data-[state=closed]:fade-out-0 data-[state=open]:fade-in-0 data-[state=closed]:zoom-out-95 data-[state=open]:zoom-in-95',
            contentToneClass,
            contentClassName
          )}
        >
          <SelectPrimitive.Viewport className="max-h-72 overflow-y-auto space-y-0.5 p-0.5">
            {options?.map(renderItem)}
            {groups?.map((group, idx) => (
              <SelectPrimitive.Group key={idx}>
                <SelectPrimitive.Label
                  className="px-2 py-1 text-xs leading-[1.45] font-medium text-text-secondary"
                >
                  {group.label}
                </SelectPrimitive.Label>
                {group.options.map(renderItem)}
              </SelectPrimitive.Group>
            ))}
          </SelectPrimitive.Viewport>
        </SelectPrimitive.Content>
      </SelectPrimitive.Portal>
    </SelectPrimitive.Root>
  );
}

export default AppSelect;
