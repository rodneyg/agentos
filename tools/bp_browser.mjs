// Isolated headless browser for the browser-parallel lane (added Nov 19 2026, t772u).
// Launches chrome-headless-shell (NOT the Google Chrome app, so AppleScript "Google Chrome",
// Rodney's windows and the screen lane are never involved) with a fresh throwaway profile and
// its own CDP port, then connects Playwright over CDP. No OS mouse/keyboard events, no windows.
// Usage in a job:  import { withIsolatedBrowser } from `${process.env.HOME}/agent-queue/tools/bp_browser.mjs`;
//                  await withIsolatedBrowser(taskDir, async ({ page, context }) => { ... });
// CLI smoke:       node ~/agent-queue/tools/bp_browser.mjs --smoke <dir>
import { spawn } from 'node:child_process';
import { existsSync, mkdtempSync, readFileSync, rmSync, mkdirSync } from 'node:fs';
import { join } from 'node:path';
import { createRequire } from 'node:module';
const HOME = process.env.HOME;
const require = createRequire(`${HOME}/playwright-flows/`);
const { chromium } = require('playwright-core');
export const SHELL = `${HOME}/playwright-flows/browsers/chromium_headless_shell-1255/chrome-headless-shell-mac-arm64/chrome-headless-shell`;
export async function withIsolatedBrowser(taskDir, fn, { timeoutMs = 15000 } = {}) {
  const root = join(taskDir, '.bp'); mkdirSync(root, { recursive: true });
  const prof = mkdtempSync(join(root, 'profile-'));
  const proc = spawn(SHELL, [`--user-data-dir=${prof}`, '--remote-debugging-port=0', '--no-first-run', '--use-mock-keychain', '--password-store=basic', 'about:blank'], { stdio: 'ignore' });
  let port; for (let i = 0; i < 150 && !port; i++) { await new Promise(r => setTimeout(r, 100)); const f = join(prof, 'DevToolsActivePort'); if (existsSync(f)) port = readFileSync(f, 'utf8').split('\n')[0]; }
  if (!port) { proc.kill('SIGKILL'); throw new Error('headless shell did not open a CDP port'); }
  let browser;
  try {
    browser = await chromium.connectOverCDP(`http://127.0.0.1:${port}`);
    const context = browser.contexts()[0]; const page = await context.newPage(); page.setDefaultTimeout(timeoutMs);
    return await fn({ browser, context, page, profileDir: prof, cdpPort: port });
  } finally {
    await browser?.close().catch(() => {}); proc.kill('SIGTERM');
    setTimeout(() => { try { proc.kill('SIGKILL'); } catch {} }, 2000).unref();
  }
}
if (process.argv[2] === '--smoke') {
  const dir = process.argv[3] || mkdtempSync('/tmp/bp-smoke-');
  const t = await withIsolatedBrowser(dir, async ({ page }) => { await page.goto('https://example.com'); return page.title(); });
  console.log(t === 'Example Domain' ? 'SMOKE PASS' : `SMOKE FAIL ${t}`); process.exit(t === 'Example Domain' ? 0 : 1);
}

