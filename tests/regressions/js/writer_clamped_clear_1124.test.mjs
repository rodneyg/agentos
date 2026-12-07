// Nov 24 2026: clear block A1974:M2002 past the Log grid end (1997) was clamped to A1974:M1997 and every flush failed.
const mod = await import(process.env.WRITER_PATH || '../../../tools/sheets_code_writer.mjs');
let fails = 0;
const { clampedClearOk, gotoRangeForClear } = mod;
if (typeof clampedClearOk !== 'function') { console.error('clampedClearOk missing'); process.exit(1); }
if (!clampedClearOk('A1974:M2002', 'A1974:M1997')) { fails++; console.error('bottom-clamped clear must be accepted'); }
if (clampedClearOk('A1974:M2002', 'A1974:L1997')) { fails++; console.error('different end column must be refused'); }
if (clampedClearOk('A1974:M2002', 'A1:M1997')) { fails++; console.error('different start must be refused'); }
if (clampedClearOk('A1998:M2005', 'A1997:M1997')) { fails++; console.error('start past grid must be refused'); }
if (clampedClearOk('A1974', 'A1973')) { fails++; console.error('single cells are not clamped clears'); }
// fake page: name box clamps rows to 1997
const mk = (grid) => { let v = ''; const box = { fill: async (a) => { const m = /!([A-Z]+)(\d+)(?::([A-Z]+)(\d+))?$/.exec(a); v = m[3] ? `${m[1]}${m[2]}:${m[3]}${Math.min(Number(m[4]), grid)}` : `${m[1]}${Math.min(Number(m[2]), grid)}`; }, press: async () => {}, inputValue: async () => v, click: async () => {}, waitFor: async () => {} };
  return { locator: () => box, waitForTimeout: async () => {}, evaluate: async () => true, waitForSelector: async () => {} }; };
try { await gotoRangeForClear(mk(1997), 'Log!A1974:M2002'); } catch (e) { fails++; console.error('clamped clear threw: ' + e.message); }
let threw = false; try { await gotoRangeForClear(mk(1997), 'Log!A1998:M2005'); } catch (e) { threw = true; }
if (!threw) { fails++; console.error('a clear starting past the grid must still throw for beyondGridPlan'); }
console.log(fails ? 'FAIL' : 'OK'); process.exit(fails ? 1 : 0);
