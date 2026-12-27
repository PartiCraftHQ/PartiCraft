/* Real internal-Agent acceptance for explicit named-region failures. */
const { chromium } = require('@playwright/test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const prompt = [
  '请只做 Abaqus 命名区域失败诊断回归，不提交求解，不调用 MPM/YAML 脚本工具。',
  '选择 Abaqus 2024，第一次调用 create_cad_feature_graph 创建标题“命名区域失败诊断回归”：body 是 size=[0.1,0.1,0.1] 的盒，result=body，named_regions=[{name:"顶面",feature:"body",entity:"surface",where:{axis:2,side:"min",geometry_type:"sphere"}}]，mesh_size=0.03。这个筛选器故意没有匹配。',
  '收到错误后不要原样重复；读取错误中的区域名、feature、entity、where 和 select_cad_topology 建议，只把 where 改为 {axis:2,side:"max",geometry_type:"plane"} 后重试一次。第二次成功后立即停止。',
  '不要调用旧的 create_fem_model、run_project_script，也不要静默删除 named_regions。',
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
      .filter((content) => content.type === 'toolRequest' && content.toolCall?.value?.name?.includes('create_cad_feature_graph')).length >= 2;
  }, sessionId, { timeout: 240_000, polling: 500 });
  await page.getByRole('button', { name: '停止', exact: true }).waitFor({ state: 'hidden', timeout: 300_000 });
  const report = await page.evaluate(async (id) => {
    const sessions = await import('/src/acp/sessions.ts');
    const content = JSON.parse(await sessions.acpExportSession(id)).conversation.flatMap((message) => message.content || []);
    return { directory: (await sessions.acpGetSessionListItem(id)).workingDir,
      calls: content.filter((item) => item.type === 'toolRequest').map((item) => item.toolCall.value),
      responses: content.filter((item) => item.type === 'toolResponse').map((item) => item.toolResult.value) };
  }, sessionId);
  const creates = report.calls.filter((item) => String(item?.name || '').includes('create_cad_feature_graph'));
  assert.equal(creates.length, 2, '内部 Agent 没有在命名区域诊断后只重试一次');
  const firstRegion = creates[0].arguments?.model?.named_regions?.[0];
  const secondRegion = creates[1].arguments?.model?.named_regions?.[0];
  assert.equal(firstRegion?.where?.geometry_type, 'sphere');
  assert.equal(secondRegion?.where?.geometry_type, 'plane');
  assert.equal(secondRegion?.where?.side, 'max');
  const errorResponse = report.responses.find((item) => {
    const text = JSON.stringify(item);
    return text.includes('命名区域 顶面 没有匹配到实体') && text.includes('select_cad_topology');
  });
  assert.ok(errorResponse, '内部 Agent 没有收到命名区域失败诊断');
  const successResponse = report.responses.find((item) => item?.structuredContent?.feature_file);
  assert.ok(successResponse, '修正 named_regions 后没有生成 feature_file');
  const meshPath = fs.readdirSync(path.join(report.directory, 'models'))
    .filter((name) => name.endsWith('.mesh.json'))
    .map((candidate) => path.join(report.directory, 'models', candidate))
    .find((candidate) => JSON.parse(fs.readFileSync(candidate, 'utf8')).physical_groups?.some((group) => group.name === '顶面'));
  assert.ok(meshPath, '修正 named_regions 后没有生成顶面物理组');
  const mesh = JSON.parse(fs.readFileSync(meshPath, 'utf8'));
  const group = mesh.physical_groups.find((item) => item.name === '顶面');
  assert.ok(group?.entities?.length, '顶面物理组为空');
  assert.equal(mesh.quality?.non_positive, 0);
  assert.ok(!report.calls.some((item) => item.name.endsWith('__create_fem_model') || item.name.endsWith('__run_project_script')),
    '内部 Agent 错误调用了旧兼容工具或脚本');
  const outputPath = path.resolve(__dirname, '../../artifacts/ai-cad-region-failure-diagnostics');
  fs.mkdirSync(outputPath, { recursive: true });
  fs.writeFileSync(path.join(outputPath, 'report.json'), JSON.stringify({ sessionId, directory: report.directory,
    firstRegion, secondRegion, physicalGroup: group, quality: mesh.quality }, null, 2));
  console.log(JSON.stringify({ passed: true, sessionId, directory: report.directory,
    regionEntities: group.entities.length, nonPositive: mesh.quality?.non_positive }));
  await browser.close();
  browser = undefined;
})().catch((error) => { console.error(error); browser?.close().catch(() => {}); process.exitCode = 1; });
