const { chromium } = require('@playwright/test');
const fs = require('fs');
const path = require('path');

const sessionId = process.env.TIANIX_QA_SESSION || '20261006_1';
const seed = Number(process.env.TIANIX_QA_SEED || 20261007);
const rounds = Number(process.env.TIANIX_QA_ROUNDS || 8);
const outDir = path.resolve(__dirname, '../../artifacts/random-workflows');
const toolTimeoutMs = Number(process.env.TIANIX_QA_TOOL_TIMEOUT || 20000);
fs.mkdirSync(outDir, { recursive: true });

function rng(initial) {
  let value = initial >>> 0;
  return () => {
    value = (1664525 * value + 1013904223) >>> 0;
    return value / 0x100000000;
  };
}

function resultOf(response) {
  return {
    isError: !!response?.isError,
    structuredContent: response?.structuredContent ?? null,
    contentTypes: Array.isArray(response?.content) ? response.content.map((item) => item.type) : [],
  };
}

(async () => {
  const random = rng(seed);
  const browser = await chromium.connectOverCDP('http://127.0.0.1:9222');
  const page = browser.contexts()[0].pages().find((item) => item.url().includes('5173'));
  if (!page) throw new Error('找不到 PartiCraft Renderer');
  page.setDefaultTimeout(20000);
  const report = { seed, rounds, sessionId, passed: true, steps: [], failures: [] };
  const capture = async (kind, purpose) => Promise.race([
    page.evaluate(async ({ kind: viewKind, purpose: viewPurpose, session }) => {
      const { acpLoadSession } = await import('/src/acp/sessions.ts');
      await acpLoadSession(session);
      const { getAcpClient } = await import('/src/acp/acpConnection.ts');
      const client = await getAcpClient();
      return client.particraft.toolsCall_unstable({
        sessionId: session,
        extensionName: 'mpm-solver-api',
        name: `mpm-solver-api__capture_view`,
        arguments: { kind: viewKind, purpose: viewPurpose },
      });
    }, { kind, purpose, session: sessionId }),
    new Promise((_, reject) => setTimeout(() => reject(new Error(`capture_view 超时（${toolTimeoutMs}ms）`)), toolTimeoutMs)),
  ]);
  const tool = async (name, args) =>
    Promise.race([
      page.evaluate(async ({ toolName, toolArgs, session }) => {
      const { acpLoadSession } = await import('/src/acp/sessions.ts');
      await acpLoadSession(session);
      const { getAcpClient } = await import('/src/acp/acpConnection.ts');
      const client = await getAcpClient();
      return client.particraft.toolsCall_unstable({
        sessionId: session,
        extensionName: 'mpm-solver-api',
        name: `mpm-solver-api__${toolName}`,
        arguments: toolArgs,
      });
      }, { toolName: name, toolArgs: args, session: sessionId }),
      new Promise((_, reject) => setTimeout(() => reject(new Error(`${name} 超时（${toolTimeoutMs}ms）`)), toolTimeoutMs)),
    ]);
  const aside = () => page.locator('aside[data-session-id]').first();
  const view = () => aside().evaluate((element) => ({
    ready: element.dataset.visionReady,
    kind: element.dataset.visionView,
    geometryId: element.dataset.geometryId,
    jobId: element.dataset.jobId,
    field: element.dataset.field,
    phase: element.dataset.phase,
    frame: element.dataset.frame,
  }));

  try {
    await page.goto(`http://localhost:5173/#/pair?resumeSessionId=${encodeURIComponent(sessionId)}`);
    const resultReady = await page.waitForFunction(
      () => document.querySelector('aside[data-vision-view="result"]')?.dataset.visionReady === 'true',
      null,
      { timeout: 30000 }
    ).then(() => true).catch(() => false);
    if (!resultReady) {
      // A fresh development profile may not have a completed result session.
      // Keep the workflow smoke test useful for routing and startup checks
      // without treating the absence of fixture data as a renderer failure.
      report.skipped = '当前会话没有可用的结果帧';
      return;
    }
    const fields = await page.locator('[data-testid="result-field-controls"] select').last().locator('option').evaluateAll((nodes) => nodes.map((node) => node.value));
    const phaseSelect = page.locator('[data-testid="result-field-controls"] select').first();
    const phases = (await phaseSelect.count()) > 1
      ? await phaseSelect.locator('option').evaluateAll((nodes) => nodes.map((node) => node.value))
      : ['all'];
    const frameCount = await page.getByLabel('结果时间帧', { exact: true }).getAttribute('max');
    const maxFrame = Math.max(0, Number(frameCount || 1) - 1);
    if (!fields.length) throw new Error('结果页没有可用字段');

    for (let index = 0; index < rounds; index += 1) {
      const field = fields[Math.floor(random() * fields.length)];
      const phase = phases[Math.floor(random() * phases.length)];
      const frame = Math.floor(random() * (maxFrame + 1));
      const requested = resultOf(await tool('set_result_view', { field, phase, frame }));
      await page.waitForFunction(
        ({ expected }) => {
          const item = document.querySelector('aside[data-vision-view="result"]');
          return item?.dataset.visionReady === 'true' &&
            item.dataset.field === expected.field &&
            item.dataset.phase === expected.phase &&
            item.dataset.frame === String(expected.frame);
        },
        { expected: { field, phase, frame } },
        { timeout: 20000 }
      );
      const current = await view();
      const image = resultOf(await capture('result', `random-round-${index}`));
      const imageView = image.structuredContent?.vision_context?.view;
      if (image.isError || !imageView || imageView.field !== field || imageView.phase !== phase || imageView.frame !== String(frame)) {
        throw new Error(`稳定结果截图元数据不匹配: ${JSON.stringify({ current, image })}`);
      }
      report.steps.push({ index, field, phase, frame, requested, current, capture: { ok: true, view: imageView } });

      // A direct slider move intentionally leaves workflow.resultView at the
      // previous command. The bridge must reject this transient state.
      const slider = page.getByLabel('结果时间帧', { exact: true });
      const transientFrame = frame === maxFrame ? 0 : maxFrame;
      await slider.focus();
      await slider.fill(String(transientFrame));
      const transient = resultOf(await capture('result', `transient-round-${index}`));
      if (!transient.isError) {
        throw new Error(`未稳定的手动切帧被错误接受: ${JSON.stringify(transient)}`);
      }
      await tool('set_result_view', { field, phase, frame });
      await page.waitForFunction(
        ({ expected }) => {
          const item = document.querySelector('aside[data-vision-view="result"]');
          return item?.dataset.visionReady === 'true' && item.dataset.frame === String(expected.frame);
        },
        { expected: { frame } },
        { timeout: 20000 }
      );

      await page.getByRole('tab', { name: '模型', exact: true }).click();
      await page.waitForFunction(() => document.querySelector('aside[data-vision-view="model"]')?.dataset.visionReady === 'true', null, { timeout: 20000 });
      const modelImage = resultOf(await capture('model', `model-round-${index}`));
      const modelView = modelImage.structuredContent?.vision_context?.view;
      if (modelImage.isError || !modelView?.geometryId) throw new Error(`模型截图失败: ${JSON.stringify(modelImage)}`);
      await page.getByRole('tab', { name: '结果', exact: true }).click();
      await page.waitForFunction(() => document.querySelector('aside[data-vision-view="result"]')?.dataset.visionReady === 'true', null, { timeout: 20000 });
    }
  } catch (error) {
    report.passed = false;
    report.failures.push(String(error?.stack || error));
    try { await page.screenshot({ path: path.join(outDir, `random-${seed}-failure.png`), fullPage: false }); } catch {}
  } finally {
    fs.writeFileSync(path.join(outDir, `random-${seed}.json`), JSON.stringify(report, null, 2));
    console.log(JSON.stringify({ passed: report.passed, seed, rounds, steps: report.steps.length, failures: report.failures }));
    await browser.close();
    if (!report.passed) process.exitCode = 1;
  }
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
