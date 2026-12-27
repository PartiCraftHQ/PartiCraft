#!/usr/bin/env node
// Offline contract conformance and drift checker for contracts/host_public v1.
// Never starts a solver, network request, or AI inference.
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const crypto = require('node:crypto');
const Ajv2020 = require('ajv/dist/2020').default;

const CONTRACT_DIR = __dirname;
const STUDIO_ROOT = path.resolve(CONTRACT_DIR, '..', '..');
const SOLVER_VERSION_FILE = path.join(STUDIO_ROOT, 'contracts', 'solver_public', 'VERSION');
const HOST_VERSION_FILE = path.join(CONTRACT_DIR, 'VERSION');
const PY_MODULE_FILE = path.join(
  STUDIO_ROOT,
  'packages',
  'solver-mcp',
  'src',
  'tianix_solver_mcp',
  'host_public_contracts.py',
);

const SCHEMA_FILES = [
  'operation.schema.json',
  'resource_handle.schema.json',
  'tool_receipt.schema.json',
  'telemetry_record.schema.json',
];

function readJson(file) {
  return JSON.parse(fs.readFileSync(file, 'utf8'));
}

function normalizedSha256(file) {
  const normalized = fs.readFileSync(file, 'utf8').replace(/\r\n/g, '\n');
  return crypto.createHash('sha256').update(normalized, 'utf8').digest('hex');
}

// 1. Single-source VERSION parity with contracts/solver_public/VERSION
const hostVersion = fs.readFileSync(HOST_VERSION_FILE, 'utf8').trim();
const solverVersion = fs.readFileSync(SOLVER_VERSION_FILE, 'utf8').trim();
assert.equal(hostVersion, solverVersion, `host_public VERSION (${hostVersion}) != solver_public VERSION (${solverVersion})`);

// 2. Compile and validate all 4 schemas
const ajv = new Ajv2020({ allErrors: true, strict: true, strictRequired: false, allowUnionTypes: true });
const schemas = {};
const digests = {};
for (const filename of SCHEMA_FILES) {
  const full = path.join(CONTRACT_DIR, filename);
  const schema = readJson(full);
  assert(ajv.validateSchema(schema), `${filename}: ${ajv.errorsText()}`);
  ajv.addSchema(schema);
  schemas[filename] = schema;
  digests[filename] = normalizedSha256(full);
}

const validators = {
  operation: ajv.getSchema('https://particraft.dev/contracts/host_public/v1/operation.schema.json'),
  resource_handle: ajv.getSchema('https://particraft.dev/contracts/host_public/v1/resource_handle.schema.json'),
  tool_receipt: ajv.getSchema('https://particraft.dev/contracts/host_public/v1/tool_receipt.schema.json'),
  telemetry_record: ajv.getSchema('https://particraft.dev/contracts/host_public/v1/telemetry_record.schema.json'),
};
for (const [key, fn] of Object.entries(validators)) {
  assert(typeof fn === 'function', `Missing compiled validator for ${key}`);
}

function assertValid(name, payload) {
  const fn = validators[name];
  assert(fn(payload), `${name} validation failed: ${ajv.errorsText(fn.errors)}`);
}

// 3. Validate synthetic fixtures
const bundle = readJson(path.join(CONTRACT_DIR, 'fixtures', 'conformance_bundle.json'));
for (const op of bundle.operations) assertValid('operation', op);
for (const rh of bundle.resource_handles) assertValid('resource_handle', rh);
for (const tr of bundle.tool_receipts) assertValid('tool_receipt', tr);
for (const rec of bundle.telemetry_records) assertValid('telemetry_record', rec);

// 4. Additive-only forward compatibility checks
const additiveOp = { ...structuredClone(bundle.operations[0]), future_host_hint: { v: 2 } };
assertValid('operation', additiveOp);
const additiveHandle = { ...structuredClone(bundle.resource_handles[0]), future_cache_tier: 'hot' };
assertValid('resource_handle', additiveHandle);
const additiveReceipt = { ...structuredClone(bundle.tool_receipts[0]), future_trace: 'ok' };
assertValid('tool_receipt', additiveReceipt);

