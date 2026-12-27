import { expect, it } from 'vitest';
import { computeFieldValidity } from '../components/Simulation/particleMask';
import { decodeScalarColumn, hydrateBinaryViews } from './frameViews';
import type { CadReply } from './precisionCad';

it.each([
  { data: [2, 5, null, 4], range: [2, 5] },
  { data: [-5, -2, null, -4], range: [-5, -2] },
  { data: [-2, 0, null, 4], range: [-2, 4] },
  { data: [null, null, null, null], range: undefined },
])('keeps the MPB mask and finite range for JSON $data', ({ data, range }) => {
  const scalars = Object.freeze({ pressure: Object.freeze(data) });
  const phase = Object.freeze({ scalars });
  const reply = hydrateBinaryViews({
    ok: true, result: { result_frame: { phases: { water: phase, solid: phase } } },
  } as unknown as CadReply);
  if (!reply.ok || !('result_frame' in reply.result)) throw Error('Missing result frame');
  const binary = new Float32Array(data.map((v) => v ?? NaN));
  expect(decodeScalarColumn(binary)).toBe(binary);
  for (const result of Object.values(reply.result.result_frame.phases!)) {
    const values = result.scalars.pressure;
    expect(values).toEqual(binary);
    const mask = computeFieldValidity(values as Float32Array, data.length);
    expect(mask).toEqual(computeFieldValidity(binary, data.length));
    expect(mask.range).toEqual(range);
    expect(data[2]).toBeNull();
  }
});