// ---- Signed-in profile (PROFILE=agent-parallel), added Nov 19 2026 6:25 PM ET ----
// Attaches over CDP to ~/agent-queue/profiles/agent-parallel (Chrome for Testing, port in
// profiles/agent-parallel.port). Starts it headless if it is not running. Each job takes a per-site
// lock (bp-slots/site-<name>), opens ONE background tab of its own, and closes only that tab.
// Never touches other tabs, never closes the browser, never reads or exports cookies.
import { execFileSync } from 'node:child_process';
const PROFILES = `${HOME}/agent-queue/profiles`;
async function cdpUp(port) { try { const r = await fetch(`http://127.0.0.1:${port}/json/version`); return r.ok; } catch { return false; } }
// t1919u: a page whose renderer stops answering CDP (seen Dec 2: a leftover
// calendar.google.com tab) makes connectOverCDP hang for every job. Probe each
// page target with Runtime.evaluate; close only targets that do not answer.
export async function closeWedgedTargets(port, { probeMs = 6000 } = {}) {
  const closed = [];
  let list = [];
  try { list = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json(); } catch { return closed; }
  for (const t of list) {
    if (t.type !== 'page' || !t.webSocketDebuggerUrl) continue;
    const ok = await new Promise((resolve) => {
      let done = false; const fin = (v) => { if (!done) { done = true; try { ws.close(); } catch {} resolve(v); } };
      let ws; try { ws = new WebSocket(t.webSocketDebuggerUrl); } catch { return resolve(true); }
      const timer = setTimeout(() => fin(false), probeMs);
      ws.onopen = () => ws.send(JSON.stringify({ id: 1, method: 'Runtime.evaluate', params: { expression: '1' } }));
      ws.onmessage = (ev) => { try { if (JSON.parse(String(ev.data)).id === 1) { clearTimeout(timer); fin(true); } } catch {} };
      ws.onerror = () => { clearTimeout(timer); fin(true); };
    });
    if (!ok) {
      try { await fetch(`http://127.0.0.1:${port}/json/close/${t.id}`); closed.push(t.url.slice(0, 120)); } catch {}
    }
  }
  if (closed.length) {
    try { (await import('node:fs')).appendFileSync(`${HOME}/agent-queue/events.log`, `${new Date().toISOString()}\tcdp-unwedge\tclosed ${closed.length} unresponsive tab(s): ${closed.join(' | ')}\n`); } catch {}
  }
  return closed;
}
async function connectCdpResilient(port) {
  try { return await chromium.connectOverCDP(`http://127.0.0.1:${port}`, { timeout: 30000 }); }
  catch (e) {
    if (!/Timeout/i.test(String(e))) throw e;
    await closeWedgedTargets(port);
    return await chromium.connectOverCDP(`http://127.0.0.1:${port}`, { timeout: 45000 });
  }
}
async function siteLock(site, waitMs) {
  const d = `${HOME}/agent-queue/bp-slots/site-${site.replace(/[^a-z0-9.-]/gi, '_')}`; const t0 = Date.now();
  for (;;) {
    try { mkdirSync(d); (await import('node:fs')).writeFileSync(`${d}/pid`, String(process.pid)); return () => { try { rmSync(d, { recursive: true }); } catch {} }; }
    catch { try { const pid = Number(readFileSync(`${d}/pid`, 'utf8')); process.kill(pid, 0); } catch { try { rmSync(d, { recursive: true }); } catch {} continue; } }
    if (Date.now() - t0 > waitMs) throw new Error(`site lock busy: ${site}`);
    await new Promise(r => setTimeout(r, 1000));
  }
}
function isSendwindowSendCaller() {
  const stack = new Error().stack || '';
  return /gmail_web_send\.mjs/.test(stack);
}
function inSendwindowQuiet() {
  try {
    execFileSync('/usr/bin/python3', [`${HOME}/agent-queue/tools/sendwindow_quiet.py`, '--in-window'], {
      timeout: 8000,
      stdio: ['ignore', 'pipe', 'ignore'],
    });
    return true;
  } catch (e) {
    if (e && e.status === 1) return false;
    return false;
  }
}
export async function withProfileTab(site, fn, { profile = 'agent-parallel', timeoutMs = 20000, lockWaitMs = 600000 } = {}) {
  if (profile !== 'agent-parallel') throw new Error('unknown profile');
  // Mon Nov 30 5:45-7:30 ET: hold heavy non-send lanes off the shared send browser.
  // Send jobs (gmail_web_send.mjs) are allowed through. Auto-reverts after 7:30.
  if (inSendwindowQuiet() && !isSendwindowSendCaller()) {
    throw new Error('sendwindow quiet: non-send profile tab held until 7:30 AM ET');
  }
  const port = readFileSync(`${PROFILES}/agent-parallel.port`, 'utf8').trim();
  if (!(await cdpUp(port))) { execFileSync('/bin/bash', [`${PROFILES}/agent-parallel.sh`, 'headless']); for (let i = 0; i < 100 && !(await cdpUp(port)); i++) await new Promise(r => setTimeout(r, 200)); }
  const unlock = await siteLock(site, lockWaitMs);
  let cdp, targetId;
  try {
    const browser = await connectCdpResilient(port);
    const context = browser.contexts()[0];
    cdp = await browser.newBrowserCDPSession();
    ({ targetId } = await cdp.send('Target.createTarget', { url: 'about:blank', background: true }));
    // Find OUR tab by targetId (other jobs create tabs at the same time).
    let page;
    for (let i = 0; i < 100 && !page; i++) {
      for (const p of context.pages()) {
        try { const s = await context.newCDPSession(p); const { targetInfo } = await s.send('Target.getTargetInfo'); await s.detach(); if (targetInfo.targetId === targetId) { page = p; break; } } catch {}
      }
      if (!page) await new Promise(r => setTimeout(r, 100));
    }
    if (!page) throw new Error('own tab not found');
    page.setDefaultTimeout(timeoutMs);
    return await fn({ page, context });
  } finally {
    if (cdp && targetId) await cdp.send('Target.closeTarget', { targetId }).catch(() => {});
    unlock();
  }
}
