import fs from 'node:fs';
import path from 'node:path';
import { randomUUID } from 'node:crypto';
import type { NativeExecutionMode } from '../utils/settings';

export function isNativeExecutionMode(value: unknown): value is NativeExecutionMode {
  return value === 'auto' || value === 'inline';
}

export function readNativeExecutionMode(
  runtimeRoot: string,
  fallback: NativeExecutionMode,
  dataRoot?: string
): NativeExecutionMode {
  try {
    const stored: unknown = JSON.parse(
      fs.readFileSync(nativeSettingsFile(runtimeRoot, dataRoot), 'utf8')
    );
    if (typeof stored !== 'object' || stored === null || Array.isArray(stored))
      throw new Error('Invalid native execution settings.');
    const mode = (stored as Record<string, unknown>).native_execution_mode;
    return isNativeExecutionMode(mode) ? mode : fallback;
  } catch (error) {
    if ((error as { code?: string }).code === 'ENOENT') return fallback;
    throw error;
  }
}

/** Mirror only this preference; memory thresholds and watchdog settings remain intact. */
export function syncNativeExecutionMode(
  runtimeRoot: string,
  mode: NativeExecutionMode,
  dataRoot?: string
): void {
  const filename = nativeSettingsFile(runtimeRoot, dataRoot);
  let settings: Record<string, unknown> = {};
  try {
    const stored: unknown = JSON.parse(fs.readFileSync(filename, 'utf8'));
    if (typeof stored !== 'object' || stored === null || Array.isArray(stored))
      throw new Error('Invalid native execution settings.');
    settings = stored as Record<string, unknown>;
  } catch (error) {
    if ((error as { code?: string }).code !== 'ENOENT') throw error;
  }
  if (settings.native_execution_mode === mode) return;
  fs.mkdirSync(path.dirname(filename), { recursive: true });
  const temporary = `${filename}.${randomUUID()}.tmp`;
  try {
    fs.writeFileSync(
      temporary,
      JSON.stringify({ ...settings, native_execution_mode: mode }, null, 2)
    );
    fs.renameSync(temporary, filename);
  } finally {
    fs.rmSync(temporary, { force: true });
  }
}

function nativeSettingsFile(runtimeRoot: string, dataRoot?: string): string {
  return path.resolve(dataRoot ?? path.resolve(runtimeRoot, '../data'), 'native-geometry/settings.json');
}
