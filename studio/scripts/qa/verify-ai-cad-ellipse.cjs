/* Real internal-Agent acceptance for ellipse sketch creation and exact B-Rep metrics. */
const { chromium } = require('@playwright/test');
const assert = require('node:assert/strict');

const prompt = [
  '请只做椭圆草图几何回归，不提交求解，不调用 MPM/YAML 脚本工具。',
  '选择 Abaqus 2024。调用一次 create_cad_feature_graph，创建 result=solid 的草图拉伸。',
  '草图只有一个完整椭圆 oval（center=[0.2,-0.1]，major_radius=0.08，minor_radius=0.03，rotation_degrees=27），然后用 extrude 沿 z 方向 0.02。',
  '成功后立即停止。结果中必须返回 mesh_info.geometry_metrics，并确认实体体积接近 pi*0.08*0.03*0.02。',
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
      .some((content) => content.type === 'toolRequest' && content.toolCall?.value?.name?.endsWith('__create_cad_feature_graph'))
      || /额度不足|Credits exhausted|Insufficient Balance/i.test(document.body.innerText);
  }, sessionId, { timeout: 240_000, polling: 500 });
  await page.getByRole('button', { name: '停止', exact: true }).waitFor({ state: 'hidden', timeout: 300_000 });
  const report = await page.evaluate(async (id) => {
    const sessions = await import('/src/acp/sessions.ts');
    const content = JSON.parse(await sessions.acpExportSession(id)).conversation.flatMap((message) => message.content || []);
    return {
      directory: (await sessions.acpGetSessionListItem(id)).workingDir,
      calls: content.filter((item) => item.type === 'toolRequest').map((item) => item.toolCall.value),
      responses: content.filter((item) => item.type === 'toolResponse').map((item) => item.toolResult.value),
    };
  }, sessionId);
  const creates = report.calls.filter((item) => item.name.endsWith('__create_cad_feature_graph'));
  if (creates.length === 0) {
    const diagnostic = report.responses.map((item) => JSON.stringify(item)).join(' ');
    const visibleText = await page.locator('body').innerText();
    if (/额度不足|Credits exhausted|Insufficient Balance/i.test(visibleText)) {
      throw new Error([
        '内部 Agent 验收被供应商额度阻塞，没有进入几何工具链。',
        `session=${sessionId}`,
        '界面已显示“额度不足 / Credits exhausted: Insufficient Balance”。',
        '补充额度或切换可用模型后再运行本回归；不要把本次结果算作几何功能失败。',
      ].join(' '));
    }
    throw new Error([
      '内部 Agent 没有产生 create_cad_feature_graph 工具调用；这不是几何求解器通过。',
      `session=${sessionId}`,
      `toolCalls=${report.calls.length}`,
      `responses=${report.responses.length}`,
      diagnostic ? `provider=${diagnostic.slice(0, 500)}` : '会话没有 Agent 响应，优先检查模型额度、供应商连接或会话状态。',
    ].join(' '));
  }
  assert.ok(creates.length <= 4, `内部 Agent 对椭圆草图的调用次数过多：${creates.length}`);
  const generated = report.responses.map((item) => item?.structuredContent)
    .filter((item) => item?.ok && item.feature_file && item.mesh?.geometry_metrics).at(-1);
  assert.ok(generated, '没有生成带精确 B-Rep 指标的实体');
  const metrics = generated.mesh.geometry_metrics;
  const expectedVolume = Math.PI * 0.08 * 0.03 * 0.02;
  assert.ok(Math.abs(metrics.solid_volume - expectedVolume) / expectedVolume < 1e-5,
    `椭圆拉伸体积不符合请求：${metrics.solid_volume}`);
  assert.ok(Math.abs(metrics.bbox_dimensions[2] - 0.02) < 1e-6,
    `拉伸厚度不符合请求：${metrics.bbox_dimensions[2]}`);
  assert.ok(!report.calls.some((item) => item.name.endsWith('__create_fem_model') || item.name.endsWith('__run_project_script')),
    '内部 Agent 错误调用了旧兼容工具或脚本');
  console.log(JSON.stringify({ passed: true, sessionId, directory: report.directory }));
  await browser.close();
  browser = undefined;
})().catch((error) => { console.error(error); browser?.close().catch(() => {}); process.exitCode = 1; });
