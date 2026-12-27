/** Public assistant text is authoritative, including questions beside tool calls.
 * Only the dedicated private thought channel is excluded by the ACP adapter. */
export function assistantDisplayText(
  text: string,
  _hasTools: boolean,
  _streaming: boolean,
  _locale: string
): string {
  return text;
}
