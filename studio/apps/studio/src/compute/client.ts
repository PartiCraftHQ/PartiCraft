import { fetchLoopback } from '../proxy';
import type { DiscoveryState, SolverInstallation, SolverLaunchConfiguration } from './types';

export async function computeRequest<T>(
  route: string,
  body?: unknown,
  workspace?: string,
  signal?: AbortSignal
): Promise<T> {
  const baseUrl = process.env.SOLVER_API_URL;
  if (!baseUrl || /:0(?:\/|$)/.test(baseUrl)) {
    throw new Error('计算服务尚未完成端口初始化');
  }
  const response = await fetchLoopback(`${baseUrl}/compute/v1${route}`, {
    method: body === undefined ? 'GET' : 'POST',
    headers: {
      Authorization: `Bearer ${process.env.SOLVER_API_KEY}`,
      'Content-Type': 'application/json',
      ...(workspace ? { 'X-Workspace-Id': workspace } : {}),
    },
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    signal: signal
      ? AbortSignal.any([signal, AbortSignal.timeout(15000)])
      : AbortSignal.timeout(15000),
  });
  const value = await response.json();
  if (!response.ok) throw new Error(value.error?.message ?? '计算服务暂不可用');
  return value as T;
}
export async function installations() {
  return (await computeRequest<{ installations: SolverInstallation[] }>('/installations'))
    .installations;
}
export const configureLaunch = (id: string, configuration: SolverLaunchConfiguration) =>
  computeRequest<SolverInstallation>(
    `/installations/${encodeURIComponent(id)}/launch`,
    configuration
  );
export const discover = (paths: string[]) =>
  computeRequest<DiscoveryState>('/discovery', { paths });
export const discovery = () => computeRequest<DiscoveryState>('/discovery');
export async function workspaceId(directory: string) {
  return (await computeRequest<{ workspace_id: string }>('/workspaces', { path: directory }))
    .workspace_id;
}
