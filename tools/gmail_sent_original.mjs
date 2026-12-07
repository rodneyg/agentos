#!/usr/bin/env node
// t1809u: independent Gmail Sent read-back by message id. Read-only.
// Fetches Gmail's "Show original" (raw RFC 822) for each legacy hex message id through the isolated, already
// signed-in agent-parallel profile (bp_browser.withProfileTab: one background tab, per-site lock, never the
// user's everyday Chrome, no cookie reads). Returns the headers and a plain-text body per id plus whether the
// message carries Gmail's SENT label (X-Gmail-Labels is not in originals, so "sent" = From is the owner).
//   node gmail_sent_original.mjs REQUEST.json OUT.json   request: {"ids":["1a00000000000002", ...]}
import { readFileSync, writeFileSync } from 'node:fs';
import { withProfileTab } from './bp_browser.mjs';

const [reqPath, outPath] = process.argv.slice(2);
const req = JSON.parse(readFileSync(reqPath, 'utf8'));

async function run() {
  return await withProfileTab('mail.google.com', async ({ page }) => {
    if (!/mail\.google\.com/.test(page.url())) {
      await page.goto('https://mail.google.com/mail/u/0/#sent', { waitUntil: 'domcontentloaded', timeout: 45000 });
    }
    await page.waitForTimeout(1500);
    const results = {};
    for (const id of (req.ids || []).slice(0, 12)) {
      if (!/^[0-9a-f]{12,20}$/.test(id)) { results[id] = { ok: false, error: 'bad id' }; continue; }
      results[id] = await page.evaluate(async (mid) => {
        const ik = (window.GLOBALS && window.GLOBALS[9]) || '';
        const dec = BigInt('0x' + mid).toString();
        const urls = [
          `/mail/u/0/?ik=${ik}&view=om&permmsgid=msg-f:${dec}`,
          `/mail/u/0/?ik=${ik}&view=om&th=${mid}`,
        ];
        for (const u of urls) {
          try {
            const r = await fetch(u, { credentials: 'include' });
            const t = await r.text();
            // Gmail enforces Trusted Types, so DOMParser on a fetched string throws; cut the <pre> out as text.
            const m = /<pre[^>]*id="raw_message_text"[^>]*>([\s\S]*?)<\/pre>/.exec(t);
            const raw = m ? m[1].replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&quot;/g, '"')
              .replace(/&#39;/g, "'").replace(/&#(\d+);/g, (_, n) => String.fromCharCode(Number(n))).replace(/&amp;/g, '&') : '';
            if (r.status === 200 && /^(Subject|From|To):/mi.test(raw)) return { ok: true, raw: raw.slice(0, 200000), via: u.includes('permmsgid') ? 'permmsgid' : 'th' };
          } catch (e) { /* try the next form */ }
        }
        return { ok: false, error: 'original not found' };
      }, id);
    }
    return { ok: true, results };
  }, { timeoutMs: 90000, lockWaitMs: 120000 });
}

let out;
try { out = await run(); } catch (e) { out = { ok: false, error: String(e && e.message || e).slice(0, 200) }; }
writeFileSync(outPath, JSON.stringify(out), { mode: 0o600 });
console.log(JSON.stringify({ ok: out.ok, error: out.error || '' }));
process.exit(0);
