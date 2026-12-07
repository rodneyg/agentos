// Nov 24 2026 GSYNC: the Name box can lag on a big tab; a late correct value must pass, a persistent mismatch must throw.
import { gotoRange } from '../../../tools/sheets_code_writer.mjs';
function seqPage(seq) {
  let i = 0; let fills = 0;
  const box = { click: async () => {}, fill: async () => { fills++; }, press: async () => {}, inputValue: async () => seq[Math.min(i++, seq.length - 1)] };
  return { page: { locator: () => box, waitForTimeout: async () => {}, keyboard: { press: async () => {} } }, fills: () => fills };
}
let fails = 0;
const a = seqPage(['A1', 'A1', 'A5953']);
await gotoRange(a.page, 'Tasks!A5953').catch(e => { fails++; console.error('late correct value must pass', e.message); });
if (a.fills() < 2) { fails++; console.error('must retype the jump once before giving up'); }
let threw = false; await gotoRange(seqPage(['A5904']).page, 'Tasks!A5905').catch(e => { threw = /want A5905 got A5904/.test(e.message); });
if (!threw) { fails++; console.error('persistent beyond-grid mismatch must still throw with the same message'); }
console.log(fails ? 'FAIL' : 'OK'); process.exit(fails ? 1 : 0);
