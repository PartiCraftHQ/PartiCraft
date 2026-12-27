/* Real internal-Agent acceptance for a changed instance transform in a compound. */
const { chromium } = require('@playwright/test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const prompt = [
  '请只做 CAD 装配实例局部重算回归，不提交求解，不调用 MPM/YAML 脚本工具。',
  '选择 Abaqus 2024，调用 create_cad_feature_graph 创建单位为 m、标题“compound实例重算回归”的 base 实体盒 size=[0.1,0.1,0.1]；创建 copy kind=instance、input=base、label=copy、matrix 的 x 平移为 0.3；再创建 assembly kind=compound、inputs=[base,copy]，result=assembly，mesh_size=0.08。',
  '使用第一次返回的 feature_file 调用 edit_cad_feature_graph，只把 copy 的矩阵 x 平移改为 0.5，不修改 base、assembly 或命名区域。',
  '检查影响报告后，使用编辑返回的 model 调用第二次 create_cad_feature_graph，保持标题和 mesh_size 不变，传入第一次返回的 mesh_manifest_file 作为 reuse_manifest，并设置 incremental_recompute=true。',
  '第二次创建返回后立即停止。确认 mesh.mesh_cache.status 是 partial_incremental_hit，incremental_recompute.scope 是 compound_independent_components，changed_components 只有 copy，reused_components 只有 base，并确认 abaqus_assembly 的实例 id=copy 的矩阵 x 平移已经是 0.5。不要调用 run_project_script、capture_view、select_cad_topology 或 create_fem_model。',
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
  const partialResponse = report.responses.find((item) => item?.structuredContent?.mesh?.mesh_cache?.status === 'partial_incremental_hit');
  assert.ok(partialResponse, '第二次创建没有返回 partial_incremental_hit');
  const result = partialResponse.structuredContent;
  assert.deepEqual(result.incremental_recompute.changed_components, ['copy']);
  assert.deepEqual(result.incremental_recompute.reused_components, ['base']);
  const copy = (result.abaqus_assembly?.instances || []).find((item) => item.id === 'copy');
  assert.ok(copy, '返回的 Abaqus assembly 缺少 copy 实例');
  assert.equal(copy.matrix[0][3], 0.5);
  assert.ok(!report.calls.some((item) => item.name.endsWith('__run_project_script') || item.name.endsWith('__create_fem_model')), '内部 Agent 错误调用了脚本或旧兼容工具');
  const outputPath = path.resolve(__dirname, '../../artifacts/ai-cad-compound-instance-partial-recompute');
  fs.mkdirSync(outputPath, { recursive: true });
  fs.writeFileSync(path.join(outputPath, 'report.json'), JSON.stringify({ sessionId, directory: report.directory,
    meshCache: result.mesh.mesh_cache, incrementalRecompute: result.incremental_recompute,
    assembly: result.abaqus_assembly }, null, 2));
  console.log(JSON.stringify({ passed: true, sessionId, directory: report.directory,
    status: result.mesh.mesh_cache.status, transform: copy.matrix[0][3] }));
  await browser.close();
  browser = undefined;
})().catch((error) => { console.error(error); browser?.close().catch(() => {}); process.exitCode = 1; });
