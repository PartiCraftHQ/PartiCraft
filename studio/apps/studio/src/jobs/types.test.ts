import { expect, it } from 'vitest';
import { parseJobLink } from './types';
it('accepts only internal job identities, never arbitrary URLs or paths', () => {
  expect(parseJobLink('tianix-job:mpm:job-abc123')).toEqual({
    backend: 'mpm',
    job_id: 'job-abc123',
  });
  expect(parseJobLink('tianix-job:compute:run-abc123')?.backend).toBe('compute');
  for (const link of [
    'file:///D:/private',
    'tianix-job:mpm:../../file',
    'tianix-job:mpm:job-abc?url=http://other',
    'javascript:alert(1)',
  ])
    expect(parseJobLink(link)).toBeNull();
});