// 5. Negative checks
const negatives = [
  ['operation', 'bad op_id', () => ({ ...structuredClone(bundle.operations[0]), op_id: 'has space!' })],
  ['operation', 'negative seq', () => ({ ...structuredClone(bundle.operations[0]), seq: -1 })],
  ['operation', 'unknown kind', () => ({ ...structuredClone(bundle.operations[0]), kind: 'arbitrary_rpc' })],
  ['resource_handle', 'raw filesystem path handle', () => ({ ...structuredClone(bundle.resource_handles[0]), handle: 'C:/secret/file.bin' })],
  ['resource_handle', 'unknown unit', () => ({ ...structuredClone(bundle.resource_handles[0]), unit: 'parsec' })],
  ['tool_receipt', 'wrong schema_version', () => ({ ...structuredClone(bundle.tool_receipts[0]), schema_version: 2 })],
  ['telemetry_record', 'unknown trigger_reason', () => ({ ...structuredClone(bundle.telemetry_records[0]), trigger_reason: 'mystery_loop' })],
  ['telemetry_record', 'privacy leak prompt field', () => ({ ...structuredClone(bundle.telemetry_records[0]), prompt: 'do not log raw text' })],
  ['telemetry_record', 'privacy leak messages field', () => ({ ...structuredClone(bundle.telemetry_records[0]), messages: [] })],
  ['telemetry_record', 'negative duration in desktop_trace', () => ({ ...structuredClone(bundle.telemetry_records[1]), decode_ms: -5 })],
];

let negativeChecks = 0;
for (const [kind, label, factory] of negatives) {
  const sample = factory();
  assert.equal(validators[kind](sample), false, `Negative case must fail: ${kind}/${label}`);
  negativeChecks++;
}

// 6. Drift check against Python contract mirror (host_public_contracts.py)
assert(fs.existsSync(PY_MODULE_FILE), `Missing Python contract module: ${PY_MODULE_FILE}`);
const pyText = fs.readFileSync(PY_MODULE_FILE, 'utf8');
assert(
  pyText.includes(`CONTRACT_VERSION = "${hostVersion}"`),
  `Python host_public_contracts.py CONTRACT_VERSION drifted from ${hostVersion}`,
);
for (const [filename, sha] of Object.entries(digests)) {
  assert(
    pyText.includes(`"${filename}": "${sha}"`),
    `Python host_public_contracts.py SHA-256 drifted for ${filename} (expected ${sha})`,
  );
}

// 7. Optional TS drift check (once UI role creates apps/studio/src/contracts/hostPublic.generated.ts)
const tsGeneratedFile = path.join(STUDIO_ROOT, 'apps', 'studio', 'src', 'contracts', 'hostPublic.generated.ts');
let tsChecked = false;
if (fs.existsSync(tsGeneratedFile)) {
  const tsText = fs.readFileSync(tsGeneratedFile, 'utf8');
  assert(
    tsText.includes(`HOST_PUBLIC_CONTRACT_VERSION = '${hostVersion}'`) ||
      tsText.includes(`HOST_PUBLIC_CONTRACT_VERSION = "${hostVersion}"`),
    `TypeScript hostPublic.generated.ts version drifted from ${hostVersion}`,
  );
  for (const [filename, sha] of Object.entries(digests)) {
    assert(tsText.includes(sha), `TypeScript hostPublic.generated.ts SHA-256 drifted for ${filename}`);
  }
  tsChecked = true;
}

console.log(
  JSON.stringify(
    {
      ok: true,
      version: hostVersion,
      schemas: SCHEMA_FILES.length,
      digests,
      negativeChecks,
      pythonMirrorChecked: true,
      tsMirrorChecked: tsChecked,
    },
    null,
    2,
  ),
);
