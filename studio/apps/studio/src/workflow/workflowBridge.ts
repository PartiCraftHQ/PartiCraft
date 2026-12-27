import { createServer } from 'node:http';
import { randomBytes, timingSafeEqual } from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import YAML from 'yaml';
import type { WorkflowStore } from './workflowStore';
import type { ProjectRepository } from '../projects/projectRepository';

import type {
  CudaSetupTask,
  EnvironmentReport,
  GpuRenderPreferences,
  GpuRenderState,
  ViewSettingsPatch,
} from '../compute/types';

export type CaptureView = (
  directory: string,
  kind: 'model' | 'result'
) => Promise<{
  data: string;
  mimeType: 'image/png';
  width: number;
  height: number;
  view: Record<string, string>;
}>;

export interface EnvironmentBridgeHandlers {
  checkEnvironment: () => Promise<EnvironmentReport>;
  getCudaSetup: () => CudaSetupTask | null;
  startCudaSetup: () => CudaSetupTask;
  pauseCudaSetup: () => CudaSetupTask | null;
  configureGpuRendering: (patch: Partial<GpuRenderPreferences>) => GpuRenderState;
  getGpuRenderState: () => GpuRenderState;
  broadcastViewSettingsUpdate: (patch: unknown) => ViewSettingsPatch;
  requestRestart?: () => void;
  webSearch?: (query: string, maxResults?: number) => Promise<unknown>;
  webFetch?: (url: string, maxChars?: number) => Promise<unknown>;
}

const DESKTOP_ENVIRONMENT_ROUTES = new Set([
  '/environment-capabilities',
  '/configure-compute',
  '/configure-gpu-rendering',
  '/relaunch-app',
  '/web-search',
  '/web-fetch',
]);

