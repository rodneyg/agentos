// Nov 24 2026 10 PM ET GSYNC: by-key append to Tasks!A5905 with a 5904-row grid ('name-box mismatch want A5905 got A5904').
import { pasteRowRun } from '../../../tools/sheets_code_writer.mjs';
import { readFileSync } from 'node:fs';
let fails = 0;
const grid = Array.from({ length: 5904 }, (_, i) => [`T-${i + 1}`, 'x', 'Done']);
const GRID_ROWS = { n: 5904 };
const calls = [];
const deps = {
  gotoRange: async (page, a1) => { calls.push(['goto', a1]); const m = /!([A-Z]+)(\d+)$/.exec(a1); if (Number(m[2]) > GRID_ROWS.n) throw new Error(`name-box mismatch want ${m[1]}${m[2]} got ${m[1]}${GRID_ROWS.n}`); },
  pasteTSV: async (page, tsv) => { calls.push(['paste', tsv]); const last = calls.filter(c => c[0] === 'goto').pop()[1]; const r = Number(/(\d+)$/.exec(last)[1]); GRID_ROWS.n = Math.max(GRID_ROWS.n, r + tsv.split('\n').length - 1); },
};
const r1 = await pasteRowRun({}, 'Tasks', { rn: 5905, c1: 1, c2: 3, cells: ['T-15200', 'new', 'Done'] }, grid, deps);
if (r1 !== 'extended') { fails++; console.error('append past grid must extend, got', r1); }
const p1 = calls.filter(c => c[0] === 'paste').pop()[1];
if (p1 !== 'T-5904\tx\tDone\nT-15200\tnew\tDone') { fails++; console.error('must carry row 5904 then the new row', JSON.stringify(p1)); }
// second append one row further must carry what was just written, never blank it
const r2 = await pasteRowRun({}, 'Tasks', { rn: 5907, c1: 1, c2: 1, cells: ['T-15201'] }, grid, deps);
const p2 = calls.filter(c => c[0] === 'paste').pop()[1];
if (r2 !== 'extended' || !p2.startsWith('T-15200\n')) { fails++; console.error('second append must carry the just-written row', r2, JSON.stringify(p2)); }
// inside the grid: plain paste, no carry
const r3 = await pasteRowRun({}, 'Tasks', { rn: 10, c1: 3, c2: 3, cells: ['Blocked'] }, grid, deps);
if (r3 !== 'ok' || calls.filter(c => c[0] === 'paste').pop()[1] !== 'Blocked') { fails++; console.error('in-grid write changed'); }
// far target still refuses (never carries the tab)
let threw = false; try { await pasteRowRun({}, 'Tasks', { rn: 9000, c1: 1, c2: 1, cells: ['x'] }, grid.slice(0, 100), deps); } catch { threw = true; }
if (!threw) { fails++; console.error('far target must refuse'); }
const src = readFileSync(new URL('../../../tools/sheets_code_writer.mjs', import.meta.url), 'utf8');
const bk = src.slice(src.indexOf('async function bulkByKey'));
if (/await gotoRange\(page, `\$\{quoteTab\(op\.tab\)\}!\$\{numToCol\((run\.c1|c)\)\}\$\{(run\.rn|rn)\}`\)/.test(bk)) { fails++; console.error('bulkByKey must not jump to row cells without the beyond-grid fallback'); }
console.log(fails ? 'FAIL' : 'OK'); process.exit(fails ? 1 : 0);
