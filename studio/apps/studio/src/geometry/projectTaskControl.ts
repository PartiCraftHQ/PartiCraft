import { execFile } from 'node:child_process';
import { pythonPath, runtimeRoot } from '../tianix/bootstrap';
import type {
  ProjectResourceState,
  TaskCancellationRequest,
  TaskCancellationResult,
} from './types';

type ControlResponses = {
  cancel_run: TaskCancellationResult;
  resource_status: ProjectResourceState;
};

export function requestProjectControl<Method extends keyof ControlResponses>(
  directory: string,
  method: Method,
  ...requests: Method extends 'cancel_run' ? [TaskCancellationRequest] : []
): Promise<ControlResponses[Method]> {
  const args = requests[0];
  return new Promise((resolve, reject) => {
    const child = execFile(
      pythonPath,
      ['-I', '-B', '-X', 'utf8', '-m', 'tianix_solver_mcp.native_geometry'],
      {
        windowsHide: true,
        timeout: 15000,
        maxBuffer: 256 * 1024,
        encoding: 'utf8',
        env: { ...process.env, PARTICRAFT_RUNTIME_ROOT: runtimeRoot },
      },
      (error, stdout) => {
        if (error) {
          reject(error);
          return;
        }
        try {
          resolve(JSON.parse(stdout));
        } catch (parseError) {
          reject(parseError);
        }
      }
    );
    child.stdin?.on('error', () => {
      /* The child callback retains the actual outcome. */
    });
    child.stdin?.end(JSON.stringify({ directory, method, args }));
  });
}
