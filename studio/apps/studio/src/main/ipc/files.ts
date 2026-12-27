import type { OpenDialogOptions, OpenDialogReturnValue } from 'electron';
import { app, BrowserWindow, dialog, ipcMain, shell } from 'electron';
import { Buffer } from 'node:buffer';
import fs from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import * as yaml from 'yaml';
import { readSelectedRecipe } from '../../desktopFileAccess';
import type { DirectoryEntry } from '../../preload';
import { dataRoot, workspaceRoot } from '../../tianix/bootstrap';
import { errorMessage } from '../../utils/conversionUtils';
import { expandTilde } from '../../utils/pathUtils';
import { addRecentDir, loadRecentDirs } from '../../utils/recentDirs';
import { appConfig } from '../configuration';
import { desktopFileAccess, requireRegularRendererWindow } from '../windows';
import { listGitWorktreeDirs } from '../worktrees';

export function registerDirectoryIpc() {
  ipcMain.handle('directory-chooser', async () => {
    return dialog.showOpenDialog({
      properties: ['openDirectory', 'createDirectory'],
      defaultPath: os.homedir(),
    });
  });

  ipcMain.handle('add-recent-dir', (_event, dir: string) => {
    if (dir) {
      addRecentDir(dir);
    }
  });

  ipcMain.handle('list-recent-dirs', () => {
    return loadRecentDirs();
  });

  ipcMain.handle('list-git-worktree-dirs', async (_event, dir: string) => {
    return await listGitWorktreeDirs(dir);
  });
}

export function registerFileIpc() {
  ipcMain.handle('is-any-window-focused', () => {
    return BrowserWindow.getFocusedWindow() !== null;
  });

  ipcMain.handle('get-is-fullscreen', (event) => {
    const win = BrowserWindow.fromWebContents(event.sender);
    return win?.isFullScreen() ?? false;
  });

  // Add file/directory selection handler
  ipcMain.handle('select-file-or-directory', async (_event, defaultPath?: string) => {
    const dialogOptions: OpenDialogOptions = {
      properties: ['openFile'],
    };

    // Set default path if provided
    if (defaultPath) {
      // Expand tilde to home directory
      const expandedPath = expandTilde(defaultPath);

      // Check if the path exists
      try {
        const stats = await fs.stat(expandedPath);
        if (stats.isDirectory()) {
          dialogOptions.defaultPath = expandedPath;
        } else {
          dialogOptions.defaultPath = path.dirname(expandedPath);
        }
        // eslint-disable-next-line @typescript-eslint/no-unused-vars
      } catch (error) {
        // If path doesn't exist, fall back to home directory and log error
        console.error(
          `Default path does not exist: ${expandedPath}, falling back to home directory`
        );
        dialogOptions.defaultPath = os.homedir();
      }
    }

    const result = (await dialog.showOpenDialog(dialogOptions)) as unknown as OpenDialogReturnValue;

    if (!result.canceled && result.filePaths.length > 0) {
      return result.filePaths[0];
    }
    return null;
  });

  ipcMain.handle('select-recipe-file', async (event) => {
    const senderWindow = requireRegularRendererWindow(event);
    const pathRoot = appConfig.PARTICRAFT_PATH_ROOT as string | undefined;
    const recipeDirectory = pathRoot
      ? path.join(pathRoot, 'config', 'recipes')
      : path.join(os.homedir(), '.config', 'particraft', 'recipes');
    let defaultPath = os.homedir();
    try {
      if ((await fs.stat(recipeDirectory)).isDirectory()) {
        defaultPath = recipeDirectory;
      }
    } catch {
      // The recipe directory is optional; the native picker falls back to the home directory.
    }

    const result = await dialog.showOpenDialog(senderWindow, {
      title: 'Select a recipe',
      defaultPath,
      properties: ['openFile'],
      filters: [{ name: 'YAML recipes', extensions: ['yaml', 'yml'] }],
    });
    if (result.canceled || result.filePaths.length === 0) {
      return null;
    }
    return readSelectedRecipe(result.filePaths[0]);
  });

  ipcMain.handle('store-file-attachment', async (event, name: string, bytes: Uint8Array) => {
    requireRegularRendererWindow(event);
    const { storeAttachment } = await import('../../attachments');
    return storeAttachment(path.join(app.getPath('userData'), 'attachments'), name, bytes);
  });
  ipcMain.handle('read-stored-attachment-image', async (event, filePath: string) => {
    requireRegularRendererWindow(event);
    const { readStoredAttachmentImage } = await import('../../attachments');
    return readStoredAttachmentImage(path.join(app.getPath('userData'), 'attachments'), filePath);
  });

  ipcMain.handle('read-project-hints', async (event) => {
    const senderWindow = requireRegularRendererWindow(event);
    return desktopFileAccess.readProjectHints(senderWindow.id);
  });

  ipcMain.handle('write-project-hints', async (event, content) => {
    const senderWindow = requireRegularRendererWindow(event);
    return desktopFileAccess.writeProjectHints(senderWindow.id, content);
  });

  // Native picker for session imports: shows hidden files (so users can
  // reach `~/.claude/projects/...` or `~/.pi/agent/sessions/...`), filters for
  // .json/.jsonl, and returns the file's contents inline so the renderer doesn't
  // need a separate read step.
  ipcMain.handle('select-import-session-file', async () => {
    const result = (await dialog.showOpenDialog({
      title: 'Import session',
      defaultPath: os.homedir(),
      properties: ['openFile', 'showHiddenFiles'],
      filters: [
        { name: 'Session files', extensions: ['json', 'jsonl'] },
        { name: 'All files', extensions: ['*'] },
      ],
    })) as unknown as OpenDialogReturnValue;

    if (result.canceled || result.filePaths.length === 0) {
      return null;
    }
    const filePath = result.filePaths[0];
    try {
      const contents = await fs.readFile(filePath, 'utf8');
      return { filePath, contents };
    } catch (err) {
      return { filePath, contents: '', error: errorMessage(err) };
    }
  });

  ipcMain.handle('write-file', async (_event, filePath, content) => {
    try {
      // Expand tilde to home directory
      const expandedPath = expandTilde(filePath);
      await fs.writeFile(expandedPath, content, { encoding: 'utf8' });
      return true;
    } catch (error) {
      console.error('Error writing to file:', error);
      return false;
    }
  });

  ipcMain.handle('write-binary-file', async (event, filePath: string, bytes: Uint8Array) => {
    let temporaryPath: string | undefined;
    try {
      requireRegularRendererWindow(event);
      const expandedPath = expandTilde(filePath);
      if (!expandedPath || !bytes || bytes.byteLength === 0) throw new Error('导出文件为空');
      // Write through a sibling temporary file so media players never observe a
      // partially written container when the user opens the file immediately.
      temporaryPath = `${expandedPath}.part-${process.pid}-${Date.now()}`;
      const data = Buffer.from(bytes.buffer, bytes.byteOffset, bytes.byteLength);
      await fs.writeFile(temporaryPath, data);
      await fs.rm(expandedPath, { force: true });
      await fs.rename(temporaryPath, expandedPath);
      temporaryPath = undefined;
      return true;
    } catch (error) {
      console.error('Error writing binary file:', error);
      if (temporaryPath) await fs.rm(temporaryPath, { force: true }).catch(() => undefined);
      return false;
    }
  });

  // Enhanced file operations
  ipcMain.handle('ensure-directory', async (_event, dirPath) => {
    try {
      // Expand tilde to home directory
      const expandedPath = expandTilde(dirPath);

      await fs.mkdir(expandedPath, { recursive: true });
      return true;
    } catch (error) {
      console.error('Error creating directory:', error);
      return false;
    }
  });

  ipcMain.handle('list-files', async (_event, dirPath, extension) => {
    try {
      // Expand tilde to home directory
      const expandedPath = expandTilde(dirPath);

      const files = await fs.readdir(expandedPath);
      if (extension) {
        return files.filter((file) => file.endsWith(extension));
      }
      return files;
    } catch (error) {
      console.error('Error listing files:', error);
      return [];
    }
  });

  ipcMain.handle('list-directory-entries', async (event, dirPath: string) => {
    requireRegularRendererWindow(event);
    const directory = expandTilde(dirPath);
    const entries = await fs.readdir(directory, { withFileTypes: true });
    const results = await Promise.all(
      entries.map(async (entry): Promise<DirectoryEntry | null> => {
        const type = entry.isSymbolicLink()
          ? await fs.stat(path.join(directory, entry.name)).catch(() => null)
          : entry;
        if (!type?.isFile() && !type?.isDirectory()) return null;
        return { name: entry.name, isDirectory: type.isDirectory() };
      })
    );
    return results.filter((entry) => entry !== null);
  });

  ipcMain.handle('show-message-box', async (_event, options) => {
    return dialog.showMessageBox(options);
  });

  ipcMain.handle('show-save-dialog', async (_event, options) => {
    return dialog.showSaveDialog(options);
  });

  ipcMain.handle('get-allowed-extensions', async () => {
    return await getAllowList();
  });
}

