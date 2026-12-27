/* Real internal-Agent acceptance for CAD edge/vertex named regions. */
const { chromium } = require('@playwright/test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const marker = `边顶点区域-${Date.now()}`;
const prompt = [
  '请只做 Abaqus 几何命名区域回归，不提交求解。',
  '选择 Abaqus 2024，使用 create_cad_feature_graph 创建一个 0.1×0.1×0.1 米长方体，id 为 base，生成精确体网格和 mesh manifest。',
  `在 named_regions 中创建三个区域：name="${marker}-体"、entity="volume"、where={geometry_type:"volume",adjacent_geometry_type:"plane",adjacent_relation:"downward",axis:0,side:"min"}；name="${marker}-边"、entity="edge"、where={geometry_type:"line",adjacent_geometry_type:"plane",adjacent_relation:"upward",axis:2,side:"min"}；name="${marker}-点"、entity="vertex"、where={geometry_type:"point",adjacent_geometry_type:"line",adjacent_relation:"upward",axis:0,side:"min"}。`,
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
  }, sessionId, { timeout: 180_000, polling: 500 });
  await page.getByRole('button', { name: '停止', exact: true }).waitFor({ state: 'hidden', timeout: 300_000 });
  const report = await page.evaluate(async (id) => {
    const sessions = await import('/src/acp/sessions.ts');
    const session = await sessions.acpGetSessionListItem(id);
    const conversation = JSON.parse(await sessions.acpExportSession(id));
    const content = conversation.conversation.flatMap((message) => message.content || []);
    return {
      directory: session.workingDir,
      calls: content.filter((item) => item.type === 'toolRequest').map((item) => item.toolCall.value),
      responses: content.filter((item) => item.type === 'toolResponse').map((item) => item.toolResult.value),
    };
  }, sessionId);
  const create = report.calls.find((item) => item.name.endsWith('__create_cad_feature_graph'));
  assert.ok(create, '内部 Agent 没有创建特征图');
  const regions = create.arguments?.model?.named_regions || [];
  const volume = regions.find((item) => item.name === `${marker}-体`);
  const edge = regions.find((item) => item.name === `${marker}-边`);
  const vertex = regions.find((item) => item.name === `${marker}-点`);
  assert.equal(volume?.entity, 'volume');
  assert.equal(volume?.where?.geometry_type, 'volume');
  assert.equal(volume?.where?.adjacent_geometry_type, 'plane');
  assert.equal(volume?.where?.adjacent_relation, 'downward');
  assert.equal(edge?.entity, 'edge');
  assert.equal(edge?.where?.geometry_type, 'line');
  assert.equal(edge?.where?.adjacent_geometry_type, 'plane');
  assert.equal(edge?.where?.adjacent_relation, 'upward');
  assert.equal(vertex?.entity, 'vertex');
  assert.equal(vertex?.where?.geometry_type, 'point');
  assert.equal(vertex?.where?.adjacent_geometry_type, 'line');
  assert.equal(vertex?.where?.adjacent_relation, 'upward');
  const response = report.responses.find((item) => item?.structuredContent?.abaqus_regions
    ?.some((entry) => entry.name === `${marker}-体`));
  assert.ok(response, '边/顶点区域没有进入 Abaqus 区域结果');
  const resultRegions = response.structuredContent.abaqus_regions;
  const volumeResult = resultRegions.find((entry) => entry.name === `${marker}-体`);
  const edgeResult = resultRegions.find((entry) => entry.name === `${marker}-边`);
  const vertexResult = resultRegions.find((entry) => entry.name === `${marker}-点`);
  assert.equal(volumeResult?.dimension, 3);
  assert.equal(volumeResult?.elset, 'PARTICRAFT_REGION_1');
  assert.ok((volumeResult?.element_count || 0) > 0);
  assert.equal(edgeResult?.dimension, 1);
  assert.equal(vertexResult?.dimension, 0);
  assert.ok(edgeResult?.nset);
  assert.ok(vertexResult?.nset);
  assert.ok((edgeResult?.node_count || 0) > 0);
  assert.ok((vertexResult?.node_count || 0) > 0);
  assert.ok(!report.calls.some((item) => item.name.endsWith('__create_fem_model')), '错误地调用了旧兼容工具');
  const outputPath = path.resolve(__dirname, '../../artifacts/ai-cad-edge-vertex-regions');
  fs.mkdirSync(outputPath, { recursive: true });
  fs.writeFileSync(path.join(outputPath, 'report.json'), JSON.stringify({
    sessionId, directory: report.directory, create: create.arguments,
    volume: volumeResult, edge: edgeResult, vertex: vertexResult,
  }, null, 2));
  console.log(JSON.stringify({ passed: true, sessionId, directory: report.directory,
    volumeDimension: volumeResult.dimension, edgeDimension: edgeResult.dimension, vertexDimension: vertexResult.dimension }));
  await browser.close();
  browser = undefined;
})().catch((error) => { console.error(error); browser?.close().catch(() => {}); process.exitCode = 1; });
