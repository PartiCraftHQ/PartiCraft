/* Real internal-Agent acceptance for affine assembly placement. */
const { chromium } = require('@playwright/test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const prompt = [
  '请只做 Abaqus 仿射装配回归，不提交求解，不调用 MPM/YAML 脚本工具。',
  '选择 Abaqus 2024，调用 create_cad_feature_graph 创建标题“仿射装配回归”：base 是 origin=[0,0,0]、size=[0.1,0.1,0.1] 的盒；scaled 是 kind=instance、input=base、label=scaled，matrix 为 x/y/z 都缩放 2 倍且 x 平移 0.3 的 4×4 矩阵 [[2,0,0,0.3],[0,2,0,0],[0,0,2,0],[0,0,0,1]]；assembly 是 kind=compound、inputs=[base,scaled]，result=assembly，mesh_size=0.05。',
  '必须使用真实 OpenCASCADE 实体和装配实例。创建成功后停止；不要调用旧的 create_fem_model、run_project_script、capture_view 或 select_cad_topology。',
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
  const create = report.calls.find((item) => String(item?.name || '').includes('create_cad_feature_graph'));
  assert.ok(create, '内部 Agent 没有调用 create_cad_feature_graph');
  const response = report.responses.find((item) => item?.structuredContent?.mesh_manifest_file);
  assert.ok(response, '仿射装配没有返回 mesh manifest');
  const modelsDir = path.join(report.directory, 'models');
  const partPath = path.resolve(report.directory, response.structuredContent.part_asset_file);
  assert.ok(fs.existsSync(partPath), '仿射装配没有生成 PART/ASSEMBLY 资产');
  const partText = fs.readFileSync(partPath, 'utf8');
  assert.match(partText, /Positive-determinant affine transform baked into PART node coordinates/);
  assert.doesNotMatch(partText, /Transform retained in abaqus_assembly/);
  const cloneMatch = partText.match(/\*PART, NAME=([A-Z0-9_]*AFFINE[A-Z0-9_]*)\r?\n/);
  assert.ok(cloneMatch, '未找到缩放实例的独立仿射 PART');
  const clone = partText.split(`*PART, NAME=${cloneMatch[1]}`)[1].split('*END PART', 1)[0];
  const nodeBlock = clone.split(/\*NODE\r?\n/)[1].split('*ELEMENT', 1)[0];
  const xValues = nodeBlock.split(/\r?\n/).filter((line) => line.trim()).map((line) => Number(line.split(',')[1].trim()));
  assert.ok(Math.min(...xValues) >= 0.3 - 1e-9);
  assert.ok(Math.max(...xValues) <= 0.5 + 1e-9);
  assert.ok(report.calls.some((item) => item.name.endsWith('create_cad_feature_graph')));
  assert.ok(!report.calls.some((item) => item.name.endsWith('__create_fem_model') || item.name.endsWith('__run_project_script')),
    '内部 Agent 错误调用了旧兼容工具或脚本');
  const outputPath = path.resolve(__dirname, '../../artifacts/ai-cad-affine-assembly');
  fs.mkdirSync(outputPath, { recursive: true });
  fs.writeFileSync(path.join(outputPath, 'report.json'), JSON.stringify({
    sessionId, directory: report.directory, partAsset: path.relative(report.directory, partPath),
    bakedPart: cloneMatch[1], xRange: [Math.min(...xValues), Math.max(...xValues)],
  }, null, 2));
  console.log(JSON.stringify({ passed: true, sessionId, directory: report.directory,
    bakedPart: cloneMatch[1], xRange: [Math.min(...xValues), Math.max(...xValues)] }));
  await browser.close();
  browser = undefined;
})().catch((error) => { console.error(error); browser?.close().catch(() => {}); process.exitCode = 1; });