async function getAllowList(): Promise<string[]> {
  if (!process.env.PARTICRAFT_ALLOWLIST) {
    return [];
  }

  const response = await fetch(process.env.PARTICRAFT_ALLOWLIST);

  if (!response.ok) {
    throw new Error(
      `Failed to fetch allowed extensions: ${response.status} ${response.statusText}`
    );
  }

  // Parse the YAML content
  const yamlContent = await response.text();
  const parsedYaml = yaml.parse(yamlContent);

  // Extract the commands from the extensions array
  if (parsedYaml && parsedYaml.extensions && Array.isArray(parsedYaml.extensions)) {
    const commands = parsedYaml.extensions.map(
      (ext: { id: string; command: string }) => ext.command
    );
    console.log(`Fetched ${commands.length} allowed extension commands`);
    return commands;
  } else {
    console.error('Invalid YAML structure:', parsedYaml);
    return [];
  }
}

export function registerResourceIpc() {
  ipcMain.handle('tianix:open-resource', async (event, resource: string) => {
    requireRegularRendererWindow(event);
    const resources = app.isPackaged ? process.resourcesPath : workspaceRoot;
    const allowed: Record<string, string> = {
      help: path.join(resources, 'docs', 'help.html'),
      licenses: app.isPackaged
        ? path.join(path.dirname(process.execPath), 'LICENSE')
        : path.join(workspaceRoot, 'LICENSE'),
      logs: path.join(dataRoot, 'logs'),
    };
    if (!allowed[resource]) throw new Error('未知资源');
    const error = await shell.openPath(allowed[resource]);
    if (error) throw new Error(error);
  });
}
