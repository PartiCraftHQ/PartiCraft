interface ProseNode {
  type: string;
  value?: string;
  children?: ProseNode[];
}

// Ordinary assistant prose can use product terminology without relabeling
// source files, code, quoted diagnostics, or technical receipts.
// Never walk quoted diagnostics, code, links, HTML, or mathematical notation.
const LITERAL = new Set([
  'code', 'inlineCode', 'blockquote', 'link', 'linkReference', 'definition',
  'image', 'imageReference', 'html', 'math', 'inlineMath',
]);

function productProse(value: string, progress: boolean): string {
  if (!progress) return value;
  return value.split('\n').map((line) => {
    if (/[\\/]|\.[a-zA-Z][a-zA-Z\d]{0,9}\b/.test(line)) return line;
    return line.replace(
      /(?<![\w./\\:-])(?:内置技能|內建技能|技能正文|技能文档|技能文件)(?![\w./\\:-])/g,
      (term) => (term === '技能正文' ? '接口说明正文' : '接口说明')
    );
  }).join('\n');
}

export function remarkProgressTerminology({
  enabled = false,
  assistant = false,
}: { enabled?: boolean; assistant?: boolean; locale?: string } = {}) {
  return (tree: ProseNode) => {
    if (!enabled && !assistant) return;
    const visit = (node: ProseNode) => {
      if (LITERAL.has(node.type)) return;
      if (node.type === 'text' && node.value) {
        node.value = productProse(node.value, enabled);
      }
      node.children?.forEach(visit);
    };
    visit(tree);
  };
}
