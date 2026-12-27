/* Real internal-Agent acceptance for semantic local mesh controls. */
const { chromium } = require('@playwright/test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const prompt = [
  '请只做 Abaqus 语义局部网格控制回归，不提交求解，不调用 MPM/YAML 脚本工具。',
  '选择 Abaqus 2024，调用 create_cad_feature_graph 创建标题“语义网格控制回归”：body 是 origin=[0,0,0]、size=[0.2,0.1,0.1] 的盒，result=body，mesh_size=0.05；mesh_controls=[{feature:"body",size:0.02,entity:"surface",where:{axis:2,side:"max",geometry_type:"plane"}}]。',
  '必须使用真实 OpenCASCADE 面筛选，把局部尺寸只施加到 z=max 的平面面；不要把 mesh_controls 降级成整个模型，也不要调用旧的 create_fem_model 或 run_project_script。创建成功后停止。',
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
      .some((content) => content.type === 'toolResponse' && content.toolResult?.value?.structuredContent?.mesh_manifest_file);
  }, sessionId, { timeout: 240_000, polling: 500 });
  await page.getByRole('button', { name: '停止', exact: true }).waitFor({ state: 'hidden', timeout: 300_000 });
  const report = await page.evaluate(async (id) => {
    const sessions = await import('/src/acp/sessions.ts');
    const content = JSON.parse(await sessions.acpExportSession(id)).conversation.flatMap((message) => message.content || []);
    return { directory: (await sessions.acpGetSessionListItem(id)).workingDir,
      calls: content.filter((item) => item.type === 'toolRequest').map((item) => item.toolCall.value),
      responses: content.filter((item) => item.type === 'toolResponse').map((item) => item.toolResult.value) };
  }, sessionId);
  const create = report.calls.find((item) => String(item?.name || '').includes('create_cad_feature_graph'));
  assert.ok(create, '内部 Agent 没有调用 create_cad_feature_graph');
  const control = create.arguments?.model?.mesh_controls?.[0];
  assert.equal(control?.entity, 'surface');
  assert.equal(control?.where?.axis, 2);
  assert.equal(control?.where?.side, 'max');
  assert.equal(control?.where?.geometry_type, 'plane');
  const response = report.responses.find((item) => item?.structuredContent?.mesh_manifest_file);
  assert.ok(response, '语义局部网格控制没有返回 mesh manifest');
  const meshPath = fs.readdirSync(path.join(report.directory, 'models'))
    .filter((name) => name.endsWith('.mesh.json'))
    .map((candidate) => path.join(report.directory, 'models', candidate))
    .find((candidate) => JSON.parse(fs.readFileSync(candidate, 'utf8')).mesh_controls?.some((item) => item.entity === 'surface'));
  assert.ok(meshPath, '网格清单没有记录 surface 局部控制');
  const mesh = JSON.parse(fs.readFileSync(meshPath, 'utf8'));
  const applied = mesh.mesh_controls.find((item) => item.entity === 'surface');
  assert.equal(applied.entity_count, 1);
  assert.equal(applied.where.side, 'max');
  assert.equal(mesh.quality?.non_positive, 0);
  assert.ok(!report.calls.some((item) => item.name.endsWith('__create_fem_model') || item.name.endsWith('__run_project_script')),
    '内部 Agent 错误调用了旧兼容工具或脚本');
  const outputPath = path.resolve(__dirname, '../../artifacts/ai-cad-semantic-mesh-control');
  fs.mkdirSync(outputPath, { recursive: true });
  fs.writeFileSync(path.join(outputPath, 'report.json'), JSON.stringify({ sessionId, directory: report.directory,
    control, applied, quality: mesh.quality }, null, 2));
  console.log(JSON.stringify({ passed: true, sessionId, directory: report.directory,
    entityCount: applied.entity_count, nonPositive: mesh.quality?.non_positive }));
  await browser.close();
  browser = undefined;
})().catch((error) => { console.error(error); browser?.close().catch(() => {}); process.exitCode = 1; });