export async function startWorkflowBridge(
  store: WorkflowStore,
  repository: () => ProjectRepository,
  captureView?: CaptureView,
  environmentHandlers?: EnvironmentBridgeHandlers
) {
  const secret = randomBytes(32).toString('hex');
  const server = createServer(async (req, res) => {
    res.setHeader('Content-Type', 'application/json; charset=utf-8');
    try {
      const supplied = Buffer.from((req.headers.authorization ?? '').replace(/^Bearer /, ''));
      const expected = Buffer.from(secret);
      if (
        supplied.length !== expected.length ||
        !timingSafeEqual(supplied, expected) ||
        req.headers.origin
      ) {
        res.writeHead(401);
        res.end('{}');
        return;
      }
      if (req.method !== 'POST') throw new Error('不支持的请求');
      const chunks: Buffer[] = [];
      let length = 0;
      for await (const chunk of req) {
        length += chunk.length;
        if (length > 1024 * 1024) throw new Error('操作说明过长');
        chunks.push(chunk);
      }
      const rawBody = Buffer.concat(chunks).toString('utf8').trim();
      // eslint-disable-next-line @typescript-eslint/no-explicit-any
      const body: Record<string, any> = rawBody ? JSON.parse(rawBody) : {};
      const route = req.url ?? '';

      if (DESKTOP_ENVIRONMENT_ROUTES.has(route)) {
        if (!environmentHandlers) {
          throw new Error('当前桌面未提供计算与渲染环境接口');
        }
        if (typeof body.directory === 'string' && body.directory) {
          const workspace = repository().resolve(body.directory);
          if (workspace && body.sessionId && workspace.sessionId !== body.sessionId) {
            throw new Error('工具未绑定当前对话');
          }
        }
        let envResult: unknown;
        switch (route) {
          case '/environment-capabilities': {
            const [report, gpuRenderState, cudaSetup] = await Promise.all([
              environmentHandlers.checkEnvironment(),
              Promise.resolve(environmentHandlers.getGpuRenderState()),
              Promise.resolve(environmentHandlers.getCudaSetup()),
            ]);
            envResult = { report, gpuRenderState, cudaSetup };
            break;
          }
          case '/configure-compute': {
            const action = String(body.action ?? 'status');
            if (action === 'recheck') {
              const report = await environmentHandlers.checkEnvironment();
              envResult = {
                ok: true,
                action,
                report,
                cudaSetup: environmentHandlers.getCudaSetup(),
              };
            } else if (action === 'setup_cuda') {
              const report = await environmentHandlers.checkEnvironment();
              if (report.cuda === 'unsupported') {
                envResult = {
                  ok: false,
                  action,
                  status: 'unsupported',
                  report,
                  cudaSetup: environmentHandlers.getCudaSetup(),
                  summary:
                    '当前设备未检测到支持 CUDA 的 NVIDIA GPU，无法配置本地 CUDA 求解加速；三维模型与后处理 WebGL GPU 渲染无需 CUDA，已可直接加速。',
                };
              } else if (report.cuda === 'driver-unavailable') {
                envResult = {
                  ok: false,
                  action,
                  status: 'driver-unavailable',
                  report,
                  cudaSetup: environmentHandlers.getCudaSetup(),
                  summary:
                    '检测到 NVIDIA GPU，但尚未安装或加载 NVIDIA 显卡驱动（nvcuda.dll 不可用）。请先更新 NVIDIA 驱动后重试。',
                };
              } else if (report.cuda === 'driver-outdated') {
                envResult = {
                  ok: false,
                  action,
                  status: 'driver-outdated',
                  report,
                  cudaSetup: environmentHandlers.getCudaSetup(),
                  summary:
                    '当前 NVIDIA 显卡驱动版本过旧，不支持 CUDA 12.x（需要 R525 或更新驱动）。请先更新驱动后再配置本地 CUDA 运行时。',
                };
              } else {
                const task = environmentHandlers.startCudaSetup();
                envResult = {
                  ok: true,
                  action,
                  status: task.state,
                  report,
                  cudaSetup: task,
                  summary: '已启动 CUDA 运行时后台配置任务。',
                };
              }
            } else if (action === 'pause_cuda') {
              const task = environmentHandlers.pauseCudaSetup();
              envResult = {
                ok: true,
                action,
                status: task?.state ?? 'idle',
                cudaSetup: task,
                summary: task ? '已请求暂停 CUDA 配置任务。' : '当前没有运行中的 CUDA 配置任务。',
              };
            } else {
              envResult = {
                ok: true,
                action: 'status',
                cudaSetup: environmentHandlers.getCudaSetup(),
                report: await environmentHandlers.checkEnvironment(),
              };
            }
            break;
          }
          case '/configure-gpu-rendering': {
            const patch: Partial<GpuRenderPreferences> = {};
            if (body.graphics_backend !== undefined) {
              patch.graphicsBackend = body.graphics_backend as GpuRenderPreferences['graphicsBackend'];
            } else if (body.graphicsBackend !== undefined) {
              patch.graphicsBackend = body.graphicsBackend as GpuRenderPreferences['graphicsBackend'];
            }
            if (body.render_quality_preset !== undefined) {
              patch.renderQualityPreset =
                body.render_quality_preset as GpuRenderPreferences['renderQualityPreset'];
            } else if (body.renderQualityPreset !== undefined) {
              patch.renderQualityPreset =
                body.renderQualityPreset as GpuRenderPreferences['renderQualityPreset'];
            }
            if (body.prefer_high_performance_gpu !== undefined) {
              patch.preferHighPerformanceGpu = Boolean(body.prefer_high_performance_gpu);
            } else if (body.preferHighPerformanceGpu !== undefined) {
              patch.preferHighPerformanceGpu = Boolean(body.preferHighPerformanceGpu);
            }
            const hasGpuPatch = Object.keys(patch).length > 0;
            const gpuRenderState = hasGpuPatch
              ? environmentHandlers.configureGpuRendering(patch)
              : environmentHandlers.getGpuRenderState();
            const appliedViewSettings = body.view_settings
              ? environmentHandlers.broadcastViewSettingsUpdate(body.view_settings)
              : body.viewSettings
                ? environmentHandlers.broadcastViewSettingsUpdate(body.viewSettings)
                : {};
            const restartRequested = body.apply_restart === true && gpuRenderState.restartRequired;
            envResult = {
              ok: true,
              gpuRenderState,
              appliedViewSettings,
              restartRequested,
            };
            if (restartRequested && environmentHandlers.requestRestart) {
              globalThis.setTimeout(() => {
                environmentHandlers.requestRestart?.();
              }, 350);
            }
            break;
          }
          case '/relaunch-app': {
            environmentHandlers.requestRestart?.();
            envResult = { ok: true, relaunching: Boolean(environmentHandlers.requestRestart) };
            break;
          }
          case '/web-search': {
            if (!environmentHandlers.webSearch) {
              throw new Error('当前桌面未提供联网搜索接口');
            }
            envResult = await environmentHandlers.webSearch(
              String(body.query ?? ''),
              body.max_results !== undefined ? Number(body.max_results) : undefined
            );
            break;
          }
          case '/web-fetch': {
            if (!environmentHandlers.webFetch) {
              throw new Error('当前桌面未提供网页读取接口');
            }
            envResult = await environmentHandlers.webFetch(
              String(body.url ?? ''),
              body.max_chars !== undefined ? Number(body.max_chars) : undefined
            );
            break;
          }
          default:
            throw new Error('不支持的工作流操作');
        }
        res.end(JSON.stringify(envResult));
        return;
      }

      const workspace = repository().resolve(String(body.directory));
      if (!workspace || !body.sessionId || workspace.sessionId !== body.sessionId)
        throw new Error('工具未绑定当前对话');
      const dir = workspace.path;
      let result: unknown;
      switch (req.url) {
        case '/read':
          result = store.read(dir);
          break;
        case '/acquire':
          result = { lease: store.acquire(dir, body.editing === true) };
          break;
        case '/release':
          result = store.release(dir, body.lease, body.error);
          break;
        case '/request':
          if (!Number.isSafeInteger(body.expectedIntentRevision) || body.expectedIntentRevision < 0)
            throw new Error('确认问题缺少有效的原始工作轮次，未发布旧问题');
          result = store.request(
            dir,
            body.stage as never,
            body.subject,
            String(body.title ?? ''),
            String(body.description ?? ''),
            body.options as never,
            body.force === true,
            body.userRequest,
            body.expectedIntentRevision as number
          );
          break;
        case '/show':
          result = store.show(
            dir,
            String(body.geometryId ?? ''),
            (body.regionIds as string[] | undefined) ?? [],
            body.particles === true
          );
          break;
        case '/show-result':
          result = store.showResult(dir, body.command);
          break;
        case '/show-native-result':
          result = store.showNativeResult(
            dir, String(body.jobId ?? ''),
            typeof body.manifestRevision === 'string' ? body.manifestRevision : undefined,
            body.fieldSelection
          );
          break;
        case '/export-result':
          result = store.exportResult(dir, {
            jobId: String(body.jobId ?? ''),
            backend: body.backend as never,
            phase: String(body.phase ?? 'all'),
            format: body.format as never,
            speed: Number(body.speed),
            resolution: (body.resolution as never) ?? 'source',
            filename: typeof body.filename === 'string' ? body.filename : undefined,
          });
          break;
        case '/capture-view':
          if (!captureView) throw new Error('当前桌面未提供视觉检查能力');
          if (body.kind !== 'model' && body.kind !== 'result') throw new Error('视觉检查类型无效');
          result = await captureView(dir, body.kind);
          break;
        default:
          throw new Error('不支持的工作流操作');
      }
      res.end(JSON.stringify(result));
    } catch (error) {
      res.writeHead(409);
      res.end(JSON.stringify({ error: error instanceof Error ? error.message : '操作失败' }));
    }
  });
  await new Promise<void>((resolve, reject) => {
    server.once('error', reject);
    server.listen(0, '127.0.0.1', () => resolve());
  });
  server.unref();
  const address = server.address() as { port: number };
  return {
    server,
    env: {
      MPM_STUDIO_BRIDGE_URL: `http://127.0.0.1:${address.port}`,
      MPM_STUDIO_BRIDGE_TOKEN: secret,
    },
  };
}

