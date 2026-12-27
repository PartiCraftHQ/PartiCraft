/* Real internal-Agent acceptance for coordinate-system based sketch modeling. */
const { chromium } = require('@playwright/test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const prompt = [
  '请只做 Abaqus 局部坐标系回归，不提交求解，不调用 MPM/YAML 脚本工具。',
  '选择 Abaqus 2024，调用 create_cad_feature_graph 创建标题“局部坐标系回归”：使用 coordinate_systems=[{id:"local",origin:[0.1,0.2,0],x_axis:[0,1,0],y_axis:[0,0,1]}]；profile 使用 kind=sketch、parameters={frame:"local",closed:true,geometry:[四条线段，局部坐标形成 0.1×0.1 闭合矩形]}；solid 使用 kind=extrude、input="profile"、parameters={direction:[0.2,0,0]}；result=solid，mesh_size=0.05。',
  '必须让草图真正按 local 坐标系定位后再沿全局 x 方向拉伸，不能把坐标系删掉、改成全局草图或用盒子替代；创建成功后立即停止。',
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
  const create = report.calls.find((item) => String(item?.name || '').endsWith('__create_cad_feature_graph'));
  assert.ok(create, '内部 Agent 没有调用 create_cad_feature_graph');
  const model = create.arguments?.model;
  const frames = model?.coordinate_systems || model?.frames;
  assert.equal(frames?.[0]?.id, 'local');
  assert.deepEqual(frames?.[0]?.x_axis, [0, 1, 0]);
  assert.deepEqual(frames?.[0]?.y_axis, [0, 0, 1]);
  assert.equal(model?.features?.find((item) => item.id === 'profile')?.parameters?.frame, 'local');
  assert.equal(model?.features?.find((item) => item.id === 'solid')?.kind, 'extrude');
  const response = report.responses.find((item) => item?.structuredContent?.mesh_manifest_file);
  assert.ok(response, '局部坐标系模型没有返回 mesh manifest');
  const meshPath = fs.readdirSync(path.join(report.directory, 'models'))
    .filter((name) => name.endsWith('.mesh.json'))
    .map((candidate) => path.join(report.directory, 'models', candidate))
    .find((candidate) => fs.readFileSync(candidate, 'utf8').includes('solid'));
  assert.ok(meshPath, '网格清单没有记录 solid');
  const mesh = JSON.parse(fs.readFileSync(meshPath, 'utf8'));
  assert.ok((mesh.feature_entities.solid || []).some((item) => item.dimension === 3), '局部坐标系草图没有生成实体体');
  assert.equal(mesh.quality?.non_positive, 0);
  assert.ok(!report.calls.some((item) => item.name.endsWith('__create_fem_model') || item.name.endsWith('__run_project_script')),
    '内部 Agent 错误调用了旧兼容工具或脚本');
  const outputPath = path.resolve(__dirname, '../../artifacts/ai-cad-coordinate-system');
  fs.mkdirSync(outputPath, { recursive: true });
  fs.writeFileSync(path.join(outputPath, 'report.json'), JSON.stringify({ sessionId, directory: report.directory,
    frames, profileFrame: model.features.find((item) => item.id === 'profile')?.parameters?.frame,
    quality: mesh.quality }, null, 2));
  console.log(JSON.stringify({ passed: true, sessionId, directory: report.directory,
    frameId: frames[0].id, solidEntities: mesh.feature_entities.solid.filter((item) => item.dimension === 3).length,
    nonPositive: mesh.quality?.non_positive }));
  await browser.close();
  browser = undefined;
})().catch((error) => { console.error(error); browser?.close().catch(() => {}); process.exitCode = 1; });
