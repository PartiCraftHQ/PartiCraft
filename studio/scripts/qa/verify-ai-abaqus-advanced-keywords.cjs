/* Real internal-Agent acceptance for thermal/composite/user-subroutine deck support. */
const { chromium } = require('@playwright/test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const prompt = [
  '请只做 Abaqus 高级关键字前处理回归，不提交求解。',
  '使用 create_abaqus_input 创建完整 .inp，必须保留实体网格、材料和以下块：',
  '*MATERIAL、*USER MATERIAL, CONSTANTS=2、*DEPVAR、*ORIENTATION、*SHELL SECTION, COMPOSITE、',
  '*COUPLED TEMPERATURE-DISPLACEMENT、*DFLUX、*TEMPERATURE、*AMPLITUDE、*OUTPUT, FIELD、*END STEP。',
  '同时提供 assets 中的 subroutines/demo.for，并把 user_subroutine 设置为 subroutines/demo.for；保留一个自定义注释。',
  '创建后调用 inspect_abaqus_input，报告材料、分析步、热耦合和输出关键字仍然存在；不要调用旧的 create_fem_model。',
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
  // The UI can hide the stop button a moment before the ACP session export
  // has flushed the final tool request/response.  Wait for both calls in the
  // persisted transcript so this acceptance test never reads a partial turn.
  await page.waitForFunction(async (id) => {
    const sessions = await import('/src/acp/sessions.ts');
    const conversation = JSON.parse(await sessions.acpExportSession(id));
    const content = conversation.conversation.flatMap((message) => message.content || []);
    const calls = content.filter((item) => item.type === 'toolRequest').map((item) => item.toolCall?.value?.name || '');
    return calls.some((name) => name.endsWith('__create_abaqus_input')) &&
      calls.some((name) => name.endsWith('__inspect_abaqus_input'));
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
  assert.ok(report.calls.some((item) => item.name.endsWith('__create_abaqus_input')), '内部 Agent 没有创建 Abaqus deck');
  assert.ok(report.calls.some((item) => item.name.endsWith('__inspect_abaqus_input')), '内部 Agent 没有检查 Abaqus deck');
  const create = report.calls.find((item) => item.name.endsWith('__create_abaqus_input'));
  assert.equal(create.arguments.user_subroutine, 'subroutines/demo.for', '没有声明用户子程序路径');
  assert.ok(create.arguments.assets?.some((item) => item.path === 'subroutines/demo.for'), '没有通过 assets 提供用户子程序');
  const inputDir = path.join(report.directory, 'inputs');
  const deck = fs.readFileSync(path.join(inputDir, (create.arguments.filename || 'model.inp')), 'utf8');
  for (const keyword of ['*USER MATERIAL', '*DEPVAR', '*ORIENTATION', '*SHELL SECTION', '*COUPLED TEMPERATURE-DISPLACEMENT', '*DFLUX', '*TEMPERATURE', '*AMPLITUDE', '*OUTPUT, FIELD', '*END STEP']) {
    assert.ok(deck.toUpperCase().includes(keyword), `输入没有保留 ${keyword}`);
  }
  assert.ok(fs.existsSync(path.join(inputDir, 'subroutines', 'demo.for')), '用户子程序资产没有保存到项目输入目录');
  const inspect = report.responses.find((item) => item?.structuredContent?.blocks?.length);
  assert.ok(inspect, '内部 Agent 没有返回结构化关键字摘要');
  assert.ok(inspect.structuredContent.blocks.some((block) => block.family === 'material'), '摘要没有材料关键字族');
  assert.ok(inspect.structuredContent.blocks.some((block) => block.family === 'analysis_step'), '摘要没有分析步关键字族');
  const outputPath = path.resolve(__dirname, '../../artifacts/ai-abaqus-advanced-keywords');
  fs.mkdirSync(outputPath, { recursive: true });
  fs.writeFileSync(path.join(outputPath, 'report.json'), JSON.stringify({ sessionId, directory: report.directory,
    calls: report.calls.map(({ name, arguments: args }) => ({ name, arguments: args })), inspection: inspect.structuredContent,
  }, null, 2));
  console.log(JSON.stringify({ passed: true, sessionId, directory: report.directory,
    userSubroutine: 'subroutines/demo.for', thermalCoupling: true, compositeShell: true }));
  await browser.close();
  browser = undefined;
})().catch((error) => { console.error(error); browser?.close().catch(() => {}); process.exitCode = 1; });
