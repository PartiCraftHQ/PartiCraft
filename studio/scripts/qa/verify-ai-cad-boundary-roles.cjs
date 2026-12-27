/* Real internal-Agent acceptance for boolean boundary-role selection. */
const { chromium } = require('@playwright/test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const prompt = [
  '请只做 Abaqus 差集几何边界角色回归，不提交求解，不调用 MPM/YAML 脚本工具。',
  '选择 Abaqus 2024，调用 create_cad_feature_graph 创建标题“边界角色回归”的差集实体：base 是 origin=[0,0,0]、size=[0.2,0.2,0.2] 的盒，tool 是 origin=[0.06,0.06,-0.02]、size=[0.08,0.08,0.24] 的贯穿盒，cut 是 kind=difference、inputs=["base","tool"]，result=cut，mesh_size=0.1。',
  '在同一次特征图中加入两个 named_regions：外壁，feature=cut、entity=surface、where={boundary_role:"outer"}；孔壁，feature=cut、entity=surface、where={boundary_role:"inner"}。不要用坐标猜测外壁或孔壁。',
  '创建成功后检查 abaqus_regions：外壁和孔壁都必须是 surface 且有实际面数量；再用第二次返回的 mesh_data_file，分别调用 select_cad_topology，按 feature_id=cut、dimension=2、boundary_role=outer 或 inner、expected_revision=当前修订筛选，并确认返回 matched 和非空实体。',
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
      .filter((content) => content.type === 'toolRequest' && content.toolCall?.value?.name?.endsWith('__create_cad_feature_graph')).length >= 1;
  }, sessionId, { timeout: 240_000, polling: 500 });
  await page.getByRole('button', { name: '停止', exact: true }).waitFor({ state: 'hidden', timeout: 300_000 });
  await page.waitForFunction(async (id) => {
    const sessions = await import('/src/acp/sessions.ts');
    const conversation = JSON.parse(await sessions.acpExportSession(id));
    const calls = conversation.conversation.flatMap((message) => message.content || [])
      .filter((item) => item.type === 'toolRequest').map((item) => item.toolCall?.value?.name || '');
    return calls.some((name) => name.endsWith('__select_cad_topology'));
  }, sessionId, { timeout: 60_000, polling: 250 });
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
  assert.equal(creates.length, 1, '内部 Agent 没有恰好创建一次特征图');
  const model = creates[0].arguments?.model;
  assert.ok(model?.features?.some((item) => item.id === 'cut' && item.kind === 'difference'), '模型没有差集结果');
  const regions = model?.named_regions || [];
  assert.equal(regions.find((item) => item.name === '外壁')?.where?.boundary_role, 'outer');
  assert.equal(regions.find((item) => item.name === '孔壁')?.where?.boundary_role, 'inner');
  const created = report.responses.find((item) => item?.structuredContent?.abaqus_regions);
  assert.ok(created, '没有返回 Abaqus 区域映射');
  const regionByName = Object.fromEntries((created.structuredContent.abaqus_regions || []).map((item) => [item.name, item]));
  assert.equal(regionByName['外壁']?.dimension, 2);
  assert.equal(regionByName['孔壁']?.dimension, 2);
  assert.ok(regionByName['外壁']?.surface_face_count > 0, '外壁没有实际网格面');
  assert.ok(regionByName['孔壁']?.surface_face_count > 0, '孔壁没有实际网格面');
  const selections = report.calls.filter((item) => item.name.endsWith('__select_cad_topology'));
  assert.ok(selections.some((item) => item.arguments?.boundary_role === 'outer'), '内部 Agent 没有按 outer 选择');
  assert.ok(selections.some((item) => item.arguments?.boundary_role === 'inner'), '内部 Agent 没有按 inner 选择');
  const matched = report.responses.filter((item) => item?.structuredContent?.status === 'matched');
  assert.ok(matched.some((item) => item.structuredContent.matches?.length > 0), '边界角色选择没有 matched 实体');
  assert.ok(!report.calls.some((item) => item.name.endsWith('__create_fem_model') || item.name.endsWith('__run_project_script')),
    '内部 Agent 错误调用了旧兼容工具或脚本');
  const outputPath = path.resolve(__dirname, '../../artifacts/ai-cad-boundary-roles');
  fs.mkdirSync(outputPath, { recursive: true });
  fs.writeFileSync(path.join(outputPath, 'report.json'), JSON.stringify({ sessionId, directory: report.directory,
    regions: regionByName, selections, matched }, null, 2));
  console.log(JSON.stringify({ passed: true, sessionId, directory: report.directory,
    selectionCount: selections.length, matchedCount: matched.length }));
  await browser.close();
  browser = undefined;
})().catch((error) => { console.error(error); browser?.close().catch(() => {}); process.exitCode = 1; });
