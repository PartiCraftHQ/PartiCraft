/* Real internal-Agent acceptance for boolean source provenance migration. */
const { chromium } = require('@playwright/test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const prompt = [
  '请只做 Abaqus 布尔分支拓扑迁移回归，不提交求解，不调用 MPM/YAML 脚本工具。',
  '选择 Abaqus 2024，第一次调用 create_cad_feature_graph 创建标题“布尔来源迁移回归”的差集实体：base 是 origin=[0,0,0]、size=[0.2,0.2,0.2] 的盒，tool 是 origin=[0.06,0.06,-0.02]、size=[0.08,0.08,0.24] 的盒，cut 是 kind=difference、inputs=["base","tool"]，result=cut，mesh_size=0.1。',
  '保持标题、mesh_size、base 和几何尺寸不变，第二次直接调用 create_cad_feature_graph：把 tool 的 feature id 改成 tool_renamed，并把 cut.inputs 改成 ["base","tool_renamed"]，result 仍为 cut。不要改变差集几何。',
  '第二次创建应返回 particraft-topology-migration/v1。检查 cut 的候选是否报告 source_features_overlap，并读取该候选的 topology_key/current_feature_revision；随后用第二次 mesh_data_file、候选 topology_key 和 expected_revision 调用 select_cad_topology，确认当前修订 matched。',
  '不要调用旧的 create_fem_model，不要用包围盒代替，不要重复调用同一工具；完成后停止。',
].join('');

let browser;
(async () => {
  browser = await chromium.connectOverCDP('http://127.0.0.1:9222');
  const page = browser.contexts()[0].pages().find((candidate) => candidate.url().includes('5173'));
  assert.ok(page, '没有找到正在运行的 PartiCraft 窗口');
  page.setDefaultTimeout(30_000);
  await page.goto('http://localhost:5173/#/');
  await page.getByTestId('project-new-chat').waitFor();
  const hub = page.getByTestId('project-new-chat');
  await hub.getByRole('button', { name: '求解器', exact: true }).click();
  await page.getByText('Abaqus 2024', { exact: true }).last().click();
  await hub.getByTestId('chat-input').fill(prompt);
  await hub.getByRole('button', { name: '发送', exact: true }).click();
  await page.waitForURL(/resumeSessionId=/);
  const sessionId = new URLSearchParams(page.url().split('?')[1]).get('resumeSessionId');
  await page.waitForFunction(async (id) => {
    const sessions = await import('/src/acp/sessions.ts');
    const conversation = JSON.parse(await sessions.acpExportSession(id));
    return conversation.conversation.flatMap((message) => message.content || [])
      .filter((content) => content.type === 'toolRequest' && content.toolCall?.value?.name?.endsWith('__create_cad_feature_graph')).length >= 2;
  }, sessionId, { timeout: 240_000, polling: 500 });
  await page.getByRole('button', { name: '停止', exact: true }).waitFor({ state: 'hidden', timeout: 300_000 });
  await page.waitForFunction(async (id) => {
    const sessions = await import('/src/acp/sessions.ts');
    const conversation = JSON.parse(await sessions.acpExportSession(id));
    const calls = conversation.conversation.flatMap((message) => message.content || [])
      .filter((item) => item.type === 'toolRequest').map((item) => item.toolCall?.value?.name || '');
    return calls.filter((name) => name.endsWith('__create_cad_feature_graph')).length >= 2
      && calls.some((name) => name.endsWith('__select_cad_topology'));
  }, sessionId, { timeout: 30_000, polling: 250 });
  const report = await page.evaluate(async (id) => {
    const sessions = await import('/src/acp/sessions.ts');
    const session = await sessions.acpGetSessionListItem(id);
    const conversation = JSON.parse(await sessions.acpExportSession(id));
    const content = conversation.conversation.flatMap((message) => message.content || []);
    return { directory: session.workingDir,
      calls: content.filter((item) => item.type === 'toolRequest').map((item) => item.toolCall.value),
      responses: content.filter((item) => item.type === 'toolResponse').map((item) => item.toolResult.value) };
  }, sessionId);
  const creates = report.calls.filter((item) => item.name.endsWith('__create_cad_feature_graph'));
  assert.equal(creates.length, 2, '内部 Agent 没有恰好创建两次特征图');
  const firstModel = creates[0].arguments?.model;
  const secondModel = creates[1].arguments?.model;
  assert.ok(firstModel?.features?.some((item) => item.id === 'tool'), '第一次模型没有 tool 分支');
  assert.ok(secondModel?.features?.some((item) => item.id === 'tool_renamed'), '第二次模型没有重命名分支');
  const secondResponse = report.responses.find((item) => item?.structuredContent?.topology_migration?.schema_version === 'particraft-topology-migration/v1');
  assert.ok(secondResponse, '第二次创建没有返回拓扑迁移报告');
  const migration = secondResponse.structuredContent.topology_migration;
  const cutCandidate = migration.candidates.find((item) => item.feature_id === 'cut'
    && item.current_feature_id === 'cut'
    && item.candidates?.some((candidate) => candidate.reasons?.includes('source_features_overlap')));
  assert.ok(cutCandidate, '没有返回差集结果的来源分支重叠候选');
  const proposed = cutCandidate.candidates[0];
  assert.deepEqual(proposed.old_source_features, ['base', 'tool']);
  assert.deepEqual(proposed.source_features, ['base', 'tool_renamed']);
  assert.equal(proposed.adjacency_status !== undefined, true);
  const select = report.calls.find((item) => item.name.endsWith('__select_cad_topology')
    && item.arguments?.topology_key === proposed.topology_key);
  assert.ok(select, '内部 Agent 没有使用差集迁移候选重新选择');
  assert.equal(select.arguments.expected_revision, migration.current_feature_revision);
  const selected = report.responses.find((item) => item?.structuredContent?.status === 'matched'
    && item?.structuredContent?.feature_revision === migration.current_feature_revision);
  assert.ok(selected, '差集迁移后的拓扑选择没有返回当前修订 matched');
  assert.ok(!report.calls.some((item) => item.name.endsWith('__create_fem_model') || item.name.endsWith('__run_project_script')),
    '内部 Agent 错误调用了旧兼容工具或脚本');
  const outputPath = path.resolve(__dirname, '../../artifacts/ai-cad-boolean-topology-provenance');
  fs.mkdirSync(outputPath, { recursive: true });
  fs.writeFileSync(path.join(outputPath, 'report.json'), JSON.stringify({ sessionId, directory: report.directory,
    migration, candidate: proposed, selected: selected.structuredContent }, null, 2));
  console.log(JSON.stringify({ passed: true, sessionId, directory: report.directory,
    candidateCount: migration.candidate_count, sourceReason: 'source_features_overlap' }));
  await browser.close();
  browser = undefined;
})().catch((error) => { console.error(error); browser?.close().catch(() => {}); process.exitCode = 1; });
