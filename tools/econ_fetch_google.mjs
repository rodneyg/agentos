#!/usr/bin/env node
// Mini-side Google reads for the economic refresh (t1140u part 4). No Grok, no model, no cookie reads.
// Uses the isolated, already signed-in agent-parallel profile through bp_browser.withProfileTab:
// one background tab, a per-site lock, never touches any other tab or the user's everyday Chrome.
//   node econ_fetch_google.mjs REQUEST.json OUT.json
//   request kinds:
//     {"kind":"jobs","sheet_id":"...","sheet":"Jobs","csv_out":"/path/jobs-raw.csv"}
//     {"kind":"gmail","queries":[{"key":"in-2026-11-21","q":"... after:2026/11/21 before:2026/11/22"}, ...]}
import { readFileSync, writeFileSync } from 'node:fs';
import { withProfileTab } from './bp_browser.mjs';

const [reqPath, outPath] = process.argv.slice(2);
const req = JSON.parse(readFileSync(reqPath, 'utf8'));

// t2012u (Dec 3 2026): gviz infers ONE type per column and blanks every minority-type cell. The Jobs
// Confirmation column mixes TRUE/FALSE with "1a23... Thank you for applying" text and Applied date mixes dates
// with text, so gviz silently dropped receipt cells that were already in the Sheet. That made the Mini's
// jobs.csv under-count confirmations (the recurring "Jobs Sheet vs Gmail" gap after every reconciliation).
// Read the CSV export endpoint (exact displayed values, same path sheets_code_writer.mjs reads back with) by
// tab gid first; fall back to gviz only if export fails.
const KNOWN_GIDS = { 'EXAMPLE_DOC_ID_01:Jobs': 1536482500 };
async function jobs() {
  return await withProfileTab('docs.google.com', async ({ page }) => {
    const gid = req.gid ?? KNOWN_GIDS[`${req.sheet_id}:${req.sheet || 'Jobs'}`];
    if (gid !== undefined) {
      try {
        const r = await page.request.get(`https://docs.google.com/spreadsheets/d/${req.sheet_id}/export?format=csv&gid=${gid}`, { timeout: 45000 });
        const ct = r.headers()['content-type'] || '';
        if (r.ok() && /csv/i.test(ct)) {
          const txt = await r.text();
          writeFileSync(req.csv_out, txt, { mode: 0o600 });
          return { ok: true, bytes: txt.length, endpoint: 'export' };
        }
      } catch (e) { /* fall through to gviz */ }
    }
    // The gviz endpoint downloads when navigated to; a same-origin in-page fetch reads it as text.
    await page.goto('https://docs.google.com/robots.txt', { waitUntil: 'domcontentloaded', timeout: 30000 });
    const r = await page.evaluate(async ({ sid, sheet }) => {
      const url = `https://docs.google.com/spreadsheets/d/${sid}/gviz/tq?tqx=out:csv&sheet=${encodeURIComponent(sheet)}`;
      const res = await fetch(url, { credentials: 'include' });
      const txt = await res.text();
      return { status: res.status, ct: res.headers.get('content-type') || '', txt };
    }, { sid: req.sheet_id, sheet: req.sheet || 'Jobs' });
    if (r.status !== 200 || !/csv/i.test(r.ct)) {
      return { ok: false, error: `jobs fetch status ${r.status} content-type ${r.ct}`.slice(0, 160) };
    }
    writeFileSync(req.csv_out, r.txt, { mode: 0o600 });
    return { ok: true, bytes: r.txt.length, endpoint: 'gviz' };
  }, { timeoutMs: 60000, lockWaitMs: 240000 });
}

async function readRows(page) {
  return await page.evaluate(() => {
    const out = [];
    for (const tr of document.querySelectorAll('tr.zA')) {
      const idEl = tr.querySelector('[data-legacy-thread-id]');
      const id = idEl ? idEl.getAttribute('data-legacy-thread-id') : '';
      if (!id) continue;
      const midEl = tr.querySelector('[data-legacy-message-id], [data-message-id]') || idEl;
      const message_id = midEl
        ? (midEl.getAttribute('data-legacy-message-id') || midEl.getAttribute('data-message-id') || '')
        : '';
      const senders = [...tr.querySelectorAll('.yW span[email], .yP[email], .zF[email]')]
        .map(e => ({ email: e.getAttribute('email') || '', name: e.getAttribute('name') || e.textContent || '' }));
      const subj = tr.querySelector('.bog');
      const dt = tr.querySelector('td.xW span[title], td.xW span');
      const sn = tr.querySelector('.y2, span.y2, .xT .y2');
      const snippet = sn ? sn.textContent.trim().replace(/^[\s\-\u2013\u2014]+/, '').slice(0, 240) : '';
      const body = snippet;
      out.push({
        id,
        thread_id: id,
        message_id,
        unread: tr.classList.contains('zE'),
        senders: senders.slice(0, 4),
        subject: subj ? subj.textContent.trim().slice(0, 160) : '',
        date: dt ? (dt.getAttribute('title') || dt.textContent || '').trim().slice(0, 40) : '',
        snippet,
        body,
      });
    }
    return out;
  });
}

