import { expect, it, vi } from 'vitest';
import bundle from '../../../../contracts/host_public/fixtures/conformance_bundle.json';
import { validateHost, digests } from './hostPublic.generated';
import { perfTrace } from '../main/perfTrace';
import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';

it('checks all host fixtures and normalized schema digests', () => {
  for (const kind of Object.keys(digests) as (keyof typeof digests)[]) {
    const bytes = readFileSync(
      '../../contracts/host_public/' + kind + '.schema.json',
      'utf8'
    ).replace(/\r\n/g, '\n');
    expect(createHash('sha256').update(bytes).digest('hex')).toBe(digests[kind]);
    for (const value of bundle[
      `${kind}s` as 'operations' | 'resource_handles' | 'tool_receipts' | 'telemetry_records'
    ])
      expect(validateHost(kind, value)).toBe(true);
    expect(validateHost(kind, {})).toBe(false);
  }
});
it('traces only allowlisted local measurements on opt-in', () => {
  const spy = vi.spyOn(console, 'info').mockImplementation(() => {});
  try {
    vi.stubEnv('PARTICRAFT_PERF_TRACE', '0');
    expect(perfTrace(false)).toBeUndefined();
    vi.stubEnv('PARTICRAFT_PERF_TRACE', '1');
    perfTrace(true)?.(20);
    const record = JSON.parse(spy.mock.calls[0][0]);
    expect(validateHost('telemetry_record', record)).toBe(true);
    expect(validateHost('telemetry_record', { ...record, prompt: 'secret' })).toBe(false);
  } finally {
    vi.unstubAllEnvs();
    spy.mockRestore();
  }
});
