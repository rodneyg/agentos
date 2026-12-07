// Codex-free Gmail sender/reader (COS-42, Nov 22 2026). Uses the signed-in agent-parallel headless profile
// (bp_browser.withProfileTab: one background tab, no OS input, no clipboard, Rodney's Chrome untouched).
// Never writes copy: it sends exactly the subject/body it is given.
// optional "attachments":["/abs/path.pdf"] on send (t1463s7424): attached before Send; any failure sends nothing.
// stdin JSON: {"mode":"sent-search","to":"contact-1022b0c3@example.com","subject":"optional"}                      -> {ok,rows:[{id,subject,date}]}
//             {"mode":"send","to":..,"subject":..,"body":..,"dry_run":false}                   -> {ok,sent,id,thread_id,subject}
// Send: opens the compose view with to/subject/body prefilled, verifies the fields, clicks Send, then finds
// the message in Sent (in:sent to:ADDR) and reads its thread id (data-legacy-thread-id = API id).
import { withProfileTab } from '~/agent-queue/tools/bp_browser.mjs';

const enc = encodeURIComponent;
// Nov 24 2026 (Rodney t1169u, outreach restore): the single-shot search failed with "gmail search did not load"
// whenever several send tickets ran at once (00:31-01:10 ET Nov 24: 49 skips, 6 ambiguous sends). Gmail web
// sometimes keeps the previous view or a "Loading" shell after a hash navigation. Now: up to 3 tries, each with a
// fresh navigation (2nd try: hard reload; 3rd: via the inbox first), 40 s per try, and a diagnostic on failure.
async function sentRowsOnce(page, q, attempt) {
  const url = 'https://mail.google.com/mail/u/0/#search/' + enc(q);
  if (attempt === 1) {
    await page.goto('https://mail.google.com/mail/u/0/#inbox', { waitUntil: 'domcontentloaded', timeout: 45000 });
    await page.waitForTimeout(1500);
  }
  await page.goto(url, { waitUntil: 'domcontentloaded', timeout: 45000 });
  if (attempt === 2) await page.reload({ waitUntil: 'domcontentloaded', timeout: 45000 });
  let state = 'wait';
  for (let i = 0; i < 50 && state === 'wait'; i++) {
    await page.waitForTimeout(800);
    state = await page.evaluate((qq) => {
      const t = document.body ? document.body.innerText : '';
      if (/sign in|choose an account/i.test((document.title || '') + ' ' + t.slice(0, 300)) && !document.querySelector('[gh=tl]')) return 'signin';
      // Only trust results once the page shows THIS search (title carries the query) to avoid reading a stale list.
      const onSearch = location.hash.startsWith('#search/') && decodeURIComponent(location.hash.slice(8)).replace(/\+/g, ' ') === qq;
      if (!onSearch) return 'wait';
      const main = document.querySelector('div[role=main]');
      if (main && /No messages matched your search/i.test(main.innerText || '')) return 'empty';
      if (main && main.querySelectorAll('tr.zA').length) return 'rows';
      if (/No messages matched your search/i.test(t)) return 'empty';
      return 'wait';
    }, q);
  }
  if (state === 'signin') throw new Error('gmail signed out in agent profile');
  if (state === 'empty') return [];
  if (state !== 'rows') {
    const diag = await page.evaluate(() => ({ title: (document.title || '').slice(0, 80), hash: location.hash.slice(0, 80), text: (document.body ? document.body.innerText : '').replace(/\s+/g, ' ').slice(0, 160) })).catch(() => ({}));
    const e = new Error('gmail search did not load'); e.diag = diag; throw e;
  }
  return await page.evaluate(() => [...document.querySelectorAll('div[role=main] tr.zA')].map(tr => {
    const idEl = tr.querySelector('[data-legacy-thread-id]');
    const subj = tr.querySelector('.bog'); const dt = tr.querySelector('td.xW span[title], td.xW span');
    return { id: idEl ? idEl.getAttribute('data-legacy-thread-id') : '', subject: subj ? subj.textContent.trim().slice(0, 200) : '', date: dt ? (dt.getAttribute('title') || dt.textContent || '').trim() : '' };
  }).filter(r => r.id));
}

async function sentRows(page, to, subject) {
  const q = `in:sent to:${to}` + (subject ? ` subject:"${subject.replace(/"/g, '')}"` : '');
  return await searchRows(page, q);
}

