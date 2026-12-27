/* Real internal-Agent acceptance for repeatable CAD mesh caching. */
const { chromium } = require('@playwright/test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const prompt = [
  '请只做 CAD 网格缓存回归，不提交求解。',
  '选择 Abaqus 2024，使用 create_cad_feature_graph 创建一个 0.2×0.1×0.1 米长方体，标题固定为“重复网格缓存回归”，mesh_size=0.02、element_order=1。',
  '在同一轮中再次用完全相同的 model、标题和网格参数调用 create_cad_feature_graph，不能修改任何参数，也不要调用旧的 create_fem_model。',
  '读取第二次返回的 mesh.mesh_cache，确认状态为 hit，并报告缓存 key；不要把缓存命中误说成重新划分网格。',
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
      .filter((content) => content.type === 'toolRequest' && content.toolCall?.value?.name?.endsWith('__create_cad_feature_graph')).length >= 2;
  }, sessionId, { timeout: 240_000, polling: 500 });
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
  const creates = report.calls.filter((item) => item.name.endsWith('__create_cad_feature_graph'));
  assert.ok(creates.length >= 2, '内部 Agent 没有重复调用相同几何');
  assert.deepEqual(creates[0].arguments?.model, creates[1].arguments?.model, '两次几何参数不一致');
  assert.equal(creates[0].arguments?.title, '重复网格缓存回归');
  assert.equal(creates[1].arguments?.title, '重复网格缓存回归');
  const hit = report.responses.find((item) => item?.structuredContent?.mesh?.mesh_cache?.status === 'hit');
  assert.ok(hit, '第二次创建没有返回 mesh_cache hit');
  assert.ok(hit.structuredContent.mesh.mesh_cache.key, '缓存命中没有 key');
  assert.ok(!report.calls.some((item) => item.name.endsWith('__create_fem_model')), '错误地调用了旧兼容工具');
  const outputPath = path.resolve(__dirname, '../../artifacts/ai-cad-mesh-cache');
  fs.mkdirSync(outputPath, { recursive: true });
  fs.writeFileSync(path.join(outputPath, 'report.json'), JSON.stringify({ sessionId, directory: report.directory,
    cache: hit.structuredContent.mesh.mesh_cache }, null, 2));
  console.log(JSON.stringify({ passed: true, sessionId, directory: report.directory,
    cache: hit.structuredContent.mesh.mesh_cache }));
  await browser.close();
  browser = undefined;
})().catch((error) => { console.error(error); browser?.close().catch(() => {}); process.exitCode = 1; });
