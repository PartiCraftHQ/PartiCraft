/* Real internal-Agent acceptance for Abaqus vendor diagnostics. */
const { chromium } = require('@playwright/test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const prompt = [
  '请只做 Abaqus 输入检查的失败诊断回归，不提交求解，也不要自动修复。',
  '使用 create_abaqus_input 创建一个结构完整的最小 C3D8 输入文件，但故意在分析步前加入 Abaqus 不存在的关键字 *PARTICRAFT_INVALID_KEYWORD，使本机 Abaqus 数据检查明确失败。',
  '随后只调用一次 check_abaqus_input。收到失败后读取返回的 diagnostic_summary、diagnostic_report 和 artifacts，指出分类、供应商文件和行号；禁止原样重复 check，也不要静默换成另一个模型。',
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
  const abaqus = page.getByText('Abaqus 2024', { exact: true }).last();
  await abaqus.waitFor({ state: 'visible', timeout: 30_000 });
  await abaqus.click();
  await hub.getByTestId('chat-input').fill(prompt);
  await hub.getByRole('button', { name: '发送', exact: true }).click();
  await page.waitForURL(/resumeSessionId=/);
  const sessionId = new URLSearchParams(page.url().split('?')[1]).get('resumeSessionId');
  await page.waitForFunction(async (id) => {
    const sessions = await import('/src/acp/sessions.ts');
    const conversation = JSON.parse(await sessions.acpExportSession(id));
    return conversation.conversation.flatMap((message) => message.content || [])
      .some((content) => content.type === 'toolRequest' && content.toolCall?.value?.name?.endsWith('__check_abaqus_input'));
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
  const checks = report.calls.filter((item) => item.name.endsWith('__check_abaqus_input'));
  assert.equal(checks.length, 1, '失败诊断不应重复调用 check_abaqus_input');
  const failure = report.responses.find((item) => item?.structuredContent?.diagnostic_report);
  assert.ok(failure, '失败响应没有返回诊断报告');
  assert.equal(failure.structuredContent.ok, false);
  assert.equal(failure.structuredContent.status, 'failed');
  assert.ok(['input_deck', 'mesh_or_definition', 'solver_diagnostic', 'license_or_environment', 'unknown'].includes(failure.structuredContent.diagnostic_summary?.category));
  assert.ok(failure.structuredContent.artifacts?.some((item) => item.startsWith('reports/abaqus-datacheck-')));
  const outputPath = path.resolve(__dirname, '../../artifacts/ai-abaqus-diagnostics');
  fs.mkdirSync(outputPath, { recursive: true });
  fs.writeFileSync(path.join(outputPath, 'report.json'), JSON.stringify({
    sessionId, directory: report.directory,
    calls: report.calls.map(({ name, arguments: args }) => ({ name, arguments: args })),
    failure: failure.structuredContent,
  }, null, 2));
  console.log(JSON.stringify({ passed: true, sessionId, directory: report.directory, checkCalls: checks.length,
    category: failure.structuredContent.diagnostic_summary?.category }));
  await browser.close();
  browser = undefined;
})().catch((error) => {
  console.error(error);
  browser?.close().catch(() => {});
  process.exitCode = 1;
});