// Nov 24 2026 (demand push): arbitrary read-only search, used for pre-send new-reply and dedupe checks.
async function searchRows(page, q) {
  let last;
  for (let attempt = 0; attempt < 3; attempt++) {
    try { return await sentRowsOnce(page, q, attempt); }
    catch (e) {
      last = e;
      if (/signed out/.test(String(e.message))) throw e;
      await page.waitForTimeout(3000 + attempt * 4000);
    }
  }
  const err = new Error('gmail search did not load after 3 tries' + (last && last.diag ? ' ' + JSON.stringify(last.diag) : ''));
  throw err;
}

async function main() {
  let input = ''; for await (const c of process.stdin) input += c;
  const req = JSON.parse(input);
  if (req.mode === 'send' && !req.dry_run) {
    {
      const { spawnSync } = await import('node:child_process');
      const path = await import('node:path');
      const url = await import('node:url');
      const root = req.queue_root || process.env.AQ_ROOT || path.resolve(path.dirname(url.fileURLToPath(import.meta.url)), '..');
      // Rodney t1392u: the one shared policy entry point (tools/policy.py) is the last line of defense for
      // every Gmail send, including callers that skip send_queue. Exit 0 allow, 16 block, 17 hold; fails closed.
      const fsP = await import('node:fs');
      let py = path.join(path.dirname(url.fileURLToPath(import.meta.url)), 'policy.py');
      if (!fsP.existsSync(py)) py = path.join(root, 'tools', 'policy.py');
      const replyP = Boolean(req.is_reply || req.thread_id || req.in_reply_to || req.dedupe_q || /^\s*(?:re|fwd?)\s*:/i.test(String(req.subject || '')));
      const args = [py, 'check', '--kind=email', '--queue=' + root, '--to=' + String(req.to || ''), '--subject=' + String(req.subject || ''),
        '--name=' + String(req.name || ''), '--company=' + String(req.company || ''), '--body=' + String(req.body || ''), '--caller=gmail_web_send'];
      if (req.cc) args.push('--cc=' + String(req.cc));
      if (replyP) args.push('--reply');
      if (req.task_dir) args.push('--task-dir=' + String(req.task_dir));
      else if (process.env.AQ_TASK_DIR) args.push('--task-dir=' + process.env.AQ_TASK_DIR);
      const r = spawnSync(process.env.PYTHON || '/usr/bin/python3', args, { encoding: 'utf8' });
      if (r.status !== 0) {
        let why = '';
        try { why = JSON.parse(String(r.stdout || '').trim().split('\n').pop()).reason || ''; } catch { why = ''; }
        const verdict = r.status === 17 ? 'held' : 'blocked';
        const msg = /contact-exclusion-blocked|^paused-or-halted/.test(why) ? why : `policy-${verdict}: ${why || String(r.stderr || 'policy error').trim().split('\n')[0]}`;
        return { ok: false, sent: false, error: msg };
      }
    }
    const isReply = Boolean(
      req.is_reply || req.thread_id || req.in_reply_to || req.dedupe_q ||
      /^\s*(?:re|fwd?)\s*:/i.test(String(req.subject || ''))
    );
    if (!isReply) {
      const fs = await import('node:fs'); const path = await import('node:path'); const url = await import('node:url');
      const root = req.queue_root || process.env.AQ_ROOT || path.resolve(path.dirname(url.fileURLToPath(import.meta.url)), '..');
      for (const rel of ['state/OUTREACH_HALT.flag', 'PAUSED', 'MEETING_PAUSE', 'CUTOFF']) {
        if (fs.existsSync(path.join(root, rel))) {
          return { ok: false, sent: false, error: 'paused-or-halted: ' + rel };
        }
      }
    }
  }
  return await withProfileTab('mail.google.com', async ({ page }) => {
    await page.setViewportSize({ width: 1500, height: 1000 });
    if (req.mode === 'sent-search') return { ok: true, rows: await sentRows(page, req.to, req.subject) };
    if (req.mode === 'search') return { ok: true, rows: await searchRows(page, req.q) };
    if (req.mode !== 'send') return { ok: false, error: 'bad mode' };
    // Privacy guard (Rodney t1152u): never send a street address or personal phone. Mirrors tools/privacy_guard.py.
    {
      let txt = `${req.subject || ''}\n${req.body || ''}`;
      try {   // approved strings only (config/privacy_whitelist.txt), same file as tools/privacy_guard.py
        const fs = await import('node:fs'); const path = await import('node:path'); const url = await import('node:url');
        const root = process.env.AQ_ROOT || path.resolve(path.dirname(url.fileURLToPath(import.meta.url)), '..');
        for (const w of fs.readFileSync(path.join(root, 'config', 'privacy_whitelist.txt'), 'utf8').split('\n').map(x => x.trim()).filter(x => x && !x.startsWith('#'))) txt = txt.split(w).join(' ');
      } catch (e) { /* no whitelist file: nothing is exempt */ }
      const bad = [/123\s+Example\s+Street/i, /Example\s+Street/i, /555[\s.\-)]*010[\s.\-]*0103/, /\b00000\b/, /\b00001\b/, /\bExample\s+Avenue\b/i,
        /\b\d{1,6}\s+(?:[NSEW]\.?\s+)?(?:[A-Z][\w.'-]*\s+){1,4}(?:st|street|ave|avenue|blvd|boulevard|rd|road|dr|drive|ln|lane|way|ct|court|pl|place|pkwy|parkway|hwy|highway)\b/i,
        /(?<![\w\/.-])(?:\+?1[\s.\-]?)?\(?\b[2-9]\d{2}\)?[\s.\-]\d{3}[\s.\-]\d{4}\b(?![\w-])/];
      if (bad.some(re => re.test(txt))) return { ok: false, sent: false, error: 'privacy-blocked' };
    }
    // Never resend: refuse when Sent already has this recipient.
    let before;
    // dedupe_q (optional): a narrower Sent query for a reply to someone already emailed before (still never resends that query's match).
    try { before = req.dedupe_q ? await searchRows(page, req.dedupe_q) : await sentRows(page, req.to, ''); }
    catch (e) { return { ok: false, sent: false, stage: 'pre-send-check', error: 'pre-send Sent check failed, nothing sent: ' + String(e.message || e).slice(0, 160) }; }
    if (before.length) return { ok: false, sent: false, error: 'already-in-sent', rows: before };
    const url = `https://mail.google.com/mail/u/0/?view=cm&fs=1&tf=1&to=${enc(req.to)}&su=${enc(req.subject)}&body=${enc(req.body)}`;
    try {
      await page.goto(url, { waitUntil: 'domcontentloaded', timeout: 45000 });
      await page.waitForSelector('div[aria-label="Message Body"], textarea[name="body"]', { timeout: 30000 });
    } catch (e) { return { ok: false, sent: false, stage: 'compose-load', error: 'compose did not load, nothing sent: ' + String(e.message || e).slice(0, 120) }; }
    await page.waitForTimeout(1500);
    const f = await page.evaluate(() => {
      const body = document.querySelector('div[aria-label="Message Body"]'); const sub = document.querySelector('input[name="subjectbox"]');
      const to = [...document.querySelectorAll('input[name="to"], span[email], div[email]')].map(e => e.getAttribute('email') || e.value || '').filter(Boolean);
      return { body: body ? body.innerText : '', subject: sub ? sub.value : '', to };
    });
    const norm = s => String(s || '').replace(/\s+/g, ' ').trim();
    const okFields = norm(f.subject) === norm(req.subject) && f.to.join(',').toLowerCase().includes(req.to.toLowerCase())
      && norm(f.body).slice(0, 200) === norm(req.body).slice(0, 200) && norm(f.body).slice(-80) === norm(req.body).slice(-80);
    if (!okFields) return { ok: false, sent: false, error: 'compose fields mismatch', got: { subject: f.subject, to: f.to, body_len: f.body.length } };
    // t1463s7424: optional attachments (absolute file paths). A missing file or a chip that never appears means nothing is sent.
    if (Array.isArray(req.attachments) && req.attachments.length) {
      const fs = await import('node:fs'); const path = await import('node:path');
      for (const fp of req.attachments) {
        if (!path.isAbsolute(fp) || !fs.existsSync(fp) || fs.statSync(fp).size === 0 || fs.statSync(fp).size > 20 * 1024 * 1024)
          return { ok: false, sent: false, stage: 'attach', error: 'attachment missing, empty, or over 20MB: ' + path.basename(fp) };
      }
      try {
        await page.locator('input[type="file"]').first().setInputFiles(req.attachments, { timeout: 20000 });
        for (const fp of req.attachments) {
          const nm = path.basename(fp);
          await page.waitForFunction((n) => (document.body ? document.body.innerText : '').includes(n), nm, { timeout: 45000 });
        }
        // wait for upload to finish: no progress bar and a remove-attachment control per file
        await page.waitForFunction((k) => !document.querySelector('[role="progressbar"]') &&
          document.querySelectorAll('[aria-label^="Remove attachment"], [aria-label^="Remove"][data-tooltip^="Remove"]').length >= k, req.attachments.length, { timeout: 60000 });
      } catch (e) {
        const d = page.locator('div[aria-label^="Discard draft"]'); if (await d.count()) await d.first().click().catch(() => {});
        return { ok: false, sent: false, stage: 'attach', error: 'attachment did not upload, nothing sent: ' + String(e.message || e).split('\n')[0].slice(0, 120) };
      }
      await page.waitForTimeout(1500);
    }
    if (req.dry_run) {
      const d = page.locator('div[aria-label^="Discard draft"]'); if (await d.count()) await d.first().click().catch(() => {});
      return { ok: true, sent: false, dry_run: true, fields_ok: true };
    }
    // A Snov.io tracker extension in this profile opens a log-in modal over the compose window and blocks clicks.
    const dismissPopups = async () => {
      for (let i = 0; i < 4; i++) {
        const x = page.locator('.login-register-popup--header-close--js');
        if (!(await x.count())) return;
        await x.first().click({ timeout: 3000, force: true }).catch(() => {});
        await page.waitForTimeout(700);
      }
    };
    await dismissPopups();
    const send = page.locator('div[role="button"][aria-label^="Send"]').first();
    await send.waitFor({ state: 'visible', timeout: 20000 });
    // Each attempt is a no-op when it throws (nothing is sent on a failed click); Sent is checked after.
    let clicked = false; const why = [];
    for (const how of ['normal', 'force', 'keyboard']) {
      try {
        if (how === 'normal') { await dismissPopups(); await send.click({ timeout: 12000 }); }
        else if (how === 'force') await send.click({ timeout: 8000, force: true });
        else { await page.locator('div[aria-label="Message Body"]').first().click({ timeout: 5000 }); await page.keyboard.press('Meta+Enter'); }
        clicked = true; break;
      } catch (e) { why.push(how + ': ' + String(e.message || e).split('\n')[0].slice(0, 80)); }
    }
    if (!clicked) return { ok: false, sent: false, error: 'could not click Send: ' + why.join(' | ') };
    let diag = { via: why.length ? 'fallback after: ' + why.join(' | ') : 'normal click' };
    for (let i = 0; i < 8; i++) {
      await page.waitForTimeout(1500);
      const st = await page.evaluate(() => ({
        url: location.href.slice(0, 120),
        msg: [...document.querySelectorAll('[role=alert], .b8, .bAq, .vh')].map(e => (e.innerText || '').trim()).filter(Boolean).join(' / ').slice(0, 200),
        hasSend: !!document.querySelector('div[role="button"][aria-label^="Send"]'),
      }));
      diag = { ...diag, ...st };
      if (!st.hasSend || /message sent|sent/i.test(st.msg)) break;
    }
    
    // Verify in Sent (poll: indexing can lag a few seconds).
    let rows = [];
    let verr = '';
    for (let i = 0; i < 6; i++) {
      try { rows = await sentRows(page, req.to, ''); verr = ''; }
      catch (e) { verr = String(e.message || e).slice(0, 160); rows = []; }
      if (rows.length) break;
      await page.waitForTimeout(5000);
    }
    if (!rows.length && verr) return { ok: false, sent: 'unknown', stage: 'post-click-verify', error: 'clicked Send but Sent check failed (' + verr + '); do NOT retry blindly', diag };
    if (!rows.length) return { ok: false, sent: 'unknown', error: 'clicked Send but not found in Sent; do NOT retry blindly', diag };
    try {  // t1392u: record in the shared policy ledger so an identical send from any path is refused
      const { spawnSync } = await import('node:child_process'); const path = await import('node:path'); const url = await import('node:url');
      const root = req.queue_root || process.env.AQ_ROOT || path.resolve(path.dirname(url.fileURLToPath(import.meta.url)), '..');
      spawnSync(process.env.PYTHON || '/usr/bin/python3', [path.join(path.dirname(url.fileURLToPath(import.meta.url)), 'policy.py'), 'record', '--kind=email', '--queue=' + root,
        '--to=' + String(req.to || ''), '--subject=' + String(req.subject || ''), '--body=' + String(req.body || '')], { encoding: 'utf8', timeout: 15000 });
    } catch { /* ledger write is best effort; send_queue record-sent also records */ }
    return { ok: true, sent: true, id: rows[0].id, thread_id: rows[0].id, subject: rows[0].subject, date: rows[0].date, count: rows.length };
  }, { timeoutMs: 45000, lockWaitMs: 300000 });
}
main().then(r => { console.log(JSON.stringify(r)); process.exit(0); }).catch(e => { console.log(JSON.stringify({ ok: false, error: String(e.message || e).slice(0, 200) })); process.exit(0); });
