import { BrowserWindow, nativeImage, type NativeImage } from 'electron';
import { registerChatImages } from '../chatImagesMain';
import { registerNativeGeometryHost } from '../geometry/nativeGeometryHost';
import { nativeConversationRoots } from '../geometry/nativeShutdown';
import { startSolverService } from '../tianix/solverProcess';
import { desktopOwner } from './identity';
import { detectMenuLocale } from './menus';
import { projectRepository } from './projects';
import { requireRegularRendererWindow } from './windows';
import { registerPrecisionCad } from './precisionCad';

async function capturePageWithTimeout(
  window: BrowserWindow,
  rect: { x: number; y: number; width: number; height: number },
  timeoutMs = 2500
): Promise<NativeImage | null> {
  if (window.isDestroyed() || window.isMinimized() || !window.isVisible()) {
    return null;
  }
  let timer: ReturnType<typeof setTimeout> | undefined;
  try {
    const image = await Promise.race<NativeImage | null>([
      window.webContents.capturePage(rect),
      new Promise<null>((resolve) => {
        timer = setTimeout(() => resolve(null), timeoutMs);
      }),
    ]);
    if (!image || image.isEmpty()) return null;
    return image;
  } catch {
    return null;
  } finally {
    if (timer) clearTimeout(timer);
  }
}

async function captureCanvasFallback(
  window: BrowserWindow,
  sessionIdJson: string,
  viewKindJson: string
): Promise<NativeImage | null> {
  try {
    const dataUrl = await window.webContents.executeJavaScript(
      `(() => {
        const sessionId = ${sessionIdJson};
        const kind = ${viewKindJson};
        const element = [...document.querySelectorAll('aside[data-session-id]')].find((item) => {
          const style = getComputedStyle(item);
          return item.dataset.sessionId === sessionId &&
            item.dataset.visionView === kind &&
            style.display !== 'none';
        });
        if (!element) return null;
        const canvases = [...element.querySelectorAll('canvas')];
        for (const canvas of canvases) {
          if (typeof canvas.__particraftCapturePng === 'function') {
            const captured = canvas.__particraftCapturePng();
            if (typeof captured === 'string' && captured.startsWith('data:image/png;base64,')) {
              return captured;
            }
          }
        }
        return null;
      })()`
    );
    if (typeof dataUrl !== 'string') return null;
    const prefix = 'data:image/png;base64,';
    if (!dataUrl.startsWith(prefix)) return null;
    const buffer = Buffer.from(dataUrl.slice(prefix.length), 'base64');
    if (!buffer.length) return null;
    const image = nativeImage.createFromBuffer(buffer);
    return image.isEmpty() ? null : image;
  } catch {
    return null;
  }
}

