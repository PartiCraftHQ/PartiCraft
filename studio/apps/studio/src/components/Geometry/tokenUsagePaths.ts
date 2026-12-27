type Point = { index: number; x: number; y: number };

export function tokenUsagePaths(points: Point[], baseline: number) {
  const isAdjacent = (a: Point | undefined, b: Point | undefined) =>
    a !== undefined && b !== undefined && b.index === a.index + 1;
  const slopeBetween = (a: Point, b: Point) => (b.y - a.y) / (b.x - a.x);
  const slopes = points.map((point, index) => {
    const previous = points[index - 1];
    const next = points[index + 1];
    const before = previous && isAdjacent(previous, point) ? slopeBetween(previous, point) : 0;
    const after = next && isAdjacent(point, next) ? slopeBetween(point, next) : 0;
    if (!isAdjacent(previous, point)) return after;
    if (!isAdjacent(point, next)) return before;
    // A monotone tangent rounds peaks and troughs without inventing larger values.
    return before * after > 0 ? (2 * before * after) / (before + after) : 0;
  });

  let line = '';
  let area = '';
  let gaps = '';
  for (const [index, point] of points.entries()) {
    const previous = points[index - 1];
    if (previous && isAdjacent(previous, point)) {
      const dx = (point.x - previous.x) / 3;
      const segment = `C${previous.x + dx},${previous.y + dx * slopes[index - 1]} ${point.x - dx},${point.y - dx * slopes[index]} ${point.x},${point.y}`;
      line += segment;
      area += segment;
    } else {
      line += `M${point.x},${point.y}`;
      area += `M${point.x},${baseline}L${point.x},${point.y}`;
      if (previous) gaps += `M${previous.x},${previous.y}L${point.x},${point.y}`;
    }
    if (!isAdjacent(point, points[index + 1])) area += `L${point.x},${baseline}Z`;
  }
  return { line, area, gaps };
}
