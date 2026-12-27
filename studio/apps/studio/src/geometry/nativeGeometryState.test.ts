import fs from 'node:fs/promises';
import syncFs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { afterEach, expect, it, vi } from 'vitest';
import {
  createNativeGeometryPublicationReader,
  projectNativeGeometryPublication,
} from './nativeGeometryState';
import type { NativeGeometryState } from './types';
const roots: string[] = [];
async function fixture() {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'particraft-native-publication-'));
  roots.push(root);
  return root;
}
async function write(root: string, name: string, value: unknown) {
  const file = path.join(root, name);
  await fs.mkdir(path.dirname(file), { recursive: true });
  await fs.writeFile(file, JSON.stringify(value));
}
afterEach(async () => {
  vi.restoreAllMocks();
  for (const root of roots.splice(0)) {
    if (
      !path.resolve(root).startsWith(path.resolve(os.tmpdir()) + path.sep) ||
      !path.basename(root).startsWith('particraft-native-publication-')
    )
      throw new Error('Unexpected cleanup target');
    await fs.rm(root, { recursive: true, force: true });
  }
});
it('reads large publications asynchronously once per immutable file version and preserves the full document tree', async () => {
  const root = await fixture();
  const document = {
    revision: 1,
    documents: [
      {
        name: 'Assembly',
        features: Array.from({ length: 1401 }, (_, i) => ({ name: `Part${i}`, faces: i + 1 })),
      },
    ],
  };
  await write(root, 'document.json', document);
  await write(root, 'tasks/cad-real.json', {
    task_id: 'cad-real',
    status: 'running',
    title: 'Import',
    execution: { mode: 'worker', reason: 'worker_available' },
    diagnostic: { code: 'NATIVE_WORKER_CONFLICT' },
    stdout: 'x'.repeat(500000),
    checkpoints: [{ revision: 1, label: 'Imported', time: 1, documents: document.documents }],
  });
  const read = vi.spyOn(fs, 'readFile');
  const sync = vi.spyOn(syncFs, 'readFileSync');
  const reader = createNativeGeometryPublicationReader();
  const first = await reader.publication(root, root, 'cad-real');
  expect(first.values.document.value).toEqual(document);
  expect(first.task?.checkpoints).toEqual([{ revision: 1, label: 'Imported', time: 1 }]);
  expect(first.task).not.toHaveProperty('stdout');
  expect(first.task?.execution).toEqual({ mode: 'worker', reason: 'worker_available' });
  expect(first.task?.diagnostic).toEqual({ code: 'NATIVE_WORKER_CONFLICT' });
  expect(first.task?.full_task_path).toBe(path.join(root, 'tasks/cad-real.json'));
  const calls = read.mock.calls.length;
  const again = await reader.publication(root, root, 'cad-real');
  expect(again.version).toBe(first.version);
  expect(again.values.document.value).toBe(first.values.document.value);
  expect(read).toHaveBeenCalledTimes(calls);
  expect(sync).not.toHaveBeenCalled();
  await write(root, 'document.json', { ...document, revision: 2 });
  expect((await reader.publication(root, root, 'cad-real')).values.document.value.revision).toBe(2);
  expect(read).toHaveBeenCalledTimes(calls + 1);
});
it('deduplicates concurrent reads without sharing data between project directories', async () => {
  const first = await fixture();
  const second = await fixture();
  await write(first, 'document.json', { label: 'First' });
  await write(second, 'document.json', { label: 'Second' });
  const reader = createNativeGeometryPublicationReader();
  const [a, b, c] = await Promise.all([
    reader.publication(first, first),
    reader.publication(first, first),
    reader.publication(second, second),
  ]);
  expect(a.values.document.value).toBe(b.values.document.value);
  expect(c.values.document.value.label).toBe('Second');
  expect(a.version).not.toBe(c.version);
});
it('does not reuse a cached publication after deletion and recreation', async () => {
  const root = await fixture();
  const reader = createNativeGeometryPublicationReader();
  await write(root, 'document.json', { revision: 1 });
  const first = await reader.publication(root, root);
  await fs.unlink(path.join(root, 'document.json'));
  expect((await reader.publication(root, root)).values.document.value).toBeNull();
  await write(root, 'document.json', { revision: 2 });
  const next = await reader.publication(root, root);
  expect(next.values.document.value.revision).toBe(2);
  expect(next.version).not.toBe(first.version);
});
it('returns only a lightweight unchanged acknowledgement and retains large trees when only runtime progress changes', () => {
  const state = {
    ok: true,
    summary: 'Published',
    engine: { provider: 'native', pid: 42, status: 'ready' },
    task: null,
    document: { provider: 'native', revision: 1, label: 'Assembly', documents: [] },
    engineering: null,
    references: [],
    selected_references: [],
  } satisfies NativeGeometryState;
  const versions = {
    document: 'project-a/doc:1',
    engineering: 'project-a/tree:1',
    references: 'project-a/refs:1',
    selected_references: 'project-a/selected:1',
  };
  const full = projectNativeGeometryPublication(state, 'source-version-1', versions);
  expect(full.document).toBe(state.document);
  const ack = projectNativeGeometryPublication(
    state,
    'source-version-1',
    versions,
    full.publication
  );
  expect(ack.unchanged).toBe(true);
  expect(ack.document).toBeNull();
  expect(ack.engine).toBeNull();
  const changed = projectNativeGeometryPublication(
    { ...state, engine: { ...state.engine, status: 'checking' } },
    'source-version-1',
    versions,
    full.publication
  );
  expect(changed.unchanged).toBeUndefined();
  expect(changed.engine?.status).toBe('checking');
  expect(changed.retained_fields).toContain('document');
  expect(changed.document).toBeNull();
  expect(changed.publication?.version).not.toBe(full.publication?.version);
  const other = projectNativeGeometryPublication(
    state,
    'source-version-2',
    { ...versions, document: 'project-b/doc:1' },
    full.publication
  );
  expect(other.document).toBe(state.document);
  expect(other.retained_fields).not.toContain('document');
});
