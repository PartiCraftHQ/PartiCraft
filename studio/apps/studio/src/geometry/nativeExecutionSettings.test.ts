import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { afterEach, expect, it } from 'vitest';
import {
  isNativeExecutionMode,
  readNativeExecutionMode,
  syncNativeExecutionMode,
} from './nativeExecutionSettings';
import { defaultSettings } from '../utils/settings';

const roots: string[] = [];
function fixture() {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'particraft-native-settings-'));
  roots.push(root);
  return {
    runtime: path.join(root, 'runtime'),
    filename: path.join(root, 'data/native-geometry/settings.json'),
  };
}
afterEach(() => {
  for (const root of roots.splice(0)) {
    if (
      path.dirname(root) !== path.resolve(os.tmpdir()) ||
      !path.basename(root).startsWith('particraft-native-settings-')
    )
      throw new Error('Unexpected cleanup target');
    fs.rmSync(root, { recursive: true, force: true });
  }
});

it('defaults to automatic execution and validates the escape switch', () => {
  expect(defaultSettings.native_execution_mode).toBe('auto');
  expect(isNativeExecutionMode('auto')).toBe(true);
  expect(isNativeExecutionMode('inline')).toBe(true);
  for (const value of [null, 'worker', '', {}, true])
    expect(isNativeExecutionMode(value)).toBe(false);
});

it('persists the switch to the native runtime while retaining memory and watchdog overrides', () => {
  const { runtime, filename } = fixture();
  expect(readNativeExecutionMode(runtime, 'auto')).toBe('auto');
  syncNativeExecutionMode(runtime, 'auto');
  fs.writeFileSync(
    filename,
    JSON.stringify({
      native_execution_mode: 'auto',
      memory_policy: { gui_max_processes: 1 },
      inline_watchdog_seconds: 22,
    })
  );
  syncNativeExecutionMode(runtime, 'inline');
  expect(readNativeExecutionMode(runtime, 'auto')).toBe('inline');
  expect(JSON.parse(fs.readFileSync(filename, 'utf8'))).toEqual({
    native_execution_mode: 'inline',
    memory_policy: { gui_max_processes: 1 },
    inline_watchdog_seconds: 22,
  });
  const modified = fs.statSync(filename).mtimeMs;
  syncNativeExecutionMode(runtime, 'inline');
  expect(fs.statSync(filename).mtimeMs).toBe(modified);
  expect(fs.readdirSync(path.dirname(filename))).toEqual(['settings.json']);
});

it('reports damaged settings instead of overwriting memory overrides', () => {
  const { runtime, filename } = fixture();
  syncNativeExecutionMode(runtime, 'auto');
  fs.writeFileSync(filename, '{damaged');
  expect(() => syncNativeExecutionMode(runtime, 'inline')).toThrow();
  expect(fs.readFileSync(filename, 'utf8')).toBe('{damaged');
});

it('keeps isolated desktop settings separate from the installation default', () => {
  const { runtime, filename } = fixture();
  const isolated = path.resolve(runtime, '../acceptance-profile');
  syncNativeExecutionMode(runtime, 'auto');
  syncNativeExecutionMode(runtime, 'inline', isolated);
  expect(readNativeExecutionMode(runtime, 'inline')).toBe('auto');
  expect(readNativeExecutionMode(runtime, 'auto', isolated)).toBe('inline');
  expect(JSON.parse(fs.readFileSync(filename, 'utf8')).native_execution_mode).toBe('auto');
  expect(
    JSON.parse(fs.readFileSync(path.join(isolated, 'native-geometry/settings.json'), 'utf8'))
      .native_execution_mode
  ).toBe('inline');
});