async function gmail() {
  return await withProfileTab('mail.google.com', async ({ page }) => {
    const results = {};
    // Nov 22 2026: the headless default viewport is 800 wide; Gmail then renders the "Next results" button at
    // x=801, off screen, so every Gmail day with more than 50 rows stopped at page 1 ("pagination did not finish").
    try { await page.setViewportSize({ width: 1500, height: 1000 }); await page.waitForTimeout(800); } catch { /* keep the default */ }
    for (const { key, q } of req.queries) {
      const res = { rows: [], total: null, complete: false, pages: 0, error: '' };
      try {
        // Nov 24 2026: one navigation + 30 s wait failed for whole days ("gmail list did not load", Gmail
        // snapshot 34 h stale). Up to 3 tries: plain, hard reload, then via the inbox.
        let state = 'wait';
        for (let attempt = 0; attempt < 3 && state === 'wait'; attempt++) {
        if (attempt === 2) { await page.goto('https://mail.google.com/mail/u/0/#inbox', { waitUntil: 'domcontentloaded', timeout: 45000 }); await page.waitForTimeout(1500); }
        await page.goto('https://mail.google.com/mail/u/0/#search/' + encodeURIComponent(q),
          { waitUntil: 'domcontentloaded', timeout: 45000 });
        if (attempt === 1) await page.reload({ waitUntil: 'domcontentloaded', timeout: 45000 });
        for (let i = 0; i < 50 && state === 'wait'; i++) {
          await page.waitForTimeout(750);
          state = await page.evaluate(() => {
            if (document.querySelectorAll('tr.zA').length) return 'rows';
            const t = document.body ? document.body.innerText : '';
            if (/No messages matched your search/i.test(t)) return 'empty';
            if (/sign in|choose an account/i.test((document.title || '') + ' ' + t.slice(0, 300)) && !document.querySelector('[gh=tl]')) return 'signin';
            return 'wait';
          });
        }
        if (state === 'wait') await page.waitForTimeout(3000 + attempt * 3000);
        }
        if (state === 'signin') { res.error = 'gmail not signed in in the agent-parallel profile'; results[key] = res; continue; }
        if (state === 'wait') { res.error = 'gmail list did not load'; results[key] = res; continue; }
        if (state === 'empty') { res.total = 0; res.complete = true; results[key] = res; continue; }
        const seen = new Set();
        let exhausted = false;
        for (let p = 0; p < 30; p++) {
          await page.waitForTimeout(600);
          const rows = await readRows(page);
          for (const r of rows) if (!seen.has(r.id)) { seen.add(r.id); res.rows.push(r); }
          res.pages = p + 1;
          const counter = await page.evaluate(() => {
            const el = document.querySelector('span.Dj');
            return el ? el.textContent : '';
          });
          const m = /of\s*(\d[\d,]*)/i.exec(counter || '');
          res.total = m ? Number(m[1].replace(/,/g, '')) : null;  // "of many" leaves total unknown
          const first = rows.length ? rows[0].id : '';
          // Gmail's older-results button is labelled "Next results" (aria-disabled on the last page).
          let clicked = false;
          const btn = page.locator('div[aria-label="Next results"]:not([aria-disabled="true"])').first();
          if (await btn.count()) {
            try { await btn.click({ timeout: 3000 }); clicked = true; } catch { clicked = false; }
            if (!clicked) {
              // Off-screen or not "actionable" for Playwright: Gmail still answers synthetic mouse events.
              clicked = await page.evaluate(() => {
                const el = document.querySelector('div[aria-label="Next results"]:not([aria-disabled="true"])');
                if (!el) return false;
                for (const t of ['mousedown', 'mouseup', 'click']) el.dispatchEvent(new MouseEvent(t, { bubbles: true, cancelable: true, view: window }));
                return true;
              });
            }
          }
          if (!clicked) { exhausted = !(await btn.count()); res.stop = `p${p} noclick btn=${await btn.count()} counter=${JSON.stringify(counter)}`; break; }
          let moved = false;
          for (let i = 0; i < 24 && !moved; i++) {
            await page.waitForTimeout(500);
            const nowFirst = await page.evaluate(() => {
              const t = document.querySelector('tr.zA [data-legacy-thread-id]');
              return t ? t.getAttribute('data-legacy-thread-id') : '';
            });
            moved = !!nowFirst && nowFirst !== first;
          }
          if (!moved) {
            // Nov 24 2026 (T-15607): a short final page ("1-48 of many", under the 50 row page size) can still show an
            // enabled Next button that goes nowhere. A short page is the last page.
            const rg = /(\d[\d,]*)\s*[\u2013\u2014-]\s*(\d[\d,]*)/.exec(counter || '');
            if (rg && (Number(rg[2].replace(/,/g, '')) - Number(rg[1].replace(/,/g, '')) + 1) < 50) { exhausted = true; res.stop = 'short last page'; break; }
          }
          if (!moved) { res.stop = `p${p} notmoved first=${first} rows=${rows.length} counter=${JSON.stringify(counter)}`; break; }
        }
        // Complete only if the last page was reached and the ids held cover the counter (a gap of 1 or 2
        // is recorded as a discrepancy: Gmail occasionally counts a conversation it does not render).
        const gap = res.total === null ? 0 : Math.max(0, res.total - res.rows.length);
        res.discrepancy = gap;
        res.complete = exhausted && gap <= 2;
        if (!res.complete) res.error = `read ${res.rows.length} of ${res.total === null ? 'many' : res.total}${exhausted ? '' : ' (pagination did not finish)'}${res.stop && !exhausted ? ' [' + res.stop + ']' : ''}`;
      } catch (e) {
        res.error = String(e && e.message || e).slice(0, 160);
      }
      results[key] = res;
    }
    return { ok: true, results };
  }, { timeoutMs: 60000, lockWaitMs: 240000 });
}

let out;
try {
  out = req.kind === 'jobs' ? await jobs() : req.kind === 'gmail' ? await gmail() : { ok: false, error: 'unknown kind' };
} catch (e) {
  out = { ok: false, error: String(e && e.message || e).slice(0, 200) };
}
writeFileSync(outPath, JSON.stringify(out), { mode: 0o600 });
console.log(JSON.stringify({ ok: out.ok, error: out.error || '' }));
process.exit(0);
