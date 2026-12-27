import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';
import { buildCSP } from '../csp';

function directives(policy: string) {
  return new Map(policy.split(';').filter(Boolean).map((entry) => {
    const [name, ...sources] = entry.trim().split(/\s+/);
    return [name, sources] as const;
  }));
}

function htmlPolicy() {
  const html = readFileSync(resolve(process.cwd(), 'index.html'), 'utf8');
  const doc = new DOMParser().parseFromString(html, 'text/html');
  return doc.querySelector('meta[http-equiv="Content-Security-Policy"]')!.getAttribute('content')!;
}

describe('standard inline tool audio under both renderer policies', () => {
  it('allows native data, blob, and particraft-media playback in the main response policy', () => {
    expect(directives(buildCSP()).get('media-src')).toEqual([
      "'self'",
      'data:',
      'blob:',
      'particraft-media:',
      'mediastream:',
    ]);
  });

  it('allows the same media sources in the intersecting HTML meta policy', () => {
    expect(directives(htmlPolicy()).get('media-src')).toEqual([
      "'self'",
      'data:',
      'blob:',
      'particraft-media:',
      'mediastream:',
    ]);
  });

  it('does not broaden scripts, defaults, objects or backend connections for audio', () => {
    for (const policy of [buildCSP(), htmlPolicy()]) {
      const actual = directives(policy);
      expect(actual.get('default-src')).toEqual(["'self'"]);
      expect(actual.get('script-src')).toEqual(["'self'", "'unsafe-inline'"]);
      expect(actual.get('object-src')).toEqual(["'none'"]);
      expect(actual.get('connect-src')).not.toContain('data:');
    }
  });
});
