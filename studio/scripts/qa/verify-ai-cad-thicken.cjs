/* Real internal-Agent acceptance for shell/thicken geometry. */
const { chromium } = require('@playwright/test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const prompt = [
  '请只做 Abaqus 壳化/加厚几何回归，不提交求解，不调用 MPM/YAML 脚本工具。',
  '选择 Abaqus 2024，调用 create_cad_feature_graph 创建标题“多实体壳化加厚回归”：left 是 origin=[0,0,0]、size=[0.2,0.2,0.2] 的盒，right 是 origin=[0.3,0,0]、size=[0.2,0.2,0.2] 的盒，assembly 是 kind=compound、inputs=["left","right"]，shell 是 kind=thicken、input=assembly、parameters={thickness:0.02,remove_faces:[{axis:2,side:"max"}]}，result=shell，mesh_size=0.08。',
  '必须对 compound 中的两个独立实体逐一使用真实 thicken/shell 几何操作，分别移除 z 方向最高的面形成两个开口壳体；不要用包围盒或手写网格替代。创建成功后停止。',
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
    const session = await sessions.acpGetSessionListItem(id);
    const conversation = JSON.parse(await sessions.acpExportSession(id));
    const content = conversation.conversation.flatMap((message) => message.content || []);
    return { directory: session.workingDir,
      calls: content.filter((item) => item.type === 'toolRequest').map((item) => item.toolCall.value),
      responses: content.filter((item) => item.type === 'toolResponse').map((item) => item.toolResult.value) };
  }, sessionId);
  const creates = report.calls.filter((item) => item.name.endsWith('__create_cad_feature_graph'));
  assert.equal(creates.length, 1, '内部 Agent 没有恰好创建一次特征图');
  const features = creates[0].arguments?.model?.features || [];
  const shell = features.find((item) => item.id === 'shell');
  assert.ok(shell, '内部 Agent 没有创建 shell 特征');
  assert.ok(['thicken', 'shell'].includes(shell.kind), '内部 Agent 没有使用 thicken/shell kind');
  assert.equal(shell.input, 'assembly');
  assert.ok(features.some((item) => item.id === 'assembly' && item.kind === 'compound'), '内部 Agent 没有创建多实体 compound');
  assert.equal(shell.parameters?.thickness, 0.02);
  assert.deepEqual(shell.parameters?.remove_faces, [{ axis: 2, side: 'max' }]);
  const graphResponse = report.responses.find((item) => item?.structuredContent?.feature_file);
  assert.ok(graphResponse, '壳化几何工具没有返回 feature_file');
  const manifestPath = path.join(report.directory, graphResponse.structuredContent.mesh_manifest_file);
  assert.ok(fs.existsSync(manifestPath), '壳化 mesh manifest 不存在');
  const meshJsonPath = fs.readdirSync(path.join(report.directory, 'models'))
    .filter((name) => name.endsWith('.mesh.json'))
    .map((name) => path.join(report.directory, 'models', name))
    .find((candidate) => JSON.parse(fs.readFileSync(candidate, 'utf8')).feature_entities?.shell);
  assert.ok(meshJsonPath, '壳化结果没有保存 shell 的实体拓扑');
  const mesh = JSON.parse(fs.readFileSync(meshJsonPath, 'utf8'));
  assert.ok(mesh.element_blocks?.some((block) => block.elements?.length > 0), '壳化结果没有真实体单元');
  assert.ok(mesh.feature_entities.shell.length > 100, '多实体壳化没有保留两个独立实体的拓扑');
  assert.equal(mesh.quality?.non_positive, 0, '壳化网格存在倒置或零体积单元');
  assert.ok(!report.calls.some((item) => item.name.endsWith('__create_fem_model') || item.name.endsWith('__run_project_script')),
    '内部 Agent 错误调用了旧兼容工具或脚本');
  const outputPath = path.resolve(__dirname, '../../artifacts/ai-cad-thicken');
  fs.mkdirSync(outputPath, { recursive: true });
  fs.writeFileSync(path.join(outputPath, 'report.json'), JSON.stringify({ sessionId, directory: report.directory,
    feature: shell, mesh: { elementBlocks: mesh.element_blocks.length, quality: mesh.quality } }, null, 2));
  console.log(JSON.stringify({ passed: true, sessionId, directory: report.directory,
    elementBlocks: mesh.element_blocks.length, nonPositive: mesh.quality?.non_positive }));
  await browser.close();
  browser = undefined;
})().catch((error) => { console.error(error); browser?.close().catch(() => {}); process.exitCode = 1; });
