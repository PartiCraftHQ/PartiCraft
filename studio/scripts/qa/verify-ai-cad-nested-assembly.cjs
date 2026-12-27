/* Real internal-Agent acceptance for nested compound assembly flattening. */
const { chromium } = require('@playwright/test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const prompt = [
  '请只做 Abaqus 嵌套装配几何回归，不提交求解，不调用 MPM/YAML 脚本工具。',
  '选择 Abaqus 2024，调用 create_cad_feature_graph 创建标题“嵌套装配回归”：base 是 origin=[0,0,0]、size=[0.1,0.1,0.1] 的盒；copy 是 kind=instance、input=base、label=copy、matrix 的 x 平移为 0.3；nested 是 kind=compound、inputs=[base,copy]；other 是 origin=[0.6,0,0]、size=[0.1,0.1,0.1] 的盒；unused 是 kind=instance、input=base、label=unused、matrix 的 x 平移为 2.0，但不放进结果；assembly 是 kind=compound、inputs=[nested,other]，result=assembly，mesh_size=0.05。',
  '另外定义两个 entity="surface" 的命名区域：base_bottom 选择 feature=base、where={axis:2,side:"min"}；other_top 选择 feature=other、where={axis:2,side:"max"}。不要把区域写到错误实体。',
  '必须使用真实 OpenCASCADE 实体和装配实例。创建成功后停止；不要调用旧的 create_fem_model、run_project_script，也不要把 nested 当成不可编辑的单一 PART。',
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
    return { directory: (await sessions.acpGetSessionListItem(id)).workingDir,
      calls: content.filter((item) => item.type === 'toolRequest').map((item) => item.toolCall.value),
      responses: content.filter((item) => item.type === 'toolResponse').map((item) => item.toolResult.value) };
  }, sessionId);
  const create = report.calls.find((item) => String(item?.name || '').includes('create_cad_feature_graph'));
  assert.ok(create, '内部 Agent 没有调用 create_cad_feature_graph');
  const features = create.arguments?.model?.features || [];
  assert.equal(features.find((item) => item.id === 'nested')?.kind, 'compound');
  const response = report.responses.find((item) => item?.structuredContent?.mesh_manifest_file);
  assert.ok(response, '嵌套装配没有返回 mesh manifest');
  const meshPath = fs.readdirSync(path.join(report.directory, 'models'))
    .filter((name) => name.endsWith('.mesh.json'))
    .map((name) => path.join(report.directory, 'models', name))
    .find((candidate) => JSON.parse(fs.readFileSync(candidate, 'utf8')).element_blocks?.length);
  assert.ok(meshPath, '嵌套装配没有生成网格文件');
  const mesh = JSON.parse(fs.readFileSync(meshPath, 'utf8'));
  const assembly = mesh.abaqus_assembly;
  assert.deepEqual(new Set(assembly.parts.map((part) => part.source_feature)), new Set(['base', 'other']));
  assert.ok(!assembly.parts.some((part) => part.source_feature === 'nested'), '嵌套 compound 被错误暴露成单一 PART');
  assert.deepEqual(new Set(assembly.instances.map((item) => item.id)), new Set(['copy', 'base-identity', 'other-identity']));
  assert.ok(!assembly.instances.some((item) => item.id === 'unused'), 'result 依赖闭包外的实例泄漏到 assembly manifest');
  const partAssetRelative = response.structuredContent.part_asset_file
    || fs.readdirSync(path.join(report.directory, 'models')).find((name) => name.endsWith('.part.inp'));
  assert.ok(partAssetRelative, '嵌套装配没有生成 PART/ASSEMBLY 资产');
  const partText = fs.readFileSync(path.resolve(report.directory, response.structuredContent.part_asset_file || `models/${partAssetRelative}`), 'utf8');
  const basePart = partText.split('*PART, NAME=PARTICRAFT_PART_BASE')[1].split('*END PART')[0];
  const otherPart = partText.split('*PART, NAME=PARTICRAFT_PART_OTHER')[1].split('*END PART')[0];
  assert.match(basePart, /Named region: base_bottom/);
  assert.match(otherPart, /Named region: other_top/);
  assert.doesNotMatch(basePart, /Named region: other_top/);
  assert.doesNotMatch(otherPart, /Named region: base_bottom/);
  assert.equal(mesh.quality?.non_positive, 0);
  assert.ok(!report.calls.some((item) => item.name.endsWith('__create_fem_model') || item.name.endsWith('__run_project_script')),
    '内部 Agent 错误调用了旧兼容工具或脚本');
  const outputPath = path.resolve(__dirname, '../../artifacts/ai-cad-nested-assembly');
  fs.mkdirSync(outputPath, { recursive: true });
  fs.writeFileSync(path.join(outputPath, 'report.json'), JSON.stringify({ sessionId, directory: report.directory,
    assembly, quality: mesh.quality }, null, 2));
  console.log(JSON.stringify({ passed: true, sessionId, directory: report.directory,
    parts: assembly.parts.length, instances: assembly.instances.length }));
  await browser.close();
  browser = undefined;
})().catch((error) => { console.error(error); browser?.close().catch(() => {}); process.exitCode = 1; });
