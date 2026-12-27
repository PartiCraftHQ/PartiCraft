/* Actual Electron regression: closing sender must not close focused other chat. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const crypto = require('node:crypto');
const { chromium } = require('@playwright/test');

(async () => {
  const browser = await chromium.connectOverCDP('http://127.0.0.1:9222');
  try {
    const context = browser.contexts()[0];
    const source = context.pages().find((page) => page.url().startsWith('http://localhost:5173'));
    assert.ok(source);
    const describe = async () => Promise.all(context.pages().map(async (page) => {
      const session = await context.newCDPSession(page);
      const { targetInfo } = await session.send('Target.getTargetInfo');
      await session.detach();
      return { url: page.url(), title: await page.title(), targetId: targetInfo.targetId };
    }));
    const report = { startedAt: new Date().toISOString(), before: await describe() };
    async function openChat(from, name) {
      const next = context.waitForEvent('page');
      await from.evaluate(() => window.electron.createChatWindow({ viewType: 'chat' }));
      const page = await next;
      await page.waitForLoadState('domcontentloaded');
      await page.waitForFunction(() => Boolean(window.electron?.closeWindow));
      const marker = `feature-map-lifecycle-${name}-${crypto.randomUUID()}`;
      await page.evaluate((marker) => {
        const url = new URL(location.href);
        url.searchParams.set('qaWindow', marker);
        history.replaceState(null, '', url);
        document.title = `PartiCraft QA ${marker}`;
      }, marker);
      return { page, marker };
    }
    const old = await openChat(source, 'old');
    const next = await openChat(old.page, 'new');
    await next.page.bringToFront();
    report.beforeClose = await describe();
    report.oldMarker = old.marker;
    report.newMarker = next.marker;
    report.action = 'old.page.evaluate(() => window.electron.closeWindow()), with new.page focused';
    await old.page.evaluate(() => window.electron.closeWindow());
    await old.page.waitForEvent('close', { timeout: 10000 }).catch(() => {
      assert.equal(old.page.isClosed(), true);
    });
    await new Promise((resolve) => setTimeout(resolve, 1600));
    assert.equal(next.page.isClosed(), false, 'The focused new chat must survive closing the sender.');
    assert.equal(await next.page.evaluate(() => Boolean(window.electron?.projects)), true);
    report.after = await describe();
    report.passed = true;
    report.finishedAt = new Date().toISOString();
    const file = path.resolve(__dirname, '../../artifacts/native-modeling-efficiency/deepseek-thinking/close-window-live-regression.json');
    fs.mkdirSync(path.dirname(file), { recursive: true });
    fs.writeFileSync(file, JSON.stringify(report, null, 2));
    console.log(JSON.stringify({ passed: true, oldClosed: old.page.isClosed(), newSurvived: !next.page.isClosed(), marker: next.marker, file }));
  } finally {
    await browser.close();
  }
})().catch((error) => { console.error(error); process.exitCode = 1; });
