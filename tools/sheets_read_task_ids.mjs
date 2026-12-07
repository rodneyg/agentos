#!/usr/bin/env node
// Read Tasks column A IDs via the signed-in agent-parallel profile. No model.
import { renameSync, writeFileSync } from 'node:fs';
import { withProfileTab } from './bp_browser.mjs';

const BOARD = '1JTpsqMj6pWvJNHn9kRnVDMmrFU4bqCLoKsAYMCiBV90';
const out = process.argv[2] || `${process.env.HOME}/agent-queue/state/board-task-ids-latest.txt`;

function parseCSV(text) {
  const rows = []; let row = [], f = '', q = false;
  for (let i = 0; i < text.length; i++) {
    const ch = text[i];
    if (q) { if (ch === '"') { if (text[i + 1] === '"') { f += '"'; i++; } else q = false; } else f += ch; }
    else if (ch === '"') q = true; else if (ch === ',') { row.push(f); f = ''; }
    else if (ch === '\n') { row.push(f); rows.push(row); row = []; f = ''; } else if (ch !== '\r') f += ch;
  }
  if (f !== '' || row.length) { row.push(f); rows.push(row); }
  return rows;
}

const result = await withProfileTab('docs.google.com', async ({ page }) => {
  const url = `https://docs.google.com/spreadsheets/d/${BOARD}/edit`;
  await page.goto(url, { waitUntil: 'domcontentloaded', timeout: 120000 });
  await page.waitForTimeout(2000);
  const href = page.url();
  const gm = href.match(/gid=(\d+)/);
  const gid = gm ? gm[1] : '1998753471';
  const exportUrl = `/spreadsheets/d/${BOARD}/export?format=csv&gid=${gid}&range=${encodeURIComponent('A:A')}`;
  let t = '';
  for (let i = 0; i < 4; i++) {
    const r = await page.request.get(`https://docs.google.com${exportUrl}`, { timeout: 60000 });
    t = r.ok() ? await r.text() : `__HTTP_${r.status()}`;
    if (t !== '__HTTP_429') break;
    await page.waitForTimeout([5000, 15000, 30000, 0][i]);
  }
  if (t.startsWith('__HTTP_')) throw new Error(`export ${t}`);
  const rows = parseCSV(t);
  const ids = rows.slice(1).map(r => String(r[0] || '').trim()).filter(Boolean);
  const counts = {};
  for (const id of ids) counts[id] = (counts[id] || 0) + 1;
  const dups = Object.entries(counts).filter(([, n]) => n > 1).map(([id, n]) => `${id}:${n}`);
  if (!ids.length) throw new Error('CSV export contained no task IDs; keeping previous snapshot');
  const tmp = `${out}.tmp-${process.pid}`;
  writeFileSync(tmp, ids.join('\n') + '\n');
  renameSync(tmp, out);
  return { ok: true, rows: ids.length, unique: new Set(ids).size, dups, gid, out };
}, { timeoutMs: 360000, lockWaitMs: 180000 });

console.log(JSON.stringify(result));
