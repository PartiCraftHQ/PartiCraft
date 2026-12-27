import type { ComponentProps } from 'react';
import paths from '../images/particraft-paths.json';
import { PartiCraftWings, TianixMark } from './TianixMark';

export function PartiCraftLogo(props: ComponentProps<'svg'>) {
  return (
    <svg
      role="img"
      aria-label="PartiCraft"
      {...props}
      viewBox="0 0 1485 381"
      preserveAspectRatio="xMinYMid meet"
    >
      <PartiCraftWings />
      <path fill="var(--pc-wordmark, #212D39)" fillRule="evenodd" d={paths.wordmark} />
    </svg>
  );
}

export function PartiCraftMark({
  className = '',
  size = 22,
}: {
  className?: string;
  size?: number;
}) {
  return (
    <TianixMark
      data-testid="sidebar-collapsed-logo-mark"
      style={{ width: size, height: size }}
      className={`shrink-0 ${className}`}
    />
  );
}
