/* Real internal-Agent acceptance for conservative incremental mesh reuse. */
const { chromium } = require('@playwright/test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const prompt = [
  '请只做 CAD 增量重算回归，不提交求解，不调用 MPM/YAML 脚本工具。',
  '选择 Abaqus 2024，调用 create_cad_feature_graph 创建单位为 m 的模型：base 是尺寸 [0.1,0.1,0.1] 的实体盒；helper 是一个不被任何实体特征引用的 sphere，center=[1,1,1]、radius=0.2；result 必须是 base。mesh_size 使用 0.2，标题固定为“增量重算回归”。',
  '然后使用第一次返回的 feature_file 调用 edit_cad_feature_graph，只把 helper 的 radius 改为 0.25，不要修改 base、result 或命名区域。',
  '检查返回的 particraft-mesh-impact/v1，确认 affected_features 只有 helper、result 没有受影响。接着使用编辑返回的 model，调用第二次 create_cad_feature_graph，保持标题和 mesh_size 不变，传入第一次返回的 mesh_manifest_file 作为 reuse_manifest，并设置 incremental_recompute=true。',
  '第二次创建返回后立即停止。确认 mesh.mesh_cache.status 是 incremental_hit，且 incremental_recompute.scope 是 unreferenced_features_without_volume_elements。全程不要调用 run_project_script、capture_view、select_cad_topology 或 create_fem_model。',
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
  assert.deepEqual(impactResponse.structuredContent.change_impact.affected_features, ['helper']);
  const reuseResponse = report.responses.find((item) => item?.structuredContent?.mesh?.mesh_cache?.status === 'incremental_hit');
  assert.ok(reuseResponse, '第二次创建没有返回 incremental_hit');
  assert.equal(reuseResponse.structuredContent.incremental_recompute.scope, 'unreferenced_features_without_volume_elements');
  assert.ok(!report.calls.some((item) => item.name.endsWith('__run_project_script') || item.name.endsWith('__create_fem_model')), '内部 Agent 错误调用了脚本或旧兼容工具');
  const outputPath = path.resolve(__dirname, '../../artifacts/ai-cad-incremental-reuse');
  fs.mkdirSync(outputPath, { recursive: true });
  fs.writeFileSync(path.join(outputPath, 'report.json'), JSON.stringify({ sessionId, directory: report.directory,
    meshCache: reuseResponse.structuredContent.mesh.mesh_cache,
    incrementalRecompute: reuseResponse.structuredContent.incremental_recompute }, null, 2));
  console.log(JSON.stringify({ passed: true, sessionId, directory: report.directory,
    status: reuseResponse.structuredContent.mesh.mesh_cache.status }));
  await browser.close();
  browser = undefined;
})().catch((error) => { console.error(error); browser?.close().catch(() => {}); process.exitCode = 1; });
