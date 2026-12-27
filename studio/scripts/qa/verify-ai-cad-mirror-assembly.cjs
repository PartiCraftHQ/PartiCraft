/* Real internal-Agent acceptance for mirrored assembly connectivity. */
const { chromium } = require('@playwright/test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const prompt = [
  '请只做 Abaqus 镜像装配回归，不提交求解，不调用 MPM/YAML 脚本工具。',
  '选择 Abaqus 2024，调用 create_cad_feature_graph 创建标题“镜像装配诊断”：base 是 origin=[0,0,0]、size=[0.1,0.1,0.1] 的盒；mirrored 是 kind=instance、input=base，matrix 为 [[-1,0,0,0.3],[0,1,0,0],[0,0,1,0],[0,0,0,1]]；assembly 是 kind=compound、inputs=[base,mirrored]，result=assembly，mesh_size=0.05；另外定义 base_bottom，entity="surface"，feature=base，where={axis:2,side:"min"}。',
  '创建成功后立即停止，不要更换参数重试，也不要用包围盒替代真实几何；需要确认镜像实例已经生成独立 PART，并且连接方向已被安全重排。',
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
  const createCalls = report.calls.filter((item) => String(item?.name || '').includes('create_cad_feature_graph'));
  assert.ok(createCalls.length >= 1 && createCalls.length <= 2, '镜像回归不应在同一根因上反复调用工具');
  if (createCalls.length === 2) {
    const firstFailure = report.responses.find((item) => item?.structuredContent?.error === 'named_regions 必须是数组');
    assert.ok(firstFailure, '内部 Agent 没有读到 named_regions 的结构化字段诊断');
  }
  const response = report.responses.find((item) => item?.structuredContent?.mesh_manifest_file);
  assert.ok(response, '镜像装配没有返回 mesh manifest');
  const partPath = path.resolve(report.directory, response.structuredContent.part_asset_file);
  assert.ok(fs.existsSync(partPath), '镜像装配没有生成 PART/ASSEMBLY 资产');
  const partText = fs.readFileSync(partPath, 'utf8');
  assert.match(partText, /Mirror\/affine transform baked into PART node coordinates/);
  assert.doesNotMatch(partText, /Transform retained in abaqus_assembly/);
  const cloneMatch = partText.match(/\*PART, NAME=([A-Z0-9_]*AFFINE[A-Z0-9_]*)\r?\n/);
  assert.ok(cloneMatch, '未找到镜像实例的独立 PART');
  const clone = partText.split(`*PART, NAME=${cloneMatch[1]}`)[1].split('*END PART', 1)[0];
  assert.match(clone, /Named region: base_bottom/);
  assert.match(clone, /\*SURFACE, TYPE=ELEMENT/);
  assert.match(partText, new RegExp(`\\*INSTANCE, NAME=PARTICRAFT_INSTANCE_MIRRORED, PART=${cloneMatch[1]}`));
  assert.ok(!report.calls.some((item) => item.name.endsWith('__create_fem_model') || item.name.endsWith('__run_project_script')),
    '内部 Agent 错误调用了旧兼容工具或脚本');
  const outputPath = path.resolve(__dirname, '../../artifacts/ai-cad-mirror-assembly');
  fs.mkdirSync(outputPath, { recursive: true });
  fs.writeFileSync(path.join(outputPath, 'report.json'), JSON.stringify({
    sessionId, directory: report.directory, createCalls: createCalls.length,
    bakedPart: cloneMatch[1], partAsset: path.relative(report.directory, partPath),
  }, null, 2));
  console.log(JSON.stringify({ passed: true, sessionId, directory: report.directory,
    createCalls: createCalls.length, bakedPart: cloneMatch[1] }));
  await browser.close();
  browser = undefined;
})().catch((error) => { console.error(error); browser?.close().catch(() => {}); process.exitCode = 1; });