export async function captureSimulationView(
  directory: string,
  kind: 'model' | 'result'
): Promise<{
  data: string;
  mimeType: 'image/png';
  width: number;
  height: number;
  view: Record<string, string>;
}> {
  const workspace = projectRepository().resolve(directory);
  if (!workspace?.sessionId) throw new Error('视觉检查未绑定当前对话');
  const sessionId = JSON.stringify(workspace.sessionId);
  const viewKind = JSON.stringify(kind);
  for (const window of BrowserWindow.getAllWindows()) {
    if (window.isDestroyed()) continue;
    // Viewer registration and the first WebGL paint are asynchronous.  A
    // single immediate probe made the Agent see a transient "not ready"
    // error and caused it to waste several tool calls.  Keep the same
    // ownership/stability checks, flush the WebGL canvas synchronously so
    // backgrounded/minimized windows paint promptly, and fall back to canvas
    // PNG readback whenever Electron's capturePage cannot sample an occluded
    // window.
    for (let attempt = 0; attempt < 40; attempt += 1) {
      try {
        const target = await window.webContents.executeJavaScript(
          `(() => {
          const sessionId = ${sessionId};
          const kind = ${viewKind};
          const aside = [...document.querySelectorAll('aside[data-session-id]')].find((item) => {
            const style = getComputedStyle(item);
            return item.dataset.sessionId === sessionId &&
              item.dataset.visionView === kind &&
              style.display !== 'none';
          });
          if (!aside) return null;
          for (const canvas of aside.querySelectorAll('canvas')) {
            if (typeof canvas.__particraftRenderNow === 'function') {
              try { canvas.__particraftRenderNow(); } catch {}
            }
          }
          if (aside.dataset.visionReady !== 'true') return null;
          const rect = aside.getBoundingClientRect();
          const hasRect = rect.width > 2 && rect.height > 2;
          const hasCanvas = [...aside.querySelectorAll('canvas')].some(
            (canvas) => typeof canvas.__particraftCapturePng === 'function' && canvas.width > 0 && canvas.height > 0
          );
          if (!hasRect && !hasCanvas) return null;
          return {
            x: Math.max(0, Math.floor(rect.left)),
            y: Math.max(0, Math.floor(rect.top)),
            width: Math.max(1, Math.ceil(rect.width)),
            height: Math.max(1, Math.ceil(rect.height)),
            hasRect,
            view: {
              kind,
              geometryId: aside.dataset.geometryId || '',
              jobId: aside.dataset.jobId || '',
              field: aside.dataset.field || '',
              phase: aside.dataset.phase || '',
              frame: aside.dataset.frame || '',
            },
          };
        })()`
        );
        if (!target) {
          // The aside is mounted before its viewer paint is marked ready.
          // Treat that state as pending rather than a failed visual check.
          await new Promise((resolve) => setTimeout(resolve, 100));
          continue;
        }
        let image: NativeImage | null = null;
        if (target.hasRect && window.isFocused() && !window.isMinimized() && window.isVisible()) {
          image = await capturePageWithTimeout(window, target);
        }
        if (!image) {
          image = await captureCanvasFallback(window, sessionId, viewKind);
        }
        if (!image && target.hasRect) {
          image = await capturePageWithTimeout(window, target);
        }
        if (!image || image.isEmpty()) {
          await new Promise((resolve) => setTimeout(resolve, 100));
          continue;
        }
        const original = image.getSize();
        if (original.width > 2560) image = image.resize({ width: 2560, quality: 'best' });
        const png = image.toPNG();
        if (png.length > 8 * 1024 * 1024) throw new Error('视觉检查图片过大，请缩小右侧窗口后重试');
        // Selection and playback can change between locating the Viewer and
        // capturePage. Accept the image only if the same rendered identity is
        // still ready after the capture; otherwise retry from a fresh target.
        const stable = await window.webContents.executeJavaScript(
          `(() => {
            const element = [...document.querySelectorAll('aside[data-session-id]')].find((item) => {
              const style = getComputedStyle(item);
              return item.dataset.sessionId === ${sessionId} &&
                item.dataset.visionView === ${viewKind} &&
                item.dataset.visionReady === 'true' &&
                style.display !== 'none';
            });
            if (!element) return false;
            const view = {
              kind: element.dataset.visionView || '',
              geometryId: element.dataset.geometryId || '',
              jobId: element.dataset.jobId || '',
              field: element.dataset.field || '',
              phase: element.dataset.phase || '',
              frame: element.dataset.frame || '',
            };
            return Object.entries(${JSON.stringify(target.view)}).every(([key, value]) => view[key] === value);
          })()`
        );
        if (!stable) {
          await new Promise((resolve) => setTimeout(resolve, 100));
          continue;
        }
        const size = image.getSize();
        return {
          data: png.toString('base64'),
          mimeType: 'image/png',
          width: size.width,
          height: size.height,
          view: target.view,
        };
      } catch (error) {
        if (error instanceof Error && error.message.includes('视觉检查图片过大')) throw error;
      }
    }
  }
  throw new Error(kind === 'model' ? '当前几何右侧视图尚未准备好' : '当前结果右侧视图尚未准备好');
}

export let nativeGeometryHost: ReturnType<typeof registerNativeGeometryHost>;

export function initializeGeometry() {
  registerPrecisionCad();
  nativeGeometryHost = registerNativeGeometryHost(
    (directory) => projectRepository().resolve(directory),
    requireRegularRendererWindow,
    () => startSolverService(),
    {
      resourceDirectories: () => projectRepository().list().projects.map((project) => project.rootPath),
      projectRoots: () =>
        nativeConversationRoots(
          projectRepository()
            .list()
            .projects.map((project) => project.rootPath)
        ).filter((directory) => Boolean(projectRepository().resolve(directory))),
      desktopOwner,
    }
  );
  registerChatImages(
    (directory, sessionId, filePath) =>
      projectRepository().resolveArtifact(directory, sessionId, filePath),
    requireRegularRendererWindow,
    detectMenuLocale
  );
}
