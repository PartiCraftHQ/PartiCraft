/* Real internal-Agent acceptance for the CAD-to-Abaqus semantic bridge. */
const { chromium } = require('@playwright/test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const marker = `semantic-bridge-${Date.now()}`;
const prompt = [
  '请做一次几何语义桥回归，不提交求解。',
  '选择 Abaqus 2024，调用 create_cad_feature_graph 创建标题“几何语义桥回归”的 0.2×0.1×0.1 米长方体，',
  `命名 bottom 和 top 两个 entity="surface" 区域，分别为 z=min 与 z=max，并共享 contact="${marker}"；生成真实网格。`,
  '不要凭猜测写集合名，也不要调用 create_abaqus_input。使用几何工具返回的 mesh_asset_file 原路径，调用 inspect_cad_semantics。',
  '根据返回内容报告 bottom/top 对应的 Abaqus NSET/ELSET/SURFACE、接触候选状态、PART/INSTANCE 名称和 INCLUDE 文件名。',
  '如果工具报参数错误，只按错误中的字段修正一次；不要重复相同调用，不要调用旧的 create_fem_model。',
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
      .some((content) => content.type === 'toolRequest' && content.toolCall?.value?.name?.endsWith('__inspect_cad_semantics'));
  }, sessionId, { timeout: 240_000, polling: 500 });
  await page.getByRole('button', { name: '停止', exact: true }).waitFor({ state: 'hidden', timeout: 240_000 });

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
  const inspectCalls = report.calls.filter((item) => item.name.endsWith('__inspect_cad_semantics'));
  assert.ok(create, '内部 Agent 没有创建几何特征图');
  assert.equal(inspectCalls.length, 1, `语义桥被重复调用 ${inspectCalls.length} 次`);
  assert.ok(!report.calls.some((item) => item.name.endsWith('__create_fem_model')), '错误调用了旧兼容工具');
  const response = report.responses.find((value) => value?.structuredContent?.schema_version === 'particraft-cad-semantics/v1');
  assert.ok(response, '没有收到 particraft-cad-semantics/v1 响应');
  const semantics = response.structuredContent;
  assert.ok(semantics.regions.some((item) => item.name === 'bottom'), '没有返回 bottom 语义区域');
  assert.ok(semantics.regions.some((item) => item.name === 'top'), '没有返回 top 语义区域');
  assert.ok(semantics.regions.every((item) => item.abaqus_surface || item.abaqus_elset || item.abaqus_nset), '区域没有可用 Abaqus 集合映射');
  assert.ok(semantics.semantic_candidates.contact_pairs.some((item) => item.contact === marker), '没有返回接触候选');
  assert.ok(semantics.assembly.parts.length >= 1 && semantics.assembly.instances.length >= 1, '没有返回 PART/INSTANCE 映射');
  assert.equal(semantics.deck_guidance.do_not_invent_set_names, true);
  assert.ok(!/[^\x00-\x7F]/.test(path.basename(semantics.mesh_asset)), 'Abaqus 网格资产文件名不是 ASCII');

  const outputPath = path.resolve(__dirname, '../../artifacts/ai-cad-semantic-bridge');
  fs.mkdirSync(outputPath, { recursive: true });
  fs.writeFileSync(path.join(outputPath, 'report.json'), JSON.stringify({
    sessionId, directory: report.directory,
    calls: report.calls.map(({ name, arguments: args }) => ({ name, arguments: args })),
    semanticSummary: {
      schema_version: semantics.schema_version, mesh_asset: semantics.mesh_asset,
      regions: semantics.regions, feature_sets: semantics.feature_sets,
      semantic_candidates: semantics.semantic_candidates, assembly: semantics.assembly,
    },
  }, null, 2));
  console.log(JSON.stringify({ passed: true, sessionId, directory: report.directory,
    inspectCalls: inspectCalls.length, regions: semantics.regions.length }));
  await browser.close();
  browser = undefined;
})().catch((error) => { console.error(error); browser?.close().catch(() => {}); process.exitCode = 1; });
