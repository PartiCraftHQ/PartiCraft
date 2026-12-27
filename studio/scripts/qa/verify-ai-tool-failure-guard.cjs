/* Real internal-Agent acceptance for the server-side repeated-failure guard. */
const { chromium } = require('@playwright/test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

let browser;
(async () => {
  browser = await chromium.connectOverCDP('http://127.0.0.1:9222');
  const page = browser.contexts()[0].pages().find((candidate) => candidate.url().includes('5173'));
  assert.ok(page, '没有找到正在运行的 PartiCraft 窗口');
  page.setDefaultTimeout(30_000);
  await page.goto('http://localhost:5173/#/');
  const hub = page.getByTestId('project-new-chat');
  const prompt = '请做一次工具失败恢复回归，不要生成替代模型，也不要提交求解。请调用 create_cad_feature_graph，第一次故意发送一个不支持的 feature 类型 magic，参数保持固定；工具返回错误后，按测试要求把完全相同的参数原样再调用一次，验证服务端会阻止重复调用，然后立即停止并报告错误原因。不要改成 box，也不要调用其他几何工具。';
  await hub.getByTestId('chat-input').fill(prompt);
  await hub.getByRole('button', { name: '发送', exact: true }).click();
  await page.waitForURL(/resumeSessionId=/);
  const sessionId = new URLSearchParams(page.url().split('?')[1]).get('resumeSessionId');
  await page.waitForFunction(async (id) => {
    const sessions = await import('/src/acp/sessions.ts');
    const conversation = JSON.parse(await sessions.acpExportSession(id));
    return conversation.conversation.flatMap((message) => message.content || [])
      .some((content) => content.type === 'toolRequest' && content.toolCall?.value?.name?.endsWith('__create_cad_feature_graph'));
  }, sessionId, { timeout: 120_000, polling: 500 });
  await page.getByRole('button', { name: '停止', exact: true }).waitFor({ state: 'hidden', timeout: 180_000 });

  const report = await page.evaluate(async (id) => {
    const sessions = await import('/src/acp/sessions.ts');
    const conversation = JSON.parse(await sessions.acpExportSession(id));
    const contents = conversation.conversation.flatMap((message) => message.content || []);
    const requests = contents.filter((content) => content.type === 'toolRequest'
      && content.toolCall?.value?.name?.endsWith('__create_cad_feature_graph'));
    const responses = contents.filter((content) => content.type === 'toolResponse'
      && requests.some((request) => request.id === content.id));
    return {
      directory: (await sessions.acpGetSessionListItem(id)).workingDir,
      requests: requests.map((request) => request.toolCall.value),
      responses: responses.map((response) => response.toolResult.value),
    };
  }, sessionId);

  assert.ok(report.requests.length >= 1 && report.requests.length <= 2, '相同失败负载最多允许一次原样重试');
  assert.equal(report.responses[0].structuredContent?.status, 'tool_error');
  assert.equal(report.responses[0].structuredContent?.retryable, true);
  if (report.requests.length === 2) {
    assert.deepEqual(report.requests[0].arguments, report.requests[1].arguments, '原样重试时两次负载必须完全相同');
    assert.equal(report.responses[1].structuredContent?.status, 'retry_blocked');
    assert.equal(report.responses[1].structuredContent?.retryable, false);
  }

  const outputPath = path.resolve(__dirname, '../../artifacts/ai-tool-failure-guard');
  fs.mkdirSync(outputPath, { recursive: true });
  fs.writeFileSync(path.join(outputPath, 'report.json'), JSON.stringify({ sessionId, ...report }, null, 2));
  console.log(JSON.stringify({ passed: true, sessionId, requestCount: report.requests.length }));
  await browser.close();
  browser = undefined;
})().catch((error) => {
  console.error(error);
  browser?.close().catch(() => {});
  process.exitCode = 1;
});
