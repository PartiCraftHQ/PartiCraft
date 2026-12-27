import { DatabaseSync } from 'node:sqlite';
import { existsSync } from 'node:fs';
import type { TokenUsageSeries } from './tokenUsage';

const maxRangeSeconds = 370 * 24 * 60 * 60;

/** Reads recorded inference usage without loading conversation content. */
export function readTokenUsageSeries(
  filenames: string | string[],
  boundaries: number[]
): TokenUsageSeries[] {
  if (
    !Array.isArray(boundaries) ||
    boundaries.length < 2 ||
    boundaries.length > 32 ||
    !boundaries.every(
      (value, index) =>
        Number.isSafeInteger(value) && value >= 0 && (index === 0 || value > boundaries[index - 1])
    ) ||
    boundaries.at(-1)! - boundaries[0] > maxRangeSeconds
  ) {
    throw new Error('Invalid token chart time range');
  }
  const paths = Array.isArray(filenames) ? filenames : [filenames];
  const edges = boundaries.slice(1, -1);
  const bucket = [
    'CASE',
    ...edges.map((_, index) => `WHEN created_timestamp < ? THEN ${index}`),
    `ELSE ${edges.length} END`,
  ].join(' ');
  const bucketExpression = edges.length ? bucket : 'CAST(0 AS INTEGER)';
  const series = new Map<string, TokenUsageSeries>();

  for (const filename of paths) {
    if (!filename || !existsSync(filename)) continue;
    const db = new DatabaseSync(filename, { readOnly: true });
    try {
      if (
        !db
          .prepare("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'usage_ledger'")
          .get()
      ) {
        continue;
      }
      const ledgerColumns = new Set(
        db.prepare('PRAGMA table_info(usage_ledger)').all().map(({ name }) => String(name))
      );
      const hasDirectProvider = ledgerColumns.has('provider');
      const sessionColumns = new Set(
        db.prepare('PRAGMA table_info(sessions)').all().map(({ name }) => String(name))
      );
      const supportsSessionModel =
        !hasDirectProvider &&
        ledgerColumns.has('session_id') &&
        ['id', 'provider_name', 'model_config_json'].every((name) => sessionColumns.has(name));
      const providerExpr = hasDirectProvider
        ? 'u.provider'
        : supportsSessionModel
          ? `CASE WHEN json_valid(s.model_config_json) THEN
              CASE WHEN json_extract(s.model_config_json, '$.model_name') = u.model THEN s.provider_name END
            END`
          : 'NULL';
      const estimate = ledgerColumns.has('est_input_tokens')
        ? "sum(CASE WHEN cost_source = 'estimated' AND typeof(u.est_input_tokens) = 'integer' AND u.est_input_tokens >= 0 THEN u.est_input_tokens END)"
        : 'NULL';
      const rows = db.prepare(`
        SELECT u.model, ${providerExpr} AS provider, ${bucketExpression} AS bucket,
          ${estimate} AS estimated,
          sum(CASE WHEN cost_source IN ('estimated', 'unknown')
                    AND coalesce(u.total_tokens, u.input_tokens + u.output_tokens) = 0
              THEN NULL ELSE coalesce(u.total_tokens, u.input_tokens + u.output_tokens) END) AS tokens
        FROM usage_ledger u
        ${supportsSessionModel ? 'LEFT JOIN sessions s ON s.id = u.session_id' : ''}
        WHERE created_timestamp >= ? AND created_timestamp < ?
          AND (cost_source IS NULL OR cost_source != 'carried_forward')
          AND typeof(coalesce(u.total_tokens, u.input_tokens + u.output_tokens)) = 'integer'
          AND coalesce(u.total_tokens, u.input_tokens + u.output_tokens) >= 0
        GROUP BY u.model, provider, bucket
        ORDER BY bucket, u.model, provider
      `);
      for (const entry of rows.iterate(...edges, boundaries[0], boundaries.at(-1)!)) {
        const model = typeof entry.model === 'string' && entry.model ? entry.model : null;
        const provider =
          typeof entry.provider === 'string' && entry.provider ? entry.provider : undefined;
        const key = JSON.stringify([model, provider]);
        let item = series.get(key);
        if (!item) {
          item = {
            model,
            totals: new Array(boundaries.length - 1).fill(null),
            ...(provider ? { provider } : {}),
          };
          series.set(key, item);
        }
        const index = Number(entry.bucket);
        if (entry.tokens != null)
          item.totals[index] = (item.totals[index] ?? 0) + Number(entry.tokens);
        if (entry.estimated != null) {
          item.estimatedInputs ??= new Array(boundaries.length - 1).fill(null);
          item.estimatedInputs[index] = (item.estimatedInputs[index] ?? 0) + Number(entry.estimated);
        }
      }
    } finally {
      db.close();
    }
  }
  return [...series.values()];
}
