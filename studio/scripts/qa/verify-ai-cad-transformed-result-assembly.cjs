/* Real internal-Agent acceptance for transformed CAD result assembly metadata. */
const { chromium } = require('@playwright/test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const standalone = process.env.TIANIX_QA_CAD_STANDALONE === '1';
const prompt = standalone ? [
  '请只做 Abaqus 几何前处理回归，不提交求解。',
  '创建一个 0.12×0.10×0.08 米的 box，id 为 body；再创建一个 instance，id 为 copy，input=body，',
  '用 4×4 矩阵把最终结果沿 x 平移 0.35 米、沿 y 平移 0.15 米、沿 z 平移 0.05 米。',
  'result 必须是 copy，不能用 compound 或把 body 作为 result；使用真实参数化 CAD 特征和 Abaqus 体网格，mesh_size=0.04。',
  '生成成功后停止，不要调用旧的 create_fem_model、脚本工具或 capture_view。',
].join('') : [
  '请只做 Abaqus 几何前处理回归，不提交求解。',
  '创建一个 0.12×0.10×0.08 米的 box，id 为 body；再创建一个 instance，id 为 copy，input=body，',
  '用矩阵先沿 y 平移 0.15 米；再创建 transform 特征，id 为 shifted，input=copy，',
  '用 4×4 矩阵沿 x 平移 0.35 米、沿 z 平移 0.05 米。最终累计位置必须是 [0.35,0.15,0.05]。',
  'result 必须是 shifted，不能用 compound 或把 body/copy 作为 result；使用真实参数化 CAD 特征和 Abaqus 体网格，mesh_size=0.04。',
  '生成成功后停止，不要调用旧的 create_fem_model、脚本工具或 capture_view。',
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
  await hub.getByRole('button', { name: '求解器' }).click();
  await page.getByRole('dialog').getByText('Abaqus 2024', { exact: true }).click();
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
    const item = await sessions.acpGetSessionListItem(id);
    const content = JSON.parse(await sessions.acpExportSession(id)).conversation.flatMap((message) => message.content || []);
    return {
      directory: item.workingDir,
      calls: content.filter((item) => item.type === 'toolRequest').map((item) => item.toolCall.value),
      responses: content.filter((item) => item.type === 'toolResponse').map((item) => item.toolResult.value),
    };
  }, sessionId);
  const create = report.calls.find((item) => String(item?.name || '').endsWith('__create_cad_feature_graph'));
  assert.ok(create, '内部 Agent 没有调用 create_cad_feature_graph');
  const model = create.arguments?.model;
  assert.equal(model?.result, standalone ? 'copy' : 'shifted');
  assert.equal(model?.features?.find((item) => item.id === (standalone ? 'copy' : 'shifted'))?.kind,
    standalone ? 'instance' : 'transform');
  const response = report.responses.find((item) => item?.structuredContent?.mesh_manifest_file);
  assert.ok(response, '没有返回 mesh manifest');
  const manifest = JSON.parse(fs.readFileSync(path.resolve(report.directory, response.structuredContent.mesh_manifest_file), 'utf8'));
  const instance = manifest.assembly?.instances?.find((item) => item.id === (standalone ? 'copy' : 'shifted-identity'));
  assert.ok(instance, standalone ? '独立实例结果没有生成 INSTANCE' : '变换结果没有生成 identity INSTANCE');
  assert.equal(instance.matrix[0][3], 0.35);
  assert.equal(instance.matrix[1][3], 0.15);
  assert.equal(instance.matrix[2][3], 0.05);
  const partAssetRelative = response.structuredContent.part_asset_file
    || fs.readdirSync(path.join(report.directory, 'models')).find((name) => name.endsWith('.part.inp'));
  assert.ok(partAssetRelative, '工具响应和项目 models 中都没有 Abaqus PART/ASSEMBLY 几何资产');
  const partAssetPath = path.resolve(report.directory, response.structuredContent.part_asset_file || `models/${partAssetRelative}`);
  assert.ok(fs.existsSync(partAssetPath), '没有返回 Abaqus PART/ASSEMBLY 几何资产');
  const partText = fs.readFileSync(partAssetPath, 'utf8');
  const nodeBlock = partText.split(/\*NODE\r?\n/)[1].split('*ELEMENT')[0];
  const xValues = nodeBlock.split(/\r?\n/).filter(Boolean).map((line) => Number(line.split(',')[1].trim()));
  assert.ok(Math.min(...xValues) >= -1e-9 && Math.max(...xValues) <= 0.12 + 1e-9,
    '变换结果的 PART 节点没有还原到局部坐标，可能会被 INSTANCE 重复平移');
  assert.match(partText, /0\.35, 0\.15, 0\.05/);
  assert.equal(manifest.mesh?.quality?.non_positive, 0);
  assert.ok(!report.calls.some((item) => item.name.endsWith('__create_fem_model') || item.name.endsWith('__run_project_script')),
    '内部 Agent 错误调用了旧工具或脚本');
  const outputPath = path.resolve(__dirname, `../../artifacts/ai-cad-transformed-result-assembly${standalone ? '-standalone' : ''}`);
  fs.mkdirSync(outputPath, { recursive: true });
  fs.writeFileSync(path.join(outputPath, 'report.json'), JSON.stringify({
    sessionId, directory: report.directory, instance,
    quality: manifest.mesh?.quality,
  }, null, 2));
  console.log(JSON.stringify({ passed: true, sessionId, directory: report.directory,
    instance: instance.id, translation: [instance.matrix[0][3], instance.matrix[1][3], instance.matrix[2][3]] }));
  await browser.close();
  browser = undefined;
})().catch((error) => { console.error(error); browser?.close().catch(() => {}); process.exitCode = 1; });
