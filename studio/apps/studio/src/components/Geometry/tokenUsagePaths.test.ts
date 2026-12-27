import { expect, it } from 'vitest';
import { tokenUsagePaths } from './tokenUsagePaths';

it('passes through the measured points and keeps a long gap out of the filled area', () => {
  const { line, area, gaps } = tokenUsagePaths(
    [
      { index: 0, x: 0, y: 7 },
      { index: 1, x: 3, y: 1 },
      { index: 2, x: 6, y: 7 },
      { index: 4, x: 12, y: 4 },
    ],
    10
  );

  expect(line).toBe('M0,7C1,5 2,1 3,1C4,1 5,5 6,7M12,4');
  expect(area).toBe('M0,10L0,7C1,5 2,1 3,1C4,1 5,5 6,7L6,10ZM12,10L12,4L12,10Z');
  expect(gaps).toBe('M6,7L12,4');
});
