/* Real internal-Agent acceptance for open Abaqus keyword pass-through. */
const { chromium } = require('@playwright/test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const prompt = [
  '请只做 Abaqus 开放关键字透传回归，不提交求解。',
  '使用 create_abaqus_input 创建完整 .inp，必须原样保留以下关键字和数据块：',
  '*PART/*END PART、*NODE、*ELEMENT, TYPE=C3D8、*ELSET、*SOLID SECTION、*MATERIAL、*ELASTIC、*DENSITY、',
  '*AMPLITUDE、*STEP, NAME=DynamicStep、*DYNAMIC、*BOUNDARY、*CLOAD、*OUTPUT, FIELD、*ELEMENT OUTPUT、*NODE OUTPUT、',
  '*RESTART、*END STEP；另外加入一个自定义注释和一个未知但合法的用户关键字块，不要把它们改写成简化模板。',
  '创建后调用 inspect_abaqus_input，报告这些关键字仍然存在、分析步上下文和输出族；不要调用旧的 create_fem_model，不要删除关键字。',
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
  assert.ok(report.calls.some((item) => item.name.endsWith('__inspect_abaqus_input')), '内部 Agent 没有检查 Abaqus deck');
  const inputDir = path.join(report.directory, 'inputs');
  const inputFiles = fs.readdirSync(inputDir).filter((name) => name.endsWith('.json'));
  assert.ok(inputFiles.length >= 1, '项目中没有保存输入版本');
  const decks = inputFiles.map((name) => JSON.parse(fs.readFileSync(path.join(inputDir, name), 'utf8')).deck);
  const deck = decks.at(-1);
  for (const keyword of ['*PART', '*NODE', '*ELEMENT', '*ELSET', '*SOLID SECTION', '*MATERIAL', '*ELASTIC', '*DENSITY', '*AMPLITUDE', '*DYNAMIC', '*BOUNDARY', '*CLOAD', '*OUTPUT, FIELD', '*ELEMENT OUTPUT', '*NODE OUTPUT', '*RESTART', '*END STEP']) {
    assert.ok(deck.toUpperCase().includes(keyword), `输入没有保留 ${keyword}`);
  }
  assert.match(deck, /未知|自定义|CUSTOM|USER/i, '输入没有保留自定义内容');
  const inspect = report.responses.find((item) => item?.structuredContent?.blocks?.length);
  assert.ok(inspect, '内部 Agent 没有返回结构化关键字摘要');
  assert.ok(inspect.structuredContent.blocks.some((block) => block.family === 'analysis_step'), '摘要没有分析步关键字族');
  assert.ok(inspect.structuredContent.blocks.some((block) => block.family === 'output'), '摘要没有输出关键字族');
  const outputPath = path.resolve(__dirname, '../../artifacts/ai-abaqus-keyword-pass-through');
  fs.mkdirSync(outputPath, { recursive: true });
  fs.writeFileSync(path.join(outputPath, 'report.json'), JSON.stringify({ sessionId, directory: report.directory,
    calls: report.calls.map(({ name, arguments: args }) => ({ name, arguments: args })), inspection: inspect.structuredContent,
  }, null, 2));
  console.log(JSON.stringify({ passed: true, sessionId, directory: report.directory,
    keywords: ['PART', 'DYNAMIC', 'AMPLITUDE', 'RESTART', 'CUSTOM'] }));
  await browser.close();
  browser = undefined;
})().catch((error) => {
  console.error(error);
  browser?.close().catch(() => {});
  process.exitCode = 1;
});
