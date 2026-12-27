import { describe, expect, it } from 'vitest';
import { buildPreviewGridGeometry } from './PrecisionCadViewport';

describe('buildPreviewGridGeometry exact universal grid display', () => {
  it('preserves every grid line on a 37x29x19 uniform grid without 12-line or 24-line decimation', () => {
    const xs = Array.from({ length: 38 }, (_, i) => i * 25);
    const ys = Array.from({ length: 30 }, (_, j) => -100 + j * 25);
    const zs = Array.from({ length: 20 }, (_, k) => 50 + k * 25);

    const geometry = buildPreviewGridGeometry(
      {
        grid_kind: 'uniform',
        axes_mm: { x: xs, y: ys, z: zs },
      },
      [10, -20, 5]
    );

    const pos = geometry.getAttribute('position');
    expect(pos).toBeDefined();
    const expectedLineCount = ys.length * zs.length + xs.length * zs.length + xs.length * ys.length;
    expect(expectedLineCount).toBe(30 * 20 + 38 * 20 + 38 * 30);
    expect(pos.count).toBe(expectedLineCount * 2);

    // Every graded/uniform X coordinate (shifted by origin.x = 10) must appear in the Y-spanning lines
    const uniqueX = new Set<number>();
    const arr = pos.array as Float32Array;
    const yLinesStart = ys.length * zs.length * 6;
    const yLinesEnd = yLinesStart + xs.length * zs.length * 6;
    for (let i = yLinesStart; i < yLinesEnd; i += 6) {
      uniqueX.add(arr[i]!);
    }
    expect(uniqueX.size).toBe(38);
    expect(Array.from(uniqueX).sort((a, b) => a - b)).toEqual(xs.map((x) => x - 10));
    geometry.dispose();
  });

  it('preserves exact non-uniform graded orthogonal coordinates across fine and coarse windows', () => {
    const xs = [0, 50, 100, 110, 120, 130, 140, 200, 300];
    const ys = [0, 40, 80, 90, 100, 160];
    const zs = [0, 25, 50, 125];

    const geometry = buildPreviewGridGeometry(
      {
        grid_kind: 'orthogonal',
        axes_mm: { x: xs, y: ys, z: zs },
      },
      [0, 0, 0]
    );

    const pos = geometry.getAttribute('position');
    const expectedLines = ys.length * zs.length + xs.length * zs.length + xs.length * ys.length;
    expect(pos.count).toBe(expectedLines * 2);

    const arr = pos.array as Float32Array;
    const seenX = new Set<number>();
    const yStart = ys.length * zs.length * 6;
    const yEnd = yStart + xs.length * zs.length * 6;
    for (let i = yStart; i < yEnd; i += 6) {
      seenX.add(arr[i]!);
    }
    expect(Array.from(seenX).sort((a, b) => a - b)).toEqual(xs);
    geometry.dispose();
  });

  it('renders octree leaf wireframe edges verbatim with display-origin translation', () => {
    const edgesMm = [
      0, 0, 0, 100, 0, 0,
      0, 0, 0, 0, 50, 0,
      50, 25, 0, 50, 25, 25,
    ];
    const geometry = buildPreviewGridGeometry(
      {
        grid_kind: 'octree',
        axes_mm: { x: [0, 100], y: [0, 100], z: [0, 100] },
        grid_edges_mm: edgesMm,
      },
      [5, 10, 15]
    );

    const pos = geometry.getAttribute('position');
    expect(pos.count).toBe(6);
    expect(Array.from(pos.array as Float32Array)).toEqual([
      -5, -10, -15, 95, -10, -15,
      -5, -10, -15, -5, 40, -15,
      45, 15, -15, 45, 15, 10,
    ]);
    geometry.dispose();
  });
});
