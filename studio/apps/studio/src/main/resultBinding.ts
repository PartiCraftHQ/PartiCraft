import fs from 'node:fs';
import path from 'node:path';
import { createHash } from 'node:crypto';
import { v5 as uuidv5 } from 'uuid';
import { resolveNativeFields, type FieldSelection } from '../geometry/nativeFields';

// Mirrors the host's versioned UUIDv5 identity. Older indexes used phase-local
// sample ordinals and may coexist with a corrected index for the same revision.
export const SNAPSHOT_INDEX_VERSION = 2;
export function seriesBinding(job: string, revision: string) {
  const key = `unified-v${SNAPSHOT_INDEX_VERSION}:${job}:${revision}`;
  return {
    folder: `imported-${uuidv5(key, uuidv5.URL)}`,
    cache: createHash('sha256').update(key).digest('hex').slice(0, 16),
  };
}

export function validateSelection(directory: string, job: string, revision: string | undefined,
  raw: unknown): FieldSelection {
  const selection = raw as FieldSelection;
  if (!revision || !/^[a-f0-9]{64}$/.test(revision)) throw new Error('结果版本无效。');
  const folder = 'results/' + seriesBinding(job, revision).folder;
  const framePath = selection?.framePath;
  if (typeof framePath !== 'string' || !framePath.startsWith(folder + '/') ||
      !/^frames\/\d{6}\.json$/.test(framePath.slice(folder.length + 1)))
    throw new Error('结果帧路径无效。');
  const read = (relative: string) => {
    const file = path.join(directory, relative);
    if (path.relative(file, fs.realpathSync(file))) throw new Error('结果路径无效。');
    const stat = fs.lstatSync(file);
    if (!stat.isFile() || stat.size > 8 * 1024 * 1024) throw new Error('结果索引无效。');
    const data = JSON.parse(fs.readFileSync(file, 'utf8'));
    if (data.job_id !== job || data.manifest_revision !== revision ||
        data.snapshot_index_version !== SNAPSHOT_INDEX_VERSION) throw new Error('结果版本不匹配。');
    return data;
  };
  const series = read(folder + '/series.json');
  const frame = read(framePath);
  const position = Number(path.basename(framePath, '.json'));
  if (series.kind !== 'unified-dual-phase' || series.selected_frame_path !== framePath ||
      series.frames?.[position]?.path !== framePath ||
      frame.schema !== 'particraft.unified-dual-phase-frame/1' || !frame.phases)
    throw new Error('结果帧不匹配。');
  resolveNativeFields(selection, framePath, sampleIndex(frame));
  return selection;
}

export function sampleIndex(frame: {
  phases: Record<string, unknown>;
  sample_ids?: Record<string, string>;
  phase_fields?: Record<string, string[]>;
}) {
  const sample_ids: Record<string, string> = {};
  const phase_fields: Record<string, string[]> = {};
  for (const phase of ['water', 'solid', 'rigid']) {
    const id = frame.sample_ids?.[phase];
    const fields = frame.phase_fields?.[phase];
    if (frame.phases[phase] && typeof id === 'string' && Array.isArray(fields)) {
      sample_ids[phase] = id;
      phase_fields[phase] = fields.filter(field => typeof field === 'string');
    }
  }
  return { sample_ids, phase_fields, hasSolid: Boolean(frame.phases.solid) };
}
