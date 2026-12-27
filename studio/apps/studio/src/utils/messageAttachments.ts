import { referenceFilePresentation } from './referenceAttachments';

/** Present attachments without modifying the persisted message. */
export function messageAttachments(text: string): {
  body: string;
  files: Array<{ path: string; name: string }>;
} {
  let body = text.trimEnd();
  const files: Array<{ path: string; name: string }> = [];
  const file = (value: string) => {
    let path = value;
    const name = path.split(/[\\/]/).pop() || path;
    if (referenceFilePresentation(name) && /^[a-z]:\\\\/i.test(value)) {
      // Per-reference instructions use JSON-escaped paths. The old trailing
      // attachment list repeated the same Windows paths with literal slashes.
      try {
        path = JSON.parse('"' + value + '"');
      } catch { /* Plain Windows paths are also supported. */ }
    }
    return { path, name };
  };
  for (;;) {
    const match = /(?:^|\s)"((?:[a-zA-Z]:[\\/]|\/)[^"\r\n]+)"$/.exec(body);
    if (!match) break;
    let fence: { marker: string; length: number } | undefined;
    for (const line of body.slice(0, match.index).split('\n')) {
      const marker = /^ {0,3}(`{3,}|~{3,})(.*)$/.exec(line);
      if (!marker) continue;
      if (!fence) fence = { marker: marker[1][0], length: marker[1].length };
      else if (
        marker[1][0] === fence.marker &&
        marker[1].length >= fence.length &&
        !marker[2].trim()
      )
        fence = undefined;
    }
    if (fence) break;
    files.unshift(file(match[1]));
    body = body.slice(0, match.index).trimEnd();
  }
  let fence: string | undefined;
  const inline: typeof files = [];
  body = body.split('\n').filter((line) => {
    const marker = /^ {0,3}(\x60{3,}|~{3,})(.*)$/.exec(line);
    if (marker) {
      if (!fence) fence = marker[1];
      else if (marker[1][0] === fence[0] && marker[1].length >= fence.length && !marker[2].trim())
        fence = undefined;
      return true;
    }
    if (fence) return true;
    const match = /^"((?:[a-zA-Z]:[\\/]|\/)[^"\r\n]+)"$/.exec(line.trim());
    if (!match) return true;
    const attachment = file(match[1]);
    if (!referenceFilePresentation(attachment.name)) return true;
    inline.push(attachment);
    return false;
  }).join('\n').trimEnd();
  const unique = new Map<string, (typeof files)[number]>();
  for (const attachment of [...inline, ...files]) {
    const key = /^[a-z]:[\\/]/i.test(attachment.path)
      ? attachment.path.replace(/\\/g, '/').toLowerCase()
      : attachment.path;
    if (!unique.has(key)) unique.set(key, attachment);
  }
  return { body, files: [...unique.values()] };
}

