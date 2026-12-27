/* Real internal-Agent acceptance for CAD-to-Abaqus coupling candidates. */
const { chromium } = require('@playwright/test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const prompt = [
  '请只做 Abaqus 前处理耦合候选回归，不提交求解。',
  '选择 Abaqus 2024，先用 create_cad_feature_graph 创建一个 0.2×0.1×0.1 米的长方体；在 model.named_regions 中定义两个区域，并且每个对象都必须显式写 entity="surface"，',
  '一个 role="control"、coupling="plate-coupling"、coupling_role="control"，另一个 role="coupled"、同一 coupling="plate-coupling"、coupling_role="surface"；',
  '两者都明确 feature="base"、where.axis=2 且 side 分别为 max 和 min，并生成精确网格和 mesh manifest。',
  '然后使用刚返回的 feature_file 调用 edit_cad_feature_graph，只把 base 尺寸改为 [0.25,0.1,0.1]，不要直接重写 JSON，也不要立即重网格。',
  '检查返回的 particraft-mesh-impact/v1：必须保留受影响区域的 coupling 语义，并把 plate-coupling 汇总为耦合候选；不要调用旧的 create_fem_model。',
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
      .some((content) => content.type === 'toolRequest' && content.toolCall?.value?.name?.endsWith('__edit_cad_feature_graph'));
  }, sessionId, { timeout: 180_000, polling: 500 });
  await page.getByRole('button', { name: '停止', exact: true }).waitFor({ state: 'hidden', timeout: 300_000 });
  await page.waitForFunction(async (id) => {
    const sessions = await import('/src/acp/sessions.ts');
    const conversation = JSON.parse(await sessions.acpExportSession(id));
    const calls = conversation.conversation.flatMap((message) => message.content || [])
      .filter((item) => item.type === 'toolRequest').map((item) => item.toolCall?.value?.name || '');
    return calls.some((name) => name.endsWith('__create_cad_feature_graph')) &&
      calls.some((name) => name.endsWith('__edit_cad_feature_graph'));
  }, sessionId, { timeout: 30_000, polling: 500 });
  const report = await page.evaluate(async (id) => {
    const sessions = await import('/src/acp/sessions.ts');
    const session = await sessions.acpGetSessionListItem(id);
    const conversation = JSON.parse(await sessions.acpExportSession(id));
    const content = conversation.conversation.flatMap((message) => message.content || []);
    return { directory: session.workingDir,
      calls: content.filter((item) => item.type === 'toolRequest').map((item) => item.toolCall.value),
      responses: content.filter((item) => item.type === 'toolResponse').map((item) => item.toolResult.value) };
  }, sessionId);
  assert.ok(report.calls.some((item) => item.name.endsWith('__create_cad_feature_graph')), '内部 Agent 没有创建参数化几何');
  const edit = report.calls.find((item) => item.name.endsWith('__edit_cad_feature_graph'));
  assert.ok(edit, '内部 Agent 没有调用特征图局部编辑');
  assert.ok(edit.arguments?.operations?.some((op) => op.action === 'replace_parameters' && op.feature_id === 'base'),
    '编辑没有修改 base 参数');
  const impactResponse = report.responses.find((item) => item?.structuredContent?.change_impact?.schema_version === 'particraft-mesh-impact/v1');
  assert.ok(impactResponse, '编辑工具没有返回 mesh impact');
  const impact = impactResponse.structuredContent.change_impact;
  const pair = impact.affected_coupling_pairs?.find((item) => item.coupling === 'plate-coupling');
  assert.ok(pair, '影响分析没有保留耦合候选');
  assert.equal(pair.status, 'ready', '控制区域和耦合面没有组成 ready 候选');
  assert.equal(pair.control_regions.length, 1);
  assert.equal(pair.surface_regions.length, 1);
  assert.ok(impact.affected_regions.some((item) => item.coupling === 'plate-coupling' && item.coupling_role === 'control'));
  assert.ok(impact.affected_regions.some((item) => item.coupling === 'plate-coupling' && item.coupling_role === 'surface'));
  assert.ok(String(impactResponse.structuredContent.next_step).includes('create_cad_feature_graph'));
  const modelFiles = fs.readdirSync(path.join(report.directory, 'models'));
  assert.ok(modelFiles.some((name) => name.endsWith('.mesh.manifest.json')), 'mesh manifest 没有保存');
  const outputPath = path.resolve(__dirname, '../../artifacts/ai-cad-coupling');
  fs.mkdirSync(outputPath, { recursive: true });
  fs.writeFileSync(path.join(outputPath, 'report.json'), JSON.stringify({ sessionId, directory: report.directory,
    calls: report.calls.map(({ name, arguments: args }) => ({ name, arguments: args })), pair,
  }, null, 2));
  console.log(JSON.stringify({ passed: true, sessionId, directory: report.directory,
    coupling: pair.coupling, status: pair.status }));
  await browser.close();
  browser = undefined;
})().catch((error) => { console.error(error); browser?.close().catch(() => {}); process.exitCode = 1; });
