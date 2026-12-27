import { TianixMark } from './TianixMark';
import { cn } from '../utils';
export default function TianixLogo({className='',size='default'}:{className?:string;size?:'default'|'small';hover?:boolean}) {
  return <TianixMark className={cn(size==='small'?'h-8 w-8':'h-16 w-16',className)} />;
}
