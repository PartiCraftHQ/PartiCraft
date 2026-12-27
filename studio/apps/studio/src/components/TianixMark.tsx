import type { ComponentProps } from 'react';
import paths from '../images/particraft-paths.json';

/** The unoutlined artwork is shared by the standalone mark and the wordmark. */
export function PartiCraftWings() {
  return (
    <>
      <path fill="var(--pc-wing, #212D39)" d={paths.primary} />
      <path fill="var(--pc-wing-blue, #126AF0)" d={paths.accent} />
    </>
  );
}

export function TianixMark(props: ComponentProps<'svg'>) {
  return (
    <svg aria-hidden="true" {...props} viewBox="0 0 398 381" preserveAspectRatio="xMidYMid meet">
      <PartiCraftWings />
    </svg>
  );
}
