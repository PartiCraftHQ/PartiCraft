import type { ContentBlock } from '@agentclientprotocol/sdk';

const GLOBAL_INSTRUCTIONS_TAG_RE =
  /^<global_user_instructions>[\s\S]*?<\/global_user_instructions>\s*/;

/**
 * Wraps non-empty global user instructions into a structured hidden context block
 * injected on the first turn of a conversation.
 */
export function formatGlobalCustomInstructionsBlock(instructions: string): string | null {
  const trimmed = instructions.trim();
  if (!trimmed) return null;
  return `<global_user_instructions>\n${trimmed}\n</global_user_instructions>`;
}

/**
 * Prepends the hidden `<global_user_instructions>` block to an ACP prompt payload
 * only on the first turn of a session, leaving UI message bubbles untouched.
 */
export function injectGlobalInstructionsIntoPrompt(
  promptBlocks: ContentBlock[],
  instructions: string,
  isFirstTurn: boolean
): ContentBlock[] {
  if (!isFirstTurn) return promptBlocks;
  const block = formatGlobalCustomInstructionsBlock(instructions);
  if (!block) return promptBlocks;
  return [{ type: 'text', text: block }, ...promptBlocks];
}

/**
 * Removes any leading hidden `<global_user_instructions>` block if a persisted
 * backend transcript ever echoes it back into user message text.
 */
export function stripGlobalInstructionsBlock(text: string): string {
  if (!text) return text;
  return text.replace(GLOBAL_INSTRUCTIONS_TAG_RE, '');
}

/**
 * Strips Markdown fences, inline code ticks, emphasis, links, headings, and
 * blockquote markers into clean plain text suitable for pasting into papers or notes.
 */
export function stripMarkdownToPlainText(markdown: string): string {
  if (!markdown) return '';

  let text = markdown.replace(/\r\n?/g, '\n');

  // Preserve inner content of fenced code blocks while stripping ```lang delimiters
  text = text.replace(/^[ \t]*```[^\n]*\n([\s\S]*?)^[ \t]*```[ \t]*$/gm, (_m, body: string) =>
    body.replace(/\n$/, '')
  );
  text = text.replace(/^[ \t]*~~~[^\n]*\n([\s\S]*?)^[ \t]*~~~[ \t]*$/gm, (_m, body: string) =>
    body.replace(/\n$/, '')
  );

  // Images: ![alt](url) -> alt
  text = text.replace(/!\[([^\]]*)\]\([^)]*\)/g, '$1');

  // Links: [label](url "title") -> label
  text = text.replace(/\[([^\]]+)\]\([^)]*\)/g, '$1');

  // Reference-style links: [label][ref] -> label
  text = text.replace(/\[([^\]]+)\]\[[^\]]*\]/g, '$1');

  // Remove reference link definitions
  text = text.replace(/^[ \t]*\[[^\]]+\]:[ \t]+\S+.*$/gm, '');

  // Inline code: `code` -> code
  text = text.replace(/`([^`\n]+)`/g, '$1');

  // Headings: ### Title -> Title
  text = text.replace(/^[ \t]*#{1,6}[ \t]+(.+?)[ \t]*#*$/gm, '$1');

  // Blockquotes: > quote -> quote
  text = text.replace(/^[ \t]*>[ \t]?/gm, '');

  // Horizontal rules
  text = text.replace(/^[ \t]*(?:[-*_][ \t]*){3,}$/gm, '');

  // Markdown table alignment rows (| --- | :---: |)
  text = text.replace(/^[ \t]*\|?(?:[ \t]*:?-{3,}:?[ \t]*\|)+[ \t]*:?-{3,}:?[ \t]*\|?[ \t]*$/gm, '');

  // Markdown table rows -> tab-separated cells
  text = text.replace(/^[ \t]*\|(.+)\|[ \t]*$/gm, (_m, row: string) =>
    row
      .split('|')
      .map((cell) => cell.trim())
      .join('\t')
  );

  // Bold, italic, strikethrough
  text = text.replace(/\*\*([^*]+)\*\*/g, '$1');
  text = text.replace(/__([^_]+)__/g, '$1');
  text = text.replace(/~~([^~]+)~~/g, '$1');
  text = text.replace(/(^|[^\w])\*([^*\n]+)\*(?!\w)/g, '$1$2');
  text = text.replace(/(^|[^\w])_([^_\n]+)_(?!\w)/g, '$1$2');

  // Unordered list markers -> clean hyphen
  text = text.replace(/^[ \t]*[*+][ \t]+/gm, '- ');

  // Normalize excessive blank lines
  text = text.replace(/\n{3,}/g, '\n\n');

  return text.trim();
}
