#!/usr/bin/env node
// Offline contract checks only. Never starts a solver, service, network request or AI.
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const crypto = require('node:crypto');
const Ajv2020 = require('ajv/dist/2020').default;
const addFormats = require('ajv-formats');

const read = (file) => JSON.parse(fs.readFileSync(file, 'utf8'));
const hash = (file) => crypto.createHash('sha256').update(fs.readFileSync(file)).digest('hex');
const schema = read(path.join(__dirname, 'protocol.schema.json'));
const ajv = new Ajv2020({ allErrors: true, strict: true, strictRequired: false });
addFormats(ajv);
assert(ajv.validateSchema(schema), ajv.errorsText());
ajv.addSchema(schema);
const validators = Object.fromEntries(Object.keys(schema.$defs).map((key) =>
  [key, ajv.compile({ $ref: `${schema.$id}#/$defs/${key}` })]));
function validate(name, value) {
  const validator = validators[name];
  assert(validator && validator(value), `${name}: ${ajv.errorsText(validator?.errors)}`);
}
function unique(items, label) {
  assert.equal(new Set(items).size, items.length, `${label}: duplicate identity`);
}
function same(left, right, label) { assert.deepEqual(left, right, label); }
function checkExample(example, bundleDirectory) {
  const mapping = { descriptor: 'SolverDescriptor', validation_request: 'ValidationRequest',
    validation: 'Validation', job_request: 'JobRequest', job: 'Job', events: 'EventPage',
    results: 'ResultManifest', preview_request: 'PreviewRequest', preview: 'Preview' };
  for (const [key, definition] of Object.entries(mapping)) validate(definition, example[key]);
  const { descriptor: d, validation_request: request, validation, job_request: submit,
    job, results, preview_request: previewRequest, preview } = example;
  assert(d.commands.includes('cancel'), 'core cancellation must be declared');
  unique(d.operations.map((item) => item.id), 'operation');
  unique(d.input_profiles.map((item) => `${item.id}@${item.version}`), 'profile');
  const pinned = { id: d.solver.id, version: d.solver.version, build: d.solver.build,
    descriptor_revision: d.revision };
  same(request.solver, pinned, 'request must pin the advertised engine build');
  const operation = d.operations.find((item) => item.id === request.operation_id);
  assert(operation, 'operation is not registered');
  const profile = d.input_profiles.find((item) => item.id === request.profile.id && item.version === request.profile.version);
  assert(profile, 'profile is not registered');
  assert(operation.input_profiles.some((item) => item.id === profile.id && item.version === profile.version), 'profile is not supported by this operation');
  for (const feature of [...request.required_features, ...operation.required_features])
    assert(d.features.includes(feature), `unsupported required feature: ${feature}`);
  const profileFile = path.resolve(bundleDirectory, example.profile_file);
  assert.equal(hash(profileFile), profile.schema.sha256, 'profile file changed without a new digest');
  assert.equal(request.profile.schema_sha256, profile.schema.sha256, 'request pins a different profile schema');
  const profileSchema = read(profileFile);
  const profileAjv = new Ajv2020({ allErrors: true, strict: true });
  addFormats(profileAjv);
  const checkInput = profileAjv.compile(profileSchema);
  assert(checkInput(request.document), `profile: ${profileAjv.errorsText(checkInput.errors)}`);
  same(validation.solver, pinned, 'validation solver mismatch');
  same(validation.profile, request.profile, 'validation profile mismatch');
  assert.equal(validation.operation_id, request.operation_id, 'validation operation mismatch');
  assert.equal(validation.status, 'valid', 'successful sample needs valid input');
  assert(!validation.issues.some((item) => item.severity === 'error'), 'valid input cannot contain error issues');
  assert.equal(validation.input_digest, validation.resolved_input.sha256, 'input digest must match the saved manifest bytes');
  assert.equal(submit.validation_id, validation.validation_id, 'submission must use this validation');
  assert.equal(submit.workspace_id, request.workspace_id, 'submission cannot cross workspaces');
  assert.equal(job.workspace_id, request.workspace_id, 'job cannot cross workspaces');
  assert.equal(job.validation_id, validation.validation_id, 'job validation mismatch');
  assert.equal(job.operation_id, request.operation_id, 'job operation mismatch');
  same(job.solver, pinned, 'job must not silently upgrade the engine');
  assert.equal(job.input_digest, validation.input_digest, 'job input changed');
  assert.equal(results.job_id, job.job_id, 'result job mismatch');
  assert.equal(results.revision, job.result_revision, 'result revision mismatch');
  if (job.status === 'succeeded') assert(results.complete, 'success needs a complete result manifest');
  same(results.provenance.solver, pinned, 'result solver mismatch');
  same(results.provenance.profile, request.profile, 'result profile mismatch');
  same(results.provenance.effective_parameters, validation.effective_parameters, 'effective parameters changed');
  assert.equal(results.provenance.validation_id, validation.validation_id, 'provenance validation mismatch');
  assert.equal(results.provenance.input_digest, validation.input_digest, 'provenance input mismatch');
  unique(results.artifacts.map((item) => item.artifact_id), 'artifact');
  const artifacts = new Map(results.artifacts.map((item) => [item.artifact_id, item]));
  function checkRef(value) {
    assert.equal(artifacts.get(value.artifact_id)?.sha256, value.sha256, 'artifact reference missing or hash mismatch');
  }
  checkRef(results.provenance.effective_parameters);
  unique(results.datasets.map((item) => item.id), 'dataset');
  for (const dataset of results.datasets) {
    unique(dataset.axes.map((item) => item.id), 'axis');
    unique(dataset.fields.map((item) => item.id), 'field');
    const fields = new Map(dataset.fields.map((item) => [item.id, item]));
    for (const field of dataset.fields) {
      assert.equal(field.components.length, field.shape.reduce((n, x) => n * x, 1), 'component count does not match shape');
      if (field.association.spatial && field.shape.length)
        assert.equal(typeof field.semantics.coordinate_system, 'string', 'spatial vector/tensor needs a coordinate system');
    }
    const samples = dataset.sample_index.inline ?? [];
    unique(samples.map((item) => item.id), 'sample');
    if (dataset.sample_index.artifact) {
      checkRef(dataset.sample_index.artifact);
      assert(dataset.sample_index.count >= samples.length, 'inline sample subset exceeds count');
    } else assert.equal(dataset.sample_index.count, samples.length, 'sample count mismatch');
    for (const sample of samples) {
      same(Object.keys(sample.coordinates).sort(), dataset.axes.map((axis) => axis.id).sort(), 'sample coordinates must match dataset axes');
      for (const id of sample.field_ids) {
        assert(fields.has(id), 'sample references an unknown field');
        if (fields.get(id).association.spatial) assert(sample.topology_revision, 'spatial data requires topology revision');
      }
      for (const representation of sample.representations) {
        checkRef(representation.artifact);
        assert(d.representations.some((format) => format.id === representation.format_id && format.version === representation.format_version), 'unadvertised result format');
        assert(representation.field_ids.every((id) => sample.field_ids.includes(id)), 'representation invents unavailable fields');
      }
    }
  }
  const dataset = results.datasets.find((item) => item.id === previewRequest.dataset_id);
  const sample = dataset?.sample_index.inline?.find((item) => item.id === previewRequest.sample_id);
  assert(sample, 'preview sample is missing from the example index');
  assert(previewRequest.field_ids.every((id) => sample.field_ids.includes(id)), 'requested field is unavailable');
  for (const feature of previewRequest.required_features) assert(d.features.includes(feature), 'preview feature is unavailable');
  assert.equal(preview.dataset_id, previewRequest.dataset_id, 'wrong preview dataset');
  assert.equal(preview.sample_id, previewRequest.sample_id, 'wrong preview sample');
  const representation = preview.representation;
  assert(previewRequest.accepted_formats.some((item) => item.id === representation.format_id && item.version === representation.format_version), 'format was not negotiated');
  assert(previewRequest.field_ids.every((id) => representation.field_ids.includes(id)), 'requested preview field is missing');
  assert(representation.field_ids.every((id) => sample.field_ids.includes(id)), 'preview invents fields');
  // A generated preview may be registered after the immutable result manifest.
  // Its metadata is fetched independently through GET /artifacts/{artifact_id}.
  const previewArtifact = example.preview_artifact ?? artifacts.get(representation.artifact.artifact_id);
  validate('Artifact', previewArtifact);
  assert.equal(previewArtifact.artifact_id, representation.artifact.artifact_id, 'preview artifact identity mismatch');
  assert.equal(previewArtifact.sha256, representation.artifact.sha256, 'preview artifact hash mismatch');
  if (artifacts.has(previewArtifact.artifact_id)) same(previewArtifact, artifacts.get(previewArtifact.artifact_id), 'committed artifact cannot change');
  assert.equal(preview.size_bytes, previewArtifact.size_bytes, 'preview size differs from committed bytes');
  assert(preview.size_bytes <= previewRequest.budget.max_bytes && preview.display_count <= previewRequest.budget.max_entities, 'preview exceeds the client budget');
  if (preview.source_count !== null) assert(preview.display_count <= preview.source_count, 'display count exceeds source count');
  let last = 0;
  for (const event of example.events.events) {
    assert.equal(event.job_id, job.job_id, 'event belongs to another job');
    assert(event.seq > last && event.seq >= example.events.oldest_seq, 'event cursor is not monotonic');
    last = event.seq;
  }
  assert(example.events.next_seq >= last, 'event cursor regressed');
}

