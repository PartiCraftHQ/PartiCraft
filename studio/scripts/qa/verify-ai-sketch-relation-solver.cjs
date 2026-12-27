/* Real internal-Agent acceptance for deterministic sketch relations. */
const { chromium } = require('@playwright/test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const prompt = [
  '请只做参数化草图关系约束回归，不提交求解。',
  '选择物质点求解器，调用 create_cad_feature_graph 创建一个不闭合草图 profile，',
  '并在 profile.parameters 中设置 solve_constraints=true。几何必须包含五条线段：',
  'base 从 [0,0] 到 [1,0]，parallel 从 [0,1] 到 [0.5,1.2]，',
  'perpendicular 从 [2,0] 到 [2.4,0.5]，equal 从 [3,0] 到 [3.4,0]，',
  'joined 从 [4,1] 到 [5,1]。约束为 parallel(base,parallel)、',
  'perpendicular(base,perpendicular)、equal(base,equal)、coincident(base,joined)。',
  '读取工具返回的 constraint_solution 和 constraint_status，确认关系求解收敛，',
  'parallel 与 base 同向、perpendicular 与 base 垂直、equal 长度为1，joined 的起点与 base 终点重合；',
  '不要调用旧的 create_fem_model。',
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
  assert.ok(create, '内部 Agent 没有创建关系草图');
  const profile = create.arguments?.model?.features?.find((feature) => feature.id === 'profile');
  assert.equal(profile?.kind, 'sketch');
  assert.equal(profile?.parameters?.solve_constraints, true);
  const featureFile = fs.readdirSync(path.join(report.directory, 'models')).find((name) => name.endsWith('.feature.json'));
  assert.ok(featureFile, '没有保存关系草图特征源');
  const result = JSON.parse(fs.readFileSync(path.join(report.directory, 'models', featureFile), 'utf8'));
  const profileResult = result.features.find((feature) => feature.id === 'profile');
  const solution = profileResult.parameters.constraint_solution;
  const geometry = Object.fromEntries(profileResult.parameters.geometry.map((item) => [item.id, item]));
  assert.equal(solution.converged, true);
  assert.equal(solution.exact_solver, true);
  assert.deepEqual(solution.unsupported_constraints, []);
  assert.equal(geometry.parallel.end[1], geometry.parallel.start[1]);
  assert.equal(geometry.perpendicular.end[0], geometry.perpendicular.start[0]);
  assert.ok(Math.abs(Math.hypot(geometry.equal.end[0] - geometry.equal.start[0], geometry.equal.end[1] - geometry.equal.start[1]) - 1) < 1e-8);
  assert.deepEqual(geometry.joined.start, geometry.base.end);
  assert.ok(!report.calls.some((item) => item.name.endsWith('__create_fem_model')), '错误地调用了旧兼容工具');
  const outputPath = path.resolve(__dirname, '../../artifacts/ai-sketch-relation-solver');
  fs.mkdirSync(outputPath, { recursive: true });
  fs.writeFileSync(path.join(outputPath, 'report.json'), JSON.stringify({ sessionId, directory: report.directory,
    constraintSolution: solution, geometry }, null, 2));
  console.log(JSON.stringify({ passed: true, sessionId, directory: report.directory,
    solved: solution.solved_geometry }));
  await browser.close();
  browser = undefined;
})().catch((error) => { console.error(error); browser?.close().catch(() => {}); process.exitCode = 1; });
