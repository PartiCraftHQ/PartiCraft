import { cn } from '../../utils';

function Skeleton({ className, ...props }: React.ComponentProps<'div'>) {
  return (
    <div
      data-slot="skeleton"
      className={cn('bg-text-primary/[0.06] dark:bg-text-primary/[0.07] animate-pulse rounded-lg', className)}
      {...props}
    />
  );
}

export { Skeleton };