const args = process.argv.slice(2);
if (args.length && (args.length !== 2 || args[0] !== '--bundle')) throw new Error('Usage: node check-contract.cjs [--bundle bundle.json]');
const bundlePath = args.length ? path.resolve(args[1]) : path.join(__dirname, 'examples/bundle.json');
const bundle = read(bundlePath);
assert(Array.isArray(bundle.examples) && bundle.examples.length, 'conformance bundle has no examples');
const directory = path.dirname(bundlePath);
for (const example of bundle.examples) checkExample(example, directory);
const specification = read(path.join(__dirname, 'openapi.json'));
const operationIds = [];
const methods = ['get', 'post', 'put', 'delete', 'patch', 'options', 'head'];
function inspectRefs(value) {
  if (!value || typeof value !== 'object') return;
  if (value.$ref) {
    const match = value.$ref.match(/^\.\/protocol\.schema\.json#\/\$defs\/(.+)$/);
    assert(match && validators[match[1]], `unresolved HTTP schema: ${value.$ref}`);
  }
  Object.values(value).forEach(inspectRefs);
}
for (const [route, operations] of Object.entries(specification.paths)) {
  assert(route.startsWith('/solver/v1/'), 'unexpected HTTP namespace');
  for (const method of methods) if (operations[method]) {
    const operation = operations[method]; operationIds.push(operation.operationId);
    for (const [, param] of route.matchAll(/\{([^}]+)\}/g))
      assert(operation.parameters?.some((item) => item.name === param && item.in === 'path' && item.required), `missing path parameter ${param}`);
    assert(operation.responses['401'] && operation.responses['409'], 'missing authorization/conflict contract');
  }
}
unique(operationIds, 'HTTP operation');
inspectRefs(specification);
let negativeChecks = 0;
if (!args.length) {
  const base = bundle.examples[0];
  const failures = [
    ['unknown physics parameter', (x) => { x.validation_request.document.parameters.typo = 1; }],
    ['unknown core request field', (x) => { x.job_request.shell = 'anything'; }],
    ['unknown required feature', (x) => { x.validation_request.required_features = ['future.required/v1']; }],
    ['unregistered operation', (x) => { x.validation_request.operation_id = 'arbitrary'; }],
    ['silent engine update', (x) => { x.job.solver.build = 'new-build'; }],
    ['changed profile', (x) => { x.validation_request.profile.schema_sha256 = 'a'.repeat(64); }],
    ['cross workspace', (x) => { x.job_request.workspace_id = 'another'; }],
    ['false success', (x) => { x.results.complete = false; }],
    ['fraction greater than one', (x) => { x.job.progress.fraction = 2; }],
    ['unknown sample field', (x) => { x.results.datasets[0].sample_index.inline[0].field_ids.push('invented'); }],
    ['wrong coordinate axis', (x) => { x.results.datasets[0].sample_index.inline[0].coordinates = { frequency: 10 }; }],
    ['missing topology', (x) => { delete x.results.datasets[0].sample_index.inline[0].topology_revision; }],
    ['wrong tensor layout', (x) => { x.results.datasets[0].fields[0].shape = [3, 3]; }],
    ['unknown representation', (x) => { x.preview.representation.format_id = 'unnegotiated'; }],
    ['display budget exceeded', (x) => { x.preview_request.budget.max_bytes = 1; }],
    ['corrupt artifact', (x) => { x.preview.representation.artifact.sha256 = 'b'.repeat(64); }],
    ['repeated event sequence', (x) => { x.events.events.push(structuredClone(x.events.events[0])); }],
  ];
  for (const [name, mutate] of failures) {
    const copy = structuredClone(base); mutate(copy);
    assert.throws(() => checkExample(copy, directory), undefined, `${name} must be rejected`);
    negativeChecks++;
  }
  const optional = structuredClone(base);
  optional.results.future_display_hint = { anything: true };
  optional.descriptor.solver.future_description = 'optional metadata must not change identity';
  optional.results.datasets[0].fields[0].association.kind = 'vendor.new_discretization_entity';
  checkExample(optional, directory);
  const generatedPreview = structuredClone(base);
  const originalPreview = base.results.artifacts.find((a) => a.artifact_id === base.preview.representation.artifact.artifact_id);
  generatedPreview.preview_artifact = { ...originalPreview, artifact_id: 'generated-preview', sha256: 'c'.repeat(64) };
  generatedPreview.preview.representation.artifact = { artifact_id: 'generated-preview', sha256: 'c'.repeat(64) };
  checkExample(generatedPreview, directory);
  assert.notEqual(bundle.examples[1].results.datasets[0].sample_index.inline[0].topology_revision,
    bundle.examples[1].results.datasets[0].sample_index.inline[1].topology_revision, 'mesh scenario must exercise changing topology');
  assert.equal(bundle.examples[2].results.datasets[0].axes.length, 0, 'scalar scenario must work without a time axis');
}
console.log(JSON.stringify({ ok: true, schemas: Object.keys(validators).length,
  scenarios: bundle.examples.length, negativeChecks, httpOperations: operationIds.length,
  scope: 'Offline schema and cross-object consistency only; not live HTTP or numerical acceptance.' }, null, 2));
