import fs from 'node:fs';
import path from 'node:path';

// Only the main process can enqueue a path. The renderer can request an open
// after the project provider mounts, including after onboarding or a reload.
const pending = new Map<string, string>();

export function queueLaunchArchive(argv: string[], packaged: boolean): boolean {
  for (let i = packaged ? 1 : 2; i < argv.length; i++) {
    if (argv[i] === '--dir') {
      i++;
      continue;
    }
    const file = argv[i].replace(/^"(.+)"$/, '$1');
    if (path.extname(file).toLowerCase() !== '.pac' || !path.isAbsolute(file)) continue;
    if (process.platform === 'win32' && !/^[a-z]:[\\/][^:]*$/i.test(file)) continue;
    try {
      if (!fs.lstatSync(file, { throwIfNoEntry: false })?.isFile()) continue;
    } catch {
      continue;
    }
    const absolute = path.resolve(file);
    pending.set(process.platform === 'win32' ? absolute.toLowerCase() : absolute, absolute);
    return true;
  }
  return false;
}

export function takeLaunchArchive(): string | undefined {
  const next = pending.entries().next();
  if (next.done) return;
  pending.delete(next.value[0]);
  return next.value[1];
}
