/* Real internal-Agent acceptance for deterministic sketch dimensions. */
const { chromium } = require('@playwright/test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const prompt = [
  '请只做参数化草图尺寸约束回归，不提交求解。',
  '选择物质点求解器，调用 create_cad_feature_graph 创建一个不闭合草图 profile，只有一条 id=edge 的线段，start=[0,0.02]、end=[0.1,0.03]。',
  '在 profile.parameters 中设置 solve_constraints=true，并添加 horizontal(edge) 和 length(edge,value=0.2) 约束。',
  '读取工具返回的 constraint_solution 和 constraint_status，确认几何被移动到水平且长度为0.2；不要把 solve_constraints 改回 false，也不要调用旧的 create_fem_model。',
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
  assert.ok(create, '内部 Agent 没有创建草图');
  const profile = create.arguments?.model?.features?.find((feature) => feature.id === 'profile');
  assert.equal(profile?.kind, 'sketch');
  assert.equal(profile?.parameters?.solve_constraints, true);
  const featureFile = fs.readdirSync(path.join(report.directory, 'models')).find((name) => name.endsWith('.feature.json'));
  assert.ok(featureFile, '没有保存草图特征源');
  const result = JSON.parse(fs.readFileSync(path.join(report.directory, 'models', featureFile), 'utf8'));
  const profileResult = result.features.find((feature) => feature.id === 'profile');
  const solution = profileResult.parameters.constraint_solution;
  assert.equal(solution.converged, true);
  assert.equal(profileResult.parameters.constraint_status.exact_solver, true);
  const edge = profileResult.parameters.geometry[0];
  assert.deepEqual(edge.start, [0, 0.02]);
  assert.deepEqual(edge.end, [0.2, 0.02]);
  assert.ok(!report.calls.some((item) => item.name.endsWith('__create_fem_model')), '错误地调用了旧兼容工具');
  const outputPath = path.resolve(__dirname, '../../artifacts/ai-sketch-constraint-solver');
  fs.mkdirSync(outputPath, { recursive: true });
  fs.writeFileSync(path.join(outputPath, 'report.json'), JSON.stringify({ sessionId, directory: report.directory,
    constraintSolution: solution, edge }, null, 2));
  console.log(JSON.stringify({ passed: true, sessionId, directory: report.directory,
    moved: solution.moved_geometry }));
  await browser.close();
  browser = undefined;
})().catch((error) => { console.error(error); browser?.close().catch(() => {}); process.exitCode = 1; });
