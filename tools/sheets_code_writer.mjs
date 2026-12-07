// Pure-code Google Sheets writer for google_outbox (COS-42, Nov 22 2026). No AI, no Codex.
// Uses the signed-in agent-parallel headless profile (bp_browser.withProfileTab): one background
// tab of its own, never Rodney's Chrome, no OS input, no system clipboard. Writes by selecting the
// target with the Name box and dispatching a synthetic paste event carrying TSV to the grid editor,
// then reads back through the CSV export endpoint (exact cell values, no gviz type inference).
// stdin: {"ops":[...]}  stdout: {"results":[{id,ok,detail,headers,read_back}]}
// Supports sheet_values (range|ranges) and sheet_bulk_update_by_key / sheet_update_by_key.
// doc_append is not supported here and returns ok=false detail "unsupported-in-code-backend".
import { withProfileTab } from '/Users/exampleowner/agent-queue/tools/bp_browser.mjs';

export function colToNum(c) { let n = 0; for (const ch of c.toUpperCase()) n = n * 26 + (ch.charCodeAt(0) - 64); return n; }
export function numToCol(n) { let s = ''; while (n > 0) { const m = (n - 1) % 26; s = String.fromCharCode(65 + m) + s; n = Math.floor((n - 1) / 26); } return s; }
export function parseRange(r) {
  const m = String(r).match(/^(?:'((?:[^']|'')+)'|([^!]+))!([A-Z]+)(\d+)(?::([A-Z]+)(\d+)?)?$/i);
  if (!m) throw new Error(`bad range ${r}`);
  const tab = (m[1] !== undefined ? m[1].replace(/''/g, "'") : m[2]);
  return { tab, c1: colToNum(m[3]), r1: Number(m[4]), c2: m[5] ? colToNum(m[5]) : null, r2: m[6] ? Number(m[6]) : null };
}
export function quoteTab(t) { return /^[A-Za-z0-9_]+$/.test(t) ? t : `'${t.replace(/'/g, "''")}'`; }
// RAW semantics: text that Sheets would parse as a formula is escaped with a leading apostrophe.
export function rawCell(v) {
  if (v === null || v === undefined) return '';
  let s = String(v).replace(/\r?\n/g, ' ').replace(/\t/g, ' ');
  if (/^[=+@]/.test(s) || (/^-/.test(s) && !/^-\d+(\.\d+)?$/.test(s))) s = "'" + s;
  return s;
}
export function toTSV(values) { return values.map(row => row.map(rawCell).join('\t')).join('\n'); }
export function parseCSV(text) {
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
// t1151u: Sheets reads '2026-11-23 06:02:29' back as '2026-11-23 6:02:29'; compare without the hour's leading zero.
// Nov 24 2026 10:07 PM ET: Tasks 'Done at (ET)' cells display minutes only, so '2026-11-24 21:00:13' read back as
// '2026-11-24 21:00' and the residual retried forever. Compare date-times to the minute.
export const norm = v => {
  let s = String(v ?? '').replace(/\s+/g, ' ').trim();
  // MO-16 (Nov 29): T-11543 read-back compared ISO "2026-11-22T05:13:38" with the sheet's
  // formatted "2026-11-22 5:13". Normalize both to YYYY-MM-DD H:MM (strip T, leading zero, seconds).
  const dm = s.match(/^(\d{4}-\d{2}-\d{2})[T ]0?(\d{1,2}):(\d{2})(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?(?: ?ET)?$/);
  if (dm) s = `${dm[1]} ${Number(dm[2])}:${dm[3]}`;
  return /^(true|false)$/i.test(s) ? s.toUpperCase() : s;
};

// Live Tasks header is "Why (evidence)". Look that column up when an op says Evidence.
// Never paste a new header: do not rename the live column.
export const TASKS_FIELD_ALIASES = { Evidence: 'Why (evidence)' };
export function resolveField(headers, field) {
  const n = norm(field);
  let i = headers.indexOf(n);
  if (i >= 0) return i;
  const alias = TASKS_FIELD_ALIASES[field] || TASKS_FIELD_ALIASES[n];
  if (alias) {
    i = headers.indexOf(norm(alias));
    if (i >= 0) return i;
  }
  return -1;
}


// t1157u: the name-box click timed out (45s) while the element existed but was covered or not yet interactive.
// Dismiss overlays, try a short click, then fall back to a DOM focus, then reload once; save a screenshot on total failure.
export async function focusNameBox(page, box, { shots = `${process.env.HOME}/agent-queue/state/shots` } = {}) {
  for (let attempt = 0; attempt < 3; attempt++) {
    await Promise.resolve(page.keyboard?.press?.('Escape')).catch(() => {});
    try { await box.click({ timeout: 8000 }); return; } catch {}
    try { await box.click({ timeout: 4000, force: true }); return; } catch {}
    const focused = typeof page.evaluate !== 'function' ? false : await page.evaluate(() => { const el = document.querySelector('#t-name-box'); if (!el) return false; el.focus(); el.select && el.select(); return document.activeElement === el; }).catch(() => false);
    if (focused) return;
    if (attempt === 1 && typeof page.reload === 'function') { await page.reload({ waitUntil: 'domcontentloaded' }).catch(() => {}); await page.waitForSelector('#t-name-box', { timeout: 45000 }).catch(() => {}); await page.waitForTimeout(2000); }
    else await page.waitForTimeout(2000);
  }
  try { const { mkdirSync } = await import('node:fs'); mkdirSync(shots, { recursive: true }); await page.screenshot({ path: `${shots}/namebox-fail-${Date.now()}.png` }); } catch {}
  throw new Error('name-box not interactive after 3 attempts');
}
export async function gotoRange(page, a1) {
  // t1151u: Tasks!A1 was overwritten with 'Done' when a paste landed on the active cell after the
  // name-box jump silently failed. Verify the name box shows the target before any paste.
  const box = page.locator('#t-name-box');
  await focusNameBox(page, box);
  await box.fill(a1); await box.press('Enter');
  await page.waitForTimeout(700);
  const want = String(a1).split('!').pop().replace(/\$/g, '').toUpperCase();
  const read = async () => String(await box.inputValue().catch(() => '')).replace(/\$/g, '').toUpperCase();
  const match = g => g === want || (!want.includes(':') && g === `${want}:${want}`) || (want.includes(':') && want === `${g}:${g}`);
  let got = await read();
  // Nov 24 2026 10:35 PM ET (GSYNC): on the 5900+ row Tasks tab the Name box still read 'A1' 700 ms after a jump to an
  // in-grid row (want A5953 got A1 while the grid had 5953 rows), so ops failed that a slower read would pass. Re-read,
  // then retype the jump once, before declaring a mismatch. A real beyond-grid clamp still throws for the fallbacks.
  for (let i = 0; got && !match(got) && i < 3; i++) {
    if (i === 1) { await focusNameBox(page, box).catch(() => {}); await box.fill(a1); await box.press('Enter'); }
    await page.waitForTimeout(1000);
    got = await read();
  }
  if (got && !match(got)) throw new Error(`name-box mismatch want ${want} got ${got}`);
}
async function pasteTSV(page, tsv) {
  await page.evaluate((text) => {
    const el = document.querySelector('.cell-input') || document.activeElement;
    el.focus();
    const dt = new DataTransfer(); dt.setData('text/plain', text);
    el.dispatchEvent(new ClipboardEvent('paste', { clipboardData: dt, bubbles: true, cancelable: true }));
  }, tsv);
  await page.waitForTimeout(900);
}
async function gidFor(page) { const h = await page.evaluate(() => location.hash + location.search); const m = h.match(/gid=(\d+)/); return m ? m[1] : null; }
async function exportCSV(page, id, gid, a1) {
  const url = `/spreadsheets/d/${id}/export?format=csv&gid=${gid}` + (a1 ? `&range=${encodeURIComponent(a1)}` : '');
  let t = '';
  for (let i = 0; i < 4; i++) {
    const r = await page.request.get(`https://docs.google.com${url}`, { timeout: 30000 });
    t = r.ok() ? await r.text() : `__HTTP_${r.status()}`;
    if (t !== '__HTTP_429') break;
    await page.waitForTimeout([5000, 15000, 30000, 0][i]);  // export is rate limited; back off, never hammer
  }
  if (t.startsWith('__HTTP_')) throw new Error(`export ${t}`);
  return parseCSV(t);
}
async function waitSaved(page) {
  for (let i = 0; i < 40; i++) {
    const s = await page.evaluate(() => (document.querySelector('.docs-title-save-label-text, #docs-save-indicator-badge')?.textContent || '')).catch(() => '');
    if (!/saving/i.test(s)) break; await page.waitForTimeout(500);
  }
  await page.waitForTimeout(1200);
}
async function tabGid(page, tab) { await gotoRange(page, `${quoteTab(tab)}!A1`); return gidFor(page); }

function compareBlock(got, r0, c0, values) {
  for (let i = 0; i < values.length; i++) for (let j = 0; j < values[i].length; j++) {
    const want = norm(values[i][j]), have = norm(got[r0 - 1 + i]?.[c0 - 1 + j]);
    if (want !== have && !(want !== '' && !isNaN(Number(want)) && Number(want) === Number(have.replace(/[$,]/g, '')))) return `${numToCol(c0 + j)}${r0 + i} want=${want.slice(0, 30)} got=${have.slice(0, 30)}`;
  }
  return null;
}
// R3 (Nov 23 2026): 33 distribution-log rows targeted Log!A1762+ while the Log grid ends at row 1761. The Name box
// cannot select a row past the grid ("name-box mismatch want A1762 got A1761"), so every flush failed. Pasting
// at the last grid row auto-extends the grid; carry the existing rows between the grid end and the target
// (read through the CSV export) so nothing is overwritten.
export const BEYOND_GRID_MAX_CARRY = 50;
export function beyondGridPlan(want, got, grid, c1, ncols) {
  const mw = /^([A-Z]+)(\d+)$/.exec(want), mg = /^([A-Z]+)(\d+)$/.exec(got || '');
  if (!mw || !mg || Number(mg[2]) >= Number(mw[2])) return null;
  const target = Number(mw[2]);
  let start = Number(mg[2]);
  // Nov 26 2026 1:15 AM ET (GSYNC 'want A7975 got F7974:K7974', 8 pending, 3 parked): a jump past the grid can leave
  // the previous paste's selection (other columns, last grid row) in the Name box. The column check refused the plan.
  // When columns differ, ignore the stale cell and anchor at the exported grid end (same carry limit).
  if (mw[1] !== mg[1]) start = 0;
  // t1169u: past the grid end the Name box can also fall back to A1 ('want A1826 got A1'). Never carry the
  // whole tab: anchor at the last exported row when it is just short of the target, else refuse.
  if (target - start > BEYOND_GRID_MAX_CARRY) {
    const end = grid.length;
    if (end >= 2 && end < target && target - end <= BEYOND_GRID_MAX_CARRY) start = end; else return null;
  }
  const carry = [];
  for (let r = start; r < target; r++) carry.push(Array.from({ length: ncols }, (_, j) => (grid[r - 1] || [])[c1 - 1 + j] ?? ''));
  return { start, carry };
}
// Nov 24 2026 (GSYNC repeat, 27+ alerts/24h): a start-cell range like 'Email Replies!A2' never cleared first, and a
// pasted empty cell does not erase existing text, so email_reply_sla's 40-row op (blank rows clear stale rows)
// failed read-back at O2 every flush. Clear the exact block whenever the values contain any blank cell.
export function needsClear(p, values, clearExact) {
  if (!clearExact) return false;
  if (p.r2 || p.c2) return true;
  const ncols = Math.max(1, ...values.map(r => r.length));
  return values.some(r => r.length < ncols || r.some(v => v === null || v === undefined || String(v) === ''));
}
// Nov 24 2026 7:25 PM ET (GSYNC stuck ~3 h, 137 alerts): the clear-first block for coalesced Log writes ran past the
// grid end (want A1974:M2002, Log ends at row 1997). The Name box clamps the selection to A1974:M1997, gotoRange threw
// and beyondGridPlan refused (same start row), so all 5 writes were quarantined. Rows past the grid are already empty:
// accept a selection with the same start and columns that is only clamped at the bottom, clear it, then paste
// (pasting auto-extends the grid).
export function clampedClearOk(want, got) {
  const re = /^([A-Z]+)(\d+):([A-Z]+)(\d+)$/;
  const w = re.exec(String(want || ''));
  if (!w) return false;
  const g = re.exec(String(got || ''));
  if (g) return w[1] === g[1] && w[2] === g[2] && w[3] === g[3] && Number(g[4]) >= Number(w[2]) && Number(g[4]) < Number(w[4]);
  const gs = /^([A-Z]+)(\d+)$/.exec(String(got || ''));
  return Boolean(gs && w[1] === w[3] && gs[1] === w[1] && Number(gs[2]) === Number(w[2]) && Number(w[2]) < Number(w[4]));
}
export async function gotoRangeForClear(page, a1) {
  try { await gotoRange(page, a1); } catch (e) {
    const m = /name-box mismatch want (\S+) got (\S+)/.exec(String(e.message || e));
    if (!m || !clampedClearOk(m[1], m[2])) throw e;
  }
}
async function writeOnly(page, rangeStr, values, clearExact, id) {
  const p = parseRange(rangeStr);
  const ncols = Math.max(1, ...values.map(r => r.length));
  const rEnd = p.r2 ?? (p.r1 + values.length - 1), cEnd = p.c2 ?? (p.c1 + ncols - 1);
  const start = `${quoteTab(p.tab)}!${numToCol(p.c1)}${p.r1}`;
  try {
    if (needsClear(p, values, clearExact)) { await gotoRangeForClear(page, `${quoteTab(p.tab)}!${numToCol(p.c1)}${p.r1}:${numToCol(cEnd)}${rEnd}`); await page.keyboard.press('Delete'); await page.waitForTimeout(600); }
    await gotoRange(page, start);
  } catch (e) {
    const m = /name-box mismatch want (\S+) got (\S+)/.exec(String(e.message || e));
    if (!m || !id) throw e;
    const gid0 = await tabGid(page, p.tab);  // t1169u: the failed jump may have left another tab active
    const grid = await exportCSV(page, id, gid0);
    const plan = beyondGridPlan(m[1].split(':')[0], m[2].split(':')[0], grid, p.c1, ncols);
    if (!plan) throw e;
    await gotoRange(page, `${quoteTab(p.tab)}!${numToCol(p.c1)}${plan.start}`);
    const gid = await gidFor(page);
    await pasteTSV(page, toTSV([...plan.carry, ...values]));
    return { p, gid };
  }
  const gid = await gidFor(page);
  if (values.length) await pasteTSV(page, toTSV(values));
  return { p, gid };
}
// t1169u: a 40-range distribution-log op needs ~4 s per range in the editor, so it could never finish inside
// the parent timeout and was killed every time. Skip ranges whose exported values already match (idempotent
// retries resume where the last run stopped) and stop at the deadline, reporting 'deferred' with progress.
export function pendingParts(parts, gridsByTab) {
  return parts.filter(part => { const p = parseRange(part.range); const g = gridsByTab.get(p.tab); return !g || compareBlock(g, p.r1, p.c1, part.values || []) !== null; });
}
async function writeMulti(page, id, parts, deadline = 0) {
  const grids0 = new Map();
  for (const part of parts) {
    const tab = parseRange(part.range).tab;
    if (!grids0.has(tab)) { try { grids0.set(tab, await exportCSV(page, id, await tabGid(page, tab))); } catch { grids0.set(tab, null); } }
  }
  const todo = pendingParts(parts, new Map([...grids0].filter(([, g]) => g)));
  if (!todo.length) return { ok: true, detail: `all ${parts.length} ranges already matched, read back matched`, read_back: [] };
  const done = []; let stopped = false;
  for (const part of todo) {
    if (deadline && done.length && Date.now() > deadline) { stopped = true; break; }
    done.push({ ...(await writeOnly(page, part.range, part.values || [], true, id)), values: part.values || [] });
  }
  await waitSaved(page);
  const grids = new Map();
  for (const d of done) {
    if (!grids.has(d.gid)) grids.set(d.gid, await exportCSV(page, id, d.gid));
    const bad = compareBlock(grids.get(d.gid), d.p.r1, d.p.c1, d.values);
    if (bad) return { ok: false, detail: `read-back mismatch ${d.p.tab}!${bad}`, read_back: [] };
  }
  if (stopped) return { ok: false, detail: `deferred: writer budget (${done.length}/${todo.length} ranges written and read back)`, read_back: [] };
  const g0 = grids.get(done[0]?.gid) || [];
  return { ok: true, detail: `wrote ${parts.length} ranges, read back matched`, read_back: [norm(g0[(done[0]?.p.r1 || 1) - 1]?.[(done[0]?.p.c1 || 1) - 1]).slice(0, 60)] };
}
async function writeBlock(page, id, rangeStr, values, clearExact) {
  const p = parseRange(rangeStr);
  const ncols = Math.max(1, ...values.map(r => r.length));
  const rEnd = p.r2 ?? (p.r1 + values.length - 1), cEnd = p.c2 ?? (p.c1 + ncols - 1);
  const full = `${quoteTab(p.tab)}!${numToCol(p.c1)}${p.r1}:${numToCol(cEnd)}${rEnd}`;
  // t1169u: single-range ops used their own goto with no beyond-grid handling, so a one-row append past the
  // grid end (Log!A1826 with 1825 rows) failed every flush. Share writeOnly's beyond-grid fallback.
  const { gid } = await writeOnly(page, rangeStr, values, clearExact, id);
  await waitSaved(page);
  const lastR = p.r1 + Math.max(values.length, 1) - 1, lastC = p.c1 + ncols - 1;
  const got = await exportCSV(page, id, gid, `${numToCol(p.c1)}${p.r1}:${numToCol(lastC)}${lastR}`);
  let bad = null;
  for (let i = 0; i < values.length && !bad; i++) for (let j = 0; j < values[i].length; j++) {
    const want = norm(values[i][j]), have = norm(got[i]?.[j]);
    if (want !== have && !(want !== '' && !isNaN(Number(want)) && Number(want) === Number(have.replace(/[$,]/g, '')))) { bad = `${numToCol(p.c1 + j)}${p.r1 + i} want=${want.slice(0, 30)} got=${have.slice(0, 30)}`; break; }
  }
  return { ok: !bad, detail: bad ? `read-back mismatch ${bad}` : `wrote ${values.length}x${ncols} at ${full}, read back matched`, read_back: [norm(got[0]?.[0]).slice(0, 60)] };
}

// Group by-key writes into one contiguous span per row. Gaps up to 3 cells are filled with the cell's current
// exported value so the paste does not change them; wider gaps split the run.
export function groupRowRuns(writes, grid) {
  const byRow = new Map();
  for (const [rn, c, v] of writes) { if (!byRow.has(rn)) byRow.set(rn, new Map()); byRow.get(rn).set(c, v); }
  const runs = [];
  for (const [rn, cols] of byRow) {
    const cs = [...cols.keys()].sort((a, b) => a - b);
    let cur = null;
    for (const c of cs) {
      if (cur && c - cur.c2 <= 4) {
        for (let k = cur.c2 + 1; k < c; k++) cur.cells.push(grid[rn - 1]?.[k - 1] ?? '');
        cur.cells.push(cols.get(c)); cur.c2 = c;
      } else { if (cur) runs.push(cur); cur = { rn, c1: c, c2: c, cells: [cols.get(c)] }; }
    }
    if (cur) runs.push(cur);
  }
  return runs;
}
// t1169u: Jobs rows keyed 'rise8 | Senior ...' also set URL (the key column) to the real link. The append
// wrote the label and the URL into the same cell, so read-back always failed one of them. When the key
// column is also a written field, that value wins for the append and is a second way to find the row.
export function keyFieldValue(r, fields, keyHeader) {
  const j = fields.findIndex(f => norm(f) === norm(keyHeader));
  const v = j >= 0 ? r[j + 1] : undefined;
  return (v === undefined || v === null || v === '') ? null : String(v);
}
export function findKeyRow(grid, kc, key, kv) {
  const at = want => grid.findIndex((g, i) => i > 0 && norm(g[kc]) === norm(want)) + 1;
  return at(key) || (kv ? at(kv) : 0);
}
// t1287u (GSYNC Nov 25 01:27 ET, F6126 want "Ready (staged)" got "Done", quarantined after 3 tries): a stale
// queued Status write tried to move a finished Board row backwards. Status is monotonic: Backlog < Todo <
// In Progress < In Review < Done. Done is terminal; Blocked may be set on any unfinished row and may be left
// for any status. A write that would regress is dropped (not pasted, not a read-back failure). op.allow_regress
// is the explicit override for a deliberate reopen.
const STATUS_RANK = { backlog: 0, todo: 1, ready: 1, staged: 1, queued: 1, 'in progress': 2, 'in review': 3, review: 3, done: 4 };
// Dec 4 2026 (rules/BOARD_STATUS_MAPPING.md): Done and Canceled are terminal (rank 4 and 'canceled'); Blocked,
// Failed and Deferred are unranked ('blocked', 'failed', 'deferred'): any of them may move to any non-terminal
// status and back, except that an existing Failed is never rewritten to Blocked by any guard mode.
const UNRANKED = new Set(['blocked', 'failed', 'deferred']);
function statusRank(v) {
  const s = norm(v).toLowerCase();
  if (!s) return -1;
  if (/^(canceled|cancelled|superseded|skipped|won.?t do)/.test(s)) return 'canceled';
  if (/^(failed|verify failed|check failed|needs attention)/.test(s)) return 'failed';
  if (/^(deferred|parked|snoozed|later)/.test(s)) return 'deferred';
  if (/^(blocked|waiting|needs rodney|pending rodney|on hold|hold\b)/.test(s)) return 'blocked';
  if (s in STATUS_RANK) return STATUS_RANK[s];
  for (const k of ['done', 'in review', 'in progress', 'ready', 'todo', 'backlog']) if (s.startsWith(k)) return STATUS_RANK[k];
  return null;
}
const isTerminal = r => r === 4 || r === 'canceled';
export function statusRegresses(cur, want) {
  const a = statusRank(cur), b = statusRank(want);
  if (a === -1 || a === null || b === null || b === -1) return false;
  if (isTerminal(a)) return a !== b;     // Done and Canceled are terminal
  if (a === 'failed' && b === 'blocked') return true;  // Failed is not Blocked
  if (UNRANKED.has(a) || UNRANKED.has(b) || isTerminal(b)) return false;
  return b < a;
}
export function dropStatusRegressions(writes, grid, statusCol, allow = false) {
  if (allow || !statusCol) return { keep: writes, dropped: [] };
  const keep = [], dropped = [];
  for (const w of writes) {
    const [rn, c, v] = w;
    if (c === statusCol && statusRegresses(grid[rn - 1]?.[c - 1], v)) dropped.push({ rn, want: norm(v).slice(0, 40), cur: norm(grid[rn - 1]?.[c - 1]).slice(0, 40) });
    else keep.push(w);
  }
  return { keep, dropped };
}
// MO-29 (Dec 4 2026): guard 'fill-blank' (every Board Tasks write from google_outbox). On an existing row a
// cell is written only when it is empty or already equal; a non-empty cell changes only for a forward Status
// move (Done and Canceled are terminal). Proper Titles, Agent names ('Claude (Mini)'), Sent-to-agent times and
// every other hand-set value are never replaced. New rows (appended IDs) are written in full.
// Board integrity (Dec 4 2026): a Failed row may move to any non-terminal status except Blocked (a retried
// Failed goes back to In Progress). A hand-set Blocked or Deferred is kept under fill-blank (MO-29); the
// 'protect' guard and unguarded writes let any non-terminal move land (rules/BOARD_STATUS_MAPPING.md rule 3).
export function statusForward(cur, want) {
  const a = statusRank(cur), b = statusRank(want);
  if (isTerminal(a)) return false;
  if (isTerminal(b)) return true;
  if (statusRegresses(cur, want)) return false;
  if (UNRANKED.has(b)) return typeof a === 'number' || (UNRANKED.has(a) && a !== b);
  if (a === 'failed') return typeof b === 'number';
  if (UNRANKED.has(a)) return false;
  return typeof a === 'number' && typeof b === 'number' && b > a;
}
// guard 'protect' (sheet_sync board-sync rows, which own their row state): a real change may land, but never
// a Done stepped back, a proper Title replaced by a slug, 'Claude (Mini)' shortened to 'Claude', or an existing
// Sent to agent / Done at time reset.
const SLUG_TITLE = /^T-\d+(-[a-z0-9]+)+$/;
export function protectedChange(field, cur, want) {
  if (field === 'Status') return statusRegresses(cur, want) || (isTerminal(statusRank(cur)) && statusRank(cur) !== statusRank(want));
  if (field === 'Title') return SLUG_TITLE.test(want) && !SLUG_TITLE.test(cur);
  if (field === 'Agent') return cur.toLowerCase().startsWith(want.toLowerCase()) && cur.length > want.length;
  if (field === 'Sent to agent' || field === 'Done at (ET)' || field === 'Done at') return true;
  return false;
}
export function dropGuarded(writes, grid, headers, newRows, mode = 'fill-blank') {
  const keep = [], dropped = [];
  for (const w of writes) {
    const [rn, c, v] = w;
    if (newRows.has(rn)) { keep.push(w); continue; }
    const cur = norm(grid[rn - 1]?.[c - 1]), want = norm(v), field = headers[c - 1] || '';
    let ok = cur === '' || cur === want;
    if (!ok) ok = mode === 'protect' ? !protectedChange(field, cur, want) : (field === 'Status' && statusForward(cur, want));
    if (ok) keep.push(w);
    else dropped.push({ rn, field, want: want.slice(0, 40), cur: cur.slice(0, 40) });
  }
  return { keep, dropped };
}
export function deltaWrites(writes, grid) { return writes.filter(([rn, c, v]) => norm(grid[rn - 1]?.[c - 1]) !== norm(v)); }
// Nov 24 2026 10 PM ET (GSYNC 'name-box mismatch want A5905 got A5904', 6 pending, 3 quarantined): by-key ops
// append new rows (rowNum = ++lastRow) but bulkByKey jumped straight to the new row with gotoRange, which has no
// beyond-grid fallback. Once the Tasks tab filled its grid (5904 rows) every coalesced board flush with a new key
// failed. Reuse beyondGridPlan: paste at the last grid row with that row's current values carried above the new
// cells (pasting auto-extends the grid), then record the pasted cells in the local grid so a later append row
// carries what was just written, not the stale empty export.
export async function pasteRowRun(page, tab, run, grid, deps = {}) {
  const go = deps.gotoRange || gotoRange, paste = deps.pasteTSV || pasteTSV;
  try { await go(page, `${quoteTab(tab)}!${numToCol(run.c1)}${run.rn}`); }
  catch (e) {
    const m = /name-box mismatch want (\S+) got (\S+)/.exec(String(e.message || e));
    const plan = m ? beyondGridPlan(m[1].split(':')[0], m[2].split(':')[0], grid, run.c1, run.cells.length) : null;
    if (!plan) throw e;
    await go(page, `${quoteTab(tab)}!${numToCol(run.c1)}${plan.start}`);
    await paste(page, toTSV([...plan.carry, run.cells]));
    noteCells(grid, run);
    return 'extended';
  }
  await paste(page, run.cells.map(rawCell).join('\t'));
  noteCells(grid, run);
  return 'ok';
}
function noteCells(grid, run) {
  while (grid.length < run.rn) grid.push([]);
  const row = grid[run.rn - 1] || (grid[run.rn - 1] = []);
  run.cells.forEach((v, j) => { row[run.c1 - 1 + j] = v === null || v === undefined ? '' : String(v); });
}
// Nov 27 2026 (sheet_sync.py): a versioned op carries the Version the Mini last saw per row. If another agent
// moved that row's Version cell since, skip the row (no cell of it is written) and report the conflict.
export function versionConflict(op, key, grid, rowNum, vcol) {
  if (vcol < 0 || !op.expect_versions || !(key in op.expect_versions)) return false;
  const have = norm(grid[rowNum - 1]?.[vcol]);
  return have !== '' && Number(have) !== Number(op.expect_versions[key]);
}
async function bulkByKey(page, id, op) {
  const fields = op.fields || [op.field];
  const rows = (Array.isArray(op.rows) && op.rows.length) ? op.rows : [[op.row_key, op.value]];
  const gid = await tabGid(page, op.tab);
  let grid = await exportCSV(page, id, gid);
  let headers = (grid[0] || []).map(norm);
  if (op.tab === 'Tasks' && fields.includes('Done at (ET)') && !headers.includes('Done at (ET)') && headers.includes('Done at')) {
    const c = headers.indexOf('Done at') + 1;
    await gotoRange(page, `${quoteTab(op.tab)}!${numToCol(c)}1`); await pasteTSV(page, 'Done at (ET)'); await waitSaved(page);
    grid = await exportCSV(page, id, gid); headers = (grid[0] || []).map(norm);
  }
  const missing = fields.filter(f => resolveField(headers, f) < 0);
  if (missing.length) return { ok: false, detail: `missing header ${missing[0]}`, headers, read_back: [] };
  const byRowNum = /^row number$/i.test(op.key_header || '');
  const kc = byRowNum ? -1 : headers.indexOf(norm(op.key_header));
  if (!byRowNum && kc < 0) return { ok: false, detail: `missing header ${op.key_header}`, headers, read_back: [] };
  let lastRow = 1; for (let i = grid.length - 1; i >= 1; i--) if (norm(grid[i]?.[byRowNum ? 0 : kc])) { lastRow = i + 1; break; }
  const vcol = op.version_field ? headers.indexOf(norm(op.version_field)) : -1; const conflicts = [];
  const appendF = new Set(op.append_fields || []);
  const writes = []; const newRows = new Set();
  for (const r of rows) {
    const key = String(r[0]);
    const kv = byRowNum ? null : keyFieldValue(r, fields, op.key_header);
    let rowNum = byRowNum ? Number(key) : findKeyRow(grid, kc, key, kv);
    if (rowNum >= 2 && versionConflict(op, key, grid, rowNum, vcol)) { conflicts.push(`${key} have=${norm(grid[rowNum - 1]?.[vcol])}`); continue; }
    if (!rowNum || rowNum < 2) { if (byRowNum) continue; rowNum = ++lastRow; newRows.add(rowNum); writes.push([rowNum, kc + 1, kv ?? key]); }
    fields.forEach((f, j) => {
      let v = r[j + 1]; if (v === undefined || v === null || v === '') return;
      const c = resolveField(headers, f) + 1; const cur = norm(grid[rowNum - 1]?.[c - 1]);
      if (appendF.has(f)) { if (cur.includes(norm(v))) return; v = cur ? `${cur} | ${v}` : v; }
      writes.push([rowNum, c, v]);
    });
  }
  if (writes.some(([rn]) => rn < 2)) return { ok: false, detail: 'refused: by-key write targeted header row 1', headers: [], read_back: [] };
  const statusCol = op.tab === 'Tasks' ? headers.indexOf('Status') + 1 : 0;
  const reg = dropStatusRegressions(writes, grid, statusCol, !!op.allow_regress);
  writes.length = 0; writes.push(...reg.keep);
  const guarded = ((op.guard === 'fill-blank' || op.guard === 'protect') && op.tab === 'Tasks') ? dropGuarded(writes, grid, headers, newRows, op.guard) : { keep: writes.slice(), dropped: [] };
  writes.length = 0; writes.push(...guarded.keep);
  // t1169u: retrying an op that already partly landed must not paste every cell again. The initial CSV
  // read is the idempotency read-back for matching cells; only send the delta to the grid editor.
  const cpre = conflicts.length ? `version conflict ${conflicts.join(' ')}; ` : '';
  // Nov 28 2026: ok + "wrote 0 cells" was treated as success and ops left the outbox unlanded.
  // No planned cells means the write did not happen; fail closed and leave the op pending.
  if (!writes.length && op.guard && (guarded.dropped.length || reg.dropped.length)) {
    // MO-29: every planned cell was protected on purpose; nothing to write is a success, not a failure.
    return { ok: true, conflicts, bad_cells: [], detail: cpre + `guarded: 0 cells needed (${guarded.dropped.length} protected, ${reg.dropped.length} status regressions dropped)`,
      headers: [], read_back: [], status_regress_dropped: reg.dropped.slice(0, 50), guard_dropped: guarded.dropped.slice(0, 50) };
  }
  if (!writes.length) {
    return { ok: false, conflicts, bad_cells: [], landed_cells: 0,
      detail: cpre + 'wrote 0 cells: no target cells planned or all were dropped',
      headers: [], read_back: [], status_regress_dropped: reg.dropped.slice(0, 50) };
  }
  const needed = deltaWrites(writes, grid);
  // 1123-2100: one paste per row (contiguous span, untouched cells keep their exported value) instead of one
  // name-box jump + paste per cell; 120-row Tasks ops (352 cells) never finished inside the 180 s timeout.
  const runs = groupRowRuns(needed, grid); const gridW = grid.map(r => [...(r || [])]);
  for (const run of runs) await pasteRowRun(page, op.tab, run, gridW);
  if (needed.length) { await waitSaved(page); grid = await exportCSV(page, id, gid); }
  // 1123-2120: a paste occasionally lands empty (seen on F4965, F4976). Re-paste only the mismatched cells once.
  const miss = writes.filter(([rn, c, v]) => norm(grid[rn - 1]?.[c - 1]) !== norm(v));
  if (miss.length && miss.length <= 40) {
    for (const [rn, c, v] of miss) { await pasteRowRun(page, op.tab, { rn, c1: c, c2: c, cells: [v] }, grid); await page.waitForTimeout(300); }
    await waitSaved(page);
    grid = await exportCSV(page, id, gid);
  }
  const bad = writes.find(([rn, c, v]) => norm(grid[rn - 1]?.[c - 1]) !== norm(v));
  // t1169u: one strict-validation reject (Tasks!F4976 'In progress' vs list 'In Progress') failed the whole
  // 20-row op every flush for 12 h. Report every rejected cell with its row key so the outbox can mark the
  // landed cells done and quarantine only the rejected ones.
  const keyOf = rn => byRowNum ? String(rn) : norm(grid[rn - 1]?.[kc]);
  const badCells = writes.filter(([rn, c, v]) => norm(grid[rn - 1]?.[c - 1]) !== norm(v))
    .map(([rn, c, v]) => ({ row_key: keyOf(rn), field: headers[c - 1] || numToCol(c), cell: `${numToCol(c)}${rn}`, want: norm(v).slice(0, 60), got: norm(grid[rn - 1]?.[c - 1]).slice(0, 60) }));
  return { ok: !bad, conflicts, bad_cells: badCells.slice(0, 50), landed_cells: writes.length - badCells.length, detail: cpre + (bad ? `read-back mismatch ${numToCol(bad[1])}${bad[0]} want=${JSON.stringify(norm(bad[2]).slice(0, 30))} got=${JSON.stringify(norm(grid[bad[0] - 1]?.[bad[1] - 1]).slice(0, 30))}` : `wrote ${writes.length} cells, read back matched`), headers: [], read_back: writes.slice(0, 3).map(w => norm(w[2]).slice(0, 40)), status_regress_dropped: reg.dropped.slice(0, 50), guard_dropped: guarded.dropped.slice(0, 50) };
}

// t1169u: a 20-row Tasks op takes ~106 s, so two ops in one call passed the 180 s parent timeout and the
// parent SIGKILLed the writer: every result was lost (TimeoutExpired) even for ops that had landed. The
// writer now stops starting ops once its budget is spent and returns 'deferred' for the rest.
export function estimateMs(op) {
  if (op.ranges) return 20000 + 4000 * op.ranges.length;
  return 20000 + 2500 * ((op.rows || []).length || 1);
}
export function budgetGate(startMs, nowMs, budgetMs, op, doneCount) {
  if (!budgetMs) return null;
  if (doneCount > 0 && nowMs - startMs + estimateMs(op) > budgetMs) return 'deferred: writer budget';
  return null;
}
export const BOARD_SHEET_ID = '1JTpsqMj6pWvJNHn9kRnVDMmrFU4bqCLoKsAYMCiBV90';
export async function runOps(ops, { budgetMs = Number(process.env.GS_WRITER_BUDGET_MS || 0), lockWaitMs = Number(process.env.GS_WRITER_LOCK_WAIT_MS || 300000) } = {}) {
  const results = [];
  const t0 = Date.now(); let started = 0;
  const bySheet = new Map();
  for (const op of ops) { if (!bySheet.has(op.spreadsheet_id)) bySheet.set(op.spreadsheet_id, []); bySheet.get(op.spreadsheet_id).push(op); }
  for (const [id, list] of bySheet) {
    try { await withProfileTab('docs.google.com', async ({ page }) => {
      await page.setViewportSize({ width: 1500, height: 1000 });
      await page.goto(`https://docs.google.com/spreadsheets/d/${id}/edit`, { waitUntil: 'domcontentloaded' });
      const ready = await page.waitForSelector('#t-name-box', { timeout: 45000 }).then(() => true).catch(() => false);
      if (!ready) { const u = page.url(); for (const op of list) results.push({ id: op.id, ok: false, detail: /accounts\.google/.test(u) ? 'google sign-in required in agent profile' : 'sheet editor did not load', headers: [], read_back: [] }); return; }
      await page.waitForTimeout(1500);
      for (const op of list) {
        const gate = budgetGate(t0, Date.now(), budgetMs, op, started);
        if (gate) { results.push({ id: op.id, ok: false, detail: gate, headers: [], read_back: [] }); continue; }
        // Nov 27 2026 Tasks-tab wipe: the Board's Tasks tab only takes keyed per-row upserts. No range
        // overwrite or clear-then-paste (Delete on a selection) may ever run there.
        if (op.spreadsheet_id === BOARD_SHEET_ID && op.kind === 'sheet_values' && [op.range, ...(op.ranges || []).map(r => r.range)].some(r => /^'?Tasks'?!/.test(String(r || '')))) { results.push({ id: op.id, ok: false, detail: 'refused: Board Tasks tab takes keyed per-row upserts only', headers: [], read_back: [] }); continue; }
        started++;
        const tOp = Date.now();
        try {
          let r;
          if (op.kind === 'sheet_values') {
            const parts = op.ranges ? op.ranges : [{ range: op.range, values: op.values }];
            r = { ok: true, detail: '', read_back: [] };
            r = parts.length > 1 ? await writeMulti(page, id, parts, budgetMs ? t0 + budgetMs - 20000 : 0) : await writeBlock(page, id, parts[0].range, parts[0].values || [], true);
            r.headers = [];
          } else if (op.kind === 'sheet_bulk_update_by_key' || op.kind === 'sheet_update_by_key') r = await bulkByKey(page, id, op);
          else r = { ok: false, detail: 'unsupported-in-code-backend', headers: [], read_back: [] };
          results.push({ id: op.id, ...r, detail: `${String(r.detail).slice(0, 110)} (${Math.round((Date.now() - tOp) / 1000)}s)` });
        } catch (e) { results.push({ id: op.id, ok: false, detail: `code-writer error ${String(e.message || e).slice(0, 100)}`, headers: [], read_back: [] }); }
      }
    }, { timeoutMs: 45000, lockWaitMs });
    } catch (e) {
      // site lock busy / browser down: say so per op (transient) instead of hanging until the parent kills us
      const seen = new Set(results.map(r => r.id));
      for (const op of list) if (!seen.has(op.id)) results.push({ id: op.id, ok: false, detail: `deferred: ${String(e.message || e).slice(0, 90)}`, headers: [], read_back: [] });
    }
  }
  return { results };
}

if (process.argv[1] && process.argv[1].endsWith('sheets_code_writer.mjs') && !process.argv.includes('--lib')) {
  let input = ''; for await (const c of process.stdin) input += c;
  const { ops } = JSON.parse(input || '{"ops":[]}');
  const out = await runOps(ops).catch(e => ({ results: [], error: String(e.message || e) }));
  process.stdout.write(JSON.stringify(out) + '\n');
  process.exit(0);
}
