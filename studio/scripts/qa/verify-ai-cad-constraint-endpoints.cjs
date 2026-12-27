/* Real internal-Agent acceptance for endpoint combinations and fixed geometry. */
const { chromium } = require('@playwright/test');
const assert = require('node:assert/strict');

const prompt = [
  '请只做约束草图求解回归，不提交求解，不调用 MPM/YAML 脚本工具。',
  '选择 Abaqus 2024。调用一次 create_cad_feature_graph，单位 m，草图 profile 设置 solve_constraints=true、closed=true，再沿 Z 拉伸 0.1 米得到 result=body，mesh_size=0.2。',
  '草图包含 edge 直线（start=[0,0], end=[0.5,0]）、round 圆弧（center=[0.5,0.5], radius=0.5，start_angle_degrees=180，end_angle_degrees=360）、locked 直线（start=[1,0.5],end=[0,0.5]）和 left 直线（start=[0,0.5],end=[0,0]）。',
  '使用 coincident 约束把 edge 的 end 与 round 的 start 连接；fixed 锁定 locked，再让 edge 与 locked 平行。约束的 geometry1/geometry2 指几何，point1/point2 只填端点名称。求解后四段应组成闭合轮廓，不得省略拉伸或直接把草图当实体网格。',
  '成功后立即停止。结果中必须保留 constraint_solution，并报告圆弧端点和 fixed 几何没有被错误移动。',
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
  assert.equal(creates.length, 1, '内部 Agent 没有只创建一次约束草图');
  assert.ok(report.responses.some((item) => item?.structuredContent?.feature_file), '没有生成 feature_file');
  assert.ok(report.responses.some((item) => JSON.stringify(item).includes('constraint_solution')), '响应没有返回约束求解结果');
  const created = report.responses.find((item) => item?.structuredContent?.feature_file)?.structuredContent;
  const sketch = created.model.features.find((feature) => feature.id === 'profile').parameters;
  const locked = sketch.geometry.find((item) => item.id === 'locked');
  const arc = sketch.geometry.find((item) => item.id === 'round');
  assert.deepEqual(locked.start, [1, 0.5], '锁定线段的起点发生变化');
  assert.deepEqual(locked.end, [0, 0.5], '锁定线段的终点发生变化');
  assert.ok(Math.abs(arc.start_angle_degrees - 270) < 1e-8, '圆弧起点没有和直线终点重合');
  assert.equal(sketch.constraint_solution.converged, true);
  assert.ok(created.mesh.volume_nodes > 0, '没有生成真实实体网格');
  assert.ok(!report.calls.some((item) => item.name.endsWith('__create_fem_model') || item.name.endsWith('__run_project_script')),
    '内部 Agent 错误调用了旧兼容工具或脚本');
  console.log(JSON.stringify({ passed: true, sessionId, directory: report.directory }));
  await browser.close();
  browser = undefined;
})().catch((error) => { console.error(error); browser?.close().catch(() => {}); process.exitCode = 1; });