/** Only the private Studio distribution is configured; external standalone installations are untouched. */
export function configureStudioExtensions(particraftPathRoot: string) {
  const filename = path.join(particraftPathRoot, 'config', 'config.yaml');
  let data: Record<string, unknown> = {};
  if (fs.existsSync(filename)) {
    try {
      const parsed = YAML.parse(fs.readFileSync(filename, 'utf8')) as unknown;
      if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
        data = parsed as Record<string, unknown>;
      }
    } catch {
      data = {};
    }
  }
  data.PARTICRAFT_CONTEXT_INPUT_TOKENS ??= 131_072;
  data.PARTICRAFT_TOOL_DISCOVERY ??= true;
  const extensions =
    data.extensions && typeof data.extensions === 'object' && !Array.isArray(data.extensions)
      ? (data.extensions as Record<string, Record<string, unknown>>)
      : {};
  const previous = extensions['mpm-solver-api'];
  extensions['mpm-solver-api'] = {
    ...previous,
    name: 'mpm-solver-api',
    type: 'stdio',
    enabled: previous?.enabled ?? true,
    bundled: true,
    cmd: process.env.MPM_PYTHON ?? 'python',
    args: ['-I', '-m', 'tianix_solver_mcp.studio_mcp'],
    env_keys: [
      'MPM_STUDIO_BRIDGE_URL',
      'MPM_STUDIO_BRIDGE_TOKEN',
      'SOLVER_API_URL',
      'SOLVER_API_KEY',
      'PARTICRAFT_SHARED_CUDA_DIR',
      ...(process.env.PARTICRAFT_SOLID_BUILD ? ['PARTICRAFT_SOLID_BUILD'] : []),
    ],
    timeout: 360,
    description: '当前项目的原生几何、成果展示、工程数据及真实求解',
  };
  if (
    !Object.values(extensions as Record<string, { type?: string; name?: string }>).some(
      (entry) =>
        entry.type === 'builtin' &&
        ['computercontroller', 'computer controller'].includes(String(entry.name).toLowerCase())
    )
  ) {
    extensions.computercontroller = {
      name: 'computercontroller',
      type: 'builtin',
      enabled: true,
      bundled: true,
      display_name: '文档工具',
      description: '读取、创建和编辑文档；实际应用控制能力以当前平台工具为准。',
      timeout: 360,
    };
  }
  data.extensions = extensions;
  fs.mkdirSync(path.dirname(filename), { recursive: true });
  const temporary = `${filename}.studio.tmp`;
  fs.writeFileSync(temporary, YAML.stringify(data));
  fs.renameSync(temporary, filename);
}
