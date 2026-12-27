/** Identity helpers shared by the Viewer and its visual-capture contract. */
export function frameRequestKey(jobId: string, phase: string, frame: number): string {
  return `${jobId}:${phase}:${frame}`;
}

export function isRenderedFrameCurrent(
  frameIndex: number | undefined,
  selectedFrame: number,
  loadedKey: string,
  selectedKey: string
): boolean {
  return frameIndex === selectedFrame && !!selectedKey && loadedKey === selectedKey;
}
