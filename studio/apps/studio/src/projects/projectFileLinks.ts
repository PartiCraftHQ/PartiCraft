const ASSET_PATH = /^(?:\.\/)?(?:reports|models|inputs|results|scripts|runs)(?:\/|$)/i;
export const isGeometryCapturePath = (value: string): boolean =>
  /^\.particraft\/geometry\/providers\/[a-z0-9_-]+\/captures\/[^/]+\.png$/i.test(value);

const fatalUtf8Decoder = new TextDecoder('utf-8', { fatal: true });

function readHexByte(input: string, index: number): number {
  if (index + 2 >= input.length || input.charCodeAt(index) !== 0x25 /* '%' */) return -1;
  const hi = Number.parseInt(input.slice(index + 1, index + 3), 16);
  if (!Number.isInteger(hi) || hi < 0 || hi > 0xff) return -1;
  return /^[0-9a-f]{2}$/i.test(input.slice(index + 1, index + 3)) ? hi : -1;
}

/**
 * Decode valid UTF-8 percent-encoded sequences while preserving literal `%`
 * characters (such as `砂土_含水率15%_模型.step` or `压实度95%_报告.pdf`)
 * without throwing `URIError`.
 */
export function safeDecodePercent(input: string): string {
  if (!input.includes('%')) return input;
  let out = '';
  let i = 0;
  while (i < input.length) {
    if (input.charCodeAt(i) !== 0x25 /* '%' */) {
      const nextPercent = input.indexOf('%', i);
      if (nextPercent === -1) {
        out += input.slice(i);
        break;
      }
      out += input.slice(i, nextPercent);
      i = nextPercent;
    }
    const b0 = readHexByte(input, i);
    if (b0 < 0) {
      out += '%';
      i += 1;
      continue;
    }
    if (b0 <= 0x7f) {
      out += String.fromCharCode(b0);
      i += 3;
      continue;
    }
    const seqLen =
      b0 >= 0xc2 && b0 <= 0xdf
        ? 2
        : b0 >= 0xe0 && b0 <= 0xef
          ? 3
          : b0 >= 0xf0 && b0 <= 0xf4
            ? 4
            : 0;
    if (seqLen === 0) {
      out += '%';
      i += 1;
      continue;
    }
    const bytes = new Uint8Array(seqLen);
    bytes[0] = b0;
    let validContinuation = true;
    for (let k = 1; k < seqLen; k += 1) {
      const bk = readHexByte(input, i + k * 3);
      if (bk < 0x80 || bk > 0xbf) {
        validContinuation = false;
        break;
      }
      bytes[k] = bk;
    }
    if (!validContinuation) {
      out += '%';
      i += 1;
      continue;
    }
    try {
      out += fatalUtf8Decoder.decode(bytes);
      i += seqLen * 3;
    } catch {
      out += '%';
      i += 1;
    }
  }
  return out;
}

