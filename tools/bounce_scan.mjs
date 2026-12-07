// Nov 24 2026 (Rodney t1169u "watch bounces"): read hard-bounce notices from Gmail in the signed-in agent-parallel
// headless profile (bp_browser.withProfileTab: one background tab, no OS input, Rodney's Chrome untouched).
// Read-only. stdout: {"ok":true,"rows":[{"thread_id","subject","snippet","date"}]}
import { withProfileTab } from '/Users/exampleowner/agent-queue/tools/bp_browser.mjs';
const q = process.argv[2] || 'from:mailer-daemon subject:"Delivery Status Notification (Failure)" newer_than:4d';
const run = async () => withProfileTab('mail.google.com', async ({ page }) => {
  await page.setViewportSize({ width: 1500, height: 1000 });
  let state = 'wait';
  for (let attempt = 0; attempt < 3 && state === 'wait'; attempt++) {
    if (attempt === 2) { await page.goto('https://mail.google.com/mail/u/0/#inbox', { waitUntil: 'domcontentloaded', timeout: 45000 }); await page.waitForTimeout(1500); }
    await page.goto('https://mail.google.com/mail/u/0/#search/' + encodeURIComponent(q), { waitUntil: 'domcontentloaded', timeout: 45000 });
    if (attempt === 1) await page.reload({ waitUntil: 'domcontentloaded', timeout: 45000 });
    for (let i = 0; i < 50 && state === 'wait'; i++) {
      await page.waitForTimeout(800);
      state = await page.evaluate(() => {
        const main = document.querySelector('div[role=main]');
        if (!location.hash.startsWith('#search/') || !main) return 'wait';
        if (/No messages matched your search/i.test(main.innerText || '')) return 'empty';
        return main.querySelectorAll('tr.zA').length ? 'rows' : 'wait';
      });
    }
  }
  if (state === 'empty') return { ok: true, rows: [] };
  if (state !== 'rows') return { ok: false, error: 'gmail search did not load' };
  const rows = await page.evaluate(() => [...document.querySelectorAll('div[role=main] tr.zA')].map(tr => {
    const idEl = tr.querySelector('[data-legacy-thread-id]');
    const sn = tr.querySelector('.y2'); const subj = tr.querySelector('.bog'); const dt = tr.querySelector('td.xW span[title], td.xW span');
    return { thread_id: idEl ? idEl.getAttribute('data-legacy-thread-id') : '', subject: subj ? subj.textContent.trim() : '',
             snippet: sn ? sn.textContent.trim().slice(0, 400) : '', date: dt ? (dt.getAttribute('title') || dt.textContent || '').trim() : '' };
  }).filter(r => r.thread_id));
  return { ok: true, rows };
}, { timeoutMs: 45000, lockWaitMs: 300000 });
run().then(r => { console.log(JSON.stringify(r)); process.exit(0); }).catch(e => { console.log(JSON.stringify({ ok: false, error: String(e.message || e).slice(0, 200) })); process.exit(0); });
