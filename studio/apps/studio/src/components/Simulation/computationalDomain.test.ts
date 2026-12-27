import { describe, expect, it } from 'vitest';
import { domainBounds, domainGridScale, hasDomainGrid, modelBounds } from './computationalDomain';
import type { ComputationalDomain } from './simulationClient';

const domain: ComputationalDomain = {
  solver: 'mpm',
  source: 'input',
  units: 'm',
  bounding_box: [
    [-1, 0, 0],
    [2, 3, 4],
  ],
  fixed_planes: [],
  outlet_planes: [],
};

describe('fixed MPM domain coordinates', () => {
  it('converts a physical domain to imported millimetre geometry without changing it', () => {
    expect(domainBounds(domain, 'mm')).toEqual([
      [-1000, 0, 0],
      [2000, 3000, 4000],
    ]);
    expect(domain.bounding_box).toEqual([
      [-1, 0, 0],
      [2, 3, 4],
    ]);
    expect(domainBounds(domain, 'model units')).toBeUndefined();
  });
  it('keeps the domain independent from changing particles and material display bounds', () => {
    const geometry = {
      bounding_box: [
        [0, 0, 0],
        [1, 1, 1],
      ],
    };
    const later = [
      [0.5, 0.1, 0.1],
      [1.5, 2, 3],
    ];
    expect(modelBounds(geometry, later)).toEqual([
      [0, 0, 0],
      [1.5, 2, 3],
    ]);
    expect(domainBounds(domain)).toEqual([
      [-1, 0, 0],
      [2, 3, 4],
    ]);
    expect(domainBounds(undefined)).toBeUndefined();
  });
  it('does not display invalid domains', () => {
    expect(
      domainBounds({
        ...domain,
        bounding_box: [
          [0, 0, 0],
          [1, 0, 1],
        ],
      })
    ).toBeUndefined();
    expect(
      domainBounds({
        ...domain,
        bounding_box: [
          [0, 0, 0],
          [NaN, 1, 1],
        ],
      })
    ).toBeUndefined();
  });
  it('validates structured and octree computational grids and unit conversion scale', () => {
    expect(hasDomainGrid(domain, 'm')).toBe(false);
    expect(domainGridScale(domain, 'mm')).toBeUndefined();

    const orthoDomain: ComputationalDomain = {
      ...domain,
      grid: {
        kind: 'orthogonal',
        cell_count: 12,
        axes_m: { x: [-1, 0, 0.5, 2], y: [0, 1, 3], z: [0, 4] },
      },
    };
    expect(domainGridScale(orthoDomain, 'mm')).toBe(1000);
    expect(domainGridScale(orthoDomain, 'model units')).toBeUndefined();
    expect(hasDomainGrid(orthoDomain, 'mm')).toBe(true);
    expect(hasDomainGrid(orthoDomain, 'model units')).toBe(false);

    const octreeDomain: ComputationalDomain = {
      ...domain,
      grid: {
        kind: 'octree',
        cell_count: 15,
        max_level: 2,
        edges_m: new Float32Array([0, 0, 0, 1, 0, 0]),
      },
    };
    expect(hasDomainGrid(octreeDomain, 'm')).toBe(true);
  });
});
