import { TianixMark } from './TianixMark';
export default function TianixActivity({
  className = '',
}: {
  className?: string;
  cycleInterval?: number;
}) {
  return <TianixMark className={'h-4 w-4 pc-loading-mark ' + className} />;
}
