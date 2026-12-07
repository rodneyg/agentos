// Zero-AI Google Doc creator for the Mini (Mini Ops overnight preflight, Nov 27 2026). No Codex, no Grok.
// Step 1 opens docs.google.com/document/create?title=... in the signed-in agent-parallel headless profile
// (bp_browser.withProfileTab: its own background tab, never Rodney's Chrome, no OS input, no clipboard).
// Step 2 reuses docs_code_writer.runOps (the existing Codex-free append with export read-back) for the body.
// stdin: {"title": "...", "text": "..."}
// stdout: {"ok": bool, "url": "...", "id": "...", "detail": "..."}; exit 0 only when the body read back.
import { withProfileTab } from '/Users/exampleowner/agent-queue/tools/bp_browser.mjs';
import { runOps } from '/Users/exampleowner/agent-queue/tools/docs_code_writer.mjs';

let input = '';
for await (const c of process.stdin) input += c;
const job = JSON.parse(input || '{}');
const title = String(job.title || 'Untitled report');
const text = String(job.text || '');
const html = String(job.html || '');
const out = { ok: false, url: '', id: '', detail: '' };
const sleep = ms => new Promise(r => setTimeout(r, ms));
try {
  await withProfileTab('docs.google.com', async ({ page }) => {
    await page.goto(`https://docs.google.com/document/create?title=${encodeURIComponent(title)}`, { waitUntil: 'domcontentloaded', timeout: 60000 });
    for (let i = 0; i < 120 && !/\/document\/d\/[^/]+/.test(page.url()); i++) await sleep(500);
    if (/accounts\.google/.test(page.url())) throw new Error('google sign-in required in agent profile');
    const m = page.url().match(/\/document\/d\/([^/?#]+)/);
    if (!m) throw new Error('no doc id after create');
    out.id = m[1];
    out.url = `https://docs.google.com/document/d/${out.id}/edit`;
    await page.waitForSelector('.kix-appview-editor', { timeout: 60000 }).catch(() => {});
    await sleep(3000); // let the new Doc save its title before the tab closes
  }, { timeoutMs: 60000, lockWaitMs: 600000 });
  if (text) {
    const op = { id: 'body', document_id: out.id, text, replace: !!html };
    if (html) op.html = html;
    const res = await runOps([op]);
    const r = (res.results || [])[0] || {};
    out.ok = !!r.ok;
    out.detail = `create ok; body: ${r.detail || res.error || 'no result'}`;
  } else {
    out.ok = true; out.detail = 'created (empty body requested)';
  }
} catch (e) {
  out.detail = `${e && e.message ? e.message : e}`.slice(0, 300);
}
process.stdout.write(JSON.stringify(out) + '\n');
process.exit(out.ok ? 0 : 1);
