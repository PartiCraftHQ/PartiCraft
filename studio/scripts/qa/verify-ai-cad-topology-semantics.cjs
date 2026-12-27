/* Real internal-Agent acceptance for stable CAD topology semantics. */
const { chromium } = require('@playwright/test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const marker = `topology-${Date.now()}`;
const prompt = [
  '请只做 Abaqus 几何拓扑语义回归，不提交求解。',
  '选择 Abaqus 2024，使用 create_cad_feature_graph 创建一个 0.2×0.1×0.1 米长方体，id 为 base；生成精确体网格和 mesh manifest。',
  `在 named_regions 中保留一个 entity="surface" 的顶面，where={geometry_type:"plane",normal:[0,0,1],normal_tolerance:0.02}，name="${marker}"。`,
  '然后使用刚返回的 mesh_data_file、feature_revision 和 feature_id=base 调用 select_cad_topology，按 dimension=2、geometry_type=plane、normal=[0,0,1]、normal_tolerance=0.02 选择当前顶面；再调用一次同一工具，按 dimension=1、geometry_type=line、adjacent_geometry_type=plane、adjacent_relation=upward 选择与平面相邻的边。',
  '不要调用旧的 create_fem_model，不要用包围盒代替，也不要重复调用同一工具。',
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
      .filter((content) => content.type === 'toolRequest' && content.toolCall?.value?.name?.endsWith('__select_cad_topology')).length >= 2;
  }, sessionId, { timeout: 180_000, polling: 500 });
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
  const selection = report.calls.find((item) => item.name.endsWith('__select_cad_topology'));
  assert.ok(selection, '内部 Agent 没有调用拓扑选择工具');
  const edgeSelection = report.calls.find((item) => item.name.endsWith('__select_cad_topology')
    && item.arguments?.dimension === 1);
  assert.ok(edgeSelection, '内部 Agent 没有调用邻接几何语义选择');
  assert.equal(edgeSelection.arguments?.geometry_type, 'line');
  assert.equal(edgeSelection.arguments?.adjacent_geometry_type, 'plane');
  assert.equal(edgeSelection.arguments?.adjacent_relation, 'upward');
  const create = report.calls.find((item) => item.name.endsWith('__create_cad_feature_graph'));
  assert.ok(create, '内部 Agent 没有创建特征图');
  const region = (create.arguments?.model?.named_regions || []).find((item) => item.name === marker);
  assert.ok(region, '内部 Agent 没有把语义面写入 named_regions');
  assert.equal(region.where?.geometry_type, 'plane');
  assert.deepEqual(region.where?.normal, [0, 0, 1]);
  assert.equal(selection.arguments?.dimension, 2);
  assert.equal(selection.arguments?.geometry_type, 'plane');
  assert.deepEqual(selection.arguments?.normal, [0, 0, 1]);
  assert.equal(selection.arguments?.normal_tolerance, 0.02);
  const response = report.responses.find((item) => item?.structuredContent?.status === 'matched'
    && item?.structuredContent?.matches?.some((candidate) => candidate.dimension === 2));
  assert.ok(response, '拓扑选择没有返回匹配实体');
  const createResponse = report.responses.find((item) => item?.structuredContent?.abaqus_regions?.some((entry) => entry.name === marker));
  assert.ok(createResponse, '语义面没有进入网格区域结果');
  const match = response.structuredContent.matches[0];
  assert.equal(match.entity_type, 'face');
  assert.equal(match.geometry_type, 'plane');
  assert.ok(match.semantic_key, '没有返回稳定 semantic_key');
  assert.equal(match.semantic_key, match.topology_key);
  assert.equal(match.center.length, 3);
  assert.ok(match.adjacent_entities, '没有返回邻接关系');
  const edgeResponse = report.responses.find((item) => item?.structuredContent?.status === 'matched'
    && item?.structuredContent?.matches?.some((candidate) => candidate.dimension === 1));
  assert.ok(edgeResponse, '邻接几何语义选择没有返回边');
  assert.ok(edgeResponse.structuredContent.matches.every((candidate) =>
    candidate.adjacent_semantics?.some((item) => item.geometry_type === 'plane')),
  '边没有返回平面邻接语义');
  assert.ok(!report.calls.some((item) => item.name.endsWith('__create_fem_model')), '错误地调用了旧兼容工具');
  const outputPath = path.resolve(__dirname, '../../artifacts/ai-cad-topology-semantics');
  fs.mkdirSync(outputPath, { recursive: true });
  fs.writeFileSync(path.join(outputPath, 'report.json'), JSON.stringify({ sessionId, directory: report.directory,
    selection: selection.arguments, match,
    edgeSelection: edgeSelection.arguments,
    edgeMatches: edgeResponse.structuredContent.matches }, null, 2));
  console.log(JSON.stringify({ passed: true, sessionId, directory: report.directory,
    entityType: match.entity_type, semanticKey: match.semantic_key }));
  await browser.close();
  browser = undefined;
})().catch((error) => { console.error(error); browser?.close().catch(() => {}); process.exitCode = 1; });
