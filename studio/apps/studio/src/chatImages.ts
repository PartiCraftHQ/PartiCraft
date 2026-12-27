export interface ChatImageFile {
  directory: string;
  sessionId: string;
  filePath: string;
}
export interface ChatImageAPI {
  read(file: ChatImageFile): Promise<{ dataUrl: string; filePath: string }>;
  mediaUrl?(file: ChatImageFile): Promise<{ url: string; mimeType: string; filePath: string }>;
  menu(request: { x: number; y: number; file?: ChatImageFile }): Promise<void>;
}
