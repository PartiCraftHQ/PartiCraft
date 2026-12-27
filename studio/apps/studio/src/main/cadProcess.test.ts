import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { expect, it, vi } from 'vitest';
import { runCadProcess, stopCadTree } from './cadProcess';

function worker(source: string, timeout = 30_000) {
  return runCadProcess(process.execPath, ['-e', source], { windowsHide: true },
    JSON.stringify({ action: 'get_document' }), timeout);
}

it.each([1, 8, 50, 100])('enforces the JSON budget on a %i MiB document through real pipes', async size => {
  const response = worker(`
    const { action } = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
    if (action !== 'get_document') process.exit(3);
    const write = data => require('node:fs').writeSync(1, data);
    write('{"ok":true,"result":{"document":{"name":"');
    const bytes = Buffer.from('图纸');
    write(bytes.subarray(0, 1));
    setTimeout(() => {
      write(bytes.subarray(1));
      write('","data":"');
      const block = 'a'.repeat(65536);
      for (let i = 0; i < ${size} * 16; i++) write(block);
      write('"},"measurements":{"volume_mm3":0},"mesh":{"vertices":[],"triangles":[],"face_ids":[]}}}');
    }, 30);
  `);
  if (size > 16) {
    await expect(response).rejects.toThrow('文档过大');
    return;
  }
  const reply = await response;
  if (!reply.ok) throw new Error(reply.error.message);
  const { document } = reply.result as unknown as { document: { name: string; data: string } };
  expect(document.name).toBe('图纸');
  expect(document.data.length).toBe(size * 1024 * 1024);
}, 35_000);

it('keeps a business error even on a nonzero exit', async () => {
  await expect(worker('console.log(JSON.stringify({ok:false,error:{message:"无文档"}}));process.exitCode=2'))
    .resolves.toEqual({ ok: false, error: { message: '无文档' } });
});

it('waits for close and drains stderr with bounded diagnostics', async () => {
  const result = worker(`
    console.log('{"ok":true}');
    process.stderr.write('x'.repeat(2000000) + 'END');
    setTimeout(() => process.exitCode = 7, 50);
  `);
  await expect(result).rejects.toThrow(/退出码 7.*END/);
  await result.catch(error => expect(error.message.length).toBeLessThan(4200));
});

it.each(['{"ok":', '{}', 'null', '{"ok":true}{}'])('rejects invalid reply %s', async value => {
  await expect(worker('console.log(' + JSON.stringify(value) + ')')).rejects.toThrow('完整回执');
});

it('rejects malformed UTF-8', async () => {
  await expect(worker('process.stdout.write(Buffer.from([255]))')).rejects.toThrow('UTF-8');
});

it('times out a hung worker', async () => {
  await expect(worker('setInterval(() => {}, 1000)', 200)).rejects.toThrow('超时');
});

it('reports launch failure', async () => {
  await expect(runCadProcess(process.execPath + '.missing', [], {}, '{}', 5000)).rejects.toThrow('启动失败');
});

it('cuts off oversized JSON before close, without waiting for a newline', async () => {
  await expect(worker(`
    process.stdout.write(Buffer.alloc(16 * 1024 * 1024 + 1, 32));
    setInterval(() => {}, 1000);
  `, 4000)).rejects.toThrow(/文档过大/);
});

it.runIf(process.platform === 'win32')('stops an owned CAD worker and its descendant', async () => {
  // Both fixtures expire on their own even if process-tree cleanup fails.
  const root = spawn(process.execPath, ['-e', `
    const child = require('node:child_process').spawn(process.execPath,
      ['-e', 'setTimeout(() => {}, 8000)'], { stdio: 'ignore', windowsHide: true });
    console.log(child.pid);
  `], { windowsHide: true });
  const [output] = await once(root.stdout, 'data');
  const descendant = Number(output.toString().trim());
  expect(descendant).toBeGreaterThan(0);
  const exit = once(root, 'exit');
  stopCadTree(root);
  await exit;
  await vi.waitFor(() => expect(() => process.kill(descendant, 0)).toThrow(), { timeout: 2000 });
}, 5000);
