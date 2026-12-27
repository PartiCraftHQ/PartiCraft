/* Real internal-Agent acceptance for explicit CAD unit-conflict recovery. */
const { chromium } = require('@playwright/test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { execFileSync } = require('node:child_process');

const prompt = [
  '请只做 CAD 导入单位冲突回归，不提交求解。',
  '选择 Abaqus 2024，目标模型单位为 m，导入 models/unit-conflict.step，严格使用 import_cad。第一次调用故意同时写 source_units="mm" 和错误的 unit_scale=1.0，验证服务必须拒绝冲突并给出正确换算值；收到错误后不要原样重试。',
  '根据错误信息只修正参数，第二次调用保持几何和文件不变，删除冲突的 unit_scale、只保留 source_units="mm"，生成 mesh_size=0.02 的真实体网格。成功后停止。',
  '不要用 box 或包围盒替代，不要调用旧的 create_fem_model、run_project_script，也不要重复调用同一组参数。',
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
  const session = await page.evaluate(async (id) => {
    const sessions = await import('/src/acp/sessions.ts');
    return sessions.acpGetSessionListItem(id);
  }, sessionId);
  const fixture = path.join(session.workingDir, 'models', 'unit-conflict.step');
  fs.mkdirSync(path.dirname(fixture), { recursive: true });
  const python = process.env.MPM_PYTHON || 'python';
  const code = [
    'import gmsh, sys',
    'gmsh.initialize([], False)',
    'gmsh.model.add("unit-conflict")',
    'gmsh.model.occ.addBox(0, 0, 0, 120, 80, 60)',
    'gmsh.model.occ.synchronize()',
    'gmsh.write(sys.argv[1])',
    'gmsh.finalize()',
  ].join(';');
  execFileSync(python, ['-c', code, fixture], { windowsHide: true, timeout: 30_000 });
  await page.waitForFunction(async (id) => {
    const sessions = await import('/src/acp/sessions.ts');
    const conversation = JSON.parse(await sessions.acpExportSession(id));
    return conversation.conversation.flatMap((message) => message.content || [])
      .filter((content) => content.type === 'toolRequest' && content.toolCall?.value?.name?.endsWith('__create_cad_feature_graph')).length >= 2;
  }, sessionId, { timeout: 240_000, polling: 500 });
  await page.getByRole('button', { name: '停止', exact: true }).waitFor({ state: 'hidden', timeout: 300_000 });
  const report = await page.evaluate(async (id) => {
    const sessions = await import('/src/acp/sessions.ts');
    const content = JSON.parse(await sessions.acpExportSession(id)).conversation.flatMap((message) => message.content || []);
    return { directory: (await sessions.acpGetSessionListItem(id)).workingDir,
      calls: content.filter((item) => item.type === 'toolRequest').map((item) => item.toolCall.value),
      responses: content.filter((item) => item.type === 'toolResponse').map((item) => item.toolResult.value) };
  }, sessionId);
  const creates = report.calls.filter((item) => item.name.endsWith('__create_cad_feature_graph'));
  assert.equal(creates.length, 2, '内部 Agent 没有按错误信息只修正一次');
  assert.equal(creates[0].arguments?.model?.features?.[0]?.parameters?.unit_scale, 1);
  assert.equal(creates[0].arguments?.model?.features?.[0]?.parameters?.source_units, 'mm');
  const firstResponse = report.responses.find((item) => item?.isError || item?.structuredContent?.ok === false);
  assert.ok(firstResponse, '第一次冲突调用没有返回错误');
  const firstText = JSON.stringify(firstResponse, null, 2);
  assert.match(firstText, /source_units=.*unit_scale=.*冲突/);
  const secondFeature = creates[1].arguments?.model?.features?.[0];
  assert.equal(secondFeature?.kind, 'import_cad');
  assert.equal(secondFeature?.parameters?.source_units, 'mm');
  assert.equal('unit_scale' in (secondFeature?.parameters || {}), false);
  const success = report.responses.find((item) => item?.structuredContent?.import_reports?.length);
  assert.ok(success, '修正后的导入没有成功报告');
  const importReport = success.structuredContent.import_reports[0];
  assert.equal(importReport.unit_scale, 0.001);
  assert.equal(importReport.unit_status, 'explicit_source_units');
  assert.ok(!report.calls.some((item) => item.name.endsWith('__create_fem_model') || item.name.endsWith('__run_project_script')),
    '内部 Agent 错误调用了旧兼容工具或脚本');
  const outputPath = path.resolve(__dirname, '../../artifacts/ai-cad-unit-conflict');
  fs.mkdirSync(outputPath, { recursive: true });
  fs.writeFileSync(path.join(outputPath, 'report.json'), JSON.stringify({ sessionId, directory: report.directory,
    first: creates[0].arguments, second: creates[1].arguments, importReport }, null, 2));
  console.log(JSON.stringify({ passed: true, sessionId, directory: report.directory,
    unitScale: importReport.unit_scale, createCalls: creates.length }));
  await browser.close();
  browser = undefined;
})().catch((error) => { console.error(error); browser?.close().catch(() => {}); process.exitCode = 1; });
