/* Real internal-Agent acceptance for sketch loop connectivity diagnostics. */
const { chromium } = require('@playwright/test');
const assert = require('node:assert/strict');

const prompt = [
  '请只做约束草图闭合轮廓失败诊断回归，不提交求解，不调用 MPM/YAML 脚本工具。',
  '选择 Abaqus 2024。第一次调用 create_cad_feature_graph 创建一个草图 profile 和沿 Z 拉伸 0.1 米的 body，result=body、mesh_size=0.2。草图显式 loops=[["a","b","c","d"]]；a、b 构成一段局部折线，c、d 构成另一段不相连折线，故意让端点不能形成连通闭合轮廓。',
  '收到错误后不要原样重复；读取错误中的轮廓和问题几何，把 c、d 改成与 b 首尾相接并闭合到 a 的四边形，只重试一次。第二次成功后立即停止。',
  '不要调用旧的 create_fem_model、run_project_script，也不要把草图替换成 box。',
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
  const sessionId = page.url().match(/resumeSessionId=([^&]+)/)?.[1];
  assert.ok(sessionId, '没有得到内部 Agent 会话');
  await page.waitForFunction(async (id) => {
    const sessions = await import('/src/acp/sessions.ts');
    const conversation = JSON.parse(await sessions.acpExportSession(id));
    return conversation.conversation.flatMap((message) => message.content || [])
      .filter((content) => content.type === 'toolRequest' && content.toolCall?.value?.name?.endsWith('__create_cad_feature_graph')).length >= 2
      || /额度不足|Credits exhausted|Insufficient Balance/i.test(document.body.innerText);
  }, sessionId, { timeout: 240_000, polling: 500 });
  await page.getByRole('button', { name: '停止', exact: true }).waitFor({ state: 'hidden', timeout: 300_000 });
  const report = await page.evaluate(async (id) => {
    const sessions = await import('/src/acp/sessions.ts');
    const content = JSON.parse(await sessions.acpExportSession(id)).conversation.flatMap((message) => message.content || []);
    return { directory: (await sessions.acpGetSessionListItem(id)).workingDir,
      calls: content.filter((item) => item.type === 'toolRequest').map((item) => item.toolCall.value),
      responses: content.filter((item) => item.type === 'toolResponse').map((item) => item.toolResult.value) };
  }, sessionId);
  const visibleText = await page.locator('body').innerText();
  if (/额度不足|Credits exhausted|Insufficient Balance/i.test(visibleText)) {
    throw new Error('内部 Agent 验收被供应商额度阻塞：界面显示“额度不足 / Credits exhausted: Insufficient Balance”；补充额度或切换可用模型后再运行。');
  }
  const creates = report.calls.filter((item) => item.name.endsWith('__create_cad_feature_graph'));
  assert.equal(creates.length, 2, '内部 Agent 没有在草图闭合诊断后只重试一次');
  const errorResponse = report.responses.find((item) => JSON.stringify(item).includes('不是闭合连接轮廓'));
  assert.ok(errorResponse, '内部 Agent 没有收到草图端点闭合诊断');
  assert.ok(report.responses.some((item) => item?.structuredContent?.feature_file), '修正草图后没有生成 feature_file');
  assert.ok(!report.calls.some((item) => item.name.endsWith('__create_fem_model') || item.name.endsWith('__run_project_script')),
    '内部 Agent 错误调用了旧兼容工具或脚本');
  console.log(JSON.stringify({ passed: true, sessionId, directory: report.directory }));
  await browser.close();
  browser = undefined;
})().catch((error) => { console.error(error); browser?.close().catch(() => {}); process.exitCode = 1; });
