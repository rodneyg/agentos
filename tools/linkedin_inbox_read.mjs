// COS-270 (Dec 3 2026): headless LinkedIn inbox enumerator. Runs in the signed-in agent-parallel
// Chrome for Testing profile via bp_browser.withProfileTab (background tab, own site lock). It never
// uses the screen lane, so it does not yield on Rodney's keyboard/mouse input and does not depend on
// the visible Chrome app (which gets force-quit during meetings). READ ONLY: it never types or sends.
// Output: one JSON object on stdout:
//   {ok, signed_in, url, read_at, threads:[{name,time,snippet,mine,sys,headline?,thread_url?,msgs?}], error?}
// Usage: node linkedin_inbox_read.mjs [--max 40] [--open 15]
const { withProfileTab } = await import(process.env.HOME + '/agent-queue/tools/bp_browser.mjs');
const arg = (k, d) => { const i = process.argv.indexOf(k); return i > 0 ? Number(process.argv[i + 1]) : d; };
const MAX = arg('--max', 40), OPEN = arg('--open', 15);
const out = { ok: false, signed_in: false, url: '', read_at: new Date().toISOString(), threads: [] };
try {
  await withProfileTab('linkedin.com', async ({ page }) => {
    await page.goto('https://www.linkedin.com/messaging/', { waitUntil: 'domcontentloaded', timeout: 120000 });
    out.url = page.url();
    if (/\/(login|uas|checkpoint|authwall)/.test(out.url)) { out.error = 'auth-wall'; return; }
    await page.waitForSelector('li.msg-conversation-listitem', { timeout: 120000, state: 'attached' });
    out.signed_in = true;
    // COS-comms-coverage (Dec 4 2026): under load the conversation list renders lazily and the old single
    // 2.5 s wait truncated reads to 4-7 threads (18:06, 18:37, 19:39 ET). Wait for the list to stop growing.
    { let prev = -1; for (let k = 0; k < 8; k++) { const c = await page.locator('li.msg-conversation-listitem').count(); if (c === prev && c >= 10) break; prev = c; await page.waitForTimeout(2500); } }
    const seen = new Set(); let opened = 0;
    for (let i = 0; i < MAX; i++) {
     try {
      const items = page.locator('li.msg-conversation-listitem');
      if (i >= await items.count()) { let grew = false; for (let r = 0; r < 4 && !grew; r++) { await items.last().scrollIntoViewIfNeeded(); await page.waitForTimeout(3000); grew = i < await items.count(); } if (!grew) break; }
      const it = items.nth(i); await it.scrollIntoViewIfNeeded(); await page.waitForTimeout(300);
      const meta = await it.evaluate(e => ({
        name: (e.querySelector('.msg-conversation-listitem__participant-names')?.innerText || '').trim(),
        time: (e.querySelector('.msg-conversation-listitem__time-stamp')?.innerText || '').trim(),
        snippet: (e.querySelector('.msg-conversation-card__message-snippet, .msg-conversation-listitem__message-snippet')?.innerText || '').trim().replace(/\s+/g, ' ').slice(0, 240),
      }));
      if (!meta.name || seen.has(meta.name)) continue; seen.add(meta.name);
      meta.mine = /^You:/.test(meta.snippet);
      meta.sys = /LinkedIn|Sponsored|a puzzle by/i.test(meta.name) || /^(LinkedIn Offer|Sponsored)/i.test(meta.snippet);
      // COS-270 fp fix: a preview without a 'Name:' sender prefix (InMail subject line) or a deleted-message
      // preview does not say who spoke last, so always open it regardless of the --open budget.
      const first = (meta.name.split(/[\s,]+/)[0] || '').replace(/[^\p{L}'-]/gu, '');
      meta.ambiguous = !meta.mine && !meta.sys && (!meta.snippet || /message has been deleted/i.test(meta.snippet) || !(first && meta.snippet.startsWith(first)));
      if (!meta.mine && !meta.sys && (opened < OPEN || meta.ambiguous)) {
        opened++;
        await it.locator('a, .msg-conversation-listitem__link').first().click({ timeout: 10000 }).catch(() => {});
        await page.waitForTimeout(3000);
        Object.assign(meta, await page.evaluate(() => {
          const headline = (document.querySelector('.msg-entity-lockup__entity-info, .msg-entity-lockup__subtitle')?.innerText || '').trim().replace(/\s+/g, ' ').slice(0, 240);
          const msgs = []; let sender = null, day = null;
          for (const li of document.querySelectorAll('li.msg-s-message-list__event')) {
            const d = li.querySelector('.msg-s-message-list__time-heading'); if (d) day = d.innerText.trim();
            const s = li.querySelector('.msg-s-message-group__name'); if (s) sender = s.innerText.trim();
            const t = li.querySelector('.msg-s-message-group__timestamp');
            const b = li.querySelector('.msg-s-event-listitem__body'); if (!b) continue;
            msgs.push({ day, at: t ? t.innerText.trim() : '', sender, text: b.innerText.trim().replace(/\s+/g, ' ').slice(0, 800) });
          }
          return { headline, thread_url: location.href, msgs: msgs.slice(-8) };
        }));
      }
      out.threads.push(meta);
     } catch (e) { out.item_errors = (out.item_errors || 0) + 1; if (out.item_errors > 8) break; }
    }
    out.ok = out.threads.length > 0;
    if (!out.ok) out.error = 'zero-threads';
  }, { timeoutMs: 60000, lockWaitMs: 300000 });
} catch (e) { out.error = String(e && e.message || e).slice(0, 300); }
console.log(JSON.stringify(out));
process.exit(0);
