/* Real internal-Agent acceptance for explicit CAD duplicate cleanup. */
const { chromium } = require('@playwright/test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { execFileSync } = require('node:child_process');

const preparePrompt = [
  '请只回复“已准备好”，不要调用任何工具，等待我的下一条指令。',
].join('');
const workPrompt = [
  '现在执行 CAD 导入去重回归。只使用 Abaqus 2024 的 create_cad_feature_graph，不提交求解，不调用 MPM/YAML 脚本工具。',
  '导入项目 models/duplicate.step，建立一个只有 import_cad 特征的模型，特征 id 为 cad，参数 path=models/duplicate.step，repair={mode:"deduplicate",confirmed:true}，result=cad，mesh_size=0.03，标题为“CAD 重合实体清理回归”。',
  '必须使用真实 import_cad 和显式 deduplicate，成功后停止；不要改成 box、包围盒或其他替代几何。',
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
  await hub.getByTestId('chat-input').fill(preparePrompt);
  await hub.getByRole('button', { name: '发送', exact: true }).click();
  await page.waitForURL(/resumeSessionId=/);
  const sessionId = new URLSearchParams(page.url().split('?')[1]).get('resumeSessionId');
  await page.getByRole('button', { name: '停止', exact: true }).waitFor({ state: 'hidden', timeout: 120_000 });
  const session = await page.evaluate(async (id) => {
    const sessions = await import('/src/acp/sessions.ts');
    const item = await sessions.acpGetSessionListItem(id);
    return { directory: item.workingDir };
  }, sessionId);
  assert.ok(session.directory, '内部 Agent 会话没有工作目录');
  fs.mkdirSync(path.join(session.directory, 'models'), { recursive: true });
  const target = path.join(session.directory, 'models', 'duplicate.step');
  const python = [
    'import gmsh, sys',
    'gmsh.initialize([], False)',
    'gmsh.option.setNumber("General.Terminal", 0)',
    'gmsh.model.add("duplicate-source")',
    'gmsh.model.occ.addBox(0, 0, 0, 0.1, 0.1, 0.1)',
    'gmsh.model.occ.addBox(0, 0, 0, 0.1, 0.1, 0.1)',
    'gmsh.model.occ.synchronize()',
    'gmsh.write(sys.argv[1])',
    'gmsh.finalize()',
  ].join(';');
  execFileSync('python', ['-c', python, target], { stdio: 'inherit' });
  assert.ok(fs.statSync(target).size > 0, '没有生成测试 STEP 文件');

  const input = page.locator('textarea[data-testid="chat-input"]:visible').last();
  await input.fill(workPrompt);
  await page.getByRole('button', { name: '发送', exact: true }).last().click();
  await page.waitForFunction(async (id) => {
    const sessions = await import('/src/acp/sessions.ts');
    const conversation = JSON.parse(await sessions.acpExportSession(id));
    return conversation.conversation.flatMap((message) => message.content || [])
      .some((content) => content.type === 'toolResponse' && content.toolResult?.value?.structuredContent?.mesh_manifest_file);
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
  const create = report.calls.find((item) => String(item?.name || '').endsWith('__create_cad_feature_graph'));
  assert.ok(create, '内部 Agent 没有调用 create_cad_feature_graph');
  const model = create.arguments?.model;
  const cad = model?.features?.find((item) => item.id === 'cad');
  assert.equal(cad?.kind, 'import_cad');
  assert.equal(cad?.parameters?.repair?.mode, 'deduplicate');
  assert.equal(cad?.parameters?.repair?.confirmed, true);
  assert.ok(String(cad?.parameters?.path).endsWith('models/duplicate.step'));
  const response = report.responses.find((item) => item?.structuredContent?.mesh_manifest_file);
  assert.ok(response, 'CAD 去重没有返回 mesh manifest');
  const importReport = response.structuredContent.import_reports?.find((item) => item.feature_id === 'cad');
  assert.ok(importReport, '工具响应没有返回 CAD 导入质量报告');
  assert.equal(importReport.repair?.mode, 'deduplicate');
  assert.equal(importReport.repair?.performed, true);
  assert.equal(importReport.repair?.before_counts?.['3'], 2);
  assert.equal(importReport.repair?.after_counts?.['3'], 1);
  assert.equal(importReport.repair?.geometry_changed, true);
  assert.equal(importReport.repair?.before_geometry?.length, 2);
  assert.equal(importReport.repair?.after_geometry?.length, 1);
  assert.equal(importReport.entity_counts?.['3'], 1);
  const manifestPath = path.resolve(report.directory, response.structuredContent.mesh_manifest_file);
  assert.ok(fs.existsSync(manifestPath), 'mesh manifest 文件不存在');
  const manifest = JSON.parse(fs.readFileSync(manifestPath, 'utf8'));
  assert.equal(manifest.mesh?.quality?.non_positive, 0);
  assert.ok(!report.calls.some((item) => item.name.endsWith('__create_fem_model') || item.name.endsWith('__run_project_script')),
    '内部 Agent 错误调用了旧兼容工具或脚本');
  const outputPath = path.resolve(__dirname, '../../artifacts/ai-cad-import-deduplicate');
  fs.mkdirSync(outputPath, { recursive: true });
  fs.writeFileSync(path.join(outputPath, 'report.json'), JSON.stringify({
    sessionId,
    directory: report.directory,
    feature: { id: cad.id, kind: cad.kind, path: cad.parameters.path, repair: cad.parameters.repair },
    importReport,
    quality: manifest.mesh?.quality,
  }, null, 2));
  console.log(JSON.stringify({ passed: true, sessionId, directory: report.directory,
    mode: importReport.repair.mode, beforeSolids: importReport.repair.before_counts['3'],
    afterSolids: importReport.repair.after_counts['3'], nonPositive: manifest.mesh?.quality?.non_positive }));
  await browser.close();
  browser = undefined;
})().catch((error) => { console.error(error); browser?.close().catch(() => {}); process.exitCode = 1; });
