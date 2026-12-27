/* Real internal-Agent acceptance for CAD import quality/unit reporting. */
const { chromium } = require('@playwright/test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { execFileSync } = require('node:child_process');
const repairRequested = process.env.TIANIX_QA_CAD_REPAIR === '1';

const prompt = [
  '请只做 CAD 导入质量报告回归，不提交求解。',
  '选择 Abaqus 2024，目标模型单位必须设为米（model.units="m"），导入当前项目 models/import-fixture.step，严格使用 import_cad 特征，不要用 box 或包围盒替代。该 STEP 的源尺寸按毫米解释，请在 import_cad.parameters 中明确写 source_units="mm"，不要猜测单位。',
  repairRequested
    ? '生成体网格时使用 mesh_size=0.02（米），在 import_cad.parameters 中显式设置 repair={mode:"heal",confirmed:true,fix_small_edges:false,sew_faces:true}；create_cad_feature_graph 返回后立即停止，测试脚本会读取返回的 particraft-cad-import-report/v1。'
    : '生成体网格时使用 mesh_size=0.02（米），create_cad_feature_graph 返回后立即停止，测试脚本会读取返回的 particraft-cad-import-report/v1；本次不要执行 repair。',
  '不要调用旧的 create_fem_model、run_project_script、capture_view、select_cad_topology 或任何 MPM/YAML 工具，不要擅自缩放或修复，不要重复调用创建工具。',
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
  const fixture = path.join(session.workingDir, 'models', 'import-fixture.step');
  fs.mkdirSync(path.dirname(fixture), { recursive: true });
  const python = process.env.MPM_PYTHON || 'python';
  const code = [
    'import gmsh, sys',
    'gmsh.initialize([], False)',
    'gmsh.model.add("import-fixture")',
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
      .some((content) => content.type === 'toolRequest' && content.toolCall?.value?.name?.endsWith('__create_cad_feature_graph'));
  }, sessionId, { timeout: 180_000, polling: 500 });
  await page.getByRole('button', { name: '停止', exact: true }).waitFor({ state: 'hidden', timeout: 300_000 });
  const report = await page.evaluate(async (id) => {
    const sessions = await import('/src/acp/sessions.ts');
    const conversation = JSON.parse(await sessions.acpExportSession(id));
    const content = conversation.conversation.flatMap((message) => message.content || []);
    return { directory: (await sessions.acpGetSessionListItem(id)).workingDir,
      calls: content.filter((item) => item.type === 'toolRequest').map((item) => item.toolCall.value),
      responses: content.filter((item) => item.type === 'toolResponse').map((item) => item.toolResult.value) };
  }, sessionId);
  const create = report.calls.find((item) => item.name.endsWith('__create_cad_feature_graph'));
  if (!create) {
    const visibleText = await page.locator('body').innerText().catch(() => '');
    const diagnostic = [
      'Credits exhausted', 'Insufficient Balance', '余额不足', '网络错误', '请求失败',
    ].find((marker) => visibleText.includes(marker));
    const suffix = diagnostic
      ? `检测到模型服务错误：${diagnostic}`
      : '会话没有产生目标工具调用，请检查模型服务、会话状态或工具注册';
    throw new Error(`内部 Agent 未创建导入特征图；${suffix}`);
  }
  const importFeature = create.arguments?.model?.features?.find((feature) => feature.kind === 'import_cad');
  assert.ok(importFeature, 'Agent 没有使用 import_cad');
  if (repairRequested) {
    assert.equal(importFeature.parameters?.repair?.mode, 'heal');
    assert.equal(importFeature.parameters?.repair?.confirmed, true);
    assert.equal(importFeature.parameters?.repair?.fix_small_edges, false);
    assert.equal(importFeature.parameters?.repair?.sew_faces, true);
  }
  const response = report.responses.find((item) => item?.structuredContent?.import_reports?.length);
  assert.ok(response, '创建工具没有返回 CAD 导入报告');
  const importReport = response.structuredContent.import_reports[0];
  assert.equal(importReport.schema_version, 'particraft-cad-import-report/v1');
  assert.equal(importReport.status, 'closed_solid');
  assert.equal(importReport.entity_counts['3'], 1);
  assert.equal(importReport.declared_units, 'm');
  assert.equal(importReport.source_units, 'mm');
  assert.equal(importReport.unit_scale, 0.001);
  assert.equal(importReport.unit_status, 'explicit_source_units');
  assert.equal(importReport.repair.required, false);
  if (repairRequested) {
    assert.equal(importReport.repair.mode, 'heal');
    assert.equal(importReport.repair.confirmed, true);
    assert.equal(importReport.repair.performed, true);
    assert.equal(importReport.repair.options.fix_small_edges, false);
    assert.equal(importReport.repair.options.sew_faces, true);
    assert.equal(importReport.repair.geometry_changed, false);
    assert.equal(importReport.repair.topology_reconfirmation_required, false);
    assert.deepEqual(importReport.repair.topology_reconfirmation_reasons, []);
    assert.ok(Array.isArray(importReport.repair.before_geometry));
    assert.ok(Array.isArray(importReport.repair.after_geometry));
    assert.ok(importReport.repair.suggested_actions.some((item) => item.includes('几何指纹未改变')));
  } else {
    assert.equal(importReport.repair.mode, 'none');
    assert.equal(importReport.repair.performed, false);
  }
  assert.ok(!report.calls.some((item) => item.name.endsWith('__create_fem_model')), '错误地调用了旧兼容工具');
  const outputPath = path.resolve(__dirname, '../../artifacts/ai-cad-import-report');
  fs.mkdirSync(outputPath, { recursive: true });
  fs.writeFileSync(path.join(outputPath, 'report.json'), JSON.stringify({ sessionId, directory: report.directory,
    importReport }, null, 2));
  console.log(JSON.stringify({ passed: true, sessionId, directory: report.directory,
    status: importReport.status, solids: importReport.entity_counts['3'] }));
  await browser.close();
  browser = undefined;
})().catch((error) => { console.error(error); browser?.close().catch(() => {}); process.exitCode = 1; });

