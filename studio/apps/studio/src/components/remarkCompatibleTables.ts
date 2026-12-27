interface MarkdownPosition {
  start: { offset?: number };
  end: { offset?: number };
}

interface MarkdownNode {
  type: string;
  value?: string;
  children?: MarkdownNode[];
  position?: MarkdownPosition;
}

/** Split only actual, unescaped GFM separators; retain every explicit cell. */
function cells(line: string): string[] | null {
  const value = line.trim();
  if (!value.startsWith('|') || !value.endsWith('|')) return null;
  const result: string[] = [];
  let start = 1;
  let escaped = false;
  for (let i = 1; i < value.length; i++) {
    if (escaped) {
      escaped = false;
    } else if (value[i] === '\\') {
      escaped = true;
    } else if (value[i] === '|') {
      result.push(value.slice(start, i).trim());
      start = i + 1;
    }
  }
  return start === value.length ? result : null;
}

/**
 * Compatibility is confined to a rejected, plain-text table paragraph.
 * No content cells are inserted, removed, merged or reordered. A missing
 * delimiter for one explicitly empty gutter is recoverable only when every
 * header/body row identifies that same, unique interior column.
 */
function tableSource(source: string): string | null {
  const lines = source.split(/\r?\n/);
  if (lines.length < 4 || /[`$<>\[\]]/.test(source)) return null;
  const alignment = cells(lines[1]);
  if (!alignment || !alignment.every((cell) => /^:?-{3,}:?$/.test(cell))) return null;
  const rows = lines.slice(2).map(cells);
  if (rows.some((row) => !row)) return null;
  const body = rows as string[][];
  const count = body[0].length;
  if (count < 2 || body.some((row) => row.length !== count)) return null;

  // Tight scalar magnitude bars followed by an explicit unit group can be
  // interpreted without joining arbitrary words/cells. Outside this exact
  // header context, including bare |x| or any code/math, preserve the source.
  const header = lines[0].replace(
    /(?<![\\|])\|([A-Za-z][A-Za-z0-9_]{0,31})\|(?=\s*(?:\([^|\r\n]+\)|（[^|\r\n]+）))/g,
    '\\|$1\\|'
  );
  const headings = cells(header);
  if (!headings || headings.length !== count) return null;
  let delimiter = lines[1];
  if (alignment.length === count - 1) {
    const empty = headings.flatMap((cell, index) =>
      index > 0 && index < count - 1 && !cell && body.every((row) => !row[index])
        ? [index]
        : []
    );
    if (empty.length !== 1) return null;
    const restored = [...alignment];
    restored.splice(empty[0], 0, '---');
    delimiter = `|${restored.join('|')}|`;
  } else if (alignment.length !== count) {
    return null;
  }
  if (header === lines[0] && delimiter === lines[1]) return null;
  return [header, delimiter, ...lines.slice(2)].join('\n');
}

function withoutFragmentPositions(node: MarkdownNode): MarkdownNode {
  const { position: _position, ...copy } = node;
  if (copy.children) copy.children = copy.children.map(withoutFragmentPositions);
  return copy;
}

/** Display-only fallback; the saved message and VFile source remain untouched. */
export function remarkCompatibleTables(this: { parse(source: string): MarkdownNode }) {
  const processor = this;
  return (tree: MarkdownNode, file: { value?: unknown }) => {
    if (typeof file.value !== 'string') return;
    const source = file.value;
    const visit = (parent: MarkdownNode) => {
      if (!parent.children) return;
      parent.children = parent.children.map((node) => {
        if (
          node.type === 'paragraph' &&
          node.children?.every((child) => child.type === 'text' || child.type === 'break')
        ) {
          const start = node.position?.start.offset;
          const end = node.position?.end.offset;
          if (typeof start === 'number' && typeof end === 'number') {
            const repaired = tableSource(source.slice(start, end));
            if (repaired) {
              // Reuse the same configured GFM/math parser; parse does not run
              // this transform recursively. Only one real table is accepted.
              const parsed = processor.parse(repaired);
              const table = parsed.children?.[0];
              if (parsed.children?.length === 1 && table?.type === 'table') {
                return { ...withoutFragmentPositions(table), position: node.position };
              }
            }
          }
        }
        if (!['code', 'inlineCode', 'math', 'inlineMath', 'table'].includes(node.type)) visit(node);
        return node;
      });
    };
    visit(tree);
  };
}
