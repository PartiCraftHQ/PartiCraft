/* Real internal-Agent acceptance for partial remeshing of an independent compound branch. */
const { chromium } = require('@playwright/test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const prompt = [
  '请只做 CAD compound 局部重算回归，不提交求解，不调用 MPM/YAML 脚本工具。',
  '选择 Abaqus 2024，调用 create_cad_feature_graph 创建单位为 m、标题“compound局部重算回归”的两个互不相交实体盒：left 的 origin=[0,0,0]、size=[0.1,0.1,0.1]；right 的 origin=[0.3,0,0]、size=[0.1,0.1,0.1]；再创建 assembly kind=compound、inputs=[left,right]，result=assembly，mesh_size=0.08。',
  '使用第一次返回的 feature_file 调用 edit_cad_feature_graph，只把 right 的 origin 改为 [0.5,0,0]，不修改 left、assembly 或命名区域。',
  '检查返回的 particraft-mesh-impact/v1，确认 affected_features 为 assembly 和 right，且没有 affected_regions。随后使用编辑返回的 model 调用第二次 create_cad_feature_graph，保持标题和 mesh_size 不变，传入第一次返回的 mesh_manifest_file 作为 reuse_manifest，并设置 incremental_recompute=true。',
  '第二次创建返回后立即停止。确认 mesh.mesh_cache.status 是 partial_incremental_hit，incremental_recompute.scope 是 compound_independent_components，changed_components 只有 right，reused_components 只有 left，并确认返回 topology_migration 且 requires_agent_or_user_confirmation=true。全程不要调用 run_project_script、capture_view、select_cad_topology 或 create_fem_model。',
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
    const content = conversation.conversation.flatMap((message) => message.content || []);
    return content.filter((item) => item.type === 'toolRequest' && item.toolCall?.value?.name?.endsWith('__create_cad_feature_graph')).length >= 2;
  }, sessionId, { timeout: 240_000, polling: 500 });
  await page.getByRole('button', { name: '停止', exact: true }).waitFor({ state: 'hidden', timeout: 300_000 });
  await page.waitForFunction(async (id) => {
    const sessions = await import('/src/acp/sessions.ts');
    const conversation = JSON.parse(await sessions.acpExportSession(id));
    const calls = conversation.conversation.flatMap((message) => message.content || [])
      .filter((item) => item.type === 'toolRequest').map((item) => item.toolCall?.value?.name || '');
    return calls.filter((name) => name.endsWith('__create_cad_feature_graph')).length >= 2
      && calls.some((name) => name.endsWith('__edit_cad_feature_graph'));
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
  assert.ok(report.calls.some((item) => item.name.endsWith('__edit_cad_feature_graph')), '内部 Agent 没有执行局部编辑');
  const second = creates[1];
  assert.equal(second.arguments?.incremental_recompute, true);
  assert.ok(String(second.arguments?.reuse_manifest || '').endsWith('.mesh.manifest.json'));
  const impactResponse = report.responses.find((item) => item?.structuredContent?.change_impact?.schema_version === 'particraft-mesh-impact/v1');
  assert.ok(impactResponse, '没有返回依赖闭包影响报告');
  assert.deepEqual(impactResponse.structuredContent.change_impact.affected_features, ['assembly', 'right']);
  assert.deepEqual(impactResponse.structuredContent.change_impact.affected_regions, []);
  const partialResponse = report.responses.find((item) => item?.structuredContent?.mesh?.mesh_cache?.status === 'partial_incremental_hit');
  assert.ok(partialResponse, '第二次创建没有返回 partial_incremental_hit');
  const partial = partialResponse.structuredContent;
  assert.equal(partial.incremental_recompute.scope, 'compound_independent_components');
  assert.deepEqual(partial.incremental_recompute.changed_components, ['right']);
  assert.deepEqual(partial.incremental_recompute.reused_components, ['left']);
  assert.equal(partial.topology_migration.requires_agent_or_user_confirmation, true);
  assert.ok(!report.calls.some((item) => item.name.endsWith('__run_project_script') || item.name.endsWith('__create_fem_model')), '内部 Agent 错误调用了脚本或旧兼容工具');
  const outputPath = path.resolve(__dirname, '../../artifacts/ai-cad-compound-partial-recompute');
  fs.mkdirSync(outputPath, { recursive: true });
  fs.writeFileSync(path.join(outputPath, 'report.json'), JSON.stringify({ sessionId, directory: report.directory,
    meshCache: partial.mesh.mesh_cache,
    incrementalRecompute: partial.incremental_recompute,
    topologyMigration: partial.topology_migration }, null, 2));
  console.log(JSON.stringify({ passed: true, sessionId, directory: report.directory,
    status: partial.mesh.mesh_cache.status, scope: partial.incremental_recompute.scope }));
  await browser.close();
  browser = undefined;
})().catch((error) => { console.error(error); browser?.close().catch(() => {}); process.exitCode = 1; });
