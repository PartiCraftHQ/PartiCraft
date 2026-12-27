/* Real internal-Agent acceptance for sketch tangency and combination diagnostics. */
const { chromium } = require('@playwright/test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const prompt = [
  '请只做草图相切关系回归，不提交求解，不调用任何 MPM/YAML 脚本工具。',
  '选择物质点求解器，调用 create_cad_feature_graph 创建不闭合草图 profile，并设置 solve_constraints=true。',
  '几何必须包含：edge 线段 start=[0,0], end=[1,0]；round 圆心=[0.4,0.8], radius=0.2；round2 圆心=[0.8,0], radius=0.1。',
  '约束必须包含 tangent(edge,round)、tangent_to(round,round2, mode=external)。',
  '只调用一次 create_cad_feature_graph，工具返回后立即停止。读取保存的 constraint_solution，确认 converged=true、exact_solver=true、unsupported_constraints 为空；',
  '并确认 round 的 y 坐标为 0.2，round 与 round2 的圆心距离为 0.3。',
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
  await page.getByText('物质点求解器', { exact: true }).last().click();
  await hub.getByTestId('chat-input').fill(prompt);
  await hub.getByRole('button', { name: '发送', exact: true }).click();
  await page.waitForURL(/resumeSessionId=/);
  const sessionId = new URLSearchParams(page.url().split('?')[1]).get('resumeSessionId');
  await page.waitForFunction(async (id) => {
    const sessions = await import('/src/acp/sessions.ts');
    const conversation = JSON.parse(await sessions.acpExportSession(id));
    return conversation.conversation.flatMap((message) => message.content || [])
      .some((content) => content.type === 'toolRequest' && content.toolCall?.value?.name?.endsWith('__create_cad_feature_graph'));
  }, sessionId, { timeout: 180_000, polling: 500 });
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
  const create = report.calls.find((item) => item.name.endsWith('__create_cad_feature_graph'));
  assert.ok(create, '内部 Agent 没有创建相切草图');
  const profile = create.arguments?.model?.features?.find((feature) => feature.kind === 'sketch');
  assert.equal(profile?.kind, 'sketch');
  assert.equal(profile?.parameters?.solve_constraints, true);
  const featureFile = fs.readdirSync(path.join(report.directory, 'models')).find((name) => name.endsWith('.feature.json'));
  assert.ok(featureFile, '没有保存相切草图特征源');
  const result = JSON.parse(fs.readFileSync(path.join(report.directory, 'models', featureFile), 'utf8'));
  const profileResult = result.features.find((feature) => feature.kind === 'sketch');
  const solution = profileResult.parameters.constraint_solution;
  const geometry = Object.fromEntries(profileResult.parameters.geometry.map((item) => [item.id, item]));
  assert.equal(solution.converged, true);
  assert.equal(solution.exact_solver, true);
  assert.deepEqual(solution.unsupported_constraints, []);
  assert.ok(Math.abs(geometry.round.center[1] - 0.2) < 1e-8);
  assert.ok(Math.abs(Math.hypot(geometry.round.center[0] - geometry.round2.center[0], geometry.round.center[1] - geometry.round2.center[1]) - 0.3) < 1e-8);
  assert.ok(!report.calls.some((item) => item.name.endsWith('__create_fem_model')), '错误地调用了旧兼容工具');
  const outputPath = path.resolve(__dirname, '../../artifacts/ai-sketch-tangent-solver');
  fs.mkdirSync(outputPath, { recursive: true });
  fs.writeFileSync(path.join(outputPath, 'report.json'), JSON.stringify({ sessionId, directory: report.directory,
    constraintSolution: solution, geometry }, null, 2));
  console.log(JSON.stringify({ passed: true, sessionId, directory: report.directory,
    solved: solution.solved_geometry }));
  await browser.close();
  browser = undefined;
})().catch((error) => { console.error(error); browser?.close().catch(() => {}); process.exitCode = 1; });
