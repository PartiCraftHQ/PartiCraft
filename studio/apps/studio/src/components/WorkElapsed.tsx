import { useEffect, useState } from 'react';
import { compactWorkDuration } from '../utils/workTiming';
export function WorkElapsed({
  startedAt,
  completedAt,
  running,
  tool = false,
}: {
  startedAt?: number;
  completedAt?: number;
  running: boolean;
  tool?: boolean;
}) {
  const [now, setNow] = useState(Date.now());
  useEffect(() => {
    if (!running) return;
    setNow(Date.now());
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [running, startedAt]);
  if (!Number.isFinite(startedAt) || (!running && !Number.isFinite(completedAt))) return null;
  const duration = (running ? now : completedAt!) - startedAt!;
  const seconds = Math.floor(duration / 1000);
  return (
    <span
      className="shrink-0 text-xs text-text-secondary tabular-nums"
      data-testid={tool ? 'tool-elapsed' : 'work-elapsed'}
    >
      {!tool && seconds >= 60 && seconds < 120
        ? `1m ${String(seconds % 60).padStart(2, '0')}s`
        : compactWorkDuration(duration)}
    </span>
  );
}
