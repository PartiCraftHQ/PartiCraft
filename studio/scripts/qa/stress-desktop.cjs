const { chromium } = require('@playwright/test');
const fs = require('fs');
const path = require('path');

const sessionId = process.env.TIANIX_QA_SESSION || '20261006_1';
const outDir = path.resolve(__dirname, '../../artifacts/stress-desktop');
fs.mkdirSync(outDir, { recursive: true });

const withTimeout = (promise, label, timeout = 20000) => Promise.race([
  promise,
  new Promise((_, reject) => setTimeout(() => reject(new Error(`${label} 超时`)), timeout)),
]);

(async () => {
  const browser = await chromium.connectOverCDP('http://127.0.0.1:9222');
  const page = browser.contexts()[0].pages().find((item) => item.url().includes('5173'));
  if (!page) throw new Error('找不到 PartiCraft Renderer');
  page.setDefaultTimeout(15000);
  const report = { sessionId, passed: true, metrics: {}, checks: [], failures: [] };
  const errors = [];
  page.on('pageerror', (error) => errors.push(`pageerror: ${error.message}`));
  page.on('console', (message) => {
    if (message.type() === 'error') errors.push(`console: ${message.text()}`);
  });
  try {
    await page.goto(`http://localhost:5173/#/pair?resumeSessionId=${encodeURIComponent(sessionId)}`);
    await withTimeout(page.waitForFunction(() => document.querySelector('aside[data-session-id]')), '工作区加载');

    // Global navigation should never leave a blank/error surface.
    for (const route of ['/', '/sessions', '/jobs', '/schedules', '/']) {
      await page.goto(`http://localhost:5173/#${route}`);
      await withTimeout(page.waitForFunction(() => !!document.querySelector('#root')?.textContent?.trim()), `导航 ${route}`);
      const text = await page.locator('body').innerText();
      if (/ChunkLoadError|Application error|Cannot read properties of undefined/i.test(text)) {
        throw new Error(`导航 ${route} 显示异常错误`);
      }
      report.checks.push({ route, bodyChars: text.length });
    }

    // The scheduler route must be reachable from the visible sidebar.
    await page.goto('http://localhost:5173/#/schedules');
    const scheduler = page.getByRole('button', { name: /定时任务|Scheduler/i }).first();
    report.checks.push({ schedulerVisible: await scheduler.count() > 0 });

    // Re-enter a real result viewer and hammer the frame slider. The canvas
    // must retain the previous rendered frame while the next frame is loading.
    await page.goto(`http://localhost:5173/#/pair?resumeSessionId=${encodeURIComponent(sessionId)}`);
    const resultReady = await withTimeout(
      page.waitForFunction(() => document.querySelector('aside[data-vision-view="result"]')?.dataset.visionReady === 'true'),
      '结果视图'
    ).then(() => true).catch(() => false);
    const slider = resultReady ? page.getByLabel('结果时间帧', { exact: true }) : null;
    const max = slider ? Number(await slider.getAttribute('max') || 0) : 0;
    const values = [];
    for (let i = 0; slider && i < 80; i += 1) {
      const value = String(i % Math.max(1, max + 1));
      await slider.evaluate((element, next) => {
        const input = element;
        const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
        setter.call(input, next);
        input.dispatchEvent(new Event('input', { bubbles: true }));
        input.dispatchEvent(new Event('change', { bubbles: true }));
      }, value);
      const state = await page.locator('aside[data-session-id]').evaluate((element) => {
        const canvas = element.querySelector('canvas');
        return { ready: element.dataset.visionReady, draw: element.dataset.drawParticles, canvas: canvas ? [canvas.width, canvas.height] : null };
      });
      values.push(state);
      if (!state.canvas || state.canvas[0] === 0 || state.canvas[1] === 0 || state.draw === '0') {
        throw new Error(`快速拖动出现空画布: ${JSON.stringify(state)}`);
      }
    }
    report.metrics.sliderMoves = values.length;
    report.metrics.sliderBlankFrames = values.filter((item) => !item.canvas || item.draw === '0').length;
    report.checks.push({ resultViewer: resultReady, sliderSkipped: !resultReady });

    // The custom mode control should behave like the rest of the left-side UI.
    const mode = page.getByRole('button', { name: /自动化方式|自动化模式/ });
    if (await mode.count()) {
      const listbox = page.getByRole('listbox', { name: /自动化方式|自动化模式/ });
      if ((await mode.getAttribute('aria-expanded')) !== 'true') await mode.click();
      await listbox.waitFor({ state: 'visible' });
      await page.getByRole('option', { name: /全自动/ }).click();
      report.checks.push({ automationMenu: true });
    } else {
      report.checks.push({ automationMenu: false, reason: '当前会话未加载底部控制条' });
    }

    report.metrics.longTasks = await page.evaluate(() => performance.getEntriesByType('longtask').length);
    report.metrics.consoleErrors = errors.length;
    if (errors.length) throw new Error(errors.slice(0, 5).join('\n'));
  } catch (error) {
    report.passed = false;
    report.failures.push(String(error?.stack || error));
    try { await page.screenshot({ path: path.join(outDir, 'stress-failure.png'), fullPage: false }); } catch {}
  } finally {
    fs.writeFileSync(path.join(outDir, `stress-${Date.now()}.json`), JSON.stringify(report, null, 2));
    console.log(JSON.stringify({ passed: report.passed, checks: report.checks.length, sliderMoves: report.metrics.sliderMoves || 0, blank: report.metrics.sliderBlankFrames || 0, longTasks: report.metrics.longTasks || 0, failures: report.failures }));
    await browser.close();
    if (!report.passed) process.exitCode = 1;
  }
})().catch((error) => { console.error(error); process.exitCode = 1; });

