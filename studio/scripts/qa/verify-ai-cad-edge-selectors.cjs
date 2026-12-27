/* Real internal-Agent acceptance for selective fillet/chamfer edges. */
const { chromium } = require('@playwright/test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const prompt = [
  '请只做 Abaqus 选择性圆角/倒角几何回归，不提交求解，不调用 MPM/YAML 脚本工具。',
  '选择 Abaqus 2024，调用 create_cad_feature_graph 创建标题“选择性边编辑回归”：round_base 是 origin=[0,0,0]、size=[0.2,0.2,0.2] 的盒，round 是 kind=fillet、input=round_base、parameters={radius:0.01,edge_selectors:[{geometry_type:"line",axis:2,side:"max"}]}；bevel_base 是 origin=[0.4,0,0]、size=[0.2,0.2,0.2] 的盒，bevel 是 kind=chamfer、input=bevel_base、parameters={distance:0.01,edge_selectors:[{geometry_type:"line",axis:2,side:"max"}]}；result 是 kind=compound、inputs=["round","bevel"]，mesh_size=0.05。',
  '必须使用真实 OpenCASCADE 圆角和倒角，并只处理 z=max 的直线边；不要把所有边都处理，不要用包围盒或手写网格替代。创建成功后停止。',
  '不要调用旧的 create_fem_model、run_project_script 或重复调用创建工具。',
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
      .some((content) => content.type === 'toolRequest' && content.toolCall?.value?.name?.endsWith('__create_cad_feature_graph'));
  }, sessionId, { timeout: 240_000, polling: 500 });
  await page.getByRole('button', { name: '停止', exact: true }).waitFor({ state: 'hidden', timeout: 300_000 });
  const report = await page.evaluate(async (id) => {
    const sessions = await import('/src/acp/sessions.ts');
    const content = JSON.parse(await sessions.acpExportSession(id)).conversation.flatMap((message) => message.content || []);
    return { directory: (await sessions.acpGetSessionListItem(id)).workingDir,
      calls: content.filter((item) => item.type === 'toolRequest').map((item) => item.toolCall.value),
      responses: content.filter((item) => item.type === 'toolResponse').map((item) => item.toolResult.value) };
  }, sessionId);
  const creates = report.calls.filter((item) => item.name.endsWith('__create_cad_feature_graph'));
  assert.equal(creates.length, 1, '内部 Agent 没有恰好创建一次特征图');
  const features = creates[0].arguments?.model?.features || [];
  const fillet = features.find((item) => item.id === 'round');
  const chamfer = features.find((item) => item.id === 'bevel');
  assert.equal(fillet?.kind, 'fillet');
  assert.equal(chamfer?.kind, 'chamfer');
  for (const feature of [fillet, chamfer]) {
    assert.equal(feature.parameters?.edge_selectors?.[0]?.geometry_type, 'line');
    assert.equal(feature.parameters?.edge_selectors?.[0]?.axis, 2);
    assert.equal(feature.parameters?.edge_selectors?.[0]?.side, 'max');
  }
  const response = report.responses.find((item) => item?.structuredContent?.feature_file);
  assert.ok(response, '选择性边编辑没有返回 feature_file');
  assert.ok(response.structuredContent.mesh_manifest_file, '选择性边编辑没有返回 mesh manifest');
  const meshPath = fs.readdirSync(path.join(report.directory, 'models'))
    .filter((name) => name.endsWith('.mesh.json'))
    .map((name) => path.join(report.directory, 'models', name))
    .find((candidate) => JSON.parse(fs.readFileSync(candidate, 'utf8')).element_blocks?.length);
  assert.ok(meshPath, '选择性边编辑没有生成网格文件');
  const mesh = JSON.parse(fs.readFileSync(meshPath, 'utf8'));
  assert.ok(mesh.element_blocks.some((block) => block.elements?.length > 0), '选择性边编辑没有真实体单元');
  assert.equal(mesh.quality?.non_positive, 0);
  assert.ok(!report.calls.some((item) => item.name.endsWith('__create_fem_model') || item.name.endsWith('__run_project_script')),
    '内部 Agent 错误调用了旧兼容工具或脚本');
  const outputPath = path.resolve(__dirname, '../../artifacts/ai-cad-edge-selectors');
  fs.mkdirSync(outputPath, { recursive: true });
  fs.writeFileSync(path.join(outputPath, 'report.json'), JSON.stringify({ sessionId, directory: report.directory,
    features: { fillet, chamfer }, mesh: { quality: mesh.quality } }, null, 2));
  console.log(JSON.stringify({ passed: true, sessionId, directory: report.directory,
    nonPositive: mesh.quality?.non_positive }));
  await browser.close();
  browser = undefined;
})().catch((error) => { console.error(error); browser?.close().catch(() => {}); process.exitCode = 1; });
