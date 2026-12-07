#!/usr/bin/env node
// t1285u: Mini-side Google Calendar read so state/calendar-busy.json no longer depends on a Grok routine.
// COS-269: also returns data-eventid, aria-label, and (when details=1) the event details
// pane text for upcoming events that have no video URL in the week-view label.
// Read-only. Uses the isolated, already signed-in agent-parallel profile (bp_browser.withProfileTab): one
// background tab, a per-site lock, never Rodney's everyday Chrome, no cookie or token reads.
//   node calendar_fetch.mjs OUT.json [weeks=4] [details=0]
// Writes {ok, fetched_at, weeks:[...], labels:[...], events:[{id,label,location,details}]} (mode 600).
import { writeFileSync } from 'node:fs';
import { withProfileTab } from './bp_browser.mjs';

const [outPath, weeksArg, detailsArg] = process.argv.slice(2);
const weeks = Math.max(1, Math.min(8, Number(weeksArg || 4)));
const wantDetails = detailsArg === '1' || detailsArg === 'details' || process.env.CALENDAR_FETCH_DETAILS === '1';

function locationFromLabel(label) {
  const m = /Location:\s*(.*)$/i.exec(label || '');
  if (!m) return '';
  const loc = m[1].trim();
  return /^No location$/i.test(loc) ? '' : loc;
}

function hasVideoHint(text) {
  return /(meet\.google\.com|hangouts\.google\.com|zoom\.us|zoom\.com|teams\.microsoft\.com|teams\.live\.com|webex\.com|whereby\.com|riverside\.fm|riverside\.com|loom\.com|around\.co|gather\.town|cal\.com\/video)/i.test(text || '');
}

let out;
try {
  out = await withProfileTab('calendar.google.com', async ({ page }) => {
    try { await page.setViewportSize({ width: 1500, height: 1100 }); } catch { /* default */ }
    const labels = [];
    const events = [];
    const seen = new Set();
    const done = [];
    const start = new Date();
    for (let w = 0; w < weeks; w++) {
      const d = new Date(start.getTime() + w * 7 * 86400000);
      const url = `https://calendar.google.com/calendar/u/0/r/week/${d.getFullYear()}/${d.getMonth() + 1}/${d.getDate()}`;
      await page.goto(url, { waitUntil: 'domcontentloaded', timeout: 45000 });
      let state = 'wait';
      for (let i = 0; i < 40 && state === 'wait'; i++) {
        await page.waitForTimeout(500);
        state = await page.evaluate(() => {
          if (/sign in|choose an account/i.test(document.title + ' ' + (document.body ? document.body.innerText.slice(0, 300) : ''))
              && !document.querySelector('[data-eventid]')) return 'signin';
          return document.querySelector('[role="main"] [data-eventid], [data-eventchip]') || /Week of/i.test(document.title) && i > 8 ? 'ready' : 'wait';
        }).catch(() => 'wait');
      }
      if (state === 'signin') return { ok: false, error: 'calendar not signed in in the agent-parallel profile' };
      if (state !== 'ready') return { ok: false, error: `calendar week ${url} did not load` };
      await page.waitForTimeout(1200);
      const got = await page.evaluate(() => [...document.querySelectorAll('[data-eventid]')].map(e => ({
        id: e.getAttribute('data-eventid') || '',
        label: (e.getAttribute('aria-label') || e.innerText || '').split('\n')[0].trim(),
      })).filter(x => x.label));
      for (const ev of got) {
        const key = ev.id + '|' + ev.label;
        if (seen.has(key)) continue;
        seen.add(key);
        labels.push(ev.label);
        events.push({
          id: ev.id,
          label: ev.label,
          location: locationFromLabel(ev.label),
          details: '',
        });
      }
      done.push(url);
    }

    if (wantDetails) {
      const horizonMs = Date.now() + 3 * 86400000;
      const need = events.filter((ev) => ev.label && !hasVideoHint(ev.label + ' ' + ev.location));
      let opened = 0;
      for (const ev of need) {
        if (opened >= 20) break;
        // Skip obvious past week-view labels when they look far away; details are best-effort.
        const yearHit = ev.label.match(/(January|February|March|April|May|June|July|August|September|October|November|December)\s+(\d{1,2}),\s+(\d{4})/i);
        if (yearHit) {
          const months = {january:0,february:1,march:2,april:3,may:4,june:5,july:6,august:7,september:8,october:9,november:10,december:11};
          const when = new Date(Number(yearHit[3]), months[yearHit[1].toLowerCase()], Number(yearHit[2]), 23, 59);
          if (when.getTime() < Date.now() - 6 * 3600000 || when.getTime() > horizonMs) continue;
        }
        try {
          const handle = page.locator(`[data-eventid="${ev.id}"]`).first();
          if (await handle.count() === 0) continue;
          await handle.click({ timeout: 3000 });
          await page.waitForTimeout(900);
          const details = await page.evaluate(() => {
            const dlg = document.querySelector('[role="dialog"], [data-eventchip-details], [jsname] [href*="zoom"], [href*="meet.google"]');
            const root = document.querySelector('[role="dialog"]') || document.body;
            const hrefs = [...root.querySelectorAll('a[href]')].map(a => a.getAttribute('href') || '').filter(Boolean);
            const text = (root.innerText || '').slice(0, 4000);
            return { text, hrefs: hrefs.slice(0, 20) };
          });
          ev.details = [details.text, ...(details.hrefs || [])].filter(Boolean).join('\n');
          opened += 1;
          await page.keyboard.press('Escape').catch(() => {});
          await page.waitForTimeout(250);
        } catch {
          await page.keyboard.press('Escape').catch(() => {});
        }
      }
    }
    return { ok: true, weeks: done, labels, events, details: wantDetails };
  }, { timeoutMs: wantDetails ? 180000 : 120000, lockWaitMs: 240000 });
} catch (e) {
  out = { ok: false, error: String(e && e.message || e).slice(0, 200) };
}
out.fetched_at = new Date().toISOString();
writeFileSync(outPath, JSON.stringify(out), { mode: 0o600 });
console.log(JSON.stringify({ ok: out.ok, n: (out.labels || []).length, events: (out.events || []).length, error: out.error || '' }));
process.exit(0);