/** Recognize references without granting filesystem access; main checks ownership. */
export function projectFilePath(value: string): string | null {
  let candidate = value.trim();
  const explicitFileUrl = /^file:/i.test(candidate);
  try {
    if (/^project-file:/i.test(candidate)) candidate = safeDecodePercent(candidate.slice(13));
    else if (/^file:/i.test(candidate)) {
      const url = new URL(candidate);
      if (url.hostname && url.hostname !== 'localhost') return null;
      candidate = safeDecodePercent(url.pathname).replace(/^\/([a-z]:\/)/i, '$1');
    } else candidate = safeDecodePercent(candidate);
  } catch {
    return null;
  }
  candidate = candidate.replace(/\\/g, '/');
  if (!candidate || /[\x00-\x1f]/.test(candidate) || candidate.startsWith('//')) return null;
  if (candidate.split('/').includes('..')) return null;
  const workspacePrefix = '/api/workspace/files/';
  if (candidate.startsWith(workspacePrefix)) {
    // Historical chat destinations identify conversation assets, rather than
    // an absolute path rooted on the current Windows drive.
    candidate = candidate.slice(workspacePrefix.length);
    if (!ASSET_PATH.test(candidate)) return null;
  } else if (!explicitFileUrl && candidate.startsWith('/') && ASSET_PATH.test(candidate.slice(1))) {
    // Chat Markdown can express a conversation asset as a web-root URL.
    // Explicit file URLs retain their absolute filesystem interpretation.
    candidate = candidate.slice(1);
  }
  if (isGeometryCapturePath(candidate) || ASSET_PATH.test(candidate) || /^[a-z]:\//i.test(candidate) || candidate.startsWith('/'))
    return candidate;
  // Explicit Markdown links may use a file in the conversation root.
  if (!candidate.includes(':') && !candidate.includes('/') && /\.[a-z0-9]{1,12}$/i.test(candidate))
    return candidate;
  return null;
}

export function projectFileName(value: string): string {
  return value.replace(/\\/g, '/').replace(/\/$/, '').split('/').pop() || value;
}

interface MarkdownNode {
  type: string;
  value?: string;
  url?: string;
  children?: MarkdownNode[];
  position?: { start: { offset?: number }; end: { offset?: number } };
}

/** CommonMark unescapes `\.` before URL handlers see a Windows destination. */
function restoreWindowsDestination(node: MarkdownNode, source: string): void {
  if (!node.url || !['image', 'link', 'definition'].includes(node.type)) return;
  const start = node.position?.start.offset;
  const end = node.position?.end.offset;
  if (start === undefined || end === undefined) return;
  const raw = source.slice(start, end);
  const destination =
    node.type === 'definition'
      ? /^\[[^\]]*\]:\s*(?:<([a-z]:\\[^<>\r\n]*)>|([a-z]:\\[^\s]*?))(?:\s+(?:"[^"]*"|'[^']*'|\([^)]*\)))?\s*$/i.exec(
          raw
        )
      : /\]\(\s*(?:<([a-z]:\\[^<>\r\n]*)>|([a-z]:\\[^\s]*?))(?:\s+(?:"[^"]*"|'[^']*'|\([^)]*\)))?\s*\)$/i.exec(
          raw
        );
  const original = destination?.[1] ?? destination?.[2];
  if (!original) return;
  // Only recover a literal source destination that explains the parsed URL
  // exactly. Ambiguous encodings keep normal Markdown interpretation.
  const unescaped = original.replace(/\\([!"#$%&'()*+,\-./:;<=>?@[\\\]^_`{|}~])/g, '$1');
  if (unescaped !== node.url) return;
  const target = projectFilePath(original);
  if (target) node.url = target;
}

/** Upgrade historical inline-code paths, without touching fenced source blocks. */
export function remarkProjectFiles({ enabled }: { enabled: boolean }) {
  return (tree: MarkdownNode, file?: { value?: unknown }) => {
    if (!enabled) return;
    const source = typeof file?.value === 'string' ? file.value : '';
    const restore = (node: MarkdownNode) => {
      restoreWindowsDestination(node, source);
      if (node.type !== 'code' && node.type !== 'inlineCode') node.children?.forEach(restore);
    };
    restore(tree);
    const visit = (node: MarkdownNode) => {
      if (node.type === 'inlineCode' && node.value) {
        // Inline code is a literal filesystem name. Preserve percent escapes
        // as filename characters; explicit URI destinations still decode once.
        const value = node.value.trim();
        const target = projectFilePath(
          /^(?:file:|project-file:|\/api\/workspace\/files\/)/i.test(value)
            ? value
            : value.replace(/%/g, '%25')
        );
        if (target && (target.includes('/') || ASSET_PATH.test(target))) {
          node.type = 'link';
          node.url = `project-file:${encodeURIComponent(target)}`;
          node.children = [{ type: 'text', value: projectFileName(target) }];
          delete node.value;
        }
      }
      if (node.type === 'link' && node.url && projectFilePath(node.url)) {
        const label = node.children?.map((child) => child.value ?? '').join('');
        if (label && projectFilePath(label)) {
          node.children = [{ type: 'text', value: projectFileName(projectFilePath(node.url)!) }];
        }
      }
      if (node.type !== 'code' && node.type !== 'link') node.children?.forEach(visit);
    };
    visit(tree);
  };
}
