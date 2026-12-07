#!/usr/bin/env node
// Read-only: export the Agent Task Board Tasks tab (A:R) to a CSV file via the signed-in
// agent-parallel profile, for outbox catch-up diffs and live read-back. Never writes the sheet.
// Usage: node tools/sheets_export_tasks_csv.mjs OUT.csv
import { writeFileSync } from 'node:fs';
import { withProfileTab } from './bp_browser.mjs';

const BOARD = '1JTpsqMj6pWvJNHn9kRnVDMmrFU4bqCLoKsAYMCiBV90';
const GID = '1998753471';
const out = process.argv[2];
if (!out) { console.error('usage: sheets_export_tasks_csv.mjs OUT.csv'); process.exit(2); }

const result = await withProfileTab('docs.google.com', async ({ page }) => {
  await page.goto(`https://docs.google.com/spreadsheets/d/${BOARD}/edit#gid=${GID}`, { waitUntil: 'domcontentloaded', timeout: 120000 });
  await page.waitForTimeout(2000);
  const url = `https://docs.google.com/spreadsheets/d/${BOARD}/export?format=csv&gid=${GID}&range=${encodeURIComponent('A:R')}`;
  let t = '';
  for (let i = 0; i < 4; i++) {
    const r = await page.request.get(url, { timeout: 120000 });
    t = r.ok() ? await r.text() : `__HTTP_${r.status()}`;
    if (t !== '__HTTP_429') break;
    await page.waitForTimeout([5000, 15000, 30000, 0][i]);
  }
  if (t.startsWith('__HTTP_')) throw new Error(`export ${t}`);
  writeFileSync(out, t);
  return { ok: true, bytes: t.length, out };
}, { timeoutMs: 240000, lockWaitMs: 240000 });
console.log(JSON.stringify(result));
process.exit(0);
