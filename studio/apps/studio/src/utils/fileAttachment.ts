export async function getAttachmentPath(file: File): Promise<string> {
  const nativePath = window.electron.getPathForFile(file);
  if (nativePath) return nativePath;
  return window.electron.storeFileAttachment(file.name, new Uint8Array(await file.arrayBuffer()));
}
