import * as React from 'react';
import * as TooltipPrimitive from '@radix-ui/react-tooltip';

import { cn } from '../../utils';

const TooltipProviderActiveContext = React.createContext(false);

function TooltipProvider({
  delayDuration = 180,
  skipDelayDuration = 320,
  ...props
}: React.ComponentProps<typeof TooltipPrimitive.Provider>) {
  return (
    <TooltipProviderActiveContext.Provider value={true}>
      <TooltipPrimitive.Provider
        data-slot="tooltip-provider"
        delayDuration={delayDuration}
        skipDelayDuration={skipDelayDuration}
        {...props}
      />
    </TooltipProviderActiveContext.Provider>
  );
}

function Tooltip({ ...props }: React.ComponentProps<typeof TooltipPrimitive.Root>) {
  const hasProvider = React.useContext(TooltipProviderActiveContext);
  if (hasProvider) {
    return <TooltipPrimitive.Root data-slot="tooltip" {...props} />;
  }
  return (
    <TooltipProvider>
      <TooltipPrimitive.Root data-slot="tooltip" {...props} />
    </TooltipProvider>
  );
}

function TooltipTrigger({ ...props }: React.ComponentProps<typeof TooltipPrimitive.Trigger>) {
  return <TooltipPrimitive.Trigger data-slot="tooltip-trigger" {...props} />;
}

function TooltipContent({
  className,
  arrowClassName: _arrowClassName,
  sideOffset = 6,
  children,
  ...props
}: React.ComponentProps<typeof TooltipPrimitive.Content> & { arrowClassName?: string }) {
  return (
    <TooltipPrimitive.Portal>
      <TooltipPrimitive.Content
        data-slot="tooltip-content"
        sideOffset={sideOffset}
        className={cn(
          'pc-tooltip-content z-[220] max-w-[280px] w-fit origin-(--radix-tooltip-content-transform-origin) rounded-lg border border-border-primary px-2.5 py-1.5 text-xs leading-[1.45] font-medium text-text-primary text-balance select-none pointer-events-none',
          className
        )}
        {...props}
      >
        {children}
      </TooltipPrimitive.Content>
    </TooltipPrimitive.Portal>
  );
}

interface HintTooltipProps {
  content?: React.ReactNode;
  side?: React.ComponentProps<typeof TooltipPrimitive.Content>['side'];
  align?: React.ComponentProps<typeof TooltipPrimitive.Content>['align'];
  sideOffset?: number;
  className?: string;
  delayDuration?: number;
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
  children: React.ReactElement<Record<string, unknown>>;
}

/**
 * Lightweight theme-adaptive replacement for native HTML `title="..."` attributes.
 * Preserves accessibility (`data-tooltip`) without triggering OS white tooltip boxes.
 */
function HintTooltip({
  content,
  side = 'top',
  align = 'center',
  sideOffset = 6,
  className,
  delayDuration,
  open,
  onOpenChange,
  children,
}: HintTooltipProps) {
  if (content === undefined || content === null || content === '') {
    return children;
  }
  const stringContent = typeof content === 'string' ? content : undefined;
  const triggerChild = stringContent
    ? React.cloneElement(children, { 'data-tooltip': stringContent })
    : children;
  return (
    <Tooltip delayDuration={delayDuration} open={open} onOpenChange={onOpenChange}>
      <TooltipTrigger asChild>{triggerChild}</TooltipTrigger>
      <TooltipContent side={side} align={align} sideOffset={sideOffset} className={className}>
        {content}
      </TooltipContent>
    </Tooltip>
  );
}

export { Tooltip, TooltipTrigger, TooltipContent, TooltipProvider, HintTooltip };
