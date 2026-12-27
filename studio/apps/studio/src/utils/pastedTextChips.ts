export const PASTE_CHIP_MIN_LINES = 15;
export const PASTE_CHIP_MIN_CHARS = 1200;

export interface PastedTextChip {
  id: string;
  content: string;
  lineCount: number;
  charCount: number;
}

export function countTextLines(text: string): number {
  if (!text) return 0;
  return text.replace(/\r\n?/g, '\n').split('\n').length;
}

export function shouldCollapsePastedText(text: string): boolean {
  if (!text) return false;
  return countTextLines(text) >= PASTE_CHIP_MIN_LINES || text.length >= PASTE_CHIP_MIN_CHARS;
}

export function createPastedTextChip(text: string, id?: string): PastedTextChip {
  const normalized = text.replace(/\r\n?/g, '\n');
  return {
    id:
      id ??
      `pasted-text-${Date.now()}-${Math.random().toString(36).slice(2, 9)}`,
    content: normalized,
    lineCount: countTextLines(normalized),
    charCount: normalized.length,
  };
}

export function composeMessageWithPastedTexts(
  body: string,
  chips: readonly PastedTextChip[]
): string {
  const parts: string[] = [];
  const trimmedBody = body.trim();
  if (trimmedBody) {
    parts.push(trimmedBody);
  }
  for (const chip of chips) {
    if (chip.content.trim()) {
      parts.push(chip.content);
    }
  }
  return parts.join('\n\n');
}

export function decodePastedTextChips(value: unknown): PastedTextChip[] {
  if (!Array.isArray(value)) return [];
  const result: PastedTextChip[] = [];
  for (const item of value) {
    if (
      item &&
      typeof item === 'object' &&
      typeof (item as { id?: unknown }).id === 'string' &&
      typeof (item as { content?: unknown }).content === 'string'
    ) {
      const raw = item as { id: string; content: string; lineCount?: unknown; charCount?: unknown };
      result.push({
        id: raw.id,
        content: raw.content,
        lineCount:
          typeof raw.lineCount === 'number' && Number.isFinite(raw.lineCount)
            ? raw.lineCount
            : countTextLines(raw.content),
        charCount:
          typeof raw.charCount === 'number' && Number.isFinite(raw.charCount)
            ? raw.charCount
            : raw.content.length,
      });
    }
  }
  return result;
}

export function encodePastedTextChips(chips: PastedTextChip[]): PastedTextChip[] {
  return chips.map((chip) => ({
    id: chip.id,
    content: chip.content,
    lineCount: chip.lineCount,
    charCount: chip.charCount,
  }));
}
