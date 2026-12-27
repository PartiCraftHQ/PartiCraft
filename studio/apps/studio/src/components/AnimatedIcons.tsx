import { TianixMark } from './TianixMark';
export default function TianixActivity({
  className = '',
  variant = 'thinking',
}: {
  className?: string;
  cycleInterval?: number;
  variant?: 'thinking' | 'waiting';
}) {
  return (
    <TianixMark
      className={'h-4 w-4 ' + (variant === 'thinking' ? 'pc-loading-mark ' : '') + className}
    />
  );
}
