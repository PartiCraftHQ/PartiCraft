/* Real internal-Agent acceptance for mixed Abaqus mesh metadata. */
const { chromium } = require('@playwright/test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const prompt = [
  '请只做 Abaqus 混合网格前处理回归，不提交求解。',
  '使用 create_abaqus_input 创建一个完整开放式 .inp，包含同一输入中的一个 C3D8 实体单元、一个 S4 壳单元和一个 B32 梁单元，保留 *NODE、三类 *ELEMENT、材料、实体/壳/梁截面、分析步、输出和自定义注释。不要调用旧的 create_fem_model。',
  '创建后调用 inspect_abaqus_input，报告真实节点数、源单元总数、元素类型和预览是否支持；确认右侧预览保留实体外表面、壳面和梁中心线。不要删除或替换任何输入关键字，也不要提交求解。',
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
      .some((content) => content.type === 'toolRequest' && content.toolCall?.value?.name?.endsWith('__inspect_abaqus_input'));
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
  assert.ok(report.calls.some((item) => item.name.endsWith('__create_abaqus_input')), '内部 Agent 没有创建 Abaqus deck');
  const inspect = report.responses.find((item) => item?.structuredContent?.mesh_summary?.preview_face_count != null)
    || report.responses.find((item) => item?.structuredContent?.validation_summary?.preview_face_count != null)
    || report.responses.find((item) => item?.structuredContent?.mesh_summary?.element_types)
    || report.responses.find((item) => item?.structuredContent?.validation_summary?.element_types);
  assert.ok(inspect, '内部 Agent 没有返回 deck 结构摘要');
  const meshSummary = inspect.structuredContent.mesh_summary || inspect.structuredContent.validation_summary;
  assert.equal(meshSummary.element_count, 3);
  assert.deepEqual(meshSummary.element_types, ['C3D8', 'S4', 'B32']);
  assert.equal(meshSummary.preview_supported, true);
  assert.ok(meshSummary.preview_face_count >= 7, '混合预览没有保留实体外表面和壳面');
  assert.ok(meshSummary.preview_edge_count >= 2, '混合预览没有保留梁中心线');
  const outputPath = path.resolve(__dirname, '../../artifacts/ai-abaqus-mixed-mesh');
  fs.mkdirSync(outputPath, { recursive: true });
  fs.writeFileSync(path.join(outputPath, 'report.json'), JSON.stringify({
    sessionId, directory: report.directory,
    calls: report.calls.map(({ name, arguments: args }) => ({ name, arguments: args })),
    inspection: inspect.structuredContent,
  }, null, 2));
  console.log(JSON.stringify({ passed: true, sessionId, directory: report.directory,
    elementCount: meshSummary.element_count,
    elementTypes: meshSummary.element_types }));
  await browser.close();
  browser = undefined;
})().catch((error) => {
  console.error(error);
  browser?.close().catch(() => {});
  process.exitCode = 1;
});
