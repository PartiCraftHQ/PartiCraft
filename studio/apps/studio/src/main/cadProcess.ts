import { execFile, spawn, type ChildProcess, type SpawnOptionsWithoutStdio } from 'node:child_process';
import path from 'node:path';
import { Worker } from 'node:worker_threads';
import { TextDecoder } from 'node:util';
import type { CadReply } from '../geometry/precisionCad';

// Match the metadata budget of the binary protocol. Large meshes use MPB1.
export const MAX_CAD_JSON_BYTES = 16 * 1024 * 1024;
export class CadReadLimitError extends Error {}

export function stopCadTree(child: ChildProcess) {
  if (child.exitCode !== null || child.signalCode !== null || child.killed) return;
  const killRoot = () => {
    if (child.exitCode === null && child.signalCode === null) child.kill('SIGKILL');
  };
  const pid = child.pid;
  if (process.platform !== 'win32' || !pid || pid <= 0) return killRoot();
  // Do not signal the root first: taskkill needs it to find the descendants.
  const taskkill = path.join(process.env.SystemRoot ?? 'C:\\Windows', 'System32', 'taskkill.exe');
  execFile(taskkill, ['/T', '/F', '/PID', String(pid)], {
    windowsHide: true, timeout: 5000,
  }, error => { if (error) killRoot(); });
}

/** Count wire bytes before allocating strings. Large replies are parsed off
 * the main thread so the original request timer can interrupt parsing. */
export class CadJsonBuffer {
  private chunks: Buffer[] = [];
  private size = 0;
  private parser?: Worker;

  append(chunk: Buffer) {
    this.size += chunk.byteLength;
    if (this.size > MAX_CAD_JSON_BYTES) {
      throw new CadReadLimitError('CAD 文档过大，请启用二进制读取。');
    }
    this.chunks.push(chunk);
  }

  async parse(): Promise<CadReply> {
    const bytes = Buffer.concat(this.chunks, this.size);
    this.chunks = [];
    const text = new TextDecoder('utf-8', { fatal: true }).decode(bytes);
    if (this.size < 256 * 1024) return JSON.parse(text);
    return new Promise<CadReply>((resolve, reject) => {
      const worker = new Worker(
        "const { parentPort, workerData } = require('node:worker_threads');" +
        "parentPort.postMessage(JSON.parse(workerData));",
        { eval: true, workerData: text }
      );
      this.parser = worker;
      worker.once('message', resolve);
      worker.once('error', reject);
      worker.once('exit', () => reject(new Error('CAD 文档解析中断。')));
    });
  }

  dispose() {
    this.chunks = [];
    void this.parser?.terminate();
    this.parser = undefined;
  }
}

export function runCadProcess(
  file: string,
  args: string[],
  options: SpawnOptionsWithoutStdio,
  input: string,
  timeoutMs: number
): Promise<CadReply> {
  return new Promise((resolve, reject) => {
    const child = spawn(file, args, options);
    const packet = new CadJsonBuffer();
    const deadline = Date.now() + timeoutMs;
    let diagnostic = '';
    let settled = false;
    let started = false;
    let inputError: Error | undefined;
    const timer = setTimeout(() => fail('精确建模进程超时'), timeoutMs);

    function fail(message: string) {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      packet.dispose();
      stopCadTree(child);
      child.stdin.destroy();
      child.stdout.destroy();
      child.stderr.destroy();
      reject(new Error(message));
    }

    child.once('spawn', () => { started = true; });
    child.on('error', error => fail((started ? '精确建模进程异常' : '精确建模进程启动失败') + '：' + error.message));
    child.stdin.on('error', error => {
      // A worker can reject a request before consuming all input. Keep its business error.
      inputError = error;
    });
    child.stderr.on('error', error => fail('精确建模诊断流异常：' + error.message));
    child.stderr.setEncoding('utf8').on('data', (chunk: string) => {
      diagnostic = (diagnostic + chunk).slice(-4096);
    });
    child.stdout.on('error', error => fail('精确建模回执流异常：' + error.message));
    child.stdout.on('data', (chunk: Buffer) => {
      if (settled) return;
      try {
        packet.append(chunk);
      } catch (error) {
        fail((error as Error).message);
      }
    });
    child.once('close', async (code, signal) => {
      if (settled) return;
      const status = signal ? '信号 ' + signal : '退出码 ' + code;
      let reply: CadReply | undefined;
      try {
        reply = await packet.parse();
      } catch (error) {
        if (!code && !signal && (error as NodeJS.ErrnoException).code === 'ERR_ENCODING_INVALID_ENCODED_DATA') {
          fail('精确建模回执不是有效的 UTF-8。');
          return;
        }
        // Report the exit status even when the worker died mid-document.
      } finally {
        packet.dispose();
      }
      if (settled) return;
      if (Date.now() >= deadline) return fail('精确建模进程超时');
      clearTimeout(timer);
      if (reply?.ok === false && typeof reply.error?.message === 'string' && reply.error.message) {
        settled = true;
        resolve(reply);
      } else if (code !== 0 || signal) {
        fail('精确建模进程异常结束（' + status + '）' + diagnostic.trim());
      } else if (inputError) {
        fail('精确建模请求写入失败：' + inputError.message);
      } else if (reply?.ok !== true || !reply.result || typeof reply.result !== 'object' || Array.isArray(reply.result)) {
        fail('精确建模进程未返回完整回执或回执格式无效。请重新读取文档。');
      } else {
        settled = true;
        resolve(reply);
      }
    });
    child.stdin.end(input);
  });
}
