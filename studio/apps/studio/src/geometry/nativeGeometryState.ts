import fs from 'node:fs/promises';
import path from 'node:path';
import { createHash } from 'node:crypto';
import type {
  NativeGeometryPublication,
  NativeGeometryState,
  NativeGeometryRetainedField,
} from './types';

type CachedJson = { version: string; value: any };
const stamp = (value: {
  dev: number;
  ino: number;
  size: number;
  mtimeMs: number;
  ctimeMs: number;
}) => `${value.dev}:${value.ino}:${value.size}:${value.mtimeMs}:${value.ctimeMs}`;

/** Per-host cache: unchanged publications are neither read nor parsed again. */
export function createNativeGeometryPublicationReader() {
  const cache = new Map<string, CachedJson>();
  const pending = new Map<string, Promise<CachedJson>>();
  const read = async (filename: string): Promise<CachedJson> => {
    const existing = pending.get(filename);
    if (existing) return existing;
    const operation = (async () => {
      for (let attempt = 0; attempt < 2; attempt++) {
        try {
          const before = await fs.stat(filename);
          const version = `${filename}:${stamp(before)}`;
          const previous = cache.get(filename);
          if (previous?.version === version) return previous;
          const text = await fs.readFile(filename, 'utf8');
          const after = await fs.stat(filename);
          if (version !== `${filename}:${stamp(after)}`) continue;
          const result = { version, value: JSON.parse(text) };
          cache.delete(filename);
          cache.set(filename, result);
          while (cache.size > 128) cache.delete(cache.keys().next().value!);
          return result;
        } catch (error) {
          if ((error as { code?: string }).code === 'ENOENT') {
            cache.delete(filename);
            return { version: 'missing', value: null };
          }
          if (!(error instanceof SyntaxError)) throw error;
        }
      }
      // Atomic publishers normally prevent this. Never cache a partial write.
      throw new Error('模型状态正在发布，请稍后读取。');
    })();
    pending.set(filename, operation);
    try {
      return await operation;
    } finally {
      if (pending.get(filename) === operation) pending.delete(filename);
    }
  };
  return {
    read,
    async publication(root: string, base: string, taskId?: string) {
      const files = {
        document: path.join(base, 'document.json'),
        engineering: path.join(root, '.particraft/engineering/tree.json'),
        references: path.join(base, 'references.json'),
        selected_references: path.join(base, 'selected-references.json'),
        workspace: path.join(base, 'workspace-state.json'),
        task_window: path.join(base, 'task-window-state.json'),
        progress: taskId ? path.join(base, 'progress', `${taskId}.json`) : null,
        registry: path.join(root, '.solver-integration/state.json'),
      };
      const entries = await Promise.all(
        Object.entries(files).map(
          async ([key, file]) =>
            [key, file ? await read(file) : { version: 'none', value: null }] as const
        )
      );
      for (const [key, item] of entries) {
        if (item.version === 'missing') item.version = `${root}:${base}:${key}:missing`;
      }
      const values = Object.fromEntries(entries) as Record<keyof typeof files, CachedJson>;
      const task = taskId
        ? await read(path.join(base, 'tasks', `${taskId}.json`))
        : { version: 'none', value: null };
      const full = task.value;
      // GUI status needs identity/progress, never checkpoint B-Reps or stdout.
      const summary = full
        ? Object.fromEntries([
            ...[
              'task_id',
              'title',
              'source_path',
              'status',
              'error',
              'created_at',
              'started_at',
              'completed_at',
              'phase',
              'timings',
              'execution',
              'diagnostic',
            ]
              .filter((key) => Object.hasOwn(full, key))
              .map((key) => [key, full[key]]),
            [
              'checkpoints',
              (full.checkpoints ?? []).map((item: any) => ({
                revision: item.revision,
                label: item.label,
                time: item.time,
              })),
            ],
            ['full_task_path', path.join(base, 'tasks', `${taskId}.json`)],
          ])
        : null;
      return {
        values,
        task: summary,
        version: createHash('sha256')
          .update(
            JSON.stringify([
              root,
              base,
              taskId,
              task.version,
              ...entries.map(([key, item]) => [key, item.version]),
            ])
          )
          .digest('hex'),
      };
    },
  };
}

/** Retain complete model trees only when this caller proves the same version. */
export function projectNativeGeometryPublication(
  state: NativeGeometryState,
  version: string,
  versions: Record<NativeGeometryRetainedField, string>,
  known?: NativeGeometryPublication
): NativeGeometryState {
  const identity = createHash('sha256')
    .update(JSON.stringify([version, state.engine, state.task?.status]))
    .digest('hex');
  const scoped = Object.fromEntries(
    Object.entries(versions).map(([key, value]) => [
      key,
      createHash('sha256').update(`${key}:${value}`).digest('hex'),
    ])
  ) as Record<NativeGeometryRetainedField, string>;
  const publication: NativeGeometryPublication = { version: identity, ...scoped };
  if (known?.version === identity)
    return {
      ok: state.ok,
      summary: state.summary,
      engine: null,
      task: null,
      document: null,
      references: [],
      publication,
      unchanged: true,
    };
  const result: NativeGeometryState = { ...state, publication };
  const retained: NativeGeometryRetainedField[] = [];
  for (const key of ['document', 'engineering', 'references', 'selected_references'] as const) {
    if (known?.[key] !== scoped[key]) continue;
    retained.push(key);
    if (key === 'document' || key === 'engineering') result[key] = null;
    else result[key] = [];
  }
  if (retained.length) result.retained_fields = retained;
  return result;
}
